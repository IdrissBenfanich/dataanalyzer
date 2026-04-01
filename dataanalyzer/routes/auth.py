"""
routes/auth.py – Authentication blueprint
==========================================
GET  /login          → Login / Register page
POST /login          → Handle login & registration
GET  /logout         → Clear session
GET  /               → Redirect to home or login
"""

from datetime import datetime
from flask import (Blueprint, render_template, request,
                   redirect, url_for, session)
from extensions import get_users, save_users

auth_bp = Blueprint("auth", __name__)


# ─────────────────────────── Index redirect ───────────────────────────────────

@auth_bp.route("/")
def index():
    if session.get("authenticated"):
        return redirect(url_for("home.home"))
    return redirect(url_for("auth.login"))


# ─────────────────────────── Login / Register ────────────────────────────────

@auth_bp.route("/login", methods=["GET", "POST"])
def login():
    error   = None
    success = None

    if request.method == "POST":
        action = request.form.get("action")

        # ── LOGIN ────────────────────────────────────────────────────────────
        if action == "login":
            username = request.form.get("username", "").strip()
            password = request.form.get("password", "")
            users    = get_users()
            user     = users.get(username)

            if user and user.get("password") == password and user.get("active", True):
                session["authenticated"] = True
                session["username"]      = username
                session["role"]          = user.get("role", "viewer")
                return redirect(url_for("home.home"))

            error = "Nom d'utilisateur ou mot de passe invalide."

        # ── SELF-REGISTRATION (creates a pending viewer account) ─────────────
        elif action == "register":
            new_username     = request.form.get("new_username", "").strip()
            new_password     = request.form.get("new_password", "")
            confirm_password = request.form.get("confirm_password", "")
            email            = request.form.get("email", "")

            if not new_username or not new_password:
                error = "Veuillez remplir tous les champs obligatoires."
            elif new_password != confirm_password:
                error = "Les mots de passe ne correspondent pas."
            else:
                users = get_users()
                if new_username in users:
                    error = "Ce nom d'utilisateur existe déjà."
                else:
                    # New self-registered accounts are viewers by default.
                    # An admin must promote them if needed.
                    users[new_username] = {
                        "password":   new_password,
                        "email":      email,
                        "role":       "viewer",
                        "created_at": str(datetime.now()),
                        "created_by": "self-registration",
                        "active":     True,
                    }
                    save_users(users)
                    success = "Compte créé ! Vous pouvez maintenant vous connecter."

    return render_template("login.html", error=error, success=success)


# ─────────────────────────── Logout ──────────────────────────────────────────

@auth_bp.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("auth.login"))
