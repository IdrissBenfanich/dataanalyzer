"""
routes/visualization.py – Power BI-style Dashboard blueprint
=============================================================
GET  /visualization        → Dashboard page  [all authenticated]
POST /api/chart            → Build a Plotly chart JSON (charts 1-9)
POST /api/dashboard/save   → Save dashboard config
GET  /api/dashboard/list   → List saved dashboards
POST /api/dashboard/delete → Delete a saved dashboard
"""

import json
from datetime import datetime

import plotly.express as px
import plotly.graph_objects as go
import numpy as np
from flask import Blueprint, render_template, request, jsonify, session
from extensions import login_required, get_filtered_df, fig_to_json

viz_bp = Blueprint("visualization", __name__)

# Palette Power BI-inspired
_COLORS = ["#00B4D8","#0077B6","#90E0EF","#48CAE4","#ADE8F4",
           "#023E8A","#0096C7","#00B4D8","#48CAE4","#90E0EF"]
_DARK   = dict(
    paper_bgcolor="rgba(0,0,0,0)",
    plot_bgcolor ="rgba(255,255,255,0.03)",
    font         =dict(color="#CBD5E1", size=11, family="DM Sans, sans-serif"),
    margin       =dict(l=12, r=12, t=12, b=12),
    xaxis        =dict(gridcolor="rgba(255,255,255,.06)", zerolinecolor="rgba(255,255,255,.08)",
                       tickfont=dict(color="#64748B", size=10)),
    yaxis        =dict(gridcolor="rgba(255,255,255,.06)", zerolinecolor="rgba(255,255,255,.08)",
                       tickfont=dict(color="#64748B", size=10)),
    legend       =dict(bgcolor="rgba(0,0,0,0)", font=dict(color="#94A3B8", size=10),
                       orientation="h", yanchor="bottom", y=1.02, xanchor="right", x=1),
)


def _prep_df():
    df = get_filtered_df()
    if df is None:
        return None, [], []
    for col in df.columns:
        try:
            df[col] = df[col].apply(
                lambda x: float(x) if str(x).replace(".", "", 1).lstrip("-").isdigit() else x)
        except Exception:
            pass
    num_cols = df.select_dtypes(include=["int64","float64"]).columns.tolist()
    cat_cols = df.select_dtypes(include=["object","category"]).columns.tolist()
    if not num_cols:
        df["_count"] = 1; num_cols = ["_count"]
    if not cat_cols:
        df["_index"] = [f"Item {i+1}" for i in range(len(df))]; cat_cols = ["_index"]
    return df, num_cols, cat_cols


@viz_bp.route("/visualization")
@login_required
def visualization():
    df, num_cols, cat_cols = _prep_df()
    has_data = df is not None
    all_cols = df.columns.tolist() if has_data else []
    auto_cfg = _smart_auto_config(df, num_cols, cat_cols) if has_data else {}
    return render_template("visualization.html",
                           has_data=has_data,
                           all_cols=all_cols,
                           num_cols=num_cols,
                           cat_cols=cat_cols,
                           auto_cfg=auto_cfg,
                           saved_dashboards=session.get("saved_dashboards", []))


# ─────────────────────────── Smart auto-config ───────────────────────────────

def _smart_auto_config(df, num_cols: list, cat_cols: list) -> dict:
    """
    Analyse the dataset and return the best chart configuration for each of
    the 9 slots.  Rules are deterministic — same data → same result.

    Heuristics
    ----------
    • Best cat for X  : column with 3-20 unique values (ideal for bars/pies)
    • Best num for Y  : column with highest variance (most interesting to plot)
    • Time column     : detected by name keywords (year, date, month, …)
    • High-card cat   : >20 uniques → treemap / sunburst
    • Two num cols    : scatter / bubble comparison
    • Many num cols   : heatmap correlation
    """
    cfg = {}

    if df is None or df.empty:
        return cfg

    # ── classify columns ──────────────────────────────────────────────────────
    # Categorical: sort by cardinality ascending (fewest uniques first = cleanest charts)
    cat_info = []
    for c in cat_cols:
        n = df[c].nunique()
        cat_info.append((c, n))
    cat_info.sort(key=lambda x: x[1])

    # pick "good" cat (3-20 uniques) and "high-card" cat (>20)
    good_cats  = [c for c, n in cat_info if 3 <= n <= 20]
    mid_cats   = [c for c, n in cat_info if 2 <= n <= 50]
    high_cats  = [c for c, n in cat_info if n > 20]
    best_cat   = good_cats[0] if good_cats else (cat_cols[0] if cat_cols else None)
    best_cat2  = good_cats[1] if len(good_cats) > 1 else best_cat

    # Numeric: sort by variance descending (highest variance = most interesting)
    num_info = []
    for c in num_cols:
        try:
            v = float(df[c].var())
        except Exception:
            v = 0.0
        num_info.append((c, v))
    num_info.sort(key=lambda x: x[1], reverse=True)

    best_num  = num_info[0][0] if num_info else None
    best_num2 = num_info[1][0] if len(num_info) > 1 else best_num
    best_num3 = num_info[2][0] if len(num_info) > 2 else best_num2

    # Detect time/date column by name
    time_keywords = ("year","annee","année","date","month","mois","quarter",
                     "trimestre","period","periode","week","semaine","time")
    time_col = None
    for c in cat_cols + num_cols:
        if any(kw in c.lower() for kw in time_keywords):
            time_col = c
            break

    x_axis   = time_col or best_cat   # prefer time series for trend
    x_cat    = best_cat
    y_top    = best_num
    y_top2   = best_num2
    y_top3   = best_num3

    # Multi-metric for evolution: pick up to 3 numeric cols
    y_multi = [c for c, _ in num_info[:3]] if num_info else ([best_num] if best_num else [])

    # ── Chart 1: Trend — best time/cat × best num ─────────────────────────────
    cfg[1] = {
        "chart_type": "area",
        "x": x_axis,
        "y": y_top,
    }

    # ── Chart 2: Donut distribution — best low-card cat ───────────────────────
    pie_cat = good_cats[0] if good_cats else best_cat
    cfg[2] = {
        "chart_type": "pie" if (pie_cat and df[pie_cat].nunique() <= 10) else "treemap",
        "x": pie_cat,
    }

    # ── Chart 3: Multi-line evolution ─────────────────────────────────────────
    cfg[3] = {
        "chart_type": "line",
        "x": x_axis,
        "y_cols": y_multi,
    }

    # ── Chart 4: Scatter comparison — top 2 numeric cols ─────────────────────
    if len(num_info) >= 2:
        cfg[4] = {
            "chart_type": "scatter",
            "x": y_top,
            "y": y_top2,
            "size": y_top3 if len(num_info) >= 3 else None,
            "color": best_cat,
        }
    else:
        cfg[4] = {"chart_type": "bar", "x": x_cat, "y": y_top}

    # ── Chart 5: Distribution histogram — highest variance numeric ────────────
    cfg[5] = {
        "chart_type": "histogram",
        "y": y_top,
        "group": best_cat if (best_cat and df[best_cat].nunique() <= 6) else None,
    }

    # ── Chart 6: Heatmap if ≥3 numeric, else stacked bar ─────────────────────
    if len(num_cols) >= 3:
        cfg[6] = {"chart_type": "heatmap"}
    else:
        cfg[6] = {
            "chart_type": "stacked",
            "x": x_cat,
            "y": y_top,
            "group": best_cat2 if best_cat2 != x_cat else (good_cats[1] if len(good_cats)>1 else x_cat),
        }

    # ── Chart 7: Top-10 ranking — best cat × best num ────────────────────────
    cfg[7] = {
        "chart_type": "bar_h",
        "x": x_cat,
        "y": y_top,
    }

    # ── Chart 8: KPI gauge — column with highest total sum ────────────────────
    # Pick the col most likely to be a meaningful business KPI (highest sum)
    kpi_col = best_num
    try:
        kpi_col = max(num_cols, key=lambda c: float(df[c].sum()))
    except Exception:
        pass
    cfg[8] = {
        "chart_type": "sum",
        "y": kpi_col,
    }

    # ── Chart 9: Sunburst — if 2 cat cols available, else single ─────────────
    cfg[9] = {
        "chart_type": "sunburst" if len(cat_cols) >= 2 else "treemap",
        "y": y_top,
    }

    # Remove None values to keep JSON clean
    return {
        k: {fk: fv for fk, fv in v.items() if fv is not None}
        for k, v in cfg.items()
    }


@viz_bp.route("/api/chart", methods=["POST"])
@login_required
def api_chart():
    df, num_cols, cat_cols = _prep_df()
    if df is None:
        return jsonify({"error": "Aucune donnée disponible"}), 400

    p          = request.json or {}
    chart_id   = p.get("chart_id", 1)
    chart_type = p.get("chart_type", "bar")
    x_col      = p.get("x") or (cat_cols[0] if cat_cols else None)
    y_col      = p.get("y") or (num_cols[0] if num_cols else None)
    y_cols     = p.get("y_cols", [y_col] if y_col else [])
    group_col  = p.get("group")
    size_col   = p.get("size")
    color_col  = p.get("color")

    try:
        fig = _build(df, chart_id, chart_type, x_col, y_col,
                     y_cols, group_col, size_col, color_col, num_cols, cat_cols)
        if fig is None:
            return jsonify({"error": "Configuration inconnue"}), 400
        layout = dict(**_DARK)
        fig.update_layout(**layout)
        return jsonify(fig_to_json(fig))
    except Exception as e:
        return jsonify({"error": str(e)}), 400


def _build(df, cid, ctype, x, y, ys, grp, sz, col, num_cols, cat_cols):
    C = _COLORS
    T = "plotly_dark"

    # ── 1. KPI Trend (area sparkline) ─────────────────────────────────────────
    if cid == 1:
        if ctype == "area":
            return px.area(df, x=x, y=y, template=T, color_discrete_sequence=[C[0]])
        if ctype == "line":
            return px.line(df, x=x, y=y, template=T, color_discrete_sequence=[C[0]], markers=True)
        if ctype == "bar":
            return px.bar(df, x=x, y=y, template=T, color_discrete_sequence=[C[0]])
        return px.scatter(df, x=x, y=y, template=T, color_discrete_sequence=[C[0]])

    # ── 2. Donut / Pie distribution ────────────────────────────────────────────
    if cid == 2:
        vc = df[x].value_counts()
        palette = ["#00B4D8","#0096C7","#0077B6","#48CAE4","#90E0EF",
                   "#ADE8F4","#CAF0F8","#023E8A","#03045E","#00B4D8"]
        if ctype == "pie":
            top = vc.nlargest(8)
            fig = px.pie(values=top.values, names=top.index.astype(str),
                         hole=0.58, color_discrete_sequence=palette, template=T)
            fig.update_traces(textinfo="percent+label", textfont_size=10, showlegend=False)
            return fig
        if ctype == "treemap":
            top = vc.nlargest(15).reset_index()
            top.columns = ["cat","val"]
            return px.treemap(top, path=["cat"], values="val",
                              color_discrete_sequence=palette, template=T)
        if ctype == "funnel":
            top = vc.nlargest(8)
            return px.funnel(x=top.values, y=top.index.astype(str),
                             color_discrete_sequence=palette, template=T)
        top = vc.nlargest(10)
        return px.bar(x=top.index.astype(str), y=top.values,
                      color=top.index.astype(str), color_discrete_sequence=palette, template=T)

    # ── 3. Multi-line evolution ────────────────────────────────────────────────
    if cid == 3:
        valid_y = [c for c in ys if c in df.columns] or [num_cols[0]]
        try:
            agg = df.groupby(x)[valid_y].mean().reset_index()
        except Exception:
            agg = df[[x]+valid_y].head(100)
        if ctype == "line":
            return px.line(agg, x=x, y=valid_y, template=T,
                           color_discrete_sequence=C, markers=True)
        if ctype == "area":
            return px.area(agg, x=x, y=valid_y, template=T, color_discrete_sequence=C)
        if ctype == "bar":
            return px.bar(agg, x=x, y=valid_y, template=T,
                          color_discrete_sequence=C, barmode="group")
        return px.scatter(agg, x=x, y=valid_y, template=T, color_discrete_sequence=C)

    # ── 4. Scatter / Bubble comparison ────────────────────────────────────────
    if cid == 4:
        if ctype == "bubble" and sz and col:
            return px.scatter(df, x=x, y=y, size=sz, color=col, template=T,
                              color_discrete_sequence=C)
        if ctype == "scatter":
            return px.scatter(df, x=x, y=y, template=T, color_discrete_sequence=[C[0]])
        if ctype == "line":
            return px.line(df, x=x, y=y, template=T, color_discrete_sequence=[C[0]])
        return px.bar(df, x=x, y=y, template=T, color_discrete_sequence=[C[0]])

    # ── 5. Distribution (box / violin / histogram) ────────────────────────────
    if cid == 5:
        has_g = bool(grp and grp != "Aucun" and grp in df.columns)
        if ctype == "box":
            return px.box(df, x=grp if has_g else None, y=y,
                          color=grp if has_g else None, template=T, color_discrete_sequence=C)
        if ctype == "violin":
            return px.violin(df, x=grp if has_g else None, y=y,
                             color=grp if has_g else None, template=T, color_discrete_sequence=C)
        if ctype == "histogram":
            return px.histogram(df, x=y, color=grp if has_g else None,
                                template=T, color_discrete_sequence=C, nbins=30)
        bins = min(15, df[y].nunique())
        vals, edges = np.histogram(df[y].dropna(), bins=bins)
        centers = (edges[:-1]+edges[1:])/2
        return px.bar(x=centers, y=vals, template=T, color_discrete_sequence=[C[0]])

    # ── 6. Heatmap / Correlation ───────────────────────────────────────────────
    if cid == 6:
        if ctype == "heatmap":
            num_df = df[num_cols[:10]].dropna()
            corr   = num_df.corr().round(2)
            fig = go.Figure(go.Heatmap(
                z=corr.values, x=corr.columns.tolist(), y=corr.index.tolist(),
                colorscale="Blues", text=corr.values, texttemplate="%{text}",
                showscale=True, colorbar=dict(tickfont=dict(color="#94A3B8"))))
            return fig
        if ctype == "scatter_matrix":
            cols_ = num_cols[:4]
            return px.scatter_matrix(df, dimensions=cols_, template=T,
                                     color_discrete_sequence=C)
        # default stacked bar
        if len(cat_cols) >= 2:
            agg = df.groupby([x, grp if (grp and grp in df.columns) else cat_cols[min(1,len(cat_cols)-1)]])[y].sum().reset_index()
            return px.bar(agg, x=x, y=y,
                          color=grp if (grp and grp in df.columns) else cat_cols[min(1,len(cat_cols)-1)],
                          template=T, color_discrete_sequence=C, barmode="stack")
        return px.bar(df, x=x, y=y, template=T, color_discrete_sequence=[C[0]])

    # ── 7. Waterfall / Rankings ────────────────────────────────────────────────
    if cid == 7:
        vc = df.groupby(x)[y].sum().reset_index().sort_values(y, ascending=False).head(10)
        if ctype == "bar_h":
            return px.bar(vc, x=y, y=x, orientation="h", template=T,
                          color=y, color_continuous_scale="Blues")
        if ctype == "waterfall":
            fig = go.Figure(go.Waterfall(
                name="", orientation="v",
                x=vc[x].astype(str).tolist(),
                y=vc[y].tolist(),
                connector=dict(line=dict(color="#00B4D8", width=1)),
                increasing=dict(marker_color="#00B4D8"),
                decreasing=dict(marker_color="#0077B6"),
                totals=dict(marker_color="#ADE8F4")))
            return fig
        return px.bar(vc, x=x, y=y, template=T, color=y, color_continuous_scale="Blues")

    # ── 8. Gauge / KPI indicator ──────────────────────────────────────────────
    if cid == 8:
        val    = float(df[y].sum() if ctype == "sum"
                       else df[y].mean() if ctype == "mean"
                       else df[y].max()  if ctype == "max"
                       else df[y].count())
        ref    = float(df[y].mean())
        maxi   = float(df[y].max()) * 1.2
        fig = go.Figure(go.Indicator(
            mode="gauge+number+delta",
            value=round(val, 2),
            delta=dict(reference=round(ref, 2),
                       increasing=dict(color="#10B981"),
                       decreasing=dict(color="#EF4444")),
            gauge=dict(
                axis=dict(range=[0, round(maxi, 2)],
                          tickcolor="#64748B",
                          tickfont=dict(color="#64748B")),
                bar=dict(color="#00B4D8"),
                bgcolor="rgba(0,0,0,0)",
                bordercolor="rgba(255,255,255,.1)",
                steps=[
                    dict(range=[0, maxi*0.33], color="rgba(0,180,216,.08)"),
                    dict(range=[maxi*0.33, maxi*0.66], color="rgba(0,180,216,.18)"),
                    dict(range=[maxi*0.66, maxi], color="rgba(0,180,216,.28)"),
                ],
                threshold=dict(
                    line=dict(color="#48CAE4", width=3),
                    thickness=0.8, value=round(ref, 2)
                )
            ),
            title=dict(text=y, font=dict(color="#94A3B8", size=13))
        ))
        return fig

    # ── 9. Sunburst / Treemap hierarchy ───────────────────────────────────────
    if cid == 9:
        if len(cat_cols) >= 2 and y in df.columns:
            c1 = cat_cols[0]
            c2 = cat_cols[min(1, len(cat_cols)-1)]
            if ctype == "sunburst":
                return px.sunburst(df, path=[c1, c2], values=y, template=T,
                                   color_discrete_sequence=C)
            if ctype == "treemap":
                return px.treemap(df, path=[c1, c2], values=y, template=T,
                                  color_discrete_sequence=C)
        vc = df[x].value_counts().nlargest(12).reset_index()
        vc.columns = ["cat","val"]
        return px.sunburst(vc, path=["cat"], values="val", template=T,
                           color_discrete_sequence=C)

    return None


# ── Dashboard save / list / delete ────────────────────────────────────────────

@viz_bp.route("/api/dashboard/save", methods=["POST"])
@login_required
def dashboard_save():
    p    = request.json or {}
    name = (p.get("name") or "Mon Dashboard").strip()
    cfg  = p.get("config", {})
    if not cfg:
        return jsonify({"error": "Config vide"}), 400
    dashboards = session.get("saved_dashboards", [])
    entry = {"name": name, "ts": datetime.now().strftime("%d/%m/%Y %H:%M"), "config": cfg}
    idx = next((i for i,d in enumerate(dashboards) if d["name"]==name), None)
    if idx is not None: dashboards[idx] = entry; msg = f"'{name}' mis à jour !"
    else:               dashboards.append(entry); msg = f"'{name}' sauvegardé !"
    session["saved_dashboards"] = dashboards; session.modified = True
    return jsonify({"ok": True, "msg": msg, "dashboards": dashboards})


@viz_bp.route("/api/dashboard/list")
@login_required
def dashboard_list():
    return jsonify(session.get("saved_dashboards", []))


@viz_bp.route("/api/dashboard/delete", methods=["POST"])
@login_required
def dashboard_delete():
    name = (request.json or {}).get("name","")
    session["saved_dashboards"] = [d for d in session.get("saved_dashboards",[]) if d["name"]!=name]
    session.modified = True
    return jsonify({"ok": True})
