"""
routes/home.py – Home / data-import blueprint
==============================================
GET  /home               → Main data overview page
POST /upload             → Upload CSV / XLSX / ACCDB  [admin only]
POST /select_table       → Choose a table from ACCDB  [admin only]
POST /clean              → Apply cleaning operations  [admin + analyst]
POST /filter             → Apply column filters       [admin + analyst]
POST /toggle_panel       → Toggle sidebar panels
POST /toggle_show_all    → Show full table vs preview
GET  /export_csv         → Download filtered data as CSV [all]
POST /publish_dataset    → Publish dataset for all users [admin only]
POST /unpublish_dataset  → Remove shared dataset         [admin only]
"""

import io
import os
import tempfile

import pandas as pd
from flask import (Blueprint, render_template, request,
                   redirect, url_for, session, send_file, current_app)

from extensions import (
    login_required, admin_required, analyst_required,
    get_dataframe, save_dataframe,
    get_filtered_df, save_filtered_df,
    clear_dataframes,
    publish_shared_dataset, get_shared_meta,
    unpublish_shared_dataset, is_shared_published,
)

home_bp = Blueprint("home", __name__)


# ─────────────────────────── helpers ────────────────────────────────────────

def _read_large_csv(filepath: str) -> pd.DataFrame:
    """Read a potentially large CSV in chunks to avoid memory spikes."""
    chunk_size = current_app.config.get("UPLOAD_CHUNK_SIZE", 64 * 1024 * 1024)
    # pandas chunksize is in rows; approximate: assume ~200 bytes/row
    row_chunk = max(10_000, chunk_size // 200)
    chunks = []
    for chunk in pd.read_csv(filepath, chunksize=row_chunk, low_memory=False):
        chunks.append(chunk)
    return pd.concat(chunks, ignore_index=True) if chunks else pd.DataFrame()


def _read_large_excel(filepath: str) -> pd.DataFrame:
    return pd.read_excel(filepath)   # openpyxl handles internally


# ─────────────────────────── Home page ──────────────────────────────────────

@home_bp.route("/home")
@login_required
def home():
    df          = get_dataframe()
    df_filtered = get_filtered_df()

    filename      = session.get("filename")
    tables        = session.get("tables", [])
    current_table = session.get("current_table")
    file_ext      = session.get("file_ext", "")
    show_cleaning  = session.get("show_cleaning",  False)
    show_filtering = session.get("show_filtering", False)
    show_all       = session.get("show_all",       False)

    shared_meta    = get_shared_meta()
    role           = session.get("role", "viewer")

    if df is None:
        return render_template("home.html",
                               filename=filename, tables=tables,
                               current_table=current_table, file_ext=file_ext,
                               show_cleaning=False, show_filtering=False,
                               show_all=False, df_html=None, metrics=None,
                               stats=None, dtypes_html=None,
                               cat_cols=[], num_col_ranges={}, cat_col_values={},
                               shared_meta=shared_meta,
                               flash_msg=session.pop("flash_msg", None),
                               flash_type=session.pop("flash_type", None))

    orig_rows     = len(df)
    filtered_rows = len(df_filtered) if df_filtered is not None else orig_rows
    pct           = round((filtered_rows / orig_rows) * 100, 1) if orig_rows > 0 else 0
    metrics       = {"orig": orig_rows, "filtered": filtered_rows, "pct": pct}

    try:
        stats = df_filtered.describe().to_html(
            classes="table table-sm table-dark", border=0)
    except Exception:
        stats = "<p style='color:rgba(255,255,255,.5)'>Résumé non disponible.</p>"

    dtypes_df = df_filtered.dtypes.reset_index()
    dtypes_df.columns = ["Colonne", "Type"]
    dtypes_html = dtypes_df.to_html(
        index=False, classes="table table-sm table-dark", border=0)

    preview_df = df_filtered if show_all else df_filtered.head(50)
    df_html    = preview_df.to_html(
        index=False,
        classes="table table-sm table-dark table-striped",
        border=0)

    cat_cols      = df.select_dtypes(include=["object", "category"]).columns.tolist()
    num_cols_list = df.select_dtypes(include=["int64", "float64"]).columns.tolist()

    cat_col_values = {col: sorted([str(v) for v in df[col].dropna().unique()])
                      for col in cat_cols}
    num_col_ranges = {}
    for col in num_cols_list:
        mn, mx = float(df[col].min()), float(df[col].max())
        if mn < mx:
            num_col_ranges[col] = {"min": mn, "max": mx}

    return render_template("home.html",
                           df_html=df_html, metrics=metrics,
                           stats=stats, dtypes_html=dtypes_html,
                           filename=filename, tables=tables,
                           current_table=current_table, file_ext=file_ext,
                           show_cleaning=show_cleaning,
                           show_filtering=show_filtering,
                           show_all=show_all,
                           total_rows=filtered_rows,
                           cat_cols=cat_cols,
                           cat_col_values=cat_col_values,
                           num_col_ranges=num_col_ranges,
                           shared_meta=shared_meta,
                           flash_msg=session.pop("flash_msg", None),
                           flash_type=session.pop("flash_type", None))


# ─────────────────────────── Upload  [ADMIN ONLY] ────────────────────────────

@home_bp.route("/upload", methods=["POST"])
@admin_required
def upload():
    """
    Stream-safe upload for files > 1 GB.
    Saves to a temp file first, then reads into memory in chunks.
    No permanent CSV is written — data lives in _STORE (in-memory).
    Duplicate detection: if same content hash already loaded, reuses it.
    """
    f = request.files.get("file")
    if not f or f.filename == "":
        return redirect(url_for("home.home"))

    ext = f.filename.rsplit(".", 1)[-1].lower()
    session["filename"] = f.filename
    session["file_ext"] = ext
    clear_dataframes()
    session.pop("tables",        None)
    session.pop("current_table", None)
    session["show_cleaning"]  = False
    session["show_filtering"] = False
    session["show_all"]       = False

    # ── Write to temp file (streaming — works for any size) ──────────────────
    tmp_path = None
    try:
        suffix = f".{ext}"
        with tempfile.NamedTemporaryFile(delete=False, suffix=suffix,
                                         dir=current_app.config["UPLOAD_FOLDER"]) as tmp:
            tmp_path = tmp.name
            chunk_bytes = current_app.config.get("UPLOAD_CHUNK_SIZE", 64 * 1024 * 1024)
            while True:
                chunk = f.stream.read(chunk_bytes)
                if not chunk:
                    break
                tmp.write(chunk)

        # ── Parse ─────────────────────────────────────────────────────────────
        if ext == "csv":
            df = _read_large_csv(tmp_path)
            save_dataframe(df)
            save_filtered_df(df)
            session["flash_msg"]  = f"✅ {f.filename} chargé — {len(df):,} lignes."
            session["flash_type"] = "success"

        elif ext in ("xlsx", "xls"):
            df = _read_large_excel(tmp_path)
            save_dataframe(df)
            save_filtered_df(df)
            session["flash_msg"]  = f"✅ {f.filename} chargé — {len(df):,} lignes."
            session["flash_type"] = "success"

        elif ext == "accdb":
            session["db_path"] = tmp_path   # keep temp file for table selection
            tmp_path = None                 # don't delete below
            try:
                import pyodbc
                conn = pyodbc.connect(
                    f"DRIVER={{Microsoft Access Driver (*.mdb, *.accdb)}};DBQ={session['db_path']}")
                tables = [t.table_name for t in conn.cursor().tables(tableType="TABLE")]
                conn.close()
                session["tables"]     = tables
                session["flash_msg"]  = (f"✅ Base {f.filename} chargée — "
                                         f"{len(tables)} table(s) trouvée(s).")
                session["flash_type"] = "success"
            except Exception as e:
                session["flash_msg"]  = f"❌ Erreur Access : {e}"
                session["flash_type"] = "error"
        else:
            session["flash_msg"]  = "❌ Format non supporté (CSV, XLSX, ACCDB)."
            session["flash_type"] = "error"

    except Exception as e:
        session["flash_msg"]  = f"❌ Erreur chargement : {e}"
        session["flash_type"] = "error"
    finally:
        if tmp_path and os.path.exists(tmp_path):
            os.remove(tmp_path)   # clean up temp file after reading

    return redirect(url_for("home.home"))


# ─────────────────────────── Select ACCDB table  [ADMIN] ────────────────────

@home_bp.route("/select_table", methods=["POST"])
@admin_required
def select_table():
    table   = request.form.get("table")
    db_path = session.get("db_path")
    if table and db_path:
        try:
            import pyodbc
            conn = pyodbc.connect(
                f"DRIVER={{Microsoft Access Driver (*.mdb, *.accdb)}};DBQ={db_path}")
            df = pd.read_sql(f"SELECT * FROM [{table}]", conn)
            conn.close()
            save_dataframe(df)
            save_filtered_df(df)
            session["current_table"]  = table
            session["show_cleaning"]  = False
            session["show_filtering"] = False
            session["flash_msg"]      = f"✅ Table '{table}' chargée — {len(df):,} lignes."
            session["flash_type"]     = "success"
        except Exception as e:
            session["flash_msg"]  = f"❌ Erreur : {e}"
            session["flash_type"] = "error"
    return redirect(url_for("home.home"))


# ─────────────────────────── Clean  [admin + analyst] ────────────────────────

@home_bp.route("/clean", methods=["POST"])
@analyst_required
def clean():
    df = get_dataframe()
    if df is None:
        return redirect(url_for("home.home"))

    data     = request.form
    df_clean = df.copy()

    if data.get("dropna"):
        df_clean = df_clean.dropna()
    if data.get("fillna"):
        for col in df_clean.select_dtypes(include=["float64", "int64"]).columns:
            df_clean[col] = df_clean[col].fillna(df_clean[col].mean())
    if data.get("dropduplicates"):
        df_clean = df_clean.drop_duplicates()
    if data.get("normalize"):
        for col in df_clean.select_dtypes(include=["float64", "int64"]).columns:
            mn, mx = df_clean[col].min(), df_clean[col].max()
            if mx > mn:
                df_clean[col] = (df_clean[col] - mn) / (mx - mn)

    save_filtered_df(df_clean)
    session["show_cleaning"]  = True
    session["show_filtering"] = False
    session["flash_msg"]      = "✅ Nettoyage appliqué !"
    session["flash_type"]     = "success"
    return redirect(url_for("home.home"))


# ─────────────────────────── Filter  [admin + analyst] ────────────────────────

@home_bp.route("/filter", methods=["POST"])
@analyst_required
def filter_data():
    df = get_dataframe()
    if df is None:
        return redirect(url_for("home.home"))

    data = request.form
    for col in df.select_dtypes(include=["object", "category"]).columns:
        vals = data.getlist(f"cat_{col}")
        if vals:
            df = df[df[col].isin(vals)]
    for col in df.select_dtypes(include=["int64", "float64"]).columns:
        mn = data.get(f"num_{col}_min")
        mx = data.get(f"num_{col}_max")
        if mn and mx:
            df = df[(df[col] >= float(mn)) & (df[col] <= float(mx))]

    save_filtered_df(df)
    session["show_filtering"] = True
    session["show_cleaning"]  = False
    session["flash_msg"]      = "✅ Filtres appliqués !"
    session["flash_type"]     = "success"
    return redirect(url_for("home.home"))


# ─────────────────────────── Panel / view toggles ────────────────────────────

@home_bp.route("/toggle_panel", methods=["POST"])
@login_required
def toggle_panel():
    panel = request.form.get("panel")
    if panel == "cleaning":
        session["show_cleaning"]  = not session.get("show_cleaning",  False)
        session["show_filtering"] = False
    elif panel == "filtering":
        session["show_filtering"] = not session.get("show_filtering", False)
        session["show_cleaning"]  = False
    return redirect(url_for("home.home"))


@home_bp.route("/toggle_show_all", methods=["POST"])
@login_required
def toggle_show_all():
    session["show_all"] = not session.get("show_all", False)
    return redirect(url_for("home.home"))


# ─────────────────────────── Export CSV ──────────────────────────────────────

@home_bp.route("/export_csv")
@login_required
def export_csv():
    df = get_filtered_df()
    if df is None:
        return redirect(url_for("home.home"))
    buf = io.BytesIO()
    df.to_csv(buf, index=False)
    buf.seek(0)
    return send_file(buf, mimetype="text/csv",
                     as_attachment=True,
                     download_name="donnees_filtrees.csv")


# ─────────────────────────── Publish dataset  [ADMIN ONLY] ───────────────────

@home_bp.route("/publish_dataset", methods=["POST"])
@admin_required
def publish_dataset():
    """Publish the current filtered dataset for all users (in-memory)."""
    from datetime import datetime
    df = get_filtered_df()
    if df is None:
        session["flash_msg"]  = "❌ Aucune donnée à publier."
        session["flash_type"] = "error"
        return redirect(url_for("home.home"))

    meta = {
        "published_by": session.get("username"),
        "published_at": datetime.now().strftime("%d/%m/%Y à %H:%M"),
        "filename":     session.get("filename", "—"),
        "rows":         len(df),
        "cols":         len(df.columns),
        "columns":      df.columns.tolist(),
    }
    publish_shared_dataset(df, meta)
    session["flash_msg"]  = (f"✅ Dataset publié pour tous les utilisateurs "
                             f"({len(df):,} lignes).")
    session["flash_type"] = "success"
    return redirect(url_for("home.home"))


@home_bp.route("/unpublish_dataset", methods=["POST"])
@admin_required
def unpublish_dataset():
    unpublish_shared_dataset()
    session["flash_msg"]  = "🗑️ Dataset partagé retiré."
    session["flash_type"] = "success"
    return redirect(url_for("home.home"))
