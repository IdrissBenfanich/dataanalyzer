"""
routes/report.py – AI Report Generator blueprint
==================================================
Uses Groq's LLaMA 3.3 70B to generate natural-language reports
from the loaded dataset.

GET  /report              → Report page          [all authenticated]
POST /api/report/generate → Generate a report    [all authenticated]
POST /api/report/chat     → Ask a follow-up Q    [all authenticated]
"""

import json
import io
import urllib.request
import urllib.error

import pandas as pd
from flask import (Blueprint, render_template, request,
                   jsonify, current_app, session)
from extensions import login_required, get_filtered_df

report_bp = Blueprint("report", __name__)


# ─────────────────────────── Save API key (session) ──────────────────────────

@report_bp.route("/api/report/set_key", methods=["POST"])
@login_required
def set_api_key():
    """Store the Groq API key in the session (not persisted to disk)."""
    key = (request.json or {}).get("api_key", "").strip()
    if not key:
        return jsonify({"error": "Clé vide."}), 400
    session["groq_api_key"] = key
    return jsonify({"ok": True})


# ─────────────────────────── Page ────────────────────────────────────────────

@report_bp.route("/report")
@login_required
def report():
    df = get_filtered_df()
    has_data = df is not None and not df.empty
    col_info = {}
    if has_data:
        for col in df.columns:
            if pd.api.types.is_numeric_dtype(df[col]):
                col_info[col] = {
                    "type": "numeric",
                    "min":  round(float(df[col].min()), 3),
                    "max":  round(float(df[col].max()), 3),
                    "mean": round(float(df[col].mean()), 3),
                    "null": int(df[col].isna().sum()),
                }
            else:
                col_info[col] = {
                    "type":   "categorical",
                    "unique": int(df[col].nunique()),
                    "top":    str(df[col].mode().iloc[0]) if not df[col].empty else "—",
                    "null":   int(df[col].isna().sum()),
                }
    api_configured = bool(
        session.get("groq_api_key", "").strip() or
        current_app.config.get("GROQ_API_KEY", "").strip()
    )
    return render_template("report.html",
                           has_data=has_data,
                           col_info=col_info,
                           rows=len(df) if has_data else 0,
                           cols=len(df.columns) if has_data else 0,
                           api_configured=api_configured)


# ─────────────────────────── API: Generate Report ────────────────────────────

@report_bp.route("/api/report/generate", methods=["POST"])
@login_required
def api_generate():
    df = get_filtered_df()
    if df is None or df.empty:
        return jsonify({"error": "Aucune donnée disponible."}), 400

    payload      = request.json or {}
    report_type  = payload.get("report_type", "general")
    language     = payload.get("language", "fr")
    focus_cols   = payload.get("focus_cols", [])
    custom_q     = payload.get("custom_question", "").strip()

    # Build dataset summary for the prompt
    summary = _build_summary(df, focus_cols)

    # Build the system + user prompt
    system_prompt = _system_prompt(language)
    user_prompt   = _user_prompt(report_type, summary, custom_q, language)

    result = _call_groq(system_prompt, user_prompt)
    if "error" in result:
        return jsonify(result), 500

    return jsonify({
        "report":   result["content"],
        "tokens":   result.get("tokens", 0),
        "model":    current_app.config["GROQ_MODEL"],
    })


# ─────────────────────────── API: Chat / Follow-up ───────────────────────────

@report_bp.route("/api/report/chat", methods=["POST"])
@login_required
def api_chat():
    df = get_filtered_df()
    if df is None or df.empty:
        return jsonify({"error": "Aucune donnée disponible."}), 400

    payload   = request.json or {}
    history   = payload.get("history", [])   # [{role, content}, ...]
    question  = payload.get("question", "").strip()
    language  = payload.get("language", "fr")

    if not question:
        return jsonify({"error": "Question vide."}), 400

    summary       = _build_summary(df, [])
    system_prompt = _system_prompt(language) + (
        f"\n\nContexte du dataset :\n{summary}"
    )

    # Rebuild messages: system + history + new question
    messages = [{"role": "system", "content": system_prompt}]
    for msg in history[-10:]:   # keep last 10 exchanges
        if msg.get("role") in ("user", "assistant"):
            messages.append({"role": msg["role"], "content": msg["content"]})
    messages.append({"role": "user", "content": question})

    result = _call_groq_messages(messages)
    if "error" in result:
        return jsonify(result), 500

    return jsonify({
        "answer": result["content"],
        "tokens": result.get("tokens", 0),
    })


# ─────────────────────────── Helpers ─────────────────────────────────────────

def _build_summary(df: pd.DataFrame, focus_cols: list) -> str:
    cols = focus_cols if focus_cols else df.columns.tolist()
    cols = [c for c in cols if c in df.columns]

    lines = [
        f"Dataset : {len(df)} lignes × {len(df.columns)} colonnes",
        f"Colonnes analysées : {', '.join(cols)}",
        "",
    ]
    for col in cols[:20]:   # cap at 20 cols to stay within token limit
        series = df[col]
        if pd.api.types.is_numeric_dtype(series):
            lines.append(
                f"• {col} [numérique] — min={series.min():.3g}, "
                f"max={series.max():.3g}, moyenne={series.mean():.3g}, "
                f"écart-type={series.std():.3g}, "
                f"valeurs manquantes={series.isna().sum()}"
            )
        else:
            top = series.mode().iloc[0] if not series.empty else "—"
            lines.append(
                f"• {col} [catégoriel] — {series.nunique()} valeurs uniques, "
                f"plus fréquente: '{top}', "
                f"valeurs manquantes={series.isna().sum()}"
            )

    # Add a tiny sample of the first 3 rows
    try:
        sample = df[cols[:8]].head(3).to_string(index=False)
        lines += ["", "Aperçu (3 premières lignes) :", sample]
    except Exception:
        pass

    return "\n".join(lines)


def _system_prompt(language: str) -> str:
    lang_label = {
        "fr": "français",
        "en": "English",
        "ar": "arabe",
        "es": "español",
    }.get(language, "français")

    return (
        f"Tu es un agent expert en analyse de données. "
        f"Tu génères des rapports professionnels clairs, structurés et perspicaces "
        f"à partir de statistiques de dataset. "
        f"Réponds TOUJOURS en {lang_label}. "
        f"Utilise du Markdown (titres ##, listes -, tableaux) pour structurer tes réponses. "
        f"Sois précis, cite les chiffres clés, identifie les tendances et anomalies. "
        f"Ne fabrique jamais de données qui ne sont pas dans le contexte fourni."
    )


def _user_prompt(report_type: str, summary: str, custom_q: str, language: str) -> str:
    templates = {
        "general": (
            "Génère un rapport d'analyse général et complet de ce dataset. "
            "Inclus : résumé exécutif, qualité des données, statistiques clés, "
            "tendances principales, valeurs aberrantes potentielles, et recommandations."
        ),
        "quality": (
            "Génère un rapport de qualité des données. "
            "Analyse : valeurs manquantes, doublons potentiels, distribution des valeurs, "
            "cohérence des types, valeurs aberrantes (outliers), et propose un plan de nettoyage."
        ),
        "stats": (
            "Génère un rapport statistique détaillé. "
            "Pour chaque variable numérique : distribution, quartiles, skewness. "
            "Pour chaque variable catégorielle : fréquences, déséquilibres. "
            "Identifie les corrélations potentielles entre variables."
        ),
        "executive": (
            "Génère un rapport exécutif synthétique (max 300 mots). "
            "Ne garde que les insights les plus importants, adaptés à un décideur non-technique. "
            "Commence par les 3 points clés en bullet points, puis un paragraphe de contexte."
        ),
        "custom": f"Question personnalisée : {custom_q}" if custom_q else (
            "Génère une analyse générale du dataset."
        ),
    }
    instruction = templates.get(report_type, templates["general"])
    return f"{instruction}\n\nDonnées du dataset :\n{summary}"


def _call_groq(system_prompt: str, user_prompt: str) -> dict:
    messages = [
        {"role": "system", "content": system_prompt},
        {"role": "user",   "content": user_prompt},
    ]
    return _call_groq_messages(messages)


def _call_groq_messages(messages: list) -> dict:
    # Priority: session key entered in UI → env/config key
    api_key = session.get("groq_api_key", "").strip() or \
              current_app.config.get("GROQ_API_KEY", "").strip()
    if not api_key:
        return {"error": "Clé API Groq non configurée. Ajoutez GROQ_API_KEY dans votre environnement."}

    body = json.dumps({
        "model":       current_app.config["GROQ_MODEL"],
        "messages":    messages,
        "max_tokens":  2048,
        "temperature": 0.4,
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
        with urllib.request.urlopen(req, timeout=60) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        content = data["choices"][0]["message"]["content"]
        tokens  = data.get("usage", {}).get("total_tokens", 0)
        return {"content": content, "tokens": tokens}
    except urllib.error.HTTPError as e:
        body_err = e.read().decode("utf-8", errors="ignore")
        try:
            msg = json.loads(body_err).get("error", {}).get("message", body_err)
        except Exception:
            msg = body_err
        return {"error": f"Groq API erreur {e.code}: {msg}"}
    except Exception as e:
        return {"error": f"Erreur réseau : {str(e)}"}
