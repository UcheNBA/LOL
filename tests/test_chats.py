import io
from datetime import timedelta
from types import SimpleNamespace

import pytest

from lol import create_app, socketio
from lol.extensions import db
from lol.models import Chat, ChatMember, Message, MessageStatus, User, utcnow
from lol.models import Reaction
from lol.presence import is_online
from lol import media as media_module


@pytest.fixture()
def app():
    app = create_app({
        "TESTING": True,
        "WTF_CSRF_ENABLED": False,
        "SQLALCHEMY_DATABASE_URI": "sqlite://",
        "RATELIMIT_ENABLED": False,
        "SECRET_KEY": "test-secret",
    })
    with app.app_context():
        db.drop_all()
        db.create_all()
    yield app
    with app.app_context():
        db.session.remove()
        db.drop_all()


@pytest.fixture()
def users(app):
    with app.app_context():
        first = User(username="first_user",
                     email="first@example.com", display_name="First User")
        first.set_password("correct-horse-battery")
        second = User(username="second_user",
                      email="second@example.com", display_name="Second User")
        second.set_password("correct-horse-battery")
        stranger = User(username="stranger",
                        email="stranger@example.com", display_name="Stranger")
        stranger.set_password("correct-horse-battery")
        db.session.add_all([first, second, stranger])
        db.session.commit()
        return first.id, second.id, stranger.id


def signed_in_client(app, username):
    client = app.test_client()
    response = client.post(
        "/auth/login", data={"identifier": username, "password": "correct-horse-battery"})
    assert response.status_code == 302, response.data.decode()
    with client.session_transaction() as session:
        assert session.get("_user_id"), response.headers.get("Set-Cookie")
    return client


def test_search_start_and_reuse_direct_chat(app, users):
    first_id, second_id, _ = users
    client = signed_in_client(app, "first_user")
    response = client.get("/api/users?q=second")
    assert response.status_code == 200
    assert response.json["users"][0]["id"] == second_id

    first_chat = client.post(
        "/api/chats", json={"user_id": second_id}).json["chat_id"]
    second_chat = client.post(
        "/api/chats", json={"user_id": second_id}).json["chat_id"]
    assert first_chat == second_chat
    with app.app_context():
        chat = db.session.get(Chat, first_chat)
        assert chat.type == "direct"
        assert {member.user_id for member in chat.members} == {
            first_id, second_id}


def test_chat_messages_are_hidden_from_nonmembers(app, users):
    first_id, second_id, stranger_id = users
    client = signed_in_client(app, "first_user")
    chat_id = client.post(
        "/api/chats", json={"user_id": second_id}).json["chat_id"]
    with app.app_context():
        message = Message(chat_id=chat_id, sender_id=first_id,
                          body="Private hello", client_id="seed-message")
        db.session.add(message)
        db.session.commit()
    stranger = signed_in_client(app, "stranger")
    with stranger.session_transaction() as session:
        assert session.get("_user_id") == str(stranger_id)
    assert stranger.get(f"/api/chats/{chat_id}/messages").status_code == 404
    assert stranger.get(f"/api/chats/{chat_id}").status_code == 404
    with app.app_context():
        assert db.session.get(User, stranger_id) is not None


def test_shared_items_are_filtered_for_chat_members(app, users):
    first_id, second_id, stranger_id = users
    client = signed_in_client(app, "first_user")
    chat_id = client.post(
        "/api/chats", json={"user_id": second_id}).json["chat_id"]
    with app.app_context():
        db.session.add_all([
            Message(chat_id=chat_id, sender_id=first_id, kind="image",
                    body="Photo", media_url="cld|image|shared/photo|png",
                    media_name="photo.png", client_id="shared-photo"),
            Message(chat_id=chat_id, sender_id=second_id, kind="file",
                    body="", media_url="r2|chat/shared/file.pdf",
                    media_name="file.pdf", client_id="shared-file"),
            Message(chat_id=chat_id, sender_id=first_id, kind="text",
                    body="See https://example.test", client_id="shared-link"),
        ])
        db.session.commit()

    media = client.get(
        f"/api/chats/{chat_id}/shared?kind=media").json["messages"]
    assert len(media) == 1
    assert media[0]["kind"] == "image"
    assert client.get(
        f"/api/chats/{chat_id}/shared?kind=files").json["messages"][0]["media"]["name"] == "file.pdf"
    assert "https://example.test" in client.get(
        f"/api/chats/{chat_id}/shared?kind=links").json["messages"][0]["body"]

    stranger = signed_in_client(app, "stranger")
    with stranger.session_transaction() as session:
        assert session.get("_user_id") == str(stranger_id)
    assert stranger.get(f"/api/chats/{chat_id}/shared").status_code == 404


def test_socket_message_is_saved_and_client_id_is_idempotent(app, users):
    first_id, second_id, _ = users
    client = signed_in_client(app, "first_user")
    chat_id = client.post(
        "/api/chats", json={"user_id": second_id}).json["chat_id"]
    socket_client = socketio.test_client(app, flask_test_client=client)
    assert socket_client.is_connected()
    joined = socket_client.emit(
        "chat:join", {"chat_id": chat_id}, callback=True)
    assert joined["ok"]
    payload = {"chat_id": chat_id, "body": "Hello in real time",
               "client_id": "stable-client-message-1"}
    first_result = socket_client.emit("message:send", payload, callback=True)
    second_result = socket_client.emit("message:send", payload, callback=True)
    assert first_result["ok"] and second_result["ok"]
    assert first_result["message"]["id"] == second_result["message"]["id"]
    assert first_result["message"]["sender_id"] == first_id
    with app.app_context():
        assert db.session.scalar(db.select(db.func.count(Message.id))) == 1
    socket_client.disconnect()


def test_socket_rejects_nonmember_send(app, users):
    _, second_id, _ = users
    first_client = signed_in_client(app, "first_user")
    chat_id = first_client.post(
        "/api/chats", json={"user_id": second_id}).json["chat_id"]
    stranger_client = signed_in_client(app, "stranger")
    socket_client = socketio.test_client(
        app, flask_test_client=stranger_client)
    joined = socket_client.emit(
        "chat:join", {"chat_id": chat_id}, callback=True)
    assert not joined["ok"]
    result = socket_client.emit("message:send", {
        "chat_id": chat_id,
        "body": "Not allowed",
        "client_id": "unauthorized-message",
    }, callback=True)
    assert not result["ok"]
    socket_client.disconnect()


def test_joining_chat_marks_pending_messages_read(app, users):
    first_id, second_id, _ = users
    first_client = signed_in_client(app, "first_user")
    chat_id = first_client.post(
        "/api/chats", json={"user_id": second_id}).json["chat_id"]
    with app.app_context():
        message = Message(
            chat_id=chat_id,
            sender_id=second_id,
            body="Read this when you open the chat",
            client_id="pending-read-check",
        )
        db.session.add(message)
        db.session.flush()
        status = MessageStatus(message_id=message.id, user_id=first_id)
        db.session.add(status)
        db.session.commit()
        message_id = message.id

    socket_client = socketio.test_client(app, flask_test_client=first_client)
    joined = socket_client.emit(
        "chat:join", {"chat_id": chat_id}, callback=True)
    assert joined["ok"]
    with app.app_context():
        status = db.session.scalar(db.select(MessageStatus).where(
            MessageStatus.message_id == message_id))
        member = db.session.scalar(db.select(ChatMember).where(
            ChatMember.chat_id == chat_id, ChatMember.user_id == first_id
        ))
        assert status.delivered_at is not None
        assert status.read_at is not None
        assert member.last_read_at is not None
    socket_client.disconnect()


def test_message_history_paginates_older_messages_in_order(app, users):
    first_id, second_id, _ = users
    client = signed_in_client(app, "first_user")
    chat_id = client.post(
        "/api/chats", json={"user_id": second_id}).json["chat_id"]
    with app.app_context():
        db.session.add_all([
            Message(
                chat_id=chat_id,
                sender_id=first_id if index % 2 == 0 else second_id,
                body=f"History message {index}",
                client_id=f"history-page-{index}",
            )
            for index in range(1, 36)
        ])
        db.session.commit()

    newest = client.get(f"/api/chats/{chat_id}/messages").json
    assert len(newest["messages"]) == 30
    assert newest["has_more"] is True
    assert newest["messages"][0]["body"] == "History message 6"
    assert newest["messages"][-1]["body"] == "History message 35"

    older = client.get(
        f"/api/chats/{chat_id}/messages?before={newest['messages'][0]['id']}"
    ).json
    assert len(older["messages"]) == 5
    assert older["has_more"] is False
    assert [message["body"] for message in older["messages"]] == [
        f"History message {index}" for index in range(1, 6)
    ]


def test_message_edit_is_limited_to_sender(app, users):
    first_id, second_id, _ = users
    owner_client = signed_in_client(app, "first_user")
    chat_id = owner_client.post(
        "/api/chats", json={"user_id": second_id}).json["chat_id"]
    socket_owner = socketio.test_client(app, flask_test_client=owner_client)
    sent = socket_owner.emit("message:send", {
        "chat_id": chat_id,
        "body": "Original text",
        "client_id": "editable-message",
    }, callback=True)
    message_id = sent["message"]["id"]

    stranger_socket = socketio.test_client(
        app, flask_test_client=signed_in_client(app, "stranger"))
    denied = stranger_socket.emit("message:edit", {
        "message_id": message_id,
        "body": "Changed by someone else",
    }, callback=True)
    assert not denied["ok"]

    edited = socket_owner.emit("message:edit", {
        "message_id": message_id,
        "body": "Updated text",
    }, callback=True)
    assert edited["ok"]
    assert edited["message"]["body"] == "Updated text"
    assert edited["message"]["edited"] is True
    with app.app_context():
        message = db.session.get(Message, message_id)
        assert message.sender_id == first_id
        assert message.edited_at is not None
    stranger_socket.disconnect()
    socket_owner.disconnect()


def test_reactions_toggle_and_aggregate(app, users):
    _, second_id, _ = users
    client = signed_in_client(app, "first_user")
    chat_id = client.post(
        "/api/chats", json={"user_id": second_id}).json["chat_id"]
    socket_client = socketio.test_client(app, flask_test_client=client)
    sent = socket_client.emit("message:send", {
        "chat_id": chat_id,
        "body": "React here",
        "client_id": "reactable-message",
    }, callback=True)
    message_id = sent["message"]["id"]

    first = socket_client.emit("message:react", {
        "message_id": message_id, "emoji": "❤️",
    }, callback=True)
    assert first["ok"]
    assert first["reactions"] == [{"emoji": "❤️", "count": 1, "reacted": True}]
    second = socket_client.emit("message:react", {
        "message_id": message_id, "emoji": "❤️",
    }, callback=True)
    assert second["ok"]
    assert second["reactions"] == []
    with app.app_context():
        assert db.session.scalar(db.select(db.func.count(Reaction.id))) == 0
    socket_client.disconnect()


def test_disconnect_records_last_seen(app, users):
    user_id, _, _ = users
    client = signed_in_client(app, "first_user")
    socket_client = socketio.test_client(app, flask_test_client=client)
    assert is_online(user_id)
    socket_client.disconnect()
    assert not is_online(user_id)
    with app.app_context():
        user = db.session.get(User, user_id)
        assert user.last_seen_at is not None


@pytest.mark.parametrize(
    ("kind", "filename", "content", "stored"),
    [
        ("image", "photo.png", b"\x89PNG\r\n\x1a\n" + b"\x00" * 8,
         "cld|image|persistent/photo|png"),
        ("video", "clip.mp4", b"\x00\x00\x00\x18ftypisom",
         "r2|chat/1/persistent.mp4"),
        ("voice", "voice.webm", b"voice bytes",
         "r2|chat/1/persistent.webm"),
    ],
)
def test_media_uploads_are_persistent_and_ignore_disappearing_timers(
        app, users, monkeypatch, kind, filename, content, stored):
    _, second_id, _ = users
    app.config["MEDIA_STORAGE_REQUIRED"] = True
    client = signed_in_client(app, "first_user")
    chat_id = client.post(
        "/api/chats", json={"user_id": second_id}).json["chat_id"]
    with app.app_context():
        chat = db.session.get(Chat, chat_id)
        chat.disappear_seconds = 86400
        db.session.commit()

    monkeypatch.setattr(media_module, "cloud_ready", lambda: True)
    monkeypatch.setattr(media_module, "r2_client", lambda: object())
    monkeypatch.setattr(
        media_module, "store_picture_in_cloud", lambda file: stored)
    monkeypatch.setattr(
        media_module, "store_in_r2",
        lambda file, chat_id, kind, ext: stored)
    monkeypatch.setattr(
        media_module, "signed_cloud_url",
        lambda stored, download=False: "https://assets.example/photo")
    monkeypatch.setattr(
        media_module, "signed_r2_url",
        lambda stored, message, download=False: "https://assets.example/media")

    response = client.post(
        f"/api/chats/{chat_id}/upload",
        data={
            "file": (io.BytesIO(content), filename),
            "client_id": f"persistent-{kind}",
            "kind": kind,
            "duration": "4",
            "body": "Saved media",
        },
        content_type="multipart/form-data",
    )
    assert response.status_code == 200, response.json
    message_id = response.json["message"]["id"]

    with app.app_context():
        message = db.session.get(Message, message_id)
        assert message.kind == kind
        assert message.media_url == stored
        assert message.media_name == filename
        assert message.expires_at is None
        message.expires_at = utcnow() - timedelta(days=1)
        db.session.commit()

    # A legacy/incorrect expiry must not hide or purge a saved media message.
    history = client.get(f"/api/chats/{chat_id}/messages")
    saved = next(row for row in history.json["messages"]
                 if row["id"] == message_id)
    assert saved["expires_at"] is None
    media_response = client.get(f"/api/messages/{message_id}/media")
    assert media_response.status_code == 302
    assert media_response.location.startswith("https://assets.example/")
    with app.app_context():
        assert media_module.purge_expired() == 0
        assert db.session.get(Message, message_id).media_url == stored

    socket_client = socketio.test_client(app, flask_test_client=client)
    hidden = socket_client.emit("message:delete", {
        "message_id": message_id, "scope": "me",
    }, callback=True)
    assert hidden["ok"]
    with app.app_context():
        message = db.session.get(Message, message_id)
        assert message.deleted_at is None
        assert message.media_url == stored

    deleted = socket_client.emit("message:delete", {
        "message_id": message_id, "scope": "everyone",
    }, callback=True)
    assert deleted["ok"]
    with app.app_context():
        message = db.session.get(Message, message_id)
        assert message.deleted_at is not None
        assert message.media_url is None
    socket_client.disconnect()


def test_chat_without_remote_storage_rejects_media_upload(
        app, users, monkeypatch, tmp_path):
    _, second_id, _ = users
    app.config["MEDIA_STORAGE_REQUIRED"] = True
    app.config["UPLOAD_DIR"] = str(tmp_path)
    client = signed_in_client(app, "first_user")
    chat_id = client.post(
        "/api/chats", json={"user_id": second_id}).json["chat_id"]
    monkeypatch.setattr(media_module, "cloud_ready", lambda: False)
    monkeypatch.setattr(media_module, "r2_client", lambda: None)

    response = client.post(
        f"/api/chats/{chat_id}/upload",
        data={
            "file": (io.BytesIO(b"\x89PNG\r\n\x1a\n" + b"\x00" * 8), "photo.png"),
            "client_id": "missing-storage",
        },
        content_type="multipart/form-data",
    )
    assert response.status_code == 503
    assert "Persistent photo storage" in response.json["error"]
    assert list(tmp_path.iterdir()) == []


def test_group_with_saved_media_cannot_be_deleted_by_last_member(app, users):
    first_id, second_id, _ = users
    client = signed_in_client(app, "first_user")
    response = client.post(
        "/api/groups",
        json={"name": "Saved media", "member_ids": [second_id]},
    )
    assert response.status_code == 200
    chat_id = response.json["chat"]["id"]
    with app.app_context():
        db.session.add(Message(
            chat_id=chat_id,
            sender_id=first_id,
            kind="image",
            body="",
            media_url="cld|image|persistent/photo|png",
            media_name="photo.png",
            client_id="group-saved-media",
        ))
        db.session.commit()

    removed = client.delete(
        f"/api/chats/{chat_id}/members/{second_id}")
    assert removed.status_code == 200
    last_member = client.delete(
        f"/api/chats/{chat_id}/members/{first_id}")
    assert last_member.status_code == 409
    with app.app_context():
        assert db.session.get(Chat, chat_id) is not None
        message = db.session.scalar(db.select(Message).where(
            Message.client_id == "group-saved-media"))
        assert message.media_url == "cld|image|persistent/photo|png"


def test_r2_reads_cloudflare_prefixed_environment_variables(monkeypatch):
    variables = {
        "CLOUDFLARE_ACCOUNT_ID": "account-id",
        "CLOUDFLARE_R2_ACCESS_KEY_ID": "access-key",
        "CLOUDFLARE_R2_SECRET_ACCESS_KEY": "secret-key",
        "CLOUDFLARE_R2_BUCKET_NAME": "bucket-name",
    }
    for primary, alternate in (
            ("R2_ACCOUNT_ID", "CLOUDFLARE_ACCOUNT_ID"),
            ("R2_ACCESS_KEY_ID", "CLOUDFLARE_R2_ACCESS_KEY_ID"),
            ("R2_SECRET_ACCESS_KEY", "CLOUDFLARE_R2_SECRET_ACCESS_KEY"),
            ("R2_BUCKET", "CLOUDFLARE_R2_BUCKET_NAME")):
        monkeypatch.delenv(primary, raising=False)
        monkeypatch.setenv(alternate, variables[alternate])
    client = object()
    options = {}

    def create_client(*args, **kwargs):
        options.update(kwargs)
        return client

    monkeypatch.setattr(
        media_module, "_r2",
        {"checked": False, "client": None, "bucket": None})
    monkeypatch.setattr(
        media_module, "boto3", SimpleNamespace(client=create_client))
    monkeypatch.setattr(
        media_module, "BotoConfig", lambda **kwargs: kwargs)

    assert media_module.r2_client() is client
    assert media_module._r2["bucket"] == "bucket-name"
    assert options["endpoint_url"] == (
        "https://account-id.r2.cloudflarestorage.com")


def test_cloudinary_reads_cloudinary_environment_aliases(monkeypatch):
    for name in (
            "CLOUDINARY_CLOUD_NAME", "CLOUDINARY_API_KEY",
            "CLOUDINARY_API_SECRET", "CLOUDINARY_URL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("CLOUDINARY_NAME", "test-cloud")
    monkeypatch.setenv("CLOUDINARY_KEY", "test-key")
    monkeypatch.setenv("CLOUDINARY_SECRET", "test-secret")
    configured = {}
    monkeypatch.setattr(
        media_module, "cloudinary",
        SimpleNamespace(config=lambda **kwargs: configured.update(kwargs)))

    assert media_module._configure_cloud()
    assert configured == {
        "cloud_name": "test-cloud",
        "api_key": "test-key",
        "api_secret": "test-secret",
        "secure": True,
    }
