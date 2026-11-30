"""Persona and watch storage against real PostgreSQL: accounts stay separate."""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import text

from backend.app.db import engine as engine_module
from backend.app.db.config import assert_is_test_url
from backend.app.db.config import test_database_url as resolve_test_database_url
from backend.app.db.loader import set_supersedes
from backend.app.db.migrate import migrate
from backend.app.persona.repository import FactStore
from backend.app.watch.repository import WatchStore

pytestmark = pytest.mark.integration


@pytest.fixture(scope="module")
def url():
    resolved = resolve_test_database_url()
    if not resolved:
        pytest.skip("NIYAMSETU_TEST_DATABASE_URL is not set; database tests skipped.")
    assert_is_test_url(resolved)
    migrate(resolved)
    return resolved


@pytest.fixture
def accounts(url):
    """Two throwaway accounts whose rows are removed afterwards."""
    run = uuid.uuid4().hex[:8]
    names = (f"it-a-{run}@example.test", f"it-b-{run}@example.test")
    yield names
    with engine_module.transaction(url) as conn:
        for table in ("user_facts", "watch_follows", "watch_alerts", "watch_runs"):
            conn.execute(text(f"DELETE FROM {table} WHERE user_contact IN (:a, :b)"),
                         {"a": names[0], "b": names[1]})


def test_facts_belong_to_one_account(url, accounts):
    a, b = accounts
    store = FactStore(url)
    assert store.propose(a, "family_income", "300000", "my family earns 3 lakh")
    assert store.confirmed(a) == {}, "a proposal is not a fact"
    store.confirm(a, "family_income", "300000", source="chat")
    store.confirm(b, "family_income", "900000", source="manual")
    assert store.confirmed(a) == {"family_income": "300000"}
    assert store.confirmed(b) == {"family_income": "900000"}
    assert not store.propose(a, "family_income", "300000", "again"), "already known"
    store.delete_all(a)
    assert store.confirmed(a) == {} and store.confirmed(b) == {"family_income": "900000"}


def test_confirming_replaces_the_value_and_clears_the_proposal(url, accounts):
    a, _ = accounts
    store = FactStore(url)
    store.confirm(a, "age", "20", source="manual")
    store.propose(a, "age", "21", "I am 21")
    assert {r["status"] for r in store.list(a)} == {"confirmed", "proposed"}
    store.confirm(a, "age", "21", source="chat")
    assert [(r["status"], r["value"]) for r in store.list(a)] == [("confirmed", "21")]


def test_runs_and_alerts_are_private_and_not_repeated(url, accounts):
    a, b = accounts
    store = WatchStore(url)
    store.follow(a, "DOC-9001")
    store.follow(a, "DOC-9001")
    assert [f["document_public_id"] for f in store.follows(a)] == ["DOC-9001"]
    assert store.follows(b) == []
    run = store.create_run(a, "DOC-9001", "upload")
    store.record_run(run, [{"agent": "Watcher", "status": "done"}], "changed", {"alerts": 1})
    assert store.run(a, run)["status"] == "changed" and store.run(a, run)["finished_at"]
    assert store.run(b, run) is None, "another account cannot read the run"
    assert store.add_alert(a, "DOC-9001", "VER-1", "VER-2", "changed", {"rows": []})
    assert not store.add_alert(a, "DOC-9001", "VER-1", "VER-2", "changed", {"rows": []})
    alert = store.alerts(a)[0]
    assert store.alerts(b) == []
    assert not store.mark_read(b, alert["id"]) and store.mark_read(a, alert["id"])


def test_a_supersedes_link_needs_two_versions_of_one_document(url):
    assert not set_supersedes("VER-999998", "VER-999999", url=url)
