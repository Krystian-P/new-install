import os
import uuid

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg import sql

from kosztorys import db
from kosztorys.web import app

SERVER = os.environ.get("TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not SERVER, reason="brak TEST_DATABASE_URL")
LOGIN = {"login": "Szef", "password": "bardzo-dlugie-haslo"}


@pytest.fixture
def settings(monkeypatch):
    name = f"kosztorys_test_{uuid.uuid4().hex[:8]}"
    monkeypatch.setenv("DATABASE_URL", SERVER)
    monkeypatch.setenv("KOSZTORYS_DB", name)
    monkeypatch.setenv("ADMIN_LOGIN", LOGIN["login"])
    monkeypatch.setenv("ADMIN_PASSWORD", LOGIN["password"])
    yield name
    with psycopg.connect(SERVER, autocommit=True) as conn:
        conn.execute(
            sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(name))
        )


def client():
    return TestClient(app, base_url="https://testserver")


def test_pages_require_login(settings):
    with client() as c:
        assert c.get("/healthz").json() == {"ok": True}
        r = c.get("/", follow_redirects=False)
        assert (r.status_code, r.headers["location"]) == (303, "/logowanie")
        r = c.post("/inwestycje", data={"name": "X"}, follow_redirects=False)
        assert r.headers["location"] == "/logowanie"


def test_data_survives_restart(settings):
    with client() as c:
        assert "Inwestycje" in c.post("/logowanie", data=LOGIN).text
        c.post("/inwestycje", data={"name": "Dom <b>jednorodzinny</b>"})
    with client() as c:
        c.post("/logowanie", data=LOGIN)
        assert "Dom &lt;b&gt;jednorodzinny" in c.get("/").text


def test_logout_ends_session(settings):
    with client() as c:
        c.post("/logowanie", data=LOGIN)
        token = c.cookies["kosztorys_session"]
        c.post("/wyloguj")
        c.cookies.set("kosztorys_session", token)
        assert c.get("/", follow_redirects=False).status_code == 303


def test_too_many_failures_block_login(settings):
    with client() as c:
        for _ in range(10):
            assert c.post("/logowanie", data=LOGIN | {"password": "zle"}).status_code == 401
        assert c.post("/logowanie", data=LOGIN).status_code == 401


def test_short_admin_password_stops_start(settings, monkeypatch):
    monkeypatch.setenv("ADMIN_PASSWORD", "krotkie")
    with pytest.raises(RuntimeError, match="ADMIN_PASSWORD"), client():
        pass


def test_refuses_other_apps_database():
    with pytest.raises(RuntimeError, match="KOSZTORYS_DB"):
        db.target_conninfo("postgresql://host/table_db", "table_db")
