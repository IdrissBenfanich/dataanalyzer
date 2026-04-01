"""
extensions.py – Shared utilities
=================================
• App initialisation + admin seed
• User DB helpers
• Role-based decorators
• In-memory DataFrame store (no CSV files on disk)
• Shared dataset (admin publishes → all users see it)
• Plotly serialisation helper
"""

import os
import json
import hashlib
import uuid as _uuid
from datetime import datetime
from functools import wraps

import pandas as pd
import plotly.utils
from flask import session, redirect, url_for, abort, current_app


# ── In-memory store  uid → {df, df_filtered} ─────────────────────────────────
_STORE: dict = {}
_HASH_CACHE: dict = {}   # content_hash → DataFrame (dedup)


def _uid() -> str:
    if "_uid" not in session:
        session["_uid"] = _uuid.uuid4().hex
    return session["_uid"]


def _df_hash(df: pd.DataFrame) -> str:
    try:
        return hashlib.md5(
            pd.util.hash_pandas_object(df, index=True).values.tobytes()
        ).hexdigest()
    except Exception:
        return hashlib.md5(str(df.shape).encode()).hexdigest()


def get_dataframe() -> pd.DataFrame | None:
    entry = _STORE.get(_uid())
    if entry and entry.get("df") is not None:
        return entry["df"]
    return _SHARED.get("df")


def save_dataframe(df: pd.DataFrame):
    h = _df_hash(df)
    if h not in _HASH_CACHE:
        _HASH_CACHE[h] = df
    df = _HASH_CACHE[h]
    entry = _STORE.setdefault(_uid(), {})
    entry["df"] = df
    entry["hash"] = h
    entry["df_filtered"] = df.copy()


def get_filtered_df() -> pd.DataFrame | None:
    entry = _STORE.get(_uid())
    if entry:
        df_filtered = entry.get("df_filtered")
        return df_filtered if df_filtered is not None else entry.get("df")
    return _SHARED.get("df")


def save_filtered_df(df: pd.DataFrame):
    _STORE.setdefault(_uid(), {})["df_filtered"] = df


def clear_dataframes():
    _STORE.pop(_uid(), None)


# ── Shared dataset (admin publishes → all users) ──────────────────────────────
_SHARED: dict = {}


def publish_shared_dataset(df: pd.DataFrame, meta: dict):
    _SHARED["df"] = df
    _SHARED["meta"] = meta


def get_shared_dataframe() -> pd.DataFrame | None:
    return _SHARED.get("df")


def get_shared_meta() -> dict:
    return _SHARED.get("meta", {})


def unpublish_shared_dataset():
    _SHARED.clear()


def is_shared_published() -> bool:
    return "df" in _SHARED


# ── App initialisation ────────────────────────────────────────────────────────
def init_app(app):
    os.makedirs(app.config["UPLOAD_FOLDER"], exist_ok=True)
    with app.app_context():
        users = _load_users(app.config["USERS_DB_PATH"])
        if not users:
            users[app.config["DEFAULT_ADMIN_USER"]] = {
                "password":   app.config["DEFAULT_ADMIN_PASS"],
                "email":      "",
                "role":       "admin",
                "created_at": str(datetime.now()),
                "created_by": "system",
                "active":     True,
            }
            _save_users(app.config["USERS_DB_PATH"], users)


# ── User DB ───────────────────────────────────────────────────────────────────
def _load_users(path: str) -> dict:
    if os.path.exists(path):
        try:
            with open(path) as f:
                return json.load(f)
        except Exception:
            pass
    return {}


def _save_users(path: str, users: dict):
    with open(path, "w") as f:
        json.dump(users, f, indent=4)


def get_users() -> dict:
    return _load_users(current_app.config["USERS_DB_PATH"])


def save_users(users: dict):
    _save_users(current_app.config["USERS_DB_PATH"], users)


# ── Role decorators ───────────────────────────────────────────────────────────
def login_required(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        if not session.get("authenticated"):
            return redirect(url_for("auth.login"))
        return f(*args, **kwargs)
    return decorated


def admin_required(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        if not session.get("authenticated"):
            return redirect(url_for("auth.login"))
        if session.get("role") != "admin":
            abort(403)
        return f(*args, **kwargs)
    return decorated


def analyst_required(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        if not session.get("authenticated"):
            return redirect(url_for("auth.login"))
        if session.get("role") not in ("admin", "analyst"):
            abort(403)
        return f(*args, **kwargs)
    return decorated


# ── Plotly helper ─────────────────────────────────────────────────────────────
def fig_to_json(fig) -> dict:
    return json.loads(plotly.utils.PlotlyJSONEncoder().encode(fig))
