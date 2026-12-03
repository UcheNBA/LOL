from collections import defaultdict, deque
from datetime import timedelta
from time import monotonic

from flask import request
from flask_login import current_user
from flask_socketio import join_room
from sqlalchemy import delete as sql_delete, select

from .chat_service import member_for, message_payload
from .extensions import db
from .media import remove_media_files
from .models import (Chat, ChatMember, Message, MessageHidden, MessageStar,
                     MessageStatus, MEDIA_KINDS, Reaction, User, utcnow)
from .presence import connect_socket, disconnect_socket

_send_times = defaultdict(deque)

MAX_EMOJI_LENGTH = 32   # matches the Reaction.emoji column size


def register_socket_handlers(socketio):
    def member_user_ids(chat_id):
        return db.session.scalars(
            select(ChatMember.user_id).where(ChatMember.chat_id == chat_id)
        ).all()

    def fail(message):
        return {"ok": False, "error": message}

    @socketio.on("chat:join")
    def join_chat(payload):
        if not current_user.is_authenticated:
            return fail("Sign in required.")
        try:
            chat_id = int((payload or {}).get("chat_id"))
        except (TypeError, ValueError):
            return fail("Invalid chat.")
        if not member_for(chat_id, current_user.id):
            return fail("Chat not found.")
        join_room(f"chat:{chat_id}")
        status_updates = []
        read_at = utcnow()
        pending_statuses = db.session.scalars(
            select(MessageStatus)
            .join(Message, MessageStatus.message_id == Message.id)
            .where(
                Message.chat_id == chat_id,
                MessageStatus.user_id == current_user.id,
                MessageStatus.read_at.is_(None),
            )
        ).all()
        for status in pending_statuses:
            status.delivered_at = status.delivered_at or read_at
            status.read_at = read_at
            status_updates.append(status.message_id)
        own_member = member_for(chat_id, current_user.id)
        if pending_statuses or not own_member.last_read_at:
            own_member.last_read_at = read_at
        db.session.commit()
        for message_id in status_updates:
            socketio.emit("message:status", {
                          "message_id": message_id, "status": "read"}, to=f"chat:{chat_id}")
        return {"ok": True}

    @socketio.on("typing")
    def typing(payload):
        if not current_user.is_authenticated:
            return
        payload = payload or {}
        try:
            chat_id = int(payload.get("chat_id"))
        except (TypeError, ValueError):
            return
        if not member_for(chat_id, current_user.id):
            return
        for user_id in member_user_ids(chat_id):
            if user_id != current_user.id:
                socketio.emit("typing", {
                    "chat_id": chat_id,
                    "user_id": current_user.id,
                    "name": current_user.display_name,
                    "typing": bool(payload.get("typing")),
                }, to=f"user:{user_id}")

    @socketio.on("message:send")
    def send_message(payload):
        if not current_user.is_authenticated:
            return fail("Sign in required.")
        payload = payload or {}
        try:
            chat_id = int(payload.get("chat_id"))
        except (TypeError, ValueError):
            return fail("Invalid chat.")
        member = member_for(chat_id, current_user.id)
        if not member:
            return fail("Chat not found.")
        body = str(payload.get("body", "")).strip()
        client_id = str(payload.get("client_id", ""))
        if not body or len(body) > 4000 or len(client_id) > 64 or not client_id:
            return fail("Message must contain 1-4000 characters.")
        now = monotonic()
        recent = _send_times[current_user.id]
        while recent and now - recent[0] > 60:
            recent.popleft()
        if len(recent) >= 30:
            return fail("You are sending messages too quickly.")
        recent.append(now)

        message = db.session.scalar(
            select(Message).where(Message.client_id == client_id))
        if message:
            if message.sender_id != current_user.id or message.chat_id != chat_id:
                return fail("Message identifier already used.")
            return {"ok": True, "message": message_payload(message, current_user.id)}

        # Reply: only to a live, normal message in the same chat.
        reply_to_id = None
        try:
            requested_reply = int(payload.get("reply_to_id"))
        except (TypeError, ValueError):
            requested_reply = None
        if requested_reply is not None:
            parent = db.session.get(Message, requested_reply)
            if (parent and parent.chat_id == chat_id and parent.deleted_at is None
                    and parent.kind != "system"):
                reply_to_id = parent.id

        chat = db.session.get(Chat, chat_id)
        created = utcnow()
        expires_at = created + \
            timedelta(seconds=chat.disappear_seconds) if chat.disappear_seconds else None
        message = Message(
            chat_id=chat_id, sender_id=current_user.id, body=body, kind="text",
            client_id=client_id, reply_to_id=reply_to_id,
            created_at=created, expires_at=expires_at)
        db.session.add(message)
        db.session.flush()
        recipients = db.session.scalars(select(ChatMember.user_id).where(
            ChatMember.chat_id == chat_id,
            ChatMember.user_id != current_user.id,
        )).all()
        for recipient_id in recipients:
            db.session.add(MessageStatus(
                message_id=message.id, user_id=recipient_id))
        chat.updated_at = created
        db.session.commit()
        data = message_payload(message, current_user.id)
        socketio.emit("message:new", data, to=f"chat:{chat_id}")
        for recipient_id in recipients:
            socketio.emit("chat:activity", {
                          "chat_id": chat_id}, to=f"user:{recipient_id}")
        socketio.emit("chat:activity", {
                      "chat_id": chat_id}, to=f"user:{current_user.id}")
        return {"ok": True, "message": data}

    @socketio.on("message:received")
    def receive_message(payload):
        if not current_user.is_authenticated:
            return {"ok": False}
        payload = payload or {}
        try:
            message_id = int(payload.get("message_id"))
        except (TypeError, ValueError):
            return {"ok": False}
        status = db.session.scalar(select(MessageStatus).where(
            MessageStatus.message_id == message_id,
            MessageStatus.user_id == current_user.id,
        ))
        if not status or not member_for(status.message.chat_id, current_user.id):
            return {"ok": False}

        changed = False
        if not status.delivered_at:
            status.delivered_at = utcnow()
            changed = True
        if payload.get("read") and not status.read_at:
            status.read_at = utcnow()
            member_for(status.message.chat_id,
                       current_user.id).last_read_at = status.read_at
            changed = True
        if not changed:
            return {"ok": True}

        db.session.commit()
        socketio.emit("message:status", {
            "message_id": message_id,
            "status": "read" if status.read_at else "delivered",
        }, to=f"chat:{status.message.chat_id}")
        return {"ok": True}

    @socketio.on("message:edit")
    def edit_message(payload):
        if not current_user.is_authenticated:
            return fail("Sign in required.")
        payload = payload or {}
        try:
            message_id = int(payload.get("message_id"))
        except (TypeError, ValueError):
            return fail("Invalid message.")
        body = str(payload.get("body", "")).strip()
        message = db.session.get(Message, message_id)
        if not message or not member_for(message.chat_id, current_user.id):
            return fail("Message not found.")
        if message.sender_id != current_user.id:
            return fail("You can only edit your own messages.")
        if message.deleted_at:
            return fail("You can’t edit a deleted message.")
        if (message.kind or "text") != "text":
            return fail("Only text messages can be edited.")
        if not body or len(body) > 4000:
            return fail("Message must contain 1-4000 characters.")
        message.body = body
        message.edited_at = utcnow()
        message.chat.updated_at = message.edited_at
        db.session.commit()
        data = message_payload(message, current_user.id)
        socketio.emit("message:updated", data, to=f"chat:{message.chat_id}")
        return {"ok": True, "message": data}

    @socketio.on("message:react")
    def react_to_message(payload):
        if not current_user.is_authenticated:
            return fail("Sign in required.")
        payload = payload or {}
        try:
            message_id = int(payload.get("message_id"))
        except (TypeError, ValueError):
            return fail("Invalid message.")

        emoji = str(payload.get("emoji", "")).strip()
        if not emoji or len(emoji) > MAX_EMOJI_LENGTH or emoji.isascii():
            return fail("Choose an emoji.")

        message = db.session.get(Message, message_id)
        if not message or not member_for(message.chat_id, current_user.id):
            return fail("Message not found.")
        if message.deleted_at or message.kind == "system":
            return fail("You can’t react to that message.")

        reaction = db.session.scalar(select(Reaction).where(
            Reaction.message_id == message_id,
            Reaction.user_id == current_user.id,
            Reaction.emoji == emoji,
        ))
        if reaction:
            db.session.delete(reaction)
        else:
            db.session.add(Reaction(
                message_id=message_id, user_id=current_user.id, emoji=emoji))
        db.session.commit()

        for user_id in member_user_ids(message.chat_id):
            socketio.emit("message:reactions", {
                "message_id": message_id,
                "reactions": message_payload(message, user_id)["reactions"],
            }, to=f"user:{user_id}")
        return {"ok": True,
                "reactions": message_payload(message, current_user.id)["reactions"]}

    @socketio.on("message:star")
    def star_message(payload):
        if not current_user.is_authenticated:
            return fail("Sign in required.")
        try:
            message_id = int((payload or {}).get("message_id"))
        except (TypeError, ValueError):
            return fail("Invalid message.")
        message = db.session.get(Message, message_id)
        if not message or not member_for(message.chat_id, current_user.id):
            return fail("Message not found.")
        if message.deleted_at or message.kind == "system":
            return fail("You can’t star that message.")
        star = db.session.get(MessageStar, (current_user.id, message_id))
        if star:
            db.session.delete(star)
            starred = False
        else:
            db.session.add(MessageStar(
                user_id=current_user.id, message_id=message_id))
            starred = True
        db.session.commit()
        # keeps your other open tabs in sync
        socketio.emit("message:starred", {"message_id": message_id, "starred": starred},
                      to=f"user:{current_user.id}")
        return {"ok": True, "starred": starred}

    @socketio.on("message:delete")
    def delete_message(payload):
        if not current_user.is_authenticated:
            return fail("Sign in required.")
        payload = payload or {}
        try:
            message_id = int(payload.get("message_id"))
        except (TypeError, ValueError):
            return fail("Invalid message.")
        message = db.session.get(Message, message_id)
        if not message or not member_for(message.chat_id, current_user.id):
            return fail("Message not found.")
        if message.kind == "system":
            return fail("Notices can’t be deleted.")
        if message.kind in MEDIA_KINDS:
            return fail("Media messages are kept permanently and can’t be deleted.")

        if payload.get("scope") == "everyone":
            if message.sender_id != current_user.id:
                return fail("You can only delete your own messages for everyone.")
            if not message.deleted_at:
                remove_media_files([message])      # the photo or voice note is really gone
                message.deleted_at = utcnow()
                message.body = ""
                message.media_url = None
                db.session.execute(
                    sql_delete(Reaction).where(Reaction.message_id == message.id))
                db.session.commit()
            socketio.emit("message:deleted", {
                "message_id": message.id,
                "chat_id": message.chat_id,
            }, to=f"chat:{message.chat_id}")
            return {"ok": True}

        if not db.session.get(MessageHidden, (message.id, current_user.id)):
            db.session.add(MessageHidden(
                message_id=message.id, user_id=current_user.id))
            db.session.commit()
        return {"ok": True}

    @socketio.on("connect")
    def connected(auth=None):
        if current_user.is_authenticated:
            user_id = current_user.id
            became_online = connect_socket(request.sid, user_id)
            join_room(f"user:{current_user.id}")
            memberships = db.session.scalars(
                select(ChatMember.chat_id).where(
                    ChatMember.user_id == current_user.id)
            ).all()
            for chat_id in memberships:
                join_room(f"chat:{chat_id}")
            if became_online:
                for chat_id in memberships:
                    socketio.emit("presence:update", {
                        "user_id": user_id,
                        "online": True,
                        "last_seen_at": None,
                    }, to=f"chat:{chat_id}")

    @socketio.on("disconnect")
    def disconnected(reason=None):
        user_id, went_offline = disconnect_socket(request.sid)
        if user_id is None or not went_offline:
            return
        user = db.session.get(User, user_id)
        if not user:
            return
        user.last_seen_at = utcnow()
        last_seen = user.last_seen_at.isoformat()
        chat_ids = db.session.scalars(select(ChatMember.chat_id).where(
            ChatMember.user_id == user_id
        )).all()
        db.session.commit()
        for chat_id in chat_ids:
            socketio.emit("presence:update", {
                "user_id": user_id,
                "online": False,
                "last_seen_at": last_seen,
            }, to=f"chat:{chat_id}")