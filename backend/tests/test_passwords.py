"""Password storage, and the guarantee that account data stays on this server."""

from __future__ import annotations

import hashlib
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import backend.app.api.auth as auth
from backend.app.api.main import create_app
from backend.app.api.passwords import (
    hash_password,
    is_legacy_hash,
    needs_rehash,
    verify_password,
    wrap_legacy_hash,
)

FRONTEND = Path(__file__).resolve().parents[2] / "frontend"


def legacy(password: str) -> str:
    return "sha256:" + hashlib.sha256(password.encode()).hexdigest()


def test_a_password_verifies_and_a_wrong_one_does_not():
    stored = hash_password("correct horse")
    assert verify_password("correct horse", stored)
    assert not verify_password("Correct horse", stored)


def test_each_hash_has_its_own_salt():
    first, second = hash_password("same one"), hash_password("same one")
    assert first != second and first.startswith("scrypt$")
    assert "same one" not in first


@pytest.mark.parametrize("stored", [
    hash_password("secret-pass"), legacy("secret-pass"), wrap_legacy_hash(legacy("secret-pass"))])
def test_the_stored_hash_is_never_accepted_as_the_password(stored):
    assert verify_password("secret-pass", stored)
    assert not verify_password(stored, stored)


def test_the_old_digest_does_not_open_a_wrapped_account():
    old = legacy("secret-pass")
    wrapped = wrap_legacy_hash(old)
    assert not verify_password(old, wrapped)
    assert not verify_password(old.split(":")[1], wrapped)
    assert old.split(":")[1] not in wrapped


def test_old_and_wrapped_hashes_are_marked_for_upgrade():
    assert needs_rehash(legacy("x" * 8)) and needs_rehash(wrap_legacy_hash(legacy("x" * 8)))
    assert not needs_rehash(hash_password("x" * 8))


@pytest.mark.parametrize("stored", ["", "plaintext", "sha256:abc", "scrypt$1$2",
                                    "scrypt$x$8$5$AAAA$AAAA", "md5$16384$8$5$AAAA$AAAA"])
def test_a_malformed_stored_value_matches_nothing(stored):
    assert not verify_password("anything", stored)


def test_only_real_legacy_digests_are_wrapped():
    assert is_legacy_hash(legacy("a"))
    with pytest.raises(ValueError):
        wrap_legacy_hash("plaintext")


# --------------------------------------------------------------------- the API

@pytest.fixture
def client(monkeypatch):
    def unavailable(*args, **kwargs):
        raise RuntimeError("tests must not touch the application database")

    monkeypatch.setattr(auth, "connection", unavailable)
    monkeypatch.setattr(auth, "_MEMORY_USERS", {})
    monkeypatch.setattr(auth, "_MEMORY_SESSIONS", {})
    return TestClient(create_app())


def register(client, password, contact="pw@example.test"):
    return client.post("/api/register", json={
        "contact": contact, "password": password, "full_name": "Pass Word"})


def test_signing_in_with_the_stored_hash_fails(client):
    assert register(client, "secret-pass").status_code == 200
    stored = auth._MEMORY_USERS["pw@example.test"]["password_hash"]
    assert stored.startswith("scrypt$")
    body = client.post("/api/login", json={"contact": "pw@example.test", "password": stored[:200]}).json()
    assert body["success"] is False


def test_a_string_that_looks_like_a_hash_is_just_a_password(client):
    # The old code stored "sha256:..." submissions as they were.
    submitted = legacy("secret-pass")
    register(client, submitted)
    assert auth._MEMORY_USERS["pw@example.test"]["password_hash"] != submitted


@pytest.mark.parametrize("password", ["12345", "x" * 257])
def test_the_server_enforces_password_length(client, password):
    assert register(client, password).status_code == 422


# --------------------------------------------------------------------- pages

def test_no_page_sends_data_to_another_service():
    """Account data once fell back to an outside database from three pages.

    Pages may link out and load fonts, but no script may call another host.
    """
    offenders = []
    for path in [*FRONTEND.glob("*.html"), *FRONTEND.glob("assets/*.js")]:
        source = path.read_text(encoding="utf-8")
        if re.search(r"supabase|sb_publishable|apikey", source, re.IGNORECASE):
            offenders.append(f"{path.name}: outside database")
        for call in re.findall(r"fetch\(\s*['\"`](https?://[^'\"`]+)", source):
            if not call.startswith(("http://127.0.0.1", "http://localhost")):
                offenders.append(f"{path.name}: fetches {call}")
        for base in re.findall(r"(?:const|let|var)\s+\w+\s*=\s*['\"](https://[^'\"]+/rest/[^'\"]*)", source):
            offenders.append(f"{path.name}: {base}")
    assert not offenders, offenders
