"""
routes/analytics.py  –  DB connectors + Anomaly detection + Custom AI prompts
==============================================================================
POST /api/db/connect        → Connect to PostgreSQL / MySQL / SQLite
POST /api/db/tables         → List tables from connected DB
POST /api/db/load_table     → Load a table as active dataset
GET  /api/anomalies         → Detect anomalies with IsolationForest
POST /api/prompts/save      → Save a custom AI prompt template
GET  /api/prompts/list      → List saved prompt templates
POST /api/prompts/run       → Run a saved prompt against the dataset
"""

import json
import time
import urllib.request
import urllib.error
from datetime import datetime

import pandas as pd
import numpy as np
from flask import Blueprint, request, jsonify, session, current_app
from extensions import (login_required, admin_required,
                        get_filtered_df, save_dataframe, save_filtered_df)

analytics_bp = Blueprint("analytics", __name__)

# In-memory stores
_DB_CONNS:   dict = {}   # uid → {type, conn_str, conn}
_PROMPTS:    dict = {}   # uid → [{id, name, prompt, created_at}]


def _uid():
    if "_uid" not in session:
        import uuid; session["_uid"] = uuid.uuid4().hex
    return session["_uid"]


def _api_key():
    return (session.get("groq_api_key") or "").strip() or \
           current_app.config.get("GROQ_API_KEY", "").strip()


def _call_groq(messages, max_tokens=1500, temperature=0.3):
    key = _api_key()
    if not key:
        return {"error": "Clé API Groq manquante."}
    body = json.dumps({
        "model": current_app.config["GROQ_MODEL"],
        "messages": messages,
        "max_tokens": max_tokens,
        "temperature": temperature,
        "stream": False,
    }).encode()
    req = urllib.request.Request(
        current_app.config["GROQ_API_URL"], data=body,
        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
        method="POST")
    try:
        with urllib.request.urlopen(req, timeout=45) as r:
            data = json.loads(r.read().decode())
        return {"content": data["choices"][0]["message"]["content"].strip(),
                "tokens": data.get("usage",{}).get("total_tokens",0)}
    except urllib.error.HTTPError as e:
        raw = e.read().decode(errors="ignore")
        try: msg = json.loads(raw).get("error",{}).get("message",raw)
        except: msg = raw
        return {"error": f"Groq API {e.code}: {msg}"}
    except Exception as e:
        return {"error": str(e)}


# ── Database connectors ───────────────────────────────────────────────────────

@analytics_bp.route("/api/db/connect", methods=["POST"])
@admin_required
def db_connect():
    """Connect to PostgreSQL, MySQL, or SQLite."""
    p       = request.json or {}
    db_type = p.get("type", "sqlite")   # sqlite | postgresql | mysql
    host    = p.get("host", "localhost")
    port    = p.get("port")
    dbname  = p.get("dbname", "")
    user    = p.get("user", "")
    password= p.get("password", "")
    filepath= p.get("filepath", "")     # for SQLite

    uid = _uid()

    try:
        if db_type == "sqlite":
            import sqlite3
            conn = sqlite3.connect(filepath or ":memory:")
            cursor = conn.cursor()
            cursor.execute("SELECT name FROM sqlite_master WHERE type='table'")
            tables = [r[0] for r in cursor.fetchall()]
            conn.close()
            _DB_CONNS[uid] = {"type": "sqlite", "filepath": filepath, "tables": tables}
            return jsonify({"ok": True, "tables": tables, "type": "sqlite"})

        elif db_type == "postgresql":
            try:
                import psycopg2
                port_ = int(port) if port else 5432
                conn = psycopg2.connect(host=host, port=port_, dbname=dbname,
                                        user=user, password=password, connect_timeout=5)
                cursor = conn.cursor()
                cursor.execute(
                    "SELECT tablename FROM pg_catalog.pg_tables "
                    "WHERE schemaname NOT IN ('pg_catalog','information_schema')")
                tables = [r[0] for r in cursor.fetchall()]
                conn.close()
                conn_str = f"host={host} port={port_} dbname={dbname} user={user} password={password}"
                _DB_CONNS[uid] = {"type": "postgresql", "conn_str": conn_str, "tables": tables}
                return jsonify({"ok": True, "tables": tables, "type": "postgresql"})
            except ImportError:
                return jsonify({"error": "psycopg2 non installé. `pip install psycopg2-binary`"}), 400

        elif db_type == "mysql":
            try:
                import mysql.connector
                port_ = int(port) if port else 3306
                conn  = mysql.connector.connect(host=host, port=port_, database=dbname,
                                                user=user, password=password, connection_timeout=5)
                cursor = conn.cursor()
                cursor.execute("SHOW TABLES")
                tables = [r[0] for r in cursor.fetchall()]
                conn.close()
                _DB_CONNS[uid] = {
                    "type": "mysql",
                    "cfg": {"host":host,"port":port_,"database":dbname,"user":user,"password":password},
                    "tables": tables
                }
                return jsonify({"ok": True, "tables": tables, "type": "mysql"})
            except ImportError:
                return jsonify({"error": "mysql-connector-python non installé."}), 400

        return jsonify({"error": f"Type inconnu : {db_type}"}), 400

    except Exception as e:
        return jsonify({"error": str(e)}), 500


@analytics_bp.route("/api/db/tables")
@login_required
def db_tables():
    conn_info = _DB_CONNS.get(_uid())
    if not conn_info:
        return jsonify({"error": "Aucune connexion active."}), 400
    return jsonify({"tables": conn_info.get("tables",[]), "type": conn_info.get("type")})


@analytics_bp.route("/api/db/load_table", methods=["POST"])
@admin_required
def db_load_table():
    table     = (request.json or {}).get("table","").strip()
    uid       = _uid()
    conn_info = _DB_CONNS.get(uid)
    if not conn_info or not table:
        return jsonify({"error": "Connexion ou table manquante."}), 400

    try:
        db_type = conn_info["type"]
        if db_type == "sqlite":
            import sqlite3
            conn = sqlite3.connect(conn_info["filepath"])
            df = pd.read_sql(f"SELECT * FROM [{table}] LIMIT 100000", conn)
            conn.close()
        elif db_type == "postgresql":
            import psycopg2
            conn = psycopg2.connect(conn_info["conn_str"])
            df = pd.read_sql(f'SELECT * FROM "{table}" LIMIT 100000', conn)
            conn.close()
        elif db_type == "mysql":
            import mysql.connector
            conn = mysql.connector.connect(**conn_info["cfg"])
            df = pd.read_sql(f"SELECT * FROM `{table}` LIMIT 100000", conn)
            conn.close()
        else:
            return jsonify({"error": "Type inconnu"}), 400

        save_dataframe(df)
        save_filtered_df(df)
        session["filename"]    = f"{table} ({db_type})"
        session["flash_msg"]   = f"✅ Table '{table}' chargée — {len(df):,} lignes."
        session["flash_type"]  = "success"
        return jsonify({"ok": True, "rows": len(df), "cols": len(df.columns),
                        "columns": df.columns.tolist()})
    except Exception as e:
        return jsonify({"error": str(e)}), 500


# ── Anomaly detection ─────────────────────────────────────────────────────────

@analytics_bp.route("/api/anomalies")
@login_required
def detect_anomalies():
    """
    Run IsolationForest on numeric columns.
    Returns anomaly rows + explanation per column.
    """
    from sklearn.ensemble import IsolationForest
    from sklearn.preprocessing import StandardScaler

    df = get_filtered_df()
    if df is None or df.empty:
        return jsonify({"error": "Aucune donnée disponible."}), 400

    contamination = float(request.args.get("contamination", 0.05))  # 5% default
    num_cols = df.select_dtypes(include=["int64","float64"]).columns.tolist()

    if len(num_cols) < 1:
        return jsonify({"error": "Aucune colonne numérique pour la détection."}), 400

    X = df[num_cols].fillna(df[num_cols].median())
    scaler = StandardScaler()
    Xs = scaler.fit_transform(X)

    iso = IsolationForest(contamination=contamination, random_state=42, n_jobs=-1)
    labels = iso.fit_predict(Xs)    # -1 = anomaly, 1 = normal
    scores = iso.score_samples(Xs)  # lower = more anomalous

    anomaly_mask = labels == -1
    n_anomalies  = int(anomaly_mask.sum())

    # Build anomaly rows
    anomaly_df = df[anomaly_mask].copy()
    anomaly_df["_anomaly_score"] = -scores[anomaly_mask]  # higher = worse
    anomaly_df = anomaly_df.sort_values("_anomaly_score", ascending=False).head(50)

    # Per-column stats: compare anomaly vs normal
    col_stats = []
    normal_df = df[~anomaly_mask]
    for col in num_cols:
        a_mean = float(anomaly_df[col].mean()) if col in anomaly_df.columns else 0
        n_mean = float(normal_df[col].mean())  if col in normal_df.columns  else 0
        a_std  = float(df[col].std())
        deviation = abs(a_mean - n_mean) / (a_std + 1e-9)
        col_stats.append({
            "col":            col,
            "normal_mean":    round(n_mean, 3),
            "anomaly_mean":   round(a_mean, 3),
            "deviation":      round(deviation, 2),
            "anomaly_pct":    round(deviation * 10, 1),
        })
    col_stats.sort(key=lambda x: x["deviation"], reverse=True)

    return jsonify({
        "n_total":    len(df),
        "n_anomalies":n_anomalies,
        "pct":        round(n_anomalies / len(df) * 100, 1),
        "contamination": contamination,
        "columns_used":  num_cols,
        "col_stats":     col_stats[:8],
        "anomaly_rows":  anomaly_df.head(20).to_dict(orient="records"),
        "columns":       anomaly_df.columns.tolist(),
    })


# ── Custom AI prompt templates ────────────────────────────────────────────────

@analytics_bp.route("/api/prompts/save", methods=["POST"])
@login_required
def save_prompt():
    uid = _uid()
    p   = request.json or {}
    name   = p.get("name","").strip()
    prompt = p.get("prompt","").strip()
    if not name or not prompt:
        return jsonify({"error": "Nom et prompt requis."}), 400

    prompts = _PROMPTS.setdefault(uid, [])
    entry = {
        "id":         len(prompts),
        "name":       name,
        "prompt":     prompt,
        "created_at": datetime.now().strftime("%d/%m/%Y %H:%M"),
        "use_count":  0,
    }
    # Update if same name
    idx = next((i for i,p_ in enumerate(prompts) if p_["name"]==name), None)
    if idx is not None: prompts[idx] = entry
    else:               prompts.append(entry)
    return jsonify({"ok": True, "prompts": prompts})


@analytics_bp.route("/api/prompts/list")
@login_required
def list_prompts():
    uid     = _uid()
    built_in = [
        {"id":"bi_1","name":"Résumé exécutif","prompt":"Génère un résumé exécutif en 3 points clés de ce dataset. Sois concis et percutant.","built_in":True},
        {"id":"bi_2","name":"Qualité des données","prompt":"Analyse la qualité des données : valeurs manquantes, doublons potentiels, outliers. Propose un plan de nettoyage prioritaire.","built_in":True},
        {"id":"bi_3","name":"Tendances cachées","prompt":"Identifie les tendances non évidentes et les corrélations surprenantes dans ce dataset. Explique leur potentielle signification business.","built_in":True},
        {"id":"bi_4","name":"Recommandations BI","prompt":"En tant que consultant BI, donne 5 recommandations actionables basées sur ce dataset pour améliorer la performance business.","built_in":True},
        {"id":"bi_5","name":"Analyse comparative","prompt":"Compare les différents segments/catégories du dataset. Lequel performe le mieux et pourquoi ?","built_in":True},
    ]
    custom = _PROMPTS.get(uid, [])
    return jsonify({"built_in": built_in, "custom": custom})


@analytics_bp.route("/api/prompts/run", methods=["POST"])
@login_required
def run_prompt():
    df = get_filtered_df()
    if df is None or df.empty:
        return jsonify({"error": "Aucune donnée disponible."}), 400

    p      = request.json or {}
    prompt = p.get("prompt","").strip()
    lang   = p.get("language","fr")
    if not prompt:
        return jsonify({"error": "Prompt vide."}), 400

    lang_label = {"fr":"français","en":"English","ar":"arabe","es":"español"}.get(lang,"français")

    # Build dataset summary
    num_cols = df.select_dtypes(include=["int64","float64"]).columns.tolist()
    cat_cols = df.select_dtypes(include=["object","category"]).columns.tolist()
    lines = [f"Dataset: {len(df)} lignes × {len(df.columns)} colonnes"]
    for col in num_cols[:10]:
        lines.append(f"• {col} [num]: min={df[col].min():.2g}, max={df[col].max():.2g}, moy={df[col].mean():.2g}")
    for col in cat_cols[:5]:
        top = df[col].mode().iloc[0] if not df[col].empty else "—"
        lines.append(f"• {col} [cat]: {df[col].nunique()} valeurs, top='{top}'")
    try:
        lines.append("\nAperçu:")
        lines.append(df.head(3).to_string(index=False))
    except: pass
    summary = "\n".join(lines)

    result = _call_groq([
        {"role":"system","content":f"Tu es un expert en analyse de données. Réponds en {lang_label}. Utilise Markdown. Dataset:\n{summary}"},
        {"role":"user",  "content": prompt}
    ], max_tokens=1500, temperature=0.4)

    if "error" in result:
        return jsonify(result), 500
    return jsonify({"content": result["content"], "tokens": result.get("tokens",0)})
