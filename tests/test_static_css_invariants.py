from __future__ import annotations

import re
from pathlib import Path

STYLES = Path(__file__).resolve().parents[1] / "vts" / "static" / "styles.css"


def _rule_blocks(css: str, selector_substring: str) -> list[tuple[str, str]]:
    """Return (selector, body) for every rule whose selector contains the
    given substring. Naive brace matcher — adequate for our flat stylesheet."""
    blocks: list[tuple[str, str]] = []
    for match in re.finditer(r"([^{}]+)\{([^}]*)\}", css):
        selector = match.group(1).strip()
        body = match.group(2)
        if selector_substring in selector:
            blocks.append((selector, body))
    return blocks


def test_hidden_utility_still_means_display_none() -> None:
    """Guards the assumption every `:not(.hidden)` guard in styles.css relies
    on: the global `.hidden` utility uses `display: none`."""
    css = STYLES.read_text(encoding="utf-8")
    hidden_rules = _rule_blocks(css, ".hidden")
    bare = [body for sel, body in hidden_rules if sel == ".hidden"]
    assert bare, ".hidden utility rule not found in styles.css"
    assert any("display" in body and "none" in body for body in bare), (
        ".hidden no longer maps to display:none — the :not(.hidden) guards "
        "assume it does"
    )


def test_prompt_select_field_display_rule_respects_hidden() -> None:
    """Regression (vts-j2kh): `.prompt-select-field { display: inline-flex }`
    has the same specificity as the browser's `[hidden]` default, so it won —
    the delivery selector stayed visible even with zero destinations, despite
    `el.hidden` being correctly set. Any rule that sets `display` on
    `.prompt-select-field` must be answered by a `[hidden] { display: none }`
    rule.

    A unit test cannot see this: the attribute was right, only the cascade
    was wrong. It took the browser verifier to catch it.
    """
    css = STYLES.read_text(encoding="utf-8")
    sets_display = [
        selector
        for selector, body in _rule_blocks(css, ".prompt-select-field")
        if re.search(r"(^|[\s;])display\s*:", body)
    ]
    assert sets_display, "expected .prompt-select-field to set display"

    guarded = [
        selector
        for selector, body in _rule_blocks(css, ".prompt-select-field")
        if "[hidden]" in selector and "none" in body
    ]
    assert guarded, (
        "`.prompt-select-field` sets `display` but nothing restores "
        "`[hidden] { display: none }`, so hiding the selector has no effect: "
        f"{sets_display}"
    )
