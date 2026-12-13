import hmac
import os
import secrets
from datetime import timedelta

from flask import Blueprint, abort, flash, redirect, render_template, request, session, url_for
from flask_login import current_user, login_user, logout_user
from sqlalchemy import func, select

from .auth import normalize_email
from .extensions import db
from .models import AdminAudit, Chat, HelpPost, Message, User, utcnow

admin_bp = Blueprint("admin", __name__, url_prefix="/admin")
STAFF_ROLES = {"moderator", "admin"}


@admin_bp.errorhandler(403)
def forbidden(error):
    return render_template("admin/forbidden.html"), 403


def admin_session_active():
    return session.get("admin_authenticated") is True


def staff_only():
    if admin_session_active():
        return None
    if current_user.is_authenticated and current_user.admin_role in STAFF_ROLES:
        return None
    if not current_user.is_authenticated:
        return redirect(url_for("admin.login"))
    abort(403)


def admin_only():
    guard = staff_only()
    if guard:
        return guard
    if admin_session_active():
        return None
    if current_user.is_authenticated and current_user.admin_role == "admin":
        return None
    abort(403)


def audit(action, target_type, target_id=None, details=""):
    db.session.add(AdminAudit(
        actor_id=current_user.id if current_user.is_authenticated else None,
        action=action,
        target_type=target_type,
        target_id=target_id,
        details=details[:500],
    ))


@admin_bp.route("/login", methods=["GET", "POST"])
def login():
    if admin_session_active():
        return redirect(url_for("admin.dashboard"))
    if request.method == "POST":
        configured_email = os.environ.get("ADMIN_EMAIL", "").strip().lower()
        configured_password = os.environ.get("ADMIN_PASSWORD", "")
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")
        if not configured_email or not configured_password:
            flash("Admin credentials are not configured on the server.", "error")
        elif not hmac.compare_digest(email, configured_email) or not hmac.compare_digest(password, configured_password):
            flash("Check the admin email and password.", "error")
        else:
            user = db.session.scalar(select(User).where(
                User.email == configured_email))
            if not user or not user.is_active:
                flash(
                    "The configured admin account does not exist or is inactive.", "error")
            else:
                logout_user()
                login_user(user)
                session["admin_authenticated"] = True
                session.permanent = True
                return redirect(url_for("admin.dashboard"))
    return render_template("admin/login.html")


@admin_bp.post("/logout")
def logout():
    session.pop("admin_authenticated", None)
    logout_user()
    return redirect(url_for("admin.login"))


def dashboard_data():
    now = utcnow()
    day_ago = now - timedelta(hours=24)
    return {
        "users": db.session.scalar(select(func.count(User.id))) or 0,
        "active_users": db.session.scalar(
            select(func.count(User.id)).where(User.last_seen_at >= day_ago)) or 0,
        "staff": db.session.scalar(
            select(func.count(User.id)).where(User.admin_role.in_(STAFF_ROLES))) or 0,
        "chats": db.session.scalar(select(func.count(Chat.id))) or 0,
        "messages": db.session.scalar(select(func.count(Message.id))) or 0,
        "messages_today": db.session.scalar(
            select(func.count(Message.id)).where(Message.created_at >= day_ago)) or 0,
        "help_posts": db.session.scalar(select(func.count(HelpPost.id))) or 0,
        "open_help": db.session.scalar(
            select(func.count(HelpPost.id)).where(HelpPost.status != "completed")) or 0,
        "recent_users": db.session.scalars(
            select(User).order_by(User.created_at.desc()).limit(8)).all(),
        "recent_help": db.session.scalars(
            select(HelpPost).order_by(HelpPost.created_at.desc()).limit(8)).all(),
        "audit_log": db.session.scalars(
            select(AdminAudit).order_by(AdminAudit.created_at.desc()).limit(12)).all(),
    }


@admin_bp.get("")
def dashboard():
    guard = staff_only()
    if guard:
        return guard
    return render_template("admin/dashboard.html", **dashboard_data())


@admin_bp.get("/employees")
def employees():
    guard = admin_only()
    if guard:
        return guard
    staff = db.session.scalars(
        select(User).where(User.admin_role.in_(STAFF_ROLES))
        .order_by(User.created_at.desc())).all()
    return render_template("admin/employees.html", employees=staff,
                           audit_log=db.session.scalars(
                               select(AdminAudit).order_by(
                                   AdminAudit.created_at.desc()).limit(20)).all())


@admin_bp.post("/employees")
def create_employee():
    guard = admin_only()
    if guard:
        return guard
    display_name = request.form.get("display_name", "").strip()
    username = request.form.get("username", "").strip().lower()
    try:
        email = normalize_email(request.form.get("email", ""))
    except Exception:
        email = None
    role = request.form.get("role", "moderator").strip()
    if not display_name or len(display_name) > 80:
        flash("Enter a valid employee name.", "error")
        return redirect(url_for("admin.employees"))
    if not username.replace("_", "a").isalnum() or not 3 <= len(username) <= 32:
        flash("Use a username with 3-32 letters, numbers, or underscores.", "error")
        return redirect(url_for("admin.employees"))
    if not email:
        flash("Enter a valid employee email.", "error")
        return redirect(url_for("admin.employees"))
    if role not in STAFF_ROLES:
        flash("Choose a valid employee role.", "error")
        return redirect(url_for("admin.employees"))
    if db.session.scalar(select(User.id).where(
            (User.username == username) | (User.email == email))):
        flash("That username or email already exists.", "error")
        return redirect(url_for("admin.employees"))

    temporary_password = secrets.token_urlsafe(12)
    employee = User(username=username, email=email,
                    display_name=display_name, admin_role=role,
                    must_change_password=True)
    employee.set_password(temporary_password)
    db.session.add(employee)
    db.session.flush()
    audit("employee_created", "user", employee.id,
          f"Created {role} account for {username}")
    db.session.commit()
    flash("Employee account created. Share the one-time password securely.", "success")
    return render_template("admin/employees.html",
                           employees=db.session.scalars(
                               select(User).where(
                                   User.admin_role.in_(STAFF_ROLES))
                               .order_by(User.created_at.desc())).all(),
                           audit_log=db.session.scalars(
                               select(AdminAudit).order_by(
                                   AdminAudit.created_at.desc()).limit(20)).all(),
                           temporary_password=temporary_password,
                           temporary_employee=employee.display_name)


@admin_bp.post("/employees/<int:user_id>/role")
def change_employee_role(user_id):
    guard = admin_only()
    if guard:
        return guard
    employee = db.session.get(User, user_id)
    role = request.form.get("role", "").strip()
    if not employee or employee.admin_role not in STAFF_ROLES:
        abort(404)
    if role not in STAFF_ROLES:
        flash("Choose a valid employee role.", "error")
        return redirect(url_for("admin.employees"))
    if employee.id == current_user.id:
        flash("You cannot change your own role.", "error")
        return redirect(url_for("admin.employees"))
    employee.admin_role = role
    audit("employee_role_changed", "user", employee.id,
          f"Changed {employee.username} to {role}")
    db.session.commit()
    flash("Employee role updated.", "success")
    return redirect(url_for("admin.employees"))


@admin_bp.post("/employees/<int:user_id>/deactivate")
def deactivate_employee(user_id):
    guard = admin_only()
    if guard:
        return guard
    employee = db.session.get(User, user_id)
    if not employee or employee.admin_role not in STAFF_ROLES:
        abort(404)
    if employee.id == current_user.id:
        flash("You cannot deactivate your own account.", "error")
        return redirect(url_for("admin.employees"))
    employee.is_active = False
    audit("employee_deactivated", "user", employee.id,
          f"Deactivated {employee.username}")
    db.session.commit()
    flash("Employee account deactivated.", "success")
    return redirect(url_for("admin.employees"))
