"""
routes/dashboard.py – Dashboard blueprint
==========================================
GET  /dashboard              → Dashboard page       [all authenticated]
POST /api/dashboard/save     → Save a dashboard config
GET  /api/dashboard/list     → List saved dashboards
POST /api/dashboard/delete   → Delete a saved dashboard
"""

import plotly.express as px
from flask import Blueprint, render_template, request, jsonify, session
from extensions import login_required, get_filtered_df, fig_to_json
from datetime import datetime

dash_bp = Blueprint("dashboard", __name__)


# ─────────────────────────── Dashboard page ──────────────────────────────────

@dash_bp.route("/dashboard")
@login_required
def dashboard():
    df     = get_filtered_df()
    charts = []

    if df is not None and not df.empty:
        for col in df.columns:
            try:
                df[col] = df[col].apply(
                    lambda x: float(x)
                    if str(x).replace(".", "", 1).lstrip("-").isdigit()
                    else x)
            except Exception:
                pass

        num_cols = df.select_dtypes(include=["int64", "float64"]).columns.tolist()
        cat_cols = df.select_dtypes(include=["object", "category"]).columns.tolist()
        color    = "#1E3A8A"

        if cat_cols and num_cols:
            fig1 = px.bar(df, x=cat_cols[0], y=num_cols[0],
                          color_discrete_sequence=[color],
                          template="plotly_white")
            fig1.update_layout(title="Tendances", height=300,
                               margin=dict(l=10, r=10, t=40, b=10))
            charts.append(fig_to_json(fig1))

            fig2 = px.pie(df, names=cat_cols[0], hole=0.5,
                          template="plotly_white")
            fig2.update_layout(title="Répartition", height=300,
                               margin=dict(l=10, r=10, t=40, b=10),
                               showlegend=False)
            charts.append(fig_to_json(fig2))

            agg  = df.groupby(cat_cols[0])[num_cols[0]].mean().reset_index()
            fig3 = px.line(agg, x=cat_cols[0], y=num_cols[0],
                           template="plotly_white", markers=True)
            fig3.update_layout(title="Évolution", height=300,
                               margin=dict(l=10, r=10, t=40, b=10))
            charts.append(fig_to_json(fig3))

        if len(num_cols) >= 2:
            fig4 = px.scatter(df, x=num_cols[0], y=num_cols[1],
                              template="plotly_white")
            fig4.update_layout(title="Comparaison", height=300,
                               margin=dict(l=10, r=10, t=40, b=10))
            charts.append(fig_to_json(fig4))

        if num_cols:
            fig5 = px.box(df, y=num_cols[0], template="plotly_white")
            fig5.update_layout(title="Distribution", height=300,
                               margin=dict(l=10, r=10, t=40, b=10))
            charts.append(fig_to_json(fig5))

    return render_template("dashboard.html",
                           charts=charts,
                           has_data=df is not None and not df.empty)


# ─────────────────────────── Dashboard CRUD ──────────────────────────────────

@dash_bp.route("/api/dashboard/save", methods=["POST"])
@login_required
def dashboard_save():
    p    = request.json
    name = (p.get("name", "Mon Dashboard") or "Mon Dashboard").strip()
    cfg  = p.get("config", {})
    if not cfg:
        return jsonify({"error": "Configuration vide"}), 400

    dashboards = session.get("saved_dashboards", [])
    entry      = {"name": name,
                  "timestamp": datetime.now().strftime("%d/%m/%Y %H:%M"),
                  "config": cfg}
    idx = next((i for i, d in enumerate(dashboards) if d["name"] == name), None)
    if idx is not None:
        dashboards[idx] = entry
        msg = f"Dashboard '{name}' mis à jour !"
    else:
        dashboards.append(entry)
        msg = f"Dashboard '{name}' sauvegardé !"

    session["saved_dashboards"] = dashboards
    session.modified            = True
    return jsonify({"ok": True, "msg": msg, "dashboards": dashboards})


@dash_bp.route("/api/dashboard/list")
@login_required
def dashboard_list():
    return jsonify(session.get("saved_dashboards", []))


@dash_bp.route("/api/dashboard/delete", methods=["POST"])
@login_required
def dashboard_delete():
    name       = request.json.get("name", "")
    dashboards = [d for d in session.get("saved_dashboards", [])
                  if d["name"] != name]
    session["saved_dashboards"] = dashboards
    session.modified            = True
    return jsonify({"ok": True, "dashboards": dashboards})
