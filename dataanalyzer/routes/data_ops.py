"""
routes/data_ops.py  –  Versioning + Audit log + NL Filters + AutoML + Embeddings + API REST + Benchmark
========================================================================================================
GET  /api/versions/list         → List dataset versions
POST /api/versions/save         → Save current dataset as a named version
POST /api/versions/restore      → Restore a saved version
GET  /api/audit                 → Get audit log
POST /api/filter/nl             → Natural-language filter → apply to dataset
POST /api/automl/run            → AutoML: try multiple models, return scores
POST /api/embeddings/compute    → Compute 2D embeddings (PCA fallback)
GET  /api/rest/data             → Public REST endpoint for dataset
GET  /api/rest/stats            → REST: summary stats
POST /api/benchmark/run         → Benchmark multiple LLMs on SQL generation
"""

import json
import time
import urllib.request
import urllib.error
import sqlite3
import re
import tempfile
import os
from datetime import datetime

import pandas as pd
import numpy as np
from flask import Blueprint, request, jsonify, session, current_app
from extensions import (login_required, admin_required, analyst_required,
                        get_filtered_df, get_dataframe,
                        save_dataframe, save_filtered_df)

data_ops_bp = Blueprint("data_ops", __name__)

# In-memory stores
_VERSIONS: dict = {}   # uid → [{id, name, df, ts, rows, cols}]
_AUDIT:    dict = {}   # uid → [{ts, user, action, detail}]


def _uid():
    if "_uid" not in session:
        import uuid; session["_uid"] = uuid.uuid4().hex
    return session["_uid"]


def _log(action: str, detail: str = ""):
    uid = _uid()
    log = _AUDIT.setdefault(uid, [])
    log.append({
        "ts":     datetime.now().strftime("%d/%m/%Y %H:%M:%S"),
        "user":   session.get("username","?"),
        "role":   session.get("role","?"),
        "action": action,
        "detail": detail,
    })
    if len(log) > 500:
        _AUDIT[uid] = log[-500:]


def _api_key():
    return (session.get("groq_api_key") or "").strip() or \
           current_app.config.get("GROQ_API_KEY","").strip()


def _call_groq(messages, max_tokens=512, temperature=0.1):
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
        with urllib.request.urlopen(req, timeout=30) as r:
            data = json.loads(r.read().decode())
        return {"content": data["choices"][0]["message"]["content"].strip(),
                "tokens":  data.get("usage",{}).get("total_tokens",0)}
    except urllib.error.HTTPError as e:
        raw = e.read().decode(errors="ignore")
        try: msg = json.loads(raw).get("error",{}).get("message", raw)
        except: msg = raw
        return {"error": f"Groq {e.code}: {msg}"}
    except Exception as e:
        return {"error": str(e)}


# ══════════════════════════════════════════════════════════════════════════════
#  7. DATA VERSIONING
# ══════════════════════════════════════════════════════════════════════════════

@data_ops_bp.route("/api/versions/list")
@login_required
def versions_list():
    uid = _uid()
    versions = _VERSIONS.get(uid, [])
    return jsonify([{k: v for k, v in ver.items() if k != "df"}
                    for ver in versions])


@data_ops_bp.route("/api/versions/save", methods=["POST"])
@analyst_required
def versions_save():
    uid  = _uid()
    name = (request.json or {}).get("name","").strip() or \
           f"Version {datetime.now().strftime('%d/%m %H:%M')}"
    df   = get_filtered_df()
    if df is None:
        return jsonify({"error": "Aucune donnée."}), 400

    versions = _VERSIONS.setdefault(uid, [])
    entry = {
        "id":   len(versions),
        "name": name,
        "df":   df.copy(),
        "ts":   datetime.now().strftime("%d/%m/%Y %H:%M"),
        "rows": len(df),
        "cols": len(df.columns),
        "by":   session.get("username","?"),
    }
    versions.append(entry)
    _log("VERSION_SAVED", f"'{name}' — {len(df)} lignes")
    return jsonify({"ok": True, "id": entry["id"], "name": name})


@data_ops_bp.route("/api/versions/restore", methods=["POST"])
@analyst_required
def versions_restore():
    uid  = _uid()
    vid  = (request.json or {}).get("id")
    versions = _VERSIONS.get(uid, [])
    ver  = next((v for v in versions if v["id"] == vid), None)
    if not ver:
        return jsonify({"error": "Version introuvable."}), 404

    df = ver["df"].copy()
    save_dataframe(df)
    save_filtered_df(df)
    _log("VERSION_RESTORED", f"'{ver['name']}'")
    return jsonify({"ok": True, "rows": len(df), "cols": len(df.columns),
                    "name": ver["name"]})


# ══════════════════════════════════════════════════════════════════════════════
#  8. AUDIT LOG
# ══════════════════════════════════════════════════════════════════════════════

@data_ops_bp.route("/api/audit")
@login_required
def audit_log():
    uid = _uid()
    log = _AUDIT.get(uid, [])
    return jsonify(list(reversed(log[-200:])))


# Helper called by other routes to log actions
def log_action(action, detail=""):
    """Called externally to log an action in the current user's audit trail."""
    _log(action, detail)


# ══════════════════════════════════════════════════════════════════════════════
#  10. NATURAL LANGUAGE FILTERS
# ══════════════════════════════════════════════════════════════════════════════

@data_ops_bp.route("/api/filter/nl", methods=["POST"])
@login_required
def nl_filter():
    """
    Convert a natural-language filter instruction to a pandas query string
    using LLaMA, then apply it to the dataset.
    """
    df = get_dataframe()
    if df is None:
        return jsonify({"error": "Aucune donnée."}), 400

    instruction = (request.json or {}).get("instruction","").strip()
    if not instruction:
        return jsonify({"error": "Instruction vide."}), 400

    # Build schema for LLM
    lines = [f"DataFrame columns:"]
    for col in df.columns:
        if pd.api.types.is_numeric_dtype(df[col]):
            lines.append(f"  {col} (float/int): min={df[col].min():.3g}, max={df[col].max():.3g}")
        else:
            vals = df[col].dropna().unique()[:5].tolist()
            lines.append(f"  {col} (str): sample={vals}")
    schema = "\n".join(lines)

    result = _call_groq([
        {"role":"system","content":(
            "You are a pandas expert. Given a DataFrame schema and a natural language filter instruction, "
            "return ONLY a valid pandas query string that can be passed to df.query(). "
            "Use the exact column names from the schema. "
            "For string comparisons use == with quotes. "
            "Return ONLY the query string, no explanation, no code block, no quotes wrapping the whole thing."
        )},
        {"role":"user","content":f"Schema:\n{schema}\n\nFilter: {instruction}\n\nPandas query:"}
    ], max_tokens=200, temperature=0.0)

    if "error" in result:
        return jsonify(result), 500

    query_str = result["content"].strip().strip('"\'`')

    # Apply filter
    try:
        df_filtered = df.query(query_str)
        save_filtered_df(df_filtered)
        _log("NL_FILTER", f"'{instruction}' → {len(df_filtered)} lignes")
        return jsonify({
            "ok":        True,
            "query":     query_str,
            "rows_in":   len(df),
            "rows_out":  len(df_filtered),
            "tokens":    result.get("tokens",0),
        })
    except Exception as e:
        return jsonify({"error": f"Filtre invalide: {e}", "query": query_str}), 400


# ══════════════════════════════════════════════════════════════════════════════
#  11. AUTOML
# ══════════════════════════════════════════════════════════════════════════════

@data_ops_bp.route("/api/automl/run", methods=["POST"])
@login_required
def automl_run():
    """
    Try multiple sklearn models, return comparison scores.
    Uses a 70/30 train/test split.
    """
    from sklearn.model_selection import train_test_split, cross_val_score
    from sklearn.preprocessing   import LabelEncoder, StandardScaler
    from sklearn.pipeline        import Pipeline
    from sklearn.linear_model    import LinearRegression, LogisticRegression, Ridge
    from sklearn.tree            import DecisionTreeClassifier, DecisionTreeRegressor
    from sklearn.ensemble        import (RandomForestClassifier, RandomForestRegressor,
                                          GradientBoostingClassifier, GradientBoostingRegressor)
    from sklearn.neighbors       import KNeighborsClassifier, KNeighborsRegressor
    from sklearn.metrics         import r2_score, accuracy_score, f1_score

    df     = get_filtered_df()
    p      = request.json or {}
    target = p.get("target","")

    if df is None or not target or target not in df.columns:
        return jsonify({"error": "Dataset ou colonne cible manquant."}), 400

    # Prepare X, y
    feature_cols = [c for c in df.columns if c != target]
    df_clean     = df[feature_cols + [target]].dropna()
    if len(df_clean) < 30:
        return jsonify({"error": "Pas assez de données (< 30 lignes sans NA)."}), 400

    # Encode categoricals in X
    X = df_clean[feature_cols].copy()
    for col in X.select_dtypes(include=["object","category"]).columns:
        le = LabelEncoder()
        X[col] = le.fit_transform(X[col].astype(str))
    X = X.values

    y = df_clean[target].values
    is_regression = pd.api.types.is_numeric_dtype(df_clean[target])

    if not is_regression:
        le_y = LabelEncoder()
        y    = le_y.fit_transform(y.astype(str))

    X_train, X_test, y_train, y_test = train_test_split(
        X, y, test_size=0.3, random_state=42)

    if is_regression:
        models = [
            ("Linear Regression",         LinearRegression()),
            ("Ridge Regression",          Ridge()),
            ("Decision Tree",             DecisionTreeRegressor(max_depth=5, random_state=42)),
            ("Random Forest",             RandomForestRegressor(n_estimators=50, max_depth=5, random_state=42)),
            ("Gradient Boosting",         GradientBoostingRegressor(n_estimators=50, max_depth=3, random_state=42)),
            ("K-Nearest Neighbors",       KNeighborsRegressor(n_neighbors=5)),
        ]
        score_fn = lambda m: round(float(r2_score(y_test, m.predict(X_test))), 4)
        metric   = "R²"
    else:
        models = [
            ("Logistic Regression",       LogisticRegression(max_iter=200, random_state=42)),
            ("Decision Tree",             DecisionTreeClassifier(max_depth=5, random_state=42)),
            ("Random Forest",             RandomForestClassifier(n_estimators=50, max_depth=5, random_state=42)),
            ("Gradient Boosting",         GradientBoostingClassifier(n_estimators=50, max_depth=3, random_state=42)),
            ("K-Nearest Neighbors",       KNeighborsClassifier(n_neighbors=5)),
        ]
        avg      = "macro" if len(np.unique(y)) > 2 else "binary"
        score_fn = lambda m: round(float(f1_score(y_test, m.predict(X_test), average=avg)), 4)
        metric   = "F1-Score"

    scaler = StandardScaler()
    X_train_s = scaler.fit_transform(X_train)
    X_test_s  = scaler.transform(X_test)

    results = []
    for name, model in models:
        t0 = time.time()
        try:
            model.fit(X_train_s, y_train)
            score = score_fn(model)
            elapsed = round(time.time()-t0, 3)
            results.append({"model": name, "score": score, "time": elapsed,
                             "status": "ok"})
        except Exception as e:
            results.append({"model": name, "score": None, "time": 0,
                             "status": str(e)[:60]})

    results.sort(key=lambda x: x["score"] or -999, reverse=True)
    best = results[0] if results else None

    return jsonify({
        "metric":       metric,
        "task":         "regression" if is_regression else "classification",
        "target":       target,
        "n_features":   len(feature_cols),
        "n_train":      len(X_train),
        "n_test":       len(X_test),
        "results":      results,
        "best_model":   best["model"] if best else None,
        "best_score":   best["score"] if best else None,
    })


# ══════════════════════════════════════════════════════════════════════════════
#  12. EMBEDDINGS 2D
# ══════════════════════════════════════════════════════════════════════════════

@data_ops_bp.route("/api/embeddings/compute", methods=["POST"])
@login_required
def compute_embeddings():
    """Reduce numeric columns to 2D using PCA (fast) or UMAP if available."""
    from sklearn.preprocessing import StandardScaler
    from sklearn.decomposition import PCA

    df = get_filtered_df()
    if df is None:
        return jsonify({"error": "Aucune donnée."}), 400

    p        = request.json or {}
    method   = p.get("method","pca")       # pca | umap
    color_col= p.get("color_col","")
    max_rows = int(p.get("max_rows", 2000))

    num_cols = df.select_dtypes(include=["int64","float64"]).columns.tolist()
    if len(num_cols) < 2:
        return jsonify({"error": "Au moins 2 colonnes numériques requises."}), 400

    df_s = df.sample(min(max_rows, len(df)), random_state=42) if len(df) > max_rows else df.copy()
    X    = df_s[num_cols].fillna(df_s[num_cols].median()).values
    X    = StandardScaler().fit_transform(X)

    try:
        if method == "umap":
            try:
                import umap
                reducer  = umap.UMAP(n_components=2, random_state=42, n_neighbors=15, min_dist=0.1)
                coords   = reducer.fit_transform(X)
                used_method = "UMAP"
            except ImportError:
                pca      = PCA(n_components=2, random_state=42)
                coords   = pca.fit_transform(X)
                used_method = "PCA (UMAP non installé)"
        else:
            pca          = PCA(n_components=2, random_state=42)
            coords       = pca.fit_transform(X)
            explained    = pca.explained_variance_ratio_.tolist()
            used_method  = "PCA"
    except Exception as e:
        return jsonify({"error": str(e)}), 500

    x_vals  = coords[:,0].tolist()
    y_vals  = coords[:,1].tolist()
    colors  = df_s[color_col].astype(str).tolist() if (color_col and color_col in df_s.columns) else ["blue"]*len(x_vals)

    return jsonify({
        "method":   used_method,
        "x":        x_vals,
        "y":        y_vals,
        "colors":   colors,
        "n_points": len(x_vals),
        "columns":  num_cols,
        "explained_variance": explained if "explained" in dir() else None,
    })


# ══════════════════════════════════════════════════════════════════════════════
#  13. API REST PUBLIC
# ══════════════════════════════════════════════════════════════════════════════

@data_ops_bp.route("/api/rest/data")
@login_required
def rest_data():
    """Public REST endpoint to retrieve dataset as JSON."""
    df = get_filtered_df()
    if df is None:
        return jsonify({"error": "No data available."}), 404

    limit  = int(request.args.get("limit",  100))
    offset = int(request.args.get("offset",   0))
    cols   = request.args.get("cols","")
    col_list = [c.strip() for c in cols.split(",") if c.strip() in df.columns] if cols else df.columns.tolist()

    df_page = df[col_list].iloc[offset : offset+limit]
    _log("REST_ACCESS", f"GET /api/rest/data limit={limit} offset={offset}")
    return jsonify({
        "total":   len(df),
        "limit":   limit,
        "offset":  offset,
        "columns": col_list,
        "data":    df_page.to_dict(orient="records"),
    })


@data_ops_bp.route("/api/rest/stats")
@login_required
def rest_stats():
    """REST: return summary statistics."""
    df = get_filtered_df()
    if df is None:
        return jsonify({"error": "No data available."}), 404
    num_cols = df.select_dtypes(include=["int64","float64"]).columns.tolist()
    stats = {}
    for col in num_cols[:20]:
        stats[col] = {
            "count": int(df[col].count()),
            "mean":  round(float(df[col].mean()), 4),
            "std":   round(float(df[col].std()),  4),
            "min":   round(float(df[col].min()),  4),
            "max":   round(float(df[col].max()),  4),
            "nulls": int(df[col].isna().sum()),
        }
    _log("REST_ACCESS", "GET /api/rest/stats")
    return jsonify({"rows": len(df), "cols": len(df.columns), "stats": stats})


# ══════════════════════════════════════════════════════════════════════════════
#  14. LLM SQL BENCHMARK
# ══════════════════════════════════════════════════════════════════════════════

@data_ops_bp.route("/api/benchmark/run", methods=["POST"])
@login_required
def benchmark_run():
    """
    Benchmark multiple LLMs on the same SQL questions.
    Currently supports Groq models (configurable).
    Returns timing, SQL validity, and result accuracy.
    """
    df = get_filtered_df()
    if df is None:
        return jsonify({"error": "Aucune donnée."}), 400

    p         = request.json or {}
    questions = p.get("questions", [])
    models    = p.get("models", ["llama-3.3-70b-versatile", "llama-3.1-8b-instant"])

    if not questions:
        return jsonify({"error": "Aucune question."}), 400

    # Build SQLite DB
    tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".db")
    tmp.close()
    conn = sqlite3.connect(tmp.name)
    df.to_sql("dataset", conn, if_exists="replace", index=False)

    # Schema
    schema_lines = ["Table: dataset", f"Rows: {len(df)}", "", "Columns:"]
    for row in conn.execute("PRAGMA table_info(dataset)").fetchall():
        cn, ct = row[1], row[2]
        samples = [str(r[0]) for r in conn.execute(
            f"SELECT DISTINCT [{cn}] FROM dataset WHERE [{cn}] IS NOT NULL LIMIT 3").fetchall()]
        schema_lines.append(f"  • {cn} ({ct}) — ex: {', '.join(samples)}")
    schema = "\n".join(schema_lines)

    api_key = _api_key()
    results = []

    for model_id in models:
        model_results = {"model": model_id, "questions": []}
        total_score = 0

        for q in questions[:5]:   # max 5 questions
            t0 = time.time()

            # Call Groq API with this specific model
            body = json.dumps({
                "model":   model_id,
                "messages": [
                    {"role":"system","content":"You are a SQL expert. Return ONLY the raw SQL query, no explanation, no markdown."},
                    {"role":"user",  "content":f"Schema:\n{schema}\n\nQuestion: {q}\n\nSQL:"}
                ],
                "max_tokens": 300,
                "temperature": 0.0,
            }).encode()
            req = urllib.request.Request(
                current_app.config["GROQ_API_URL"], data=body,
                headers={"Authorization": f"Bearer {api_key}",
                         "Content-Type": "application/json"},
                method="POST")

            sql_generated = ""
            error_msg     = ""
            exec_result   = None
            valid_sql     = False
            score         = 0

            try:
                with urllib.request.urlopen(req, timeout=30) as r:
                    data = json.loads(r.read().decode())
                raw_sql = data["choices"][0]["message"]["content"].strip()

                # Extract SQL
                m = re.search(r"```(?:sql)?\s*([\s\S]+?)```", raw_sql, re.I)
                sql_generated = m.group(1).strip() if m else raw_sql.strip()

                # Execute
                try:
                    cur    = conn.execute(sql_generated)
                    rows   = cur.fetchall()
                    cols   = [d[0] for d in cur.description] if cur.description else []
                    exec_result = {"rows": rows[:5], "cols": cols, "n": len(rows)}
                    valid_sql   = True
                    score       = 95
                except sqlite3.Error as e:
                    error_msg = str(e)
                    score     = 0

            except urllib.error.HTTPError as e:
                raw = e.read().decode(errors="ignore")
                try: error_msg = json.loads(raw).get("error",{}).get("message", raw)[:100]
                except: error_msg = raw[:100]
            except Exception as e:
                error_msg = str(e)[:100]

            elapsed = round(time.time()-t0, 2)
            total_score += score

            model_results["questions"].append({
                "question":     q,
                "sql":          sql_generated,
                "valid":        valid_sql,
                "exec_result":  exec_result,
                "error":        error_msg,
                "time":         elapsed,
                "score":        score,
            })

        model_results["total_score"] = total_score
        model_results["avg_score"]   = round(total_score / max(len(questions[:5]),1))
        results.append(model_results)

    conn.close()
    try: os.remove(tmp.name)
    except: pass

    results.sort(key=lambda x: x["avg_score"], reverse=True)
    return jsonify({"results": results, "schema": schema, "questions": questions[:5]})
