import pytest

from lol import create_app
from lol.extensions import db
from lol.models import User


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
        users = [
            User(username="owner", email="owner@example.test",
                 phone="+10000000001", display_name="Help Owner"),
            User(username="helper", email="helper@example.test",
                 phone="+10000000002", display_name="Local Helper"),
            User(username="other", email="other@example.test",
                 phone="+10000000003", display_name="Other User"),
        ]
        for user in users:
            user.set_password("correct-horse-battery")
        db.session.add_all(users)
        db.session.commit()
    yield app
    with app.app_context():
        db.session.remove()
        db.drop_all()


def signed_in_client(app, username):
    client = app.test_client()
    response = client.post(
        "/auth/login",
        data={"identifier": username, "password": "correct-horse-battery"},
    )
    assert response.status_code == 302
    return client


def test_help_post_acceptance_protects_contact_details(app):
    owner = signed_in_client(app, "owner")
    created = owner.post("/api/help", json={
        "kind": "request",
        "category": "food",
        "title": "Groceries for an elderly neighbor",
        "details": "A small grocery delivery is needed this afternoon.",
        "location": "Northside",
        "urgency": "today",
    })
    assert created.status_code == 201
    post_id = created.json["post"]["id"]
    assert created.json["post"]["owner"]["email"] == "owner@example.test"

    other = signed_in_client(app, "other")
    listing = other.get("/api/help").json["posts"][0]
    assert listing["owner"]["email"] is None
    assert listing["owner"]["phone"] is None

    helper = signed_in_client(app, "helper")
    accepted = helper.post(f"/api/help/{post_id}/accept")
    assert accepted.status_code == 200
    assert accepted.json["post"]["status"] == "accepted"
    assert accepted.json["post"]["owner"]["email"] == "owner@example.test"
    assert accepted.json["post"]["helper"]["email"] == "helper@example.test"

    owner_view = owner.get("/api/help").json["posts"][0]
    assert owner_view["helper"]["phone"] == "+10000000002"
    assert other.get("/api/help").json["posts"][0]["helper"]["email"] is None


def test_help_status_follows_the_supported_workflow(app):
    owner = signed_in_client(app, "owner")
    post_id = owner.post("/api/help", json={
        "kind": "offer",
        "category": "tutoring",
        "title": "Free math tutoring",
        "details": "I can help with basic algebra on weekends.",
        "location": "Community library",
    }).json["post"]["id"]

    helper = signed_in_client(app, "helper")
    assert helper.post(f"/api/help/{post_id}/accept").status_code == 200
    assert helper.patch(
        f"/api/help/{post_id}/status", json={"status": "in_progress"}
    ).status_code == 200
    completed = helper.patch(
        f"/api/help/{post_id}/status", json={"status": "completed"}
    )
    assert completed.status_code == 200
    assert completed.json["post"]["status"] == "completed"
    assert completed.json["post"]["completed_at"]

    assert owner.patch(
        f"/api/help/{post_id}/status", json={"status": "in_progress"}
    ).status_code == 403


def test_help_post_rejects_invalid_data(app):
    client = signed_in_client(app, "owner")
    response = client.post("/api/help", json={
        "kind": "unknown",
        "category": "food",
        "title": "Help",
        "details": "Details",
        "location": "Local",
    })
    assert response.status_code == 400
    assert "request or offer" in response.json["error"]
