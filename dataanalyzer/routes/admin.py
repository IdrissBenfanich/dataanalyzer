"""
routes/admin.py – Admin panel blueprint
========================================
All routes are protected by @admin_required.

GET  /admin/                → Dashboard: list all users
POST /admin/user/create     → Create a new user with a chosen role
POST /admin/user/edit       → Edit role / password / status of any user
POST /admin/user/delete     → Delete a user (cannot delete yourself)
"""

from datetime import datetime
from flask import (Blueprint, render_template, request,
                   redirect, url_for, session, flash)
from extensions import get_users, save_users, admin_required

admin_bp = Blueprint("admin", __name__)


# ─────────────────────────── Admin dashboard ─────────────────────────────────

@admin_bp.route("/")
@admin_required
def admin_panel():
    users = get_users()
    return render_template("admin.html",
                           users=users,
                           current_user=session.get("username"))


# ─────────────────────────── Create user ─────────────────────────────────────

@admin_bp.route("/user/create", methods=["POST"])
@admin_required
def create_user():
    username = request.form.get("username", "").strip()
    password = request.form.get("password", "").strip()
    email    = request.form.get("email", "").strip()
    role     = request.form.get("role", "viewer")           # admin|analyst|viewer

    if role not in ("admin", "analyst", "viewer"):
        role = "viewer"

    users = get_users()
    if not username or not password:
        flash("Nom d'utilisateur et mot de passe requis.", "error")
    elif username in users:
        flash(f"L'utilisateur '{username}' existe déjà.", "error")
    else:
        users[username] = {
            "password":   password,
            "email":      email,
            "role":       role,
            "created_at": str(datetime.now()),
            "created_by": session.get("username"),
            "active":     True,
        }
        save_users(users)
        flash(f"Utilisateur '{username}' créé avec le rôle '{role}'.", "success")

    return redirect(url_for("admin.admin_panel"))


# ─────────────────────────── Edit user ───────────────────────────────────────

@admin_bp.route("/user/edit", methods=["POST"])
@admin_required
def edit_user():
    target   = request.form.get("username", "").strip()
    new_role = request.form.get("role", "viewer")
    new_pass = request.form.get("password", "").strip()
    active   = request.form.get("active") == "1"

    if new_role not in ("admin", "analyst", "viewer"):
        new_role = "viewer"

    users = get_users()
    if target not in users:
        flash("Utilisateur introuvable.", "error")
    else:
        users[target]["role"]   = new_role
        users[target]["active"] = active
        if new_pass:
            users[target]["password"] = new_pass
        save_users(users)
        flash(f"Utilisateur '{target}' mis à jour.", "success")

    return redirect(url_for("admin.admin_panel"))


# ─────────────────────────── Delete user ─────────────────────────────────────

@admin_bp.route("/user/delete", methods=["POST"])
@admin_required
def delete_user():
    target = request.form.get("username", "").strip()
    me     = session.get("username")

    if target == me:
        flash("Vous ne pouvez pas supprimer votre propre compte.", "error")
        return redirect(url_for("admin.admin_panel"))

    users = get_users()
    if target in users:
        del users[target]
        save_users(users)
        flash(f"Utilisateur '{target}' supprimé.", "success")
    else:
        flash("Utilisateur introuvable.", "error")

    return redirect(url_for("admin.admin_panel"))
