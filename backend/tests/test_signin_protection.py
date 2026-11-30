"""Limits on sign-in attempts, and what is kept about sessions."""

from __future__ import annotations

import threading
import time

import pytest
from fastapi.testclient import TestClient

import backend.app.api.auth as auth
from backend.app.api.main import create_app
from backend.app.api.ratelimit import Rule, SlidingWindow, account_key


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


RULE = Rule("t", 3, 60)


def test_the_limit_blocks_and_then_lets_go():
    clock = Clock()
    limiter = SlidingWindow(clock)
    assert [limiter.attempt([(RULE, "a")]) for _ in range(3)] == [0, 0, 0]
    assert limiter.attempt([(RULE, "a")]) == 60
    clock.now += 59
    assert limiter.attempt([(RULE, "a")]) == 1
    clock.now += 2
    assert limiter.attempt([(RULE, "a")]) == 0


def test_trying_while_blocked_does_not_extend_the_block():
    clock = Clock()
    limiter = SlidingWindow(clock)
    for _ in range(3):
        limiter.attempt([(RULE, "a")])
    for _ in range(50):
        limiter.attempt([(RULE, "a")])
    clock.now += 61
    assert limiter.attempt([(RULE, "a")]) == 0


def test_a_parallel_burst_cannot_exceed_the_limit():
    limiter, allowed = SlidingWindow(), []
    start = threading.Barrier(40)

    def go():
        start.wait()
        allowed.append(limiter.attempt([(RULE, "burst")]) == 0)

    threads = [threading.Thread(target=go) for _ in range(40)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sum(allowed) == 3


@pytest.mark.parametrize("typed", ["9876543210", "+91 98765 43210", "09876543210", "91-9876543210"])
def test_a_phone_number_has_one_allowance_however_it_is_typed(typed):
    assert account_key(typed) == "9876543210"


def test_emails_are_not_treated_as_phone_numbers():
    assert account_key(" User1234567890@X.com ") == "user1234567890@x.com"


# --------------------------------------------------------------------- the API

@pytest.fixture
def no_database(monkeypatch):
    def unavailable(*args, **kwargs):
        raise RuntimeError("tests must not touch the application database")

    monkeypatch.setattr(auth, "connection", unavailable)
    monkeypatch.setattr(auth, "_MEMORY_USERS", {})
    monkeypatch.setattr(auth, "_MEMORY_SESSIONS", {})


@pytest.fixture
def client(no_database):
    client = TestClient(create_app())
    assert client.post("/api/register", json={
        "contact": "owner@example.test", "password": "right-password",
        "full_name": "Owner"}).status_code == 200
    return client


def login(client, password, contact="owner@example.test"):
    return client.post("/api/login", json={"contact": contact, "password": password})


def test_the_sixth_wrong_guess_is_refused_even_if_it_is_right(client):
    for _ in range(5):
        assert login(client, "wrong-guess").status_code == 200
    blocked = login(client, "right-password")
    assert blocked.status_code == 429 and int(blocked.headers["Retry-After"]) > 0
    assert blocked.json()["success"] is False and "Too many attempts" in blocked.json()["error"]


def test_a_successful_sign_in_resets_the_count(client):
    for _ in range(3):
        for _ in range(4):
            login(client, "wrong-guess")
        assert login(client, "right-password").json()["success"] is True


def test_unknown_accounts_are_limited_the_same_way(client):
    codes = [login(client, "x" * 8, "nobody@example.test").status_code for _ in range(6)]
    assert codes == [200] * 5 + [429]


def test_account_lookups_are_limited(client):
    codes = [client.post("/api/check-user", json={"contact": f"u{i}@example.test"}).status_code
             for i in range(31)]
    assert codes[:30] == [200] * 30 and codes[30] == 429


def test_forwarded_for_cannot_buy_more_attempts(client):
    for i in range(5):
        client.post("/api/login", json={"contact": "owner@example.test", "password": "nope-nope"},
                    headers={"X-Forwarded-For": f"10.0.0.{i}"})
    blocked = client.post("/api/login", json={"contact": "owner@example.test", "password": "nope-nope"},
                          headers={"X-Forwarded-For": "10.0.0.99"})
    assert blocked.status_code == 429


# -------------------------------------------------------------------- sessions

def test_the_token_itself_is_never_kept(no_database):
    token = auth.create_session_token("a@example.test")
    assert token not in str(auth._MEMORY_SESSIONS)
    assert list(auth._MEMORY_SESSIONS) == [auth.session_digest(token)]


def test_the_stored_fingerprint_does_not_sign_anyone_in(no_database):
    token = auth.create_session_token("a@example.test")
    assert auth.resolve_session_contact(token) == "a@example.test"
    assert auth.resolve_session_contact(auth.session_digest(token)) is None


def test_a_session_held_in_memory_expires(no_database, monkeypatch):
    token = auth.create_session_token("a@example.test")
    later = time.time() + auth._SESSION_SECONDS + 1
    monkeypatch.setattr(auth.time, "time", lambda: later)
    assert auth.resolve_session_contact(token) is None


def test_sign_out_ends_the_session(no_database):
    token = auth.create_session_token("a@example.test")
    assert auth.invalidate_session_token(token)
    assert auth.resolve_session_contact(token) is None
