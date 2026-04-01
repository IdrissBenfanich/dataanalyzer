"""
routes/ai_agent.py – NL→SQL Agent
===================================
Exact same logic as benchmarktest/app.py, integrated into DataAnalyzer.

Uses the dataset already loaded via the home page (in-memory store).
Falls back to uploading a new file if no dataset is loaded.

GET  /ai_agent                → Agent page
POST /api/ai/query            → NL→SQL via Groq + execute
POST /api/ai/execute_raw      → Execute raw SQL
POST /api/ai/schema           → Return DB schema
"""

import os
import re
import sqlite3
import tempfile
import time
import uuid

import pandas as pd
from flask import Blueprint, render_template, request, jsonify, session, current_app
from extensions import login_required, get_filtered_df

ai_agent_bp = Blueprint("ai_agent", __name__)

# ── SQLite cache  uid → {path, table, schema, col_info, rows, cols} ───────────
_DB_CACHE: dict = {}


# ─────────────────────────── Helpers ─────────────────────────────────────────

def _uid() -> str:
    if "_uid" not in session:
        session["_uid"] = uuid.uuid4().hex
    return session["_uid"]


def _api_key() -> str:
    """Key always comes from config.py — no UI input needed."""
    return current_app.config.get("GROQ_API_KEY", "").strip()


def _get_or_build_db() -> tuple:
    """
    Returns (db_path, table, schema, col_info, error).
    Builds SQLite from the in-memory dataset if cache is stale.
    """
    uid = _uid()
    df  = get_filtered_df()

    if df is None or df.empty:
        return None, None, None, None, "Aucune donnée chargée. Importez un fichier depuis l'Accueil."

    # Check cache validity
    cache_key = (len(df), tuple(df.columns))
    cached    = _DB_CACHE.get(uid)
    if cached and cached.get("key") == cache_key and os.path.exists(cached["path"]):
        return cached["path"], cached["table"], cached["schema"], cached["col_info"], None

    # Build fresh SQLite DB
    try:
        tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".db", prefix=f"da_{uid}_")
        tmp.close()

        conn = sqlite3.connect(tmp.name)
        df.to_sql("dataset", conn, if_exists="replace", index=False)

        # Schema string
        lines = [f"Table : dataset", f"Lignes : {len(df)}", "", "Colonnes :"]
        for row in conn.execute("PRAGMA table_info(dataset)").fetchall():
            col_name, col_type = row[1], row[2]
            samples = [
                str(r[0]) for r in conn.execute(
                    f"SELECT DISTINCT [{col_name}] FROM dataset "
                    f"WHERE [{col_name}] IS NOT NULL LIMIT 5"
                ).fetchall()
            ]
            lines.append(f"  • {col_name} ({col_type}) — ex: {', '.join(samples) or '—'}")
        schema = "\n".join(lines)
        conn.close()

        col_info = {
            col: ("numeric" if pd.api.types.is_numeric_dtype(df[col]) else "categorical")
            for col in df.columns
        }

        _DB_CACHE[uid] = {
            "path":     tmp.name,
            "table":    "dataset",
            "schema":   schema,
            "col_info": col_info,
            "rows":     len(df),
            "cols":     len(df.columns),
            "key":      cache_key,
        }
        return tmp.name, "dataset", schema, col_info, None

    except Exception as e:
        return None, None, None, None, f"Erreur SQLite : {e}"


def _call_llama(messages: list, system: str) -> dict:
    """Call Groq API using the official SDK. Returns {content, tokens} or {error}."""
    api_key = _api_key()
    if not api_key:
        return {"error": "Clé API Groq manquante dans config.py."}

    try:
        from groq import Groq
        client   = Groq(api_key=api_key)
        response = client.chat.completions.create(
            model="llama-3.3-70b-versatile",
            temperature=0,
            messages=[{"role": "system", "content": system}, *messages],
        )
        content = response.choices[0].message.content.strip()
        tokens  = getattr(response.usage, "total_tokens", 0) if response.usage else 0
        return {"content": content, "tokens": tokens}

    except Exception as e:
        return {"error": f"Erreur API Groq : {e}"}


def _extract_sql(raw: str) -> str:
    raw   = raw.strip()
    match = re.search(r"```(?:sql)?\s*([\s\S]+?)```", raw, re.IGNORECASE)
    if match:
        return match.group(1).strip()

    lines, sql_lines, inside = raw.splitlines(), [], False
    for line in lines:
        if not inside and re.match(
            r"^\s*(SELECT|WITH|INSERT|UPDATE|DELETE|CREATE|DROP|ALTER)\b",
            line, re.IGNORECASE
        ):
            inside = True
        if inside:
            sql_lines.append(line)

    return "\n".join(sql_lines).strip() if sql_lines else raw.strip()


def _execute_sql(db_path: str, sql: str) -> dict:
    try:
        conn = sqlite3.connect(db_path)
        conn.row_factory = sqlite3.Row
        t0     = time.time()
        cursor = conn.execute(sql)
        rows   = cursor.fetchall()
        elapsed = round((time.time() - t0) * 1000, 1)
        cols    = [d[0] for d in cursor.description] if cursor.description else []
        conn.close()
        return {
            "columns":    cols,
            "rows":       [list(r) for r in rows[:500]],
            "row_count":  len(rows),
            "elapsed_ms": elapsed,
        }
    except sqlite3.Error as e:
        return {"error": str(e)}


# ─────────────────────────── Routes ──────────────────────────────────────────

@ai_agent_bp.route("/ai_agent")
@login_required
def ai_agent():
    db_path, table, schema, col_info, err = _get_or_build_db()
    has_data = err is None

    uid    = _uid()
    cached = _DB_CACHE.get(uid, {})

    return render_template(
        "ai_agent.html",
        has_data  = has_data,
        schema    = schema,
        table     = table,
        col_info  = col_info or {},
        rows      = cached.get("rows", 0),
        cols      = cached.get("cols", 0),
    )


@ai_agent_bp.route("/api/ai/query", methods=["POST"])
@login_required
def nl_to_sql():
    """NL question → LLaMA generates SQL → execute → return all."""
    db_path, table, schema, _, err = _get_or_build_db()
    if err:
        return jsonify({"error": err}), 400

    payload  = request.json or {}
    question = payload.get("question", "").strip()
    if not question:
        return jsonify({"error": "Question vide."}), 400

    system = (
        "Tu es un expert SQL. On te donne le schéma d'une table SQLite "
        "et une question en langage naturel. "
        "Tu dois répondre UNIQUEMENT avec la requête SQL, sans aucune explication, "
        "sans texte avant ni après, sans markdown. "
        "La requête doit être valide SQLite. "
        "Utilise des crochets [] pour les noms de colonnes avec espaces. "
        "Ne fabrique jamais de colonnes qui ne sont pas dans le schéma."
    )
    user = (
        f"Schéma de la base :\n{schema}\n\n"
        f"Question : {question}\n\n"
        f"Requête SQL :"
    )

    t_start = time.time()
    result  = _call_llama([{"role": "user", "content": user}], system)
    gen_time = round(time.time() - t_start, 2)

    if "error" in result:
        return jsonify({"error": result["error"]}), 500

    sql         = _extract_sql(result["content"])
    exec_result = _execute_sql(db_path, sql)

    return jsonify({
        "question": question,
        "sql":      sql,
        "gen_time": gen_time,
        "tokens":   result.get("tokens", 0),
        "model":    "llama-3.3-70b-versatile",
        **exec_result,
    })


@ai_agent_bp.route("/api/ai/execute_raw", methods=["POST"])
@login_required
def execute_raw():
    db_path, _, _, _, err = _get_or_build_db()
    if err:
        return jsonify({"error": err}), 400

    sql = (request.json or {}).get("sql", "").strip()
    if not sql:
        return jsonify({"error": "Requête vide."}), 400

    return jsonify(_execute_sql(db_path, sql))


@ai_agent_bp.route("/api/ai/schema", methods=["POST"])
@login_required
def get_schema():
    _, table, schema, _, err = _get_or_build_db()
    if err:
        return jsonify({"error": err}), 400
    return jsonify({"schema": schema, "table": table})
