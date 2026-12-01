"""The Ask page's answer layout, executed by Node against the page's own code.

``frontend/check_answer_ux.mjs`` lifts the render functions out of chat.html
and checks that sources are folded by default and counted exactly, that no
source list means no panel, that section labels render, and that a comparison
shows important rows first. Skipped where Node is not installed.
"""

import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
NODE = shutil.which("node")


@pytest.mark.skipif(NODE is None, reason="Node.js is not installed")
@pytest.mark.parametrize("script", ["check_answer_ux.mjs", "check_chat_render.mjs"])
def test_chat_render_checks_pass(script):
    result = subprocess.run([NODE, str(ROOT / "frontend" / script)], capture_output=True, text=True,
                            encoding="utf-8", timeout=60)
    assert result.returncode == 0, result.stdout[-2000:] + result.stderr[-1000:]


def test_the_compare_page_never_says_mentions_you():
    """The old keyword badge implied a change applied to the reader."""
    page = (ROOT / "frontend" / "updates.html").read_text(encoding="utf-8")
    assert "Mentions you" not in page
    for label in ("Directly relevant", "May be relevant", "Indirect relevance",
                  "Not specifically relevant", "Cannot determine"):
        assert label in page
    assert "We couldn't confirm" in (ROOT / "backend" / "app" / "comparison" / "chronology.py").read_text(encoding="utf-8")
