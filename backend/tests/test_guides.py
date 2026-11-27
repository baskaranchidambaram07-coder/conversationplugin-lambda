"""No guide links to a file that is not there (M15)."""

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
PLACES = ("*.md", "docs/*.md", "examples/**/*.md", "infra/**/*.md")
GUIDES = sorted(path for place in PLACES for path in ROOT.glob(place))


@pytest.mark.parametrize("guide", GUIDES, ids=lambda path: str(path.relative_to(ROOT)))
def test_every_link_in_a_guide_reaches_a_file(guide):
    links = re.findall(r"\]\(([^)\s#]+)(?:#[^)]*)?\)", guide.read_text(encoding="utf-8"))
    missing = [link for link in links if "://" not in link and not (guide.parent / link).exists()]
    assert not missing
