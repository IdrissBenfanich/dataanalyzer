"""
routes/export.py  –  Export PDF / PowerPoint + Scheduled reports
=================================================================
POST /api/export/pdf       → Export dataset + stats as PDF
POST /api/export/pptx      → Export dashboard as PowerPoint
POST /api/export/schedule  → Schedule auto email report
GET  /api/export/schedules → List scheduled reports
POST /api/export/schedule/delete → Delete a schedule
"""

import io
import os
import json
from datetime import datetime

import pandas as pd
from flask import Blueprint, request, jsonify, send_file, session, current_app
from extensions import login_required, get_filtered_df, get_shared_meta

export_bp = Blueprint("export", __name__)

# In-memory schedule store  uid → [{name, email, freq, last_sent, cfg}]
_SCHEDULES: dict = {}


# ── helpers ──────────────────────────────────────────────────────────────────

def _uid():
    if "_uid" not in session:
        import uuid
        session["_uid"] = uuid.uuid4().hex
    return session["_uid"]


# ── PDF export ────────────────────────────────────────────────────────────────

@export_bp.route("/api/export/pdf", methods=["POST"])
@login_required
def export_pdf():
    from fpdf import FPDF

    df = get_filtered_df()
    if df is None or df.empty:
        return jsonify({"error": "Aucune donnée disponible."}), 400

    p        = request.json or {}
    title    = p.get("title", "Rapport DataAnalyzer")
    sections = p.get("sections", ["overview", "stats", "sample"])

    pdf = FPDF()
    pdf.set_auto_page_break(auto=True, margin=15)
    pdf.add_page()

    # ── Cover ──────────────────────────────────────────────────────────────
    pdf.set_fill_color(13, 17, 23)
    pdf.rect(0, 0, 210, 297, "F")

    pdf.set_text_color(0, 180, 216)
    pdf.set_font("Helvetica", "B", 26)
    pdf.set_xy(15, 40)
    pdf.cell(180, 12, title[:60], align="C")

    pdf.set_text_color(148, 163, 184)
    pdf.set_font("Helvetica", "", 11)
    pdf.set_xy(15, 60)
    meta = get_shared_meta()
    fname = meta.get("filename", session.get("filename", "dataset"))
    pdf.cell(180, 8, f"Fichier : {fname}", align="C")

    pdf.set_xy(15, 72)
    pdf.cell(180, 8,
             f"Généré le {datetime.now().strftime('%d/%m/%Y à %H:%M')} "
             f"par {session.get('username', '?')}",
             align="C")

    # ── KPI bar ────────────────────────────────────────────────────────────
    num_cols = df.select_dtypes(include=["int64","float64"]).columns.tolist()
    cat_cols = df.select_dtypes(include=["object","category"]).columns.tolist()

    pdf.set_fill_color(22, 27, 34)
    pdf.rect(10, 90, 190, 36, "F")
    pdf.set_text_color(0, 180, 216)
    pdf.set_font("Helvetica", "B", 18)
    pdf.set_xy(10, 95)
    pdf.cell(63, 10, str(len(df)), align="C")
    pdf.cell(63, 10, str(len(df.columns)), align="C")
    pdf.cell(63, 10, str(len(num_cols)), align="C")

    pdf.set_text_color(100, 116, 139)
    pdf.set_font("Helvetica", "", 9)
    pdf.set_xy(10, 110)
    pdf.cell(63, 8, "Lignes", align="C")
    pdf.cell(63, 8, "Colonnes", align="C")
    pdf.cell(63, 8, "Numériques", align="C")

    # ── Stats table ────────────────────────────────────────────────────────
    if "stats" in sections and num_cols:
        pdf.add_page()
        pdf.set_fill_color(13, 17, 23); pdf.rect(0, 0, 210, 297, "F")

        pdf.set_text_color(0, 180, 216)
        pdf.set_font("Helvetica", "B", 14)
        pdf.set_xy(15, 15)
        pdf.cell(0, 8, "Statistiques descriptives")

        stats = df[num_cols[:8]].describe().round(2)
        col_w = min(30, 170 // (len(num_cols[:8]) + 1))
        row_h = 7

        pdf.set_xy(15, 28)
        pdf.set_fill_color(22, 27, 34)
        pdf.set_text_color(0, 180, 216)
        pdf.set_font("Helvetica", "B", 8)
        pdf.cell(25, row_h, "Stat", border=0, fill=True)
        for col in stats.columns:
            pdf.cell(col_w, row_h, str(col)[:10], border=0, fill=True)
        pdf.ln()

        pdf.set_text_color(203, 213, 225)
        pdf.set_font("Helvetica", "", 8)
        for idx_name in stats.index:
            pdf.set_x(15)
            pdf.set_fill_color(28, 35, 51) if stats.index.get_loc(idx_name) % 2 == 0 else pdf.set_fill_color(22, 27, 34)
            pdf.cell(25, row_h, str(idx_name), border=0, fill=True)
            for col in stats.columns:
                val = stats.loc[idx_name, col]
                pdf.cell(col_w, row_h, f"{val:.2f}" if isinstance(val, float) else str(val),
                         border=0, fill=True)
            pdf.ln()

    # ── Data sample ────────────────────────────────────────────────────────
    if "sample" in sections:
        pdf.add_page()
        pdf.set_fill_color(13, 17, 23); pdf.rect(0, 0, 210, 297, "F")

        pdf.set_text_color(0, 180, 216)
        pdf.set_font("Helvetica", "B", 14)
        pdf.set_xy(15, 15)
        pdf.cell(0, 8, f"Aperçu des données (10 premières lignes)")

        sample = df.head(10)
        cols   = sample.columns[:7].tolist()   # max 7 cols for width
        cw     = 170 // len(cols)

        pdf.set_xy(15, 28)
        pdf.set_fill_color(22, 27, 34)
        pdf.set_text_color(0, 180, 216)
        pdf.set_font("Helvetica", "B", 7)
        for c in cols:
            pdf.cell(cw, 7, str(c)[:12], border=0, fill=True)
        pdf.ln()

        pdf.set_font("Helvetica", "", 7)
        for _, row in sample.iterrows():
            pdf.set_x(15)
            pdf.set_text_color(203, 213, 225)
            for c in cols:
                val = str(row[c])[:14]
                pdf.cell(cw, 6, val, border=0)
            pdf.ln()

    buf = io.BytesIO(bytes(pdf.output()))
    buf.seek(0)
    return send_file(buf, mimetype="application/pdf", as_attachment=True,
                     download_name=f"rapport_{datetime.now().strftime('%Y%m%d_%H%M')}.pdf")


# ── PowerPoint export ─────────────────────────────────────────────────────────

@export_bp.route("/api/export/pptx", methods=["POST"])
@login_required
def export_pptx():
    from pptx import Presentation
    from pptx.util import Inches, Pt, Emu
    from pptx.dml.color import RGBColor
    from pptx.enum.text import PP_ALIGN

    df = get_filtered_df()
    if df is None or df.empty:
        return jsonify({"error": "Aucune donnée disponible."}), 400

    p     = request.json or {}
    title = p.get("title", "Dashboard DataAnalyzer")

    prs = Presentation()
    prs.slide_width  = Inches(13.33)
    prs.slide_height = Inches(7.5)

    BG   = RGBColor(13, 17, 23)
    BLUE = RGBColor(0, 180, 216)
    GRAY = RGBColor(148, 163, 184)
    WHITE= RGBColor(241, 245, 249)

    def dark_slide(prs):
        sl = prs.slides.add_slide(prs.slide_layouts[6])   # blank
        bg = sl.background; fill = bg.fill
        fill.solid(); fill.fore_color.rgb = BG
        return sl

    def add_text(sl, text, l, t, w, h, size=14, bold=False, color=WHITE, align=PP_ALIGN.LEFT):
        tb = sl.shapes.add_textbox(Inches(l), Inches(t), Inches(w), Inches(h))
        tf = tb.text_frame; tf.word_wrap = True
        p_ = tf.paragraphs[0]; p_.alignment = align
        run = p_.add_run(); run.text = text
        run.font.size = Pt(size); run.font.bold = bold
        run.font.color.rgb = color

    def add_rect(sl, l, t, w, h, color):
        sh = sl.shapes.add_shape(1, Inches(l), Inches(t), Inches(w), Inches(h))
        sh.fill.solid(); sh.fill.fore_color.rgb = color
        sh.line.fill.background()
        return sh

    # ── Slide 1: Cover ────────────────────────────────────────────────────
    sl = dark_slide(prs)
    add_rect(sl, 0, 2.8, 13.33, 0.06, BLUE)
    add_text(sl, title, 1, 1.5, 11, 1.2, size=36, bold=True, color=WHITE, align=PP_ALIGN.CENTER)
    meta = get_shared_meta()
    fname = meta.get("filename", session.get("filename","dataset"))
    add_text(sl, f"Fichier : {fname}  |  {datetime.now().strftime('%d/%m/%Y')}",
             1, 3.2, 11, 0.5, size=14, color=GRAY, align=PP_ALIGN.CENTER)
    add_text(sl, f"Généré par {session.get('username','?')} via DataAnalyzer",
             1, 3.8, 11, 0.5, size=12, color=GRAY, align=PP_ALIGN.CENTER)

    # ── Slide 2: KPIs ─────────────────────────────────────────────────────
    num_cols = df.select_dtypes(include=["int64","float64"]).columns.tolist()
    cat_cols = df.select_dtypes(include=["object","category"]).columns.tolist()

    sl = dark_slide(prs)
    add_text(sl, "Indicateurs clés", 0.5, 0.3, 12, 0.7, size=22, bold=True, color=BLUE)

    kpis = [
        ("Lignes",      str(len(df)),        RGBColor(0,180,216)),
        ("Colonnes",    str(len(df.columns)),RGBColor(16,185,129)),
        ("Numériques",  str(len(num_cols)),  RGBColor(245,158,11)),
        ("Catégorielles",str(len(cat_cols)), RGBColor(139,92,246)),
    ]
    for i,(lbl,val,col) in enumerate(kpis):
        x = 0.4 + i * 3.2
        add_rect(sl, x, 1.2, 2.9, 1.8, RGBColor(22,27,34))
        add_rect(sl, x, 1.2, 2.9, 0.06, col)
        add_text(sl, val, x, 1.4, 2.9, 0.9, size=36, bold=True, color=WHITE, align=PP_ALIGN.CENTER)
        add_text(sl, lbl, x, 2.4, 2.9, 0.4, size=12, color=GRAY, align=PP_ALIGN.CENTER)

    # ── Slide 3: Stats table ──────────────────────────────────────────────
    if num_cols:
        sl = dark_slide(prs)
        add_text(sl, "Statistiques descriptives", 0.5, 0.3, 12, 0.7, size=22, bold=True, color=BLUE)
        stats = df[num_cols[:6]].describe().round(2)
        row_h = 0.55; start_y = 1.2; cw = 1.9

        add_rect(sl, 0.3, start_y, 1.4, row_h, RGBColor(22,27,34))
        add_text(sl, "Stat", 0.35, start_y+0.1, 1.3, row_h, size=9, bold=True, color=BLUE)
        for ci, col in enumerate(stats.columns):
            x = 1.8 + ci*cw
            add_rect(sl, x, start_y, cw-0.05, row_h, RGBColor(22,27,34))
            add_text(sl, str(col)[:14], x+0.05, start_y+0.1, cw-0.1, row_h, size=9, bold=True, color=BLUE)

        for ri, idx_name in enumerate(stats.index):
            y = start_y + (ri+1)*row_h
            bg = RGBColor(28,35,51) if ri%2==0 else RGBColor(22,27,34)
            add_rect(sl, 0.3, y, 1.4, row_h, bg)
            add_text(sl, str(idx_name), 0.35, y+0.1, 1.3, row_h, size=9, color=GRAY)
            for ci, col in enumerate(stats.columns):
                x = 1.8 + ci*cw
                add_rect(sl, x, y, cw-0.05, row_h, bg)
                val = stats.loc[idx_name, col]
                add_text(sl, f"{val:.2f}" if isinstance(val,float) else str(val),
                         x+0.05, y+0.1, cw-0.1, row_h, size=9, color=WHITE)

    # ── Slide 4: Top values per cat ────────────────────────────────────────
    if cat_cols and num_cols:
        sl = dark_slide(prs)
        add_text(sl, f"Top valeurs — {cat_cols[0]}", 0.5, 0.3, 12, 0.7, size=22, bold=True, color=BLUE)
        top = df.groupby(cat_cols[0])[num_cols[0]].sum().nlargest(8).reset_index()
        max_val = top[num_cols[0]].max()
        bar_w_max = 8.0
        for i, row in top.iterrows():
            y = 1.2 + i * 0.7
            ratio = float(row[num_cols[0]]) / max_val if max_val > 0 else 0
            add_rect(sl, 2.5, y, bar_w_max * ratio, 0.5, RGBColor(0,120,160))
            add_text(sl, str(row[cat_cols[0]])[:20], 0.3, y+0.05, 2.1, 0.5, size=10, color=GRAY)
            add_text(sl, f"{row[num_cols[0]]:,.0f}", 2.6 + bar_w_max*ratio, y+0.05, 2, 0.5,
                     size=10, color=BLUE)

    buf = io.BytesIO()
    prs.save(buf); buf.seek(0)
    return send_file(buf,
                     mimetype="application/vnd.openxmlformats-officedocument.presentationml.presentation",
                     as_attachment=True,
                     download_name=f"dashboard_{datetime.now().strftime('%Y%m%d_%H%M')}.pptx")


# ── Scheduled reports ─────────────────────────────────────────────────────────

@export_bp.route("/api/export/schedule", methods=["POST"])
@login_required
def create_schedule():
    uid  = _uid()
    p    = request.json or {}
    name  = p.get("name", "Mon rapport").strip()
    email = p.get("email", "").strip()
    freq  = p.get("freq", "daily")      # daily | weekly | monthly
    fmt   = p.get("format", "pdf")      # pdf | pptx

    if not email:
        return jsonify({"error": "Email requis."}), 400

    schedules = _SCHEDULES.setdefault(uid, [])
    entry = {
        "id":         len(schedules),
        "name":       name,
        "email":      email,
        "freq":       freq,
        "format":     fmt,
        "created_at": datetime.now().strftime("%d/%m/%Y %H:%M"),
        "last_sent":  None,
        "active":     True,
    }
    schedules.append(entry)
    return jsonify({"ok": True, "schedule": entry, "schedules": schedules})


@export_bp.route("/api/export/schedules")
@login_required
def list_schedules():
    return jsonify(_SCHEDULES.get(_uid(), []))


@export_bp.route("/api/export/schedule/delete", methods=["POST"])
@login_required
def delete_schedule():
    idx = (request.json or {}).get("id")
    schedules = _SCHEDULES.get(_uid(), [])
    _SCHEDULES[_uid()] = [s for s in schedules if s["id"] != idx]
    return jsonify({"ok": True, "schedules": _SCHEDULES[_uid()]})
