import re

import pytest

from lol import create_app
from lol.extensions import db
from lol.models import AdminAudit, User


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
                 display_name="App Owner", admin_role="admin"),
            User(username="moderator", email="moderator@example.test",
                 display_name="Community Moderator", admin_role="moderator"),
            User(username="member", email="member@example.test",
                 display_name="Regular Member"),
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
    response = client.post("/auth/login", data={
        "identifier": username,
        "password": "correct-horse-battery",
    })
    assert response.status_code == 302
    return client


def test_admin_dashboard_requires_staff_role(app):
    assert signed_in_client(app, "member").get("/admin").status_code == 403
    assert signed_in_client(app, "moderator").get("/admin").status_code == 200
    assert signed_in_client(app, "owner").get("/admin").status_code == 200


def test_admin_email_bootstrap_promotes_existing_account(monkeypatch, tmp_path):
    monkeypatch.setenv("ADMIN_EMAIL", "owner@example.com")
    database_uri = f"sqlite:///{tmp_path / 'bootstrap.sqlite'}"
    configured_app = create_app({
        "TESTING": True,
        "WTF_CSRF_ENABLED": False,
        "SQLALCHEMY_DATABASE_URI": database_uri,
        "RATELIMIT_ENABLED": False,
        "SECRET_KEY": "test-secret",
    })
    with configured_app.app_context():
        db.drop_all()
        db.create_all()
        user = User(username="bootstrap_owner", email="owner@example.com",
                    display_name="Bootstrap Owner")
        user.set_password("correct-horse-battery")
        db.session.add(user)
        db.session.commit()

    # Bootstrap runs at app creation, so this test verifies the query shape
    # against a real existing account by recreating the app on the same database.
    configured_app = create_app({
        "TESTING": True,
        "WTF_CSRF_ENABLED": False,
        "SQLALCHEMY_DATABASE_URI": database_uri,
        "RATELIMIT_ENABLED": False,
        "SECRET_KEY": "test-secret",
    })
    with configured_app.app_context():
        promoted = db.session.scalar(db.select(User).where(
            User.email == "owner@example.com"))
        assert promoted.admin_role == "admin"


def test_staff_login_redirects_to_admin(app):
    owner = app.test_client().post("/auth/login", data={
        "identifier": "owner",
        "password": "correct-horse-battery",
    })
    moderator = app.test_client().post("/auth/login", data={
        "identifier": "moderator",
        "password": "correct-horse-battery",
    })
    member = app.test_client().post("/auth/login", data={
        "identifier": "member",
        "password": "correct-horse-battery",
    })
    assert owner.location.endswith("/admin")
    assert moderator.location.endswith("/admin")
    assert member.location.endswith("/")


def test_admin_can_create_employee_with_forced_password_change(app):
    client = signed_in_client(app, "owner")
    response = client.post("/admin/employees", data={
        "display_name": "New Moderator",
        "username": "new_moderator",
        "email": "new.moderator@example.com",
        "role": "moderator",
    })
    assert response.status_code == 200
    assert b"ONE-TIME PASSWORD" in response.data
    temporary_password = re.search(
        rb"<code>([^<]+)</code>", response.data).group(1).decode()

    with app.app_context():
        employee = db.session.scalar(
            db.select(User).where(User.username == "new_moderator"))
        assert employee.admin_role == "moderator"
        assert employee.must_change_password is True
        assert db.session.scalar(db.select(AdminAudit).where(
            AdminAudit.action == "employee_created")) is not None

    employee_client = app.test_client()
    login = employee_client.post("/auth/login", data={
        "identifier": "new_moderator",
        "password": temporary_password,
    })
    assert login.status_code == 302
    assert login.location.endswith("/auth/change-password")


def test_moderator_cannot_manage_employees(app):
    client = signed_in_client(app, "moderator")
    assert client.get("/admin/employees").status_code == 403
    assert client.post("/admin/employees", data={
        "display_name": "Unauthorized",
        "username": "unauthorized",
        "email": "unauthorized@example.com",
        "role": "moderator",
    }).status_code == 403


def test_admin_can_change_role_and_deactivate_employee(app):
    owner = signed_in_client(app, "owner")
    owner.post("/admin/employees", data={
        "display_name": "Staff Member",
        "username": "staff_member",
        "email": "staff@example.com",
        "role": "moderator",
    })
    with app.app_context():
        employee_id = db.session.scalar(db.select(User.id).where(
            User.username == "staff_member"))

    assert owner.post(f"/admin/employees/{employee_id}/role", data={
        "role": "admin",
    }).status_code == 302
    assert owner.post(
        f"/admin/employees/{employee_id}/deactivate").status_code == 302

    with app.app_context():
        employee = db.session.get(User, employee_id)
        assert employee.admin_role == "admin"
        assert employee.is_active is False

    inactive_client = app.test_client()
    login = inactive_client.post("/auth/login", data={
        "identifier": "staff_member",
        "password": "correct-horse-battery",
    })
    assert login.status_code == 200
