from flask import Blueprint, jsonify, request
from flask_login import current_user, login_required
from sqlalchemy import select

from .extensions import db, limiter
from .models import HelpPost, utcnow

help_bp = Blueprint("help_exchange", __name__, url_prefix="/api/help")

KINDS = {"request", "offer"}
CATEGORIES = {"food", "transport", "shelter", "tutoring", "health", "other"}
URGencies = {"urgent", "today", "normal"}
STATUSES = {"requested", "accepted", "in_progress", "completed"}


def json_error(message, status=400):
    return jsonify({"error": message}), status


def help_payload(post):
    can_contact = (post.owner_id == current_user.id
                   or post.helper_id == current_user.id)
    return {
        "id": post.id,
        "kind": post.kind,
        "category": post.category,
        "title": post.title,
        "details": post.details,
        "location": post.location,
        "urgency": post.urgency,
        "status": post.status,
        "owner": {
            "id": post.owner.id,
            "display_name": post.owner.display_name,
            "username": post.owner.username,
            "email": post.owner.email if can_contact else None,
            "phone": post.owner.phone if can_contact else None,
        },
        "helper": ({
            "id": post.helper.id,
            "display_name": post.helper.display_name,
            "username": post.helper.username,
            "email": post.helper.email if can_contact else None,
            "phone": post.helper.phone if can_contact else None,
        } if post.helper else None),
        "is_owner": post.owner_id == current_user.id,
        "is_helper": post.helper_id == current_user.id,
        "created_at": post.created_at.isoformat(),
        "accepted_at": post.accepted_at.isoformat() if post.accepted_at else None,
        "completed_at": post.completed_at.isoformat() if post.completed_at else None,
    }


@help_bp.get("")
@login_required
def list_posts():
    kind = request.args.get("kind", "").strip().lower()
    category = request.args.get("category", "").strip().lower()
    status = request.args.get("status", "").strip().lower()
    query = select(HelpPost).where(HelpPost.status != "completed")
    if kind:
        if kind not in KINDS:
            return json_error("Choose a valid help type.")
        query = query.where(HelpPost.kind == kind)
    if category:
        if category not in CATEGORIES:
            return json_error("Choose a valid category.")
        query = query.where(HelpPost.category == category)
    if status:
        if status not in STATUSES:
            return json_error("Choose a valid status.")
        query = query.where(HelpPost.status == status)
    posts = db.session.scalars(query.order_by(
        HelpPost.created_at.desc()).limit(100)).all()
    return jsonify({"posts": [help_payload(post) for post in posts]})


@help_bp.post("")
@login_required
@limiter.limit("10 per minute")
def create_post():
    data = request.get_json(silent=True) or {}
    kind = str(data.get("kind") or "").strip().lower()
    category = str(data.get("category") or "").strip().lower()
    title = str(data.get("title") or "").strip()
    details = str(data.get("details") or "").strip()
    location = str(data.get("location") or "").strip()
    urgency = str(data.get("urgency") or "normal").strip().lower()
    if kind not in KINDS:
        return json_error("Choose request or offer.")
    if category not in CATEGORIES:
        return json_error("Choose a valid category.")
    if not title or len(title) > 120:
        return json_error("Add a title up to 120 characters.")
    if not details or len(details) > 1000:
        return json_error("Add details up to 1000 characters.")
    if not location or len(location) > 120:
        return json_error("Add a location or area up to 120 characters.")
    if urgency not in URGencies:
        return json_error("Choose a valid urgency.")

    post = HelpPost(owner_id=current_user.id, kind=kind,
                    category=category, title=title, details=details,
                    location=location, urgency=urgency)
    db.session.add(post)
    db.session.commit()
    return jsonify({"post": help_payload(post)}), 201


@help_bp.post("/<int:post_id>/accept")
@login_required
def accept_post(post_id):
    post = db.session.get(HelpPost, post_id)
    if not post or post.status != "requested":
        return json_error("This help post is no longer available.", 404)
    if post.owner_id == current_user.id:
        return json_error("You cannot accept your own post.")
    post.helper_id = current_user.id
    post.status = "accepted"
    post.accepted_at = utcnow()
    db.session.commit()
    return jsonify({"post": help_payload(post)})


@help_bp.patch("/<int:post_id>/status")
@login_required
def update_status(post_id):
    post = db.session.get(HelpPost, post_id)
    if not post:
        return json_error("Help post not found.", 404)
    status = str((request.get_json(silent=True) or {}).get(
        "status") or "").strip().lower()
    if post.helper_id != current_user.id:
        return json_error("Only the accepted helper can update this post.", 403)
    allowed = {
        "accepted": {"in_progress"},
        "in_progress": {"completed"},
    }
    if status not in allowed.get(post.status, set()):
        return json_error("That status change is not allowed.")
    post.status = status
    if status == "completed":
        post.completed_at = utcnow()
    db.session.commit()
    return jsonify({"post": help_payload(post)})
