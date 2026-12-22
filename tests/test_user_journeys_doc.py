"""docs/user-journeys.md and the journey tests list each other (vts-6ybt).

A journey that is documented but has no test is a promise nobody keeps; a
journey test that is not documented can be deleted without anyone noticing it
was a journey. Both directions are checked, and journey ids are unique.
"""
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DOC = ROOT / "docs" / "user-journeys.md"

_HEADING = re.compile(r"^## (\d+)\. (.+)$", re.MULTILINE)
_RUN = re.compile(r"^Run: `([^`]+)`\s*$", re.MULTILINE)


def _journeys() -> list[tuple[int, str, list[str]]]:
    text = DOC.read_text(encoding="utf-8")
    heads = list(_HEADING.finditer(text))
    out = []
    for i, m in enumerate(heads):
        end = heads[i + 1].start() if i + 1 < len(heads) else len(text)
        out.append((int(m.group(1)), m.group(2), _RUN.findall(text[m.end():end])))
    return out


def _journey_files() -> set[str]:
    found = {p.relative_to(ROOT).as_posix() for p in (ROOT / "tests/ui/scenarios").glob("journey-*.mjs")}
    found |= {p.relative_to(ROOT).as_posix() for p in (ROOT / "tests/mcp").glob("test_journey_*.py")}
    return found


def test_the_document_has_journeys_with_unique_ids():
    ids = [n for n, _t, _r in _journeys()]
    assert ids, "no journeys found in docs/user-journeys.md"
    assert len(ids) == len(set(ids)), f"journey ids repeat: {ids}"
    assert ids == list(range(1, len(ids) + 1)), f"journey ids are not 1..N in order: {ids}"


def test_every_journey_names_exactly_one_test_file_that_exists():
    for number, title, runs in _journeys():
        assert len(runs) == 1, f"journey {number} ({title}) needs exactly one `Run:` line, has {runs}"
        assert (ROOT / runs[0]).is_file(), (
            f"journey {number} ({title}) runs {runs[0]}, which does not exist. "
            "Journeys change only on the owner's decision: restore the test or "
            "ask the owner; do not edit the document to fit."
        )


def test_every_journey_test_is_in_the_document():
    documented = {r for _n, _t, runs in _journeys() for r in runs}
    missing = sorted(_journey_files() - documented)
    assert not missing, (
        f"journey tests not listed in docs/user-journeys.md: {missing}. "
        "Add the journey to the document (with its steps) or rename the file "
        "if it is not a journey."
    )


def test_journey_one_names_copy_save_and_share():
    first = next(t for t in _journeys() if t[0] == 1)
    text = DOC.read_text(encoding="utf-8")
    section = text[text.index("## 1."):text.index("## 2.")]
    assert all(word in section for word in ("Copy", "Save", "Share"))
    assert first[2]
