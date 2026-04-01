"""
routes/merge.py – Fusion & Nettoyage blueprint
===============================================
Full interactive fusion page — no page reloads, all via JSON API.

GET  /merge                    → Page (analyst + admin)
POST /api/merge/tables_info    → Get columns for selected tables
POST /api/merge/combine        → Combine selected tables + columns → returns data
POST /api/merge/clean          → Apply cleaning on merged data
POST /api/merge/filter         → Apply filters on merged data
POST /api/merge/chart          → Build a Plotly chart from merged data
GET  /api/merge/export         → Download merged+filtered data as CSV
"""

import io
import json

import pandas as pd
import plotly.express as px
import plotly.utils
from flask import Blueprint, render_template, request, jsonify, session, send_file
from extensions import analyst_required, login_required

merge_bp = Blueprint("merge", __name__)

# ── In-memory store for merged DataFrames ────────────────────────────────────
# uid → { "base": DataFrame, "working": DataFrame }
_MERGE_STORE: dict = {}


def _uid():
    if "_uid" not in session:
        import uuid; session["_uid"] = uuid.uuid4().hex
    return session["_uid"]


def _get_base():
    return _MERGE_STORE.get(_uid(), {}).get("base")


def _get_working():
    d = _MERGE_STORE.get(_uid(), {})
    return d.get("working") if d.get("working") is not None else d.get("base")


def _set_base(df):
    _MERGE_STORE.setdefault(_uid(), {})["base"] = df
    _MERGE_STORE[_uid()]["working"] = df.copy()


def _set_working(df):
    _MERGE_STORE.setdefault(_uid(), {})["working"] = df


def _fig_json(fig):
    return json.loads(plotly.utils.PlotlyJSONEncoder().encode(fig))


def _df_to_resp(df, max_rows=500):
    """Serialize a DataFrame for the frontend."""
    preview = df.head(max_rows)
    return {
        "columns":   df.columns.tolist(),
        "rows":      preview.values.tolist(),
        "total":     len(df),
        "shown":     len(preview),
        "num_cols":  df.select_dtypes(include=["int64","float64"]).columns.tolist(),
        "cat_cols":  df.select_dtypes(include=["object","category"]).columns.tolist(),
    }


# ─────────────────────────── Page ────────────────────────────────────────────

@merge_bp.route("/merge")
@analyst_required
def merge():
    tables  = session.get("tables", [])
    has_db  = bool(session.get("db_path")) and bool(tables)
    # also support CSV/XLSX already loaded via home page
    from extensions import get_dataframe
    has_df  = get_dataframe() is not None
    return render_template("merge.html",
                           tables=tables,
                           has_db=has_db,
                           has_df=has_df)


# ─────────────────────────── API: table column info ──────────────────────────

@merge_bp.route("/api/merge/tables_info", methods=["POST"])
@analyst_required
def tables_info():
    """Return column names for a list of tables from the Access DB."""
    db_path = session.get("db_path")
    tables  = (request.json or {}).get("tables", [])
    if not db_path or not tables:
        return jsonify({"error": "DB ou tables manquantes."}), 400
    try:
        import pyodbc
        conn = pyodbc.connect(
            f"DRIVER={{Microsoft Access Driver (*.mdb, *.accdb)}};DBQ={db_path}")
        result = {}
        for tbl in tables:
            df_tmp = pd.read_sql(f"SELECT TOP 1 * FROM [{tbl}]", conn)
            result[tbl] = df_tmp.columns.tolist()
        conn.close()
        return jsonify(result)
    except Exception as e:
        return jsonify({"error": str(e)}), 500


# ─────────────────────────── API: combine ────────────────────────────────────

@merge_bp.route("/api/merge/combine", methods=["POST"])
@analyst_required
def combine():
    """
    Combine selected tables + columns.
    Source can be:
      - Access DB (if db_path in session)
      - Currently loaded CSV/XLSX (virtual 'split' mode)
    """
    p       = request.json or {}
    source  = p.get("source", "db")   # "db" or "df"
    selections = p.get("selections", {})   # {table: [col1, col2, ...]}

    if source == "db":
        db_path = session.get("db_path")
        if not db_path:
            return jsonify({"error": "Aucune base de données chargée."}), 400
        try:
            import pyodbc
            conn = pyodbc.connect(
                f"DRIVER={{Microsoft Access Driver (*.mdb, *.accdb)}};DBQ={db_path}")
            combined = pd.DataFrame()
            for tbl, cols in selections.items():
                df_tmp = pd.read_sql(f"SELECT * FROM [{tbl}]", conn)
                if cols:
                    valid_cols = [c for c in cols if c in df_tmp.columns]
                    df_tmp = df_tmp[valid_cols] if valid_cols else df_tmp
                combined = pd.concat([combined, df_tmp], axis=1) if not combined.empty else df_tmp
            conn.close()
            _set_base(combined)
            return jsonify(_df_to_resp(combined))
        except Exception as e:
            return jsonify({"error": str(e)}), 500

    elif source == "df":
        from extensions import get_dataframe
        df = get_dataframe()
        if df is None:
            return jsonify({"error": "Aucun dataset chargé."}), 400
        cols = p.get("columns", [])
        if cols:
            df = df[[c for c in cols if c in df.columns]]
        _set_base(df)
        return jsonify(_df_to_resp(df))

    return jsonify({"error": "Source inconnue."}), 400


# ─────────────────────────── API: clean ──────────────────────────────────────

@merge_bp.route("/api/merge/clean", methods=["POST"])
@analyst_required
def clean():
    df = _get_working()
    if df is None:
        return jsonify({"error": "Aucune donnée fusionnée."}), 400

    ops = request.json or {}
    df  = df.copy()

    if ops.get("dropna"):
        df = df.dropna()
    if ops.get("fillna"):
        for col in df.select_dtypes(include=["float64","int64"]).columns:
            df[col] = df[col].fillna(df[col].mean())
    if ops.get("dropduplicates"):
        df = df.drop_duplicates()
    if ops.get("normalize"):
        for col in df.select_dtypes(include=["float64","int64"]).columns:
            mn, mx = df[col].min(), df[col].max()
            if mx > mn:
                df[col] = (df[col] - mn) / (mx - mn)

    _set_working(df)
    return jsonify(_df_to_resp(df))


# ─────────────────────────── API: filter ─────────────────────────────────────

@merge_bp.route("/api/merge/filter", methods=["POST"])
@analyst_required
def filter_data():
    df = _get_working()
    if df is None:
        return jsonify({"error": "Aucune donnée."}), 400

    p      = request.json or {}
    cat_f  = p.get("cat_filters", {})    # {col: [val1, val2]}
    num_f  = p.get("num_filters", {})    # {col: [min, max]}

    df = df.copy()
    for col, vals in cat_f.items():
        if vals and col in df.columns:
            df = df[df[col].astype(str).isin([str(v) for v in vals])]
    for col, rng in num_f.items():
        if col in df.columns and len(rng) == 2:
            df = df[(df[col] >= rng[0]) & (df[col] <= rng[1])]

    _set_working(df)
    return jsonify(_df_to_resp(df))


# ─────────────────────────── API: chart ──────────────────────────────────────

@merge_bp.route("/api/merge/chart", methods=["POST"])
@analyst_required
def chart():
    df = _get_working()
    if df is None:
        return jsonify({"error": "Aucune donnée."}), 400

    p          = request.json or {}
    chart_type = p.get("type", "bar")
    x_col      = p.get("x")
    y_col      = p.get("y")

    C = ["#00B4D8","#10B981","#F59E0B","#EF4444","#8B5CF6","#EC4899"]

    try:
        if chart_type == "scatter":
            fig = px.scatter(df, x=x_col, y=y_col, template="plotly_dark",
                             color_discrete_sequence=C)
        elif chart_type == "bar":
            fig = px.bar(df, x=x_col, y=y_col, template="plotly_dark",
                         color_discrete_sequence=C)
        elif chart_type == "histogram":
            fig = px.histogram(df, x=x_col, template="plotly_dark",
                               color_discrete_sequence=C, nbins=30)
        elif chart_type == "line":
            fig = px.line(df, x=x_col, y=y_col, template="plotly_dark",
                          color_discrete_sequence=C, markers=True)
        elif chart_type == "box":
            fig = px.box(df, x=x_col, y=y_col, template="plotly_dark",
                         color_discrete_sequence=C)
        elif chart_type == "pie":
            vc = df[x_col].value_counts().nlargest(10)
            fig = px.pie(values=vc.values, names=vc.index.astype(str),
                         hole=0.5, template="plotly_dark",
                         color_discrete_sequence=C)
        else:
            return jsonify({"error": "Type inconnu"}), 400

        fig.update_layout(
            paper_bgcolor="rgba(0,0,0,0)",
            plot_bgcolor="rgba(255,255,255,0.03)",
            font=dict(color="#94A3B8", size=11),
            margin=dict(l=40, r=16, t=20, b=40),
            legend=dict(bgcolor="rgba(0,0,0,0)", font=dict(color="#94A3B8")),
        )
        return jsonify(_fig_json(fig))
    except Exception as e:
        return jsonify({"error": str(e)}), 400


# ─────────────────────────── API: export CSV ─────────────────────────────────

@merge_bp.route("/api/merge/export")
@login_required
def export():
    df = _get_working()
    if df is None:
        return jsonify({"error": "Aucune donnée."}), 400
    buf = io.BytesIO()
    df.to_csv(buf, index=False)
    buf.seek(0)
    return send_file(buf, mimetype="text/csv", as_attachment=True,
                     download_name="donnees_fusionnees.csv")


# ─────────────────────────── API: stats for filter panel ─────────────────────

@merge_bp.route("/api/merge/stats", methods=["GET"])
@login_required
def stats():
    """Return col stats for the filter sidebar."""
    df = _get_base()
    if df is None:
        return jsonify({"error": "Aucune donnée."}), 400
    num_cols = df.select_dtypes(include=["int64","float64"]).columns.tolist()
    cat_cols = df.select_dtypes(include=["object","category"]).columns.tolist()
    result = {
        "num": {c: {"min": round(float(df[c].min()),3),
                    "max": round(float(df[c].max()),3)}
                for c in num_cols},
        "cat": {c: sorted([str(v) for v in df[c].dropna().unique()])
                for c in cat_cols},
    }
    return jsonify(result)
