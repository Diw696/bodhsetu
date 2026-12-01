"""Shared pytest fixtures.

Every PDF used by the automated tests is generated here from
:mod:`backend.tests.pdf_builder`. They are synthetic fixtures, not government
documents, and no test asserts anything about the real corpus - real-document
checks are a separate, manual validation run (see ``backend/docs/pdf-extraction.md``).
"""

from __future__ import annotations

from pathlib import Path

import pytest

from .pdf_builder import (
    build_password_protected_pdf_bytes,
    build_pdf_bytes,
    build_pdf_without_pages,
    page_lines,
)


@pytest.fixture
def three_page_pdf(tmp_path: Path) -> Path:
    """A three-page PDF where every page carries meaningful, identifiable text."""
    path = tmp_path / "three_page.pdf"
    path.write_bytes(build_pdf_bytes([page_lines(n) for n in (1, 2, 3)]))
    return path


@pytest.fixture
def pdf_with_blank_middle_page(tmp_path: Path) -> Path:
    """Three pages where page 2 has no text at all.

    This stands in for a scanned or image-only page. It is *not* a real scanned
    document, and the tests that use it only assert how the pipeline reports
    such a page.
    """
    path = tmp_path / "blank_middle.pdf"
    path.write_bytes(build_pdf_bytes([page_lines(1), [], page_lines(3)]))
    return path


@pytest.fixture
def pdf_with_text_poor_page(tmp_path: Path) -> Path:
    """Two pages, the second carrying only a couple of characters."""
    path = tmp_path / "text_poor.pdf"
    path.write_bytes(build_pdf_bytes([page_lines(1), ["ok"]]))
    return path


@pytest.fixture
def pdf_with_all_pages_blank(tmp_path: Path) -> Path:
    """Two pages, neither carrying any text - the ``failed`` status case."""
    path = tmp_path / "all_blank.pdf"
    path.write_bytes(build_pdf_bytes([[], []]))
    return path


@pytest.fixture
def pdf_with_info_metadata(tmp_path: Path) -> Path:
    """A single-page PDF carrying a populated ``/Info`` dictionary."""
    path = tmp_path / "with_info.pdf"
    path.write_bytes(
        build_pdf_bytes(
            [page_lines(1)],
            info={
                "Title": "Fixture Title",
                "Author": "NiyamSetu Test Suite",
                "Creator": "backend.tests.pdf_builder",
            },
        )
    )
    return path


@pytest.fixture
def html_file_named_pdf(tmp_path: Path) -> Path:
    """An HTML page saved with a ``.pdf`` extension.

    This is the real failure mode that prompted the byte-level check: the first
    download attempt against the RBI document host returned an interstitial HTML
    page with ``Content-Type: text/html`` for a ``.PDF`` URL.
    """
    path = tmp_path / "actually_html.pdf"
    path.write_text(
        "<!DOCTYPE html>\n<html><body>Access denied</body></html>\n",
        encoding="utf-8",
    )
    return path


@pytest.fixture
def truncated_pdf(tmp_path: Path) -> Path:
    """A file with a valid PDF header but a destroyed body."""
    path = tmp_path / "truncated.pdf"
    full = build_pdf_bytes([page_lines(1)])
    path.write_bytes(full[:60])
    return path


@pytest.fixture
def zero_byte_pdf(tmp_path: Path) -> Path:
    path = tmp_path / "empty.pdf"
    path.write_bytes(b"")
    return path


@pytest.fixture
def pdf_with_no_pages(tmp_path: Path) -> Path:
    """A well-formed PDF whose page tree is empty.

    Distinct from ``truncated_pdf``: this file parses cleanly. The failure is
    semantic, not structural, so it must surface as ``PDF_HAS_NO_PAGES`` rather
    than as a parse error.
    """
    path = tmp_path / "no_pages.pdf"
    path.write_bytes(build_pdf_without_pages())
    return path


@pytest.fixture
def password_protected_pdf(tmp_path: Path) -> Path:
    """A PDF encrypted with a non-empty user password, which we never supply.

    Stands in for a government PDF locked by its publisher. The pipeline must
    refuse it loudly; returning a document whose every page is empty would look
    like a successful extraction of a scanned file and quietly poison the corpus.
    """
    path = tmp_path / "locked.pdf"
    path.write_bytes(
        build_password_protected_pdf_bytes([page_lines(1)], "fixture-password")
    )
    return path


#: Fixtures whose presence means a test cannot run without PostgreSQL.
_DATABASE_FIXTURES = frozenset(
    {"db", "db_url", "loaded", "real_corpus_db", "api_db"}
)


def pytest_collection_modifyitems(items):
    """Auto-apply the ``integration`` marker to anything needing a database.

    Marking by hand does not stay accurate: ``test_db_schema.py`` mixes tests
    that need a server with ten that do not (config validation, migration
    discovery), so a module-level marker would be a lie in both directions.

    Keying off the fixtures a test actually requests makes the marker derived
    rather than maintained, so ``-m "not integration"`` reliably selects the
    suite that runs on a machine with no PostgreSQL, and ``-m integration``
    reliably selects the tests whose result depends on one.
    """
    for item in items:
        if _DATABASE_FIXTURES & set(getattr(item, "fixturenames", ())):
            item.add_marker("integration")


@pytest.fixture(autouse=True)
def _no_paid_external_services(monkeypatch):
    """Tests never call the web-search API or the fallback model, even when .env has their keys.

    An empty variable wins over .env (``load_dotenv`` never overrides), so a
    developer's keys cannot leak into, or bill, a test run.
    """
    monkeypatch.setenv("TAVILY_API_KEY", "")
    monkeypatch.setenv("GEMINI_API_KEY", "")
