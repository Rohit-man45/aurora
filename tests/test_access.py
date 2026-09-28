"""The optional access key, and the headers every response carries."""

from __future__ import annotations

import pytest

from aurora import config


@pytest.fixture
def locked(client, monkeypatch):
    """Aurora with AURORA_ACCESS_KEY set, and a browser with no cookie yet."""
    monkeypatch.setattr(config, "ACCESS_KEY", "open-sesame")
    client.cookies.clear()
    yield client
    client.cookies.clear()


def test_without_a_key_nothing_is_locked(client):
    assert client.get("/api/sessions").status_code == 200
    assert client.get("/api/health").json()["locked"] is False


def test_with_a_key_the_api_is_locked_but_the_page_is_not(locked):
    assert locked.get("/api/sessions").status_code == 401
    assert locked.get("/api/health").json() == {"status": "ok", "locked": True}
    assert locked.get("/").status_code == 200                # the page itself holds no data
    assert locked.get("/js/main.js").status_code == 200


def test_the_right_key_opens_it_and_the_wrong_one_does_not(locked):
    assert locked.post("/api/login", json={"key": "wrong"}).status_code == 401
    assert locked.get("/api/sessions").status_code == 401

    r = locked.post("/api/login", json={"key": "open-sesame"})
    assert r.status_code == 200
    assert "open-sesame" not in r.headers["set-cookie"]      # the cookie holds a token, not the key
    assert locked.get("/api/sessions").status_code == 200
    assert locked.get("/api/health").json()["locked"] is False


def test_responses_carry_safe_headers(client):
    r = client.get("/api/health")
    assert r.headers["x-content-type-options"] == "nosniff"
    assert r.headers["x-frame-options"] == "SAMEORIGIN"
