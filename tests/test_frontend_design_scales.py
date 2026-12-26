"""The stylesheet takes its sizes from the token scales (vts-9q0k).

Before the scales the sheet held 26 font sizes, 50 spacing values and 23 corner
radii, most of them a fraction of a pixel apart: every new rule brought its own.
These tests keep a raw size out of the stylesheet; the tokens are defined at the
top of styles.css, and a value that has to stay raw goes into ALLOWED with the
reason.
"""

from __future__ import annotations

import re

import pytest

from vts.frontend_sources import STATIC, frontend_js_source

# (selector, property, value) -> why it cannot come from a scale.
ALLOWED = {
    (".sr-only", "margin", "-1px"): "the visually-hidden recipe, not spacing",
    ("#preset-select.sr-only", "margin", "-1px"): "the visually-hidden recipe, not spacing",
    (".main-tab", "margin-bottom", "-1px"): "laps the tab's underline over the bar's 1px border",
    (".record-view.record-has-mini", "padding-bottom", "5rem"): "clears the fixed mini-player, whose height it follows",
}

SPACING = re.compile(r"(padding|margin|gap|row-gap|column-gap)(-|$)")
RADIUS = re.compile(r"border(-\w+)*-radius$")
HEIGHT = re.compile(r"(min-|max-)?height$")
# The last part of a selector is a pressed thing: .icon-btn, .option-pill, button …
PRESSED = re.compile(r"(btn|button|pill|-toggle)(\b|_)[^\s>+~]*$")


def _strip_comments(css: str) -> str:
    return re.sub(r"/\*.*?\*/", " ", css, flags=re.S)


def _rules(css: str) -> list[tuple[str, list[tuple[str, str]]]]:
    """(selector, declarations) of every rule, the ones inside @media included."""
    out = []
    for match in re.finditer(r"([^{};]+)\{([^{}]*)\}", _strip_comments(css)):
        selector = " ".join(match.group(1).split())
        decls = []
        for decl in match.group(2).split(";"):
            prop, colon, value = decl.partition(":")
            if colon:
                decls.append((prop.strip(), " ".join(value.split())))
        out.append((selector, decls))
    return out


def _only(value: str, tokens: str, words: str = "") -> bool:
    """Nothing is left of the value once the allowed tokens and words are gone.

    A fallback (`var(--r-md, 12px)`) is not a bare token, so it is left over:
    the raw size inside it is what the page shows when the name is mistyped.
    """
    rest = re.sub(rf"var\(--({tokens})\)", " ", value)
    rest = re.sub(r"\bcalc\(", "(", rest)
    rest = re.sub(rf"(?<![\w.-])({words or 'inherit'}|inherit|0)(?![\w.%-])", " ", rest)
    rest = re.sub(r"-?\d+ \*|\* -?\d+", " ", rest)  # calc's plain multipliers
    return not re.sub(r"[()\s+*/-]", "", rest)


def scale_violations(css: str) -> list[tuple[str, str, str]]:
    bad = []
    for selector, decls in _rules(css):
        for prop, value in decls:
            if prop == "font-size":
                ok = _only(value, r"fs-[\w-]+")
            elif prop == "font":
                ok = value == "inherit"
            elif RADIUS.match(prop):
                ok = _only(value, r"r-[\w-]+", "50%") or value == "50%"
            elif SPACING.match(prop):
                ok = _only(value, r"sp-\d+|dot(?:-sm)?", "auto")
            elif HEIGHT.match(prop) and any(
                "::" not in s and PRESSED.search(s.strip()) for s in selector.split(",")
            ):
                # `- 2px`: a control inside a 1px outline of the full height.
                ok = _only(value.replace(" - 2px", ""), r"h-[\w-]+", "auto|none")
            else:
                continue
            if not ok:
                bad.append((selector, prop, value))
    return bad


def _styles() -> str:
    return (STATIC / "styles.css").read_text(encoding="utf-8")


def test_sizes_come_from_the_scales() -> None:
    bad = [v for v in scale_violations(_styles()) if v not in ALLOWED]
    assert not bad, (
        "raw sizes in styles.css; use the --fs-*, --sp-*, --r-* or --h-* token nearest to each, "
        f"or add it to ALLOWED with a reason: {bad}"
    )


def test_allow_list_has_no_stale_entries() -> None:
    assert set(ALLOWED) <= set(scale_violations(_styles()))


@pytest.mark.parametrize("css", [
    ".x { font-size: 0.85rem; }",
    ".x { font: 600 13px var(--font-sans); }",
    ".x { font-size: var(--fs-meta, 11px); }",
    ".x { padding: var(--sp-8) 0.55rem; }",
    ".x { margin-top: 3px; }",
    ".x { margin: calc(-1 * 0.3rem) 0 0; }",
    ".x { gap: 1.2em; }",
    "@media (max-width: 40rem) { .x { gap: 5px; } }",
    ".x { border-radius: 9px; }",
    ".x { border-radius: var(--r-lg, 12px); }",
    ".x { border-bottom-left-radius: 0.6rem; }",
    ".x .icon-btn { height: 1.9rem; }",
    ".y, .x-pill { min-height: 33px; }",
    ".x { color: red; /* note; */ padding: 7px; }",
])
def test_a_raw_size_is_caught(css: str) -> None:
    assert scale_violations(css), css


@pytest.mark.parametrize("css", [
    ".x { font-size: var(--fs-ui); }",
    ".x { font: inherit; font-size: inherit; }",
    ".x { padding: 0 var(--sp-8) var(--sp-4) auto; }",
    ".x { margin: calc(-1 * var(--sp-4)) 0 calc(var(--dot) + var(--sp-10)); }",
    ".x { border-radius: 0 0 var(--r-lg) var(--r-lg); }",
    ".x { border-radius: 50%; }",
    ".x-btn { height: var(--h-control); }",
    ".x-btn svg { height: 1rem; }",
    ".x-btn::after { height: 1rem; }",
    ".x { height: 1rem; width: 3px; /* padding: 7px; */ }",
])
def test_a_scaled_size_passes(css: str) -> None:
    assert not scale_violations(css), css


def test_every_token_is_defined_and_used() -> None:
    """A mistyped var() renders as nothing at all, and a token nobody reads is
    a value somebody will tune in vain."""
    css = _strip_comments(_styles())
    defined = set(re.findall(r"(--[\w-]+)\s*:", css))
    used = set(re.findall(r"var\(\s*(--[\w-]+)", css + frontend_js_source()))
    assert used <= defined, f"undefined tokens: {sorted(used - defined)}"
    assert defined <= used, f"tokens nothing reads: {sorted(defined - used)}"


def test_the_bare_button_has_no_look() -> None:
    """The filled look is a variant (.primary). As the element's default it had
    to be undone in every row, tab, chip and link that is a <button>."""
    base = [dict(d) for s, d in _rules(_styles()) if s == "button"]
    assert len(base) == 1
    assert base[0]["background"] == "none"
    assert base[0]["color"] == "inherit"


def test_mono_text_is_not_synthetically_bold() -> None:
    """fonts.css ships Plex Mono in 400 and 500; the browser fakes the rest."""
    fonts = _strip_comments((STATIC / "fonts.css").read_text(encoding="utf-8"))
    weights = {
        dict(d)["font-weight"] for _, d in _rules(fonts) if "Plex Mono" in dict(d).get("font-family", "")
    }
    assert weights == {"400", "500"}
    heavy = [
        (selector, dict(d)["font-weight"]) for selector, d in _rules(_styles())
        if dict(d).get("font-family") == "var(--font-mono)"
        and dict(d).get("font-weight", "400") not in weights
    ]
    assert not heavy
