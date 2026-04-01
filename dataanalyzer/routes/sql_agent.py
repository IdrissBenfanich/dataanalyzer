"""
routes/sql_agent.py – NL→SQL Agent blueprint
=============================================
Transforms natural-language questions into SQL queries using
LLaMA 3.3 70B (Groq), executes them on a SQLite database built
from the loaded dataset, and returns results.

GET  /sql_agent                   → Agent page
POST /api/sql/query               → NL→SQL + execute
POST /api/sql/execute_raw         → Execute raw SQL typed by user
POST /api/sql/schema              → Return DB schema
POST /api/sql/set_key             → Save Groq API key in session
"""

import json
import sqlite3
import tempfile
import os
import time
import urllib.request
import urllib.error

import pandas as pd
from flask import (Blueprint, render_template, request,
                   jsonify, session, current_app, g)
from extensions import login_required, get_filtered_df

sql_agent_bp = Blueprint("sql_agent", __name__)

# ── In-memory SQLite cache: uid → (db_path, table_name, schema) ──────────────
_DB_CACHE: dict = {}


# ─────────────────────────── Helpers ─────────────────────────────────────────

def _uid():
    if "_uid" not in session:
        import uuid
        session["_uid"] = uuid.uuid4().hex
    return session["_uid"]


def _get_or_build_db() -> tuple:
    """
    Returns (db_path, table_name, schema_str, error_str).
    Builds a SQLite file from the current filtered DataFrame if not cached.
    """
    uid = _uid()
    df  = get_filtered_df()

    if df is None or df.empty:
        return None, None, None, "Aucune donnée chargée. Importez un fichier depuis Accueil."

    # Rebuild if shape changed (user re-uploaded)
    cached = _DB_CACHE.get(uid)
    cache_key = (len(df), tuple(df.columns))
    if cached and cached.get("key") == cache_key and os.path.exists(cached["path"]):
        return cached["path"], cached["table"], cached["schema"], None

    # Build new SQLite file
    try:
        tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".db", prefix=f"da_{uid}_")
        tmp.close()
        conn = sqlite3.connect(tmp.name)
        table_name = "dataset"
        df.to_sql(table_name, conn, if_exists="replace", index=False)
        schema = _build_schema(conn, table_name, df)
        conn.close()
        _DB_CACHE[uid] = {
            "path":   tmp.name,
            "table":  table_name,
            "schema": schema,
            "key":    cache_key,
        }
        return tmp.name, table_name, schema, None
    except Exception as e:
        return None, None, None, f"Erreur construction base : {str(e)}"


def _build_schema(conn: sqlite3.Connection, table: str, df: pd.DataFrame) -> str:
    """Build a human-readable + LLM-friendly schema description."""
    lines = [f"Table : {table}"]
    lines.append(f"Lignes : {len(df)}")
    lines.append("")
    lines.append("Colonnes :")
    cursor = conn.execute(f"PRAGMA table_info({table})")
    for row in cursor.fetchall():
        col_name = row[1]
        col_type = row[2]
        # Add sample values for context
        sample_q = conn.execute(
            f"SELECT DISTINCT [{col_name}] FROM {table} "
            f"WHERE [{col_name}] IS NOT NULL LIMIT 5"
        )
        samples = [str(r[0]) for r in sample_q.fetchall()]
        sample_str = ", ".join(samples) if samples else "—"
        lines.append(f"  • {col_name} ({col_type}) — ex: {sample_str}")
    return "\n".join(lines)


def _call_groq(messages: list) -> dict:
    """Call Groq chat API. Returns {content, tokens} or {error}."""
    api_key = (session.get("groq_api_key") or "").strip() or \
              current_app.config.get("GROQ_API_KEY", "").strip()
    if not api_key:
        return {"error": "Clé API Groq manquante. Entrez-la dans le panneau latéral."}

    body = json.dumps({
        "model":       current_app.config["GROQ_MODEL"],
        "messages":    messages,
        "max_tokens":  512,
        "temperature": 0.1,   # low temp for deterministic SQL
        "stream":      False,
    }).encode("utf-8")

    req = urllib.request.Request(
        current_app.config["GROQ_API_URL"],
        data=body,
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type":  "application/json",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        content = data["choices"][0]["message"]["content"].strip()
        tokens  = data.get("usage", {}).get("total_tokens", 0)
        return {"content": content, "tokens": tokens}
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", errors="ignore")
        try:
            msg = json.loads(raw).get("error", {}).get("message", raw)
        except Exception:
            msg = raw
        return {"error": f"Groq API {e.code}: {msg}"}
    except Exception as e:
        return {"error": f"Erreur réseau : {str(e)}"}


def _extract_sql(raw: str) -> str:
    """Strip markdown fences and extract the SQL statement."""
    # Remove ```sql ... ``` or ``` ... ```
    import re
    raw = raw.strip()
    match = re.search(r"```(?:sql)?\s*([\s\S]+?)```", raw, re.IGNORECASE)
    if match:
        return match.group(1).strip()
    # Fallback: take first SELECT/WITH/INSERT/... line onwards
    lines = raw.splitlines()
    sql_lines = []
    inside = False
    for line in lines:
        if not inside and re.match(r"^\s*(SELECT|WITH|INSERT|UPDATE|DELETE|CREATE|DROP|ALTER)\b",
                                   line, re.IGNORECASE):
            inside = True
        if inside:
            sql_lines.append(line)
    return "\n".join(sql_lines).strip() if sql_lines else raw.strip()


def _execute_sql(db_path: str, sql: str) -> dict:
    """Execute SQL and return {columns, rows, row_count} or {error}."""
    try:
        conn = sqlite3.connect(db_path)
        conn.row_factory = sqlite3.Row
        t0     = time.time()
        cursor = conn.execute(sql)
        rows   = cursor.fetchall()
        elapsed = round((time.time() - t0) * 1000, 1)
        cols   = [d[0] for d in cursor.description] if cursor.description else []
        conn.close()
        return {
            "columns":   cols,
            "rows":      [list(r) for r in rows[:500]],   # cap at 500 rows
            "row_count": len(rows),
            "elapsed_ms": elapsed,
        }
    except sqlite3.Error as e:
        return {"error": str(e)}


# ─────────────────────────── Routes ──────────────────────────────────────────

@sql_agent_bp.route("/sql_agent")
@login_required
def sql_agent():
    df       = get_filtered_df()
    has_data = df is not None and not df.empty
    schema   = None
    table    = None
    col_info = {}

    if has_data:
        _, table, schema, _ = _get_or_build_db()
        for col in df.columns:
            if pd.api.types.is_numeric_dtype(df[col]):
                col_info[col] = "numeric"
            else:
                col_info[col] = "categorical"

    api_configured = bool(
        (session.get("groq_api_key") or "").strip() or
        current_app.config.get("GROQ_API_KEY", "").strip()
    )

    return render_template("sql_agent.html",
                           has_data=has_data,
                           schema=schema,
                           table=table,
                           col_info=col_info,
                           rows=len(df) if has_data else 0,
                           cols=len(df.columns) if has_data else 0,
                           api_configured=api_configured)


@sql_agent_bp.route("/api/sql/set_key", methods=["POST"])
@login_required
def set_api_key():
    key = (request.json or {}).get("api_key", "").strip()
    if not key:
        return jsonify({"error": "Clé vide."}), 400
    session["groq_api_key"] = key
    return jsonify({"ok": True})


@sql_agent_bp.route("/api/sql/schema", methods=["POST"])
@login_required
def get_schema():
    _, table, schema, err = _get_or_build_db()
    if err:
        return jsonify({"error": err}), 400
    return jsonify({"schema": schema, "table": table})


@sql_agent_bp.route("/api/sql/query", methods=["POST"])
@login_required
def nl_to_sql():
    """NL question → LLaMA SQL generation → execute → return all."""
    db_path, table, schema, err = _get_or_build_db()
    if err:
        return jsonify({"error": err}), 400

    payload  = request.json or {}
    question = payload.get("question", "").strip()
    if not question:
        return jsonify({"error": "Question vide."}), 400

    # ── Build prompt ──────────────────────────────────────────────────────────
    system = (
        "Tu es un expert SQL. On te donne le schéma d'une table SQLite "
        "et une question en langage naturel. "
        "Tu dois répondre UNIQUEMENT avec la requête SQL, sans aucune explication, "
        "sans texte avant ni après, sans markdown. "
        "La requête doit être valide SQLite. "
        "Utilise des guillemets doubles ou crochets [] pour les noms de colonnes avec espaces. "
        "Ne fabrique jamais de colonnes qui ne sont pas dans le schéma."
    )
    user = (
        f"Schéma de la base :\n{schema}\n\n"
        f"Question : {question}\n\n"
        f"Requête SQL :"
    )

    t_start = time.time()
    result  = _call_groq([
        {"role": "system", "content": system},
        {"role": "user",   "content": user},
    ])
    gen_time = round(time.time() - t_start, 2)

    if "error" in result:
        return jsonify({"error": result["error"]}), 500

    raw_sql = result["content"]
    sql     = _extract_sql(raw_sql)

    # ── Execute ───────────────────────────────────────────────────────────────
    exec_result = _execute_sql(db_path, sql)

    return jsonify({
        "question":   question,
        "sql":        sql,
        "gen_time":   gen_time,
        "tokens":     result.get("tokens", 0),
        "model":      current_app.config["GROQ_MODEL"],
        **exec_result,        # columns, rows, row_count, elapsed_ms  OR  error
    })


@sql_agent_bp.route("/api/sql/execute_raw", methods=["POST"])
@login_required
def execute_raw():
    """Execute a raw SQL query typed by the user."""
    db_path, table, schema, err = _get_or_build_db()
    if err:
        return jsonify({"error": err}), 400

    sql = (request.json or {}).get("sql", "").strip()
    if not sql:
        return jsonify({"error": "Requête vide."}), 400

    result = _execute_sql(db_path, sql)
    return jsonify(result)
