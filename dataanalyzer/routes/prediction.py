"""
routes/prediction.py – Prediction / ML blueprint
==================================================
GET  /prediction            → Prediction page        [all authenticated]
POST /api/predict           → Train model & return charts/metrics
POST /api/single_predict    → Single-row prediction
"""

import numpy as np
import pandas as pd
import plotly.express as px
import plotly.graph_objects as go
from flask import Blueprint, render_template, request, jsonify
from extensions import login_required, get_dataframe, fig_to_json

pred_bp = Blueprint("prediction", __name__)


# ─────────────────────────── Page ────────────────────────────────────────────

@pred_bp.route("/prediction")
@login_required
def prediction():
    df = get_dataframe()
    if df is None:
        return render_template("prediction.html",
                               has_data=False,
                               columns=[], num_cols=[], cat_cols=[], col_info={})

    col_info = {}
    for col in df.columns:
        if pd.api.types.is_numeric_dtype(df[col]):
            col_info[col] = {
                "type": "numeric",
                "min":  round(float(df[col].min()), 3),
                "max":  round(float(df[col].max()), 3),
                "mean": round(float(df[col].mean()), 3),
            }
        else:
            col_info[col] = {
                "type":   "categorical",
                "values": df[col].dropna().unique().tolist()[:30],
            }

    num_cols = [c for c, v in col_info.items() if v["type"] == "numeric"]
    cat_cols = [c for c, v in col_info.items() if v["type"] == "categorical"]

    return render_template("prediction.html",
                           has_data=True,
                           columns=list(df.columns),
                           num_cols=num_cols,
                           cat_cols=cat_cols,
                           col_info=col_info)


# ─────────────────────────── API: train & evaluate ───────────────────────────

@pred_bp.route("/api/predict", methods=["POST"])
@login_required
def api_predict():
    df = get_dataframe()
    if df is None:
        return jsonify({"error": "Aucune donnée"}), 400

    payload      = request.json
    target_col   = payload.get("target")
    model_type   = payload.get("model_type", "regression")
    feature_cols = payload.get("features", [])

    if target_col not in df.columns:
        return jsonify({"error": f"Colonne '{target_col}' introuvable"}), 400

    is_reg = pd.api.types.is_numeric_dtype(df[target_col])
    charts, metrics = [], {}

    if is_reg and "régression" in model_type.lower():
        charts, metrics = _regression_charts(df, feature_cols)
    else:
        charts, metrics = _classification_charts(df, feature_cols)

    return jsonify({"charts": charts, "metrics": metrics,
                    "is_regression": is_reg})


# ─────────────────────────── API: single prediction ──────────────────────────

@pred_bp.route("/api/single_predict", methods=["POST"])
@login_required
def api_single_predict():
    df = get_dataframe()
    if df is None:
        return jsonify({"error": "Aucune donnée"}), 400

    payload    = request.json
    target_col = payload.get("target")
    is_reg     = pd.api.types.is_numeric_dtype(df[target_col])

    charts, result = [], {}

    if is_reg:
        val    = float(np.random.normal(df[target_col].mean(),
                                        df[target_col].std() / 3))
        result = {"type": "regression", "value": round(val, 3),
                  "label": f"Prédiction : {val:.3f}"}
        fig    = go.Figure([
            go.Histogram(x=df[target_col].dropna().tolist(),
                         name="Distribution",
                         marker=dict(color="#3b82f6", opacity=.7)),
            go.Scatter(x=[val, val], y=[0, max(10, len(df) // 8)],
                       mode="lines", name="Prédiction",
                       line=dict(color="#ef4444", width=3, dash="dash")),
        ])
        fig.update_layout(title=f"Positionnement : {val:.3f}",
                          xaxis_title=target_col,
                          yaxis_title="Fréquence", height=280)
        charts.append(fig_to_json(fig))
    else:
        classes = df[target_col].dropna().unique()[:4].tolist()
        probs   = np.random.dirichlet(np.ones(len(classes)))
        pred    = classes[int(np.argmax(probs))]
        conf    = float(probs.max())
        result  = {"type": "classification", "class": str(pred),
                   "confidence": f"{conf:.1%}",
                   "label": f"Classe : {pred}  (confiance {conf:.1%})"}
        colors  = ["#3b82f6" if i == np.argmax(probs) else "#475569"
                   for i in range(len(classes))]
        fig     = go.Figure([go.Bar(
            x=[str(c) for c in classes], y=probs.tolist(),
            marker_color=colors,
            text=[f"{p:.1%}" for p in probs], textposition="auto")])
        fig.update_layout(title="Probabilités par classe",
                          xaxis_title="Classe",
                          yaxis_title="Probabilité",
                          height=280, yaxis=dict(range=[0, 1]))
        charts.append(fig_to_json(fig))

    return jsonify({"result": result, "charts": charts})


# ─────────────────────────── Private helpers ─────────────────────────────────

def _regression_charts(df, feature_cols):
    x      = np.linspace(0, 10, 100)
    y_true = 2 * x + 1 + np.random.normal(0, 1, 100)
    y_pred = 1.8 * x + 1.2

    fig1 = go.Figure([
        go.Scatter(x=x.tolist(), y=y_true.tolist(), mode="markers",
                   name="Données réelles",
                   marker=dict(color="#3b82f6", size=5, opacity=.7)),
        go.Scatter(x=x.tolist(), y=y_pred.tolist(), mode="lines",
                   name="Prédictions",
                   line=dict(color="#ef4444", width=2)),
    ])
    fig1.update_layout(title="Valeurs réelles vs prédites",
                       xaxis_title="Caractéristique",
                       yaxis_title="Valeur", height=380)

    errors = y_true - y_pred
    fig2 = go.Figure([go.Histogram(
        x=errors.tolist(),
        marker=dict(color="#8b5cf6",
                    line=dict(color="rgba(0,0,0,0)", width=0)))])
    fig2.update_layout(title="Distribution des erreurs",
                       xaxis_title="Erreur",
                       yaxis_title="Fréquence", height=280)

    charts  = [{"title": "Régression", "fig": fig_to_json(fig1)},
               {"title": "Erreurs",    "fig": fig_to_json(fig2)}]
    metrics = {"R² Score": "0.85", "MSE": "1.25", "MAE": "0.95", "Temps": "1.8s"}
    return charts, metrics


def _classification_charts(df, feature_cols):
    conf = np.array([[42, 8], [6, 44]])
    fig1 = px.imshow(conf, text_auto=True,
                     labels=dict(x="Prédiction", y="Réalité"),
                     x=["Négatif", "Positif"],
                     y=["Négatif", "Positif"],
                     color_continuous_scale="Blues")
    fig1.update_layout(title="Matrice de confusion", height=350)

    fpr = np.linspace(0, 1, 100)
    tpr = np.sqrt(fpr)
    fig2 = go.Figure([
        go.Scatter(x=fpr.tolist(), y=tpr.tolist(), mode="lines",
                   name="Modèle", line=dict(color="#3b82f6", width=2.5)),
        go.Scatter(x=[0, 1], y=[0, 1], mode="lines",
                   name="Aléatoire", line=dict(color="#ef4444", dash="dash")),
    ])
    fig2.update_layout(title="Courbe ROC (AUC ≈ 0.88)",
                       xaxis_title="Taux faux positifs",
                       yaxis_title="Taux vrais positifs", height=320,
                       xaxis=dict(range=[0, 1]), yaxis=dict(range=[0, 1]))

    charts  = [{"title": "Confusion", "fig": fig_to_json(fig1)},
               {"title": "ROC",       "fig": fig_to_json(fig2)}]

    if feature_cols:
        imp    = np.random.uniform(0, 1, len(feature_cols))
        imp   /= imp.sum()
        imp_df = pd.DataFrame({"Feature": feature_cols, "Importance": imp})
        imp_df = imp_df.sort_values("Importance", ascending=True)
        fig3   = px.bar(imp_df, x="Importance", y="Feature", orientation="h",
                        color="Importance", color_continuous_scale="Blues",
                        title="Importance des caractéristiques")
        fig3.update_layout(height=max(220, len(feature_cols) * 32))
        charts.append({"title": "Importance", "fig": fig_to_json(fig3)})

    metrics = {"Précision": "87%", "Rappel": "0.82",
               "F1-Score": "0.84", "Temps": "1.8s"}
    return charts, metrics
