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
    (".layout", "margin", "var(--sp-20) auto calc(2 * var(--sp-32))"): "the page's bottom room, double the largest step",
    (".record-view.record-has-mini", "padding-bottom", "5rem"): "clears the fixed mini-player, whose height it follows",
}

SPACING = re.compile(r"(padding|margin|gap|row-gap|column-gap)(-|$)")
RADIUS = re.compile(r"border(-\w+)*-radius$")
HEIGHT = re.compile(r"(min-|max-)?(height|block-size)$")
# The last part of a selector is a pressed thing: .icon-btn, .option-pill, button …
PRESSED = re.compile(r"(btn|button|pill|-toggle)(\b|_)[^\s>+~]*$")


def _strip_comments(css: str) -> str:
    return re.sub(r"/\*.*?\*/", " ", css, flags=re.S)


def _selectors(selector: str) -> list[str]:
    """The selectors of a comma list; commas inside :is(…) and the like stay."""
    return [s.strip() for s in re.split(r",(?![^()]*\))", selector)]


def _rules(css: str) -> list[tuple[str, list[tuple[str, str]]]]:
    """(selector, declarations) of every rule, the ones inside @media included."""
    out = []
    for match in re.finditer(r"([^{};]+)\{([^{}]*)\}", _strip_comments(css)):
        selector = " ".join(match.group(1).split())
        decls = []
        for decl in match.group(2).split(";"):
            prop, colon, value = decl.partition(":")
            if colon:
                value = re.sub(r"!\s*important\s*$", "", value)
                decls.append((prop.strip(), " ".join(value.split())))
        out.append((selector, decls))
    return out


def _only(value: str, tokens: str, words: str = "") -> bool:
    """Nothing is left of the value once the allowed tokens and words are gone.

    A fallback (`var(--r-md, 12px)`) is not a bare token, so it is left over:
    the raw size inside it is what the page shows when the name is mistyped.
    """
    rest = re.sub(rf"var\(--({tokens})\)", " ", value)
    # The device's own inset (notch, home bar); with a fallback it is not bare.
    rest = re.sub(r"env\(safe-area-inset-(top|right|bottom|left)\)", " ", rest)
    rest = re.sub(r"\b(calc|max)\(", "(", rest)
    rest = re.sub(rf"(?<![\w.-])({words or 'inherit'}|inherit|0)(?![\w.%-])", " ", rest)
    # Negation only: any other multiplier makes up a step the scale lacks.
    rest = re.sub(r"(?<![\w.-])-1 \*|\* -1(?![\w.])", " ", rest)
    return not re.sub(r"[()\s+*/,-]", "", rest)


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
                "::" not in s and PRESSED.search(s) for s in _selectors(selector)
            ):
                # `- 2px`: a control inside a 1px outline of the full height.
                ok = _only(value.replace(" - 2px", ""), r"h-[\w-]+", "auto|none")
            else:
                continue
            if not ok:
                bad.append((selector, prop, value))
    return bad


# `button`, alone or wrapped in :is()/:where(), with no class, state or ancestor.
BARE_BUTTON = re.compile(r"button|:(is|where)\(([^()]*,)?\s*button\s*(,[^()]*)?\)")


def bare_button_looks(css: str) -> list[tuple[str, str, str]]:
    """Fill or text colour given to every <button> by any rule."""
    return [
        (selector, prop, value)
        for selector, decls in _rules(css)
        if any(BARE_BUTTON.fullmatch(s) for s in _selectors(selector))
        for prop, value in decls
        if (prop.startswith("background") and value not in ("none", "transparent"))
        or (prop == "color" and value != "inherit")
    ]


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
    ".x { padding: 7px !important; }",
    ".x { padding-bottom: max(12px, env(safe-area-inset-bottom)); }",
    ".x { padding-bottom: env(safe-area-inset-bottom, 12px); }",
    ".x { margin: env(keyboard-inset-height); }",
    ".x-btn { block-size: 33px; }",
    ".x-btn { min-block-size: 2rem !important; }",
    ".x { margin-top: calc(7 * var(--sp-2)); }",
    ".x { gap: calc(var(--sp-4) * 3); }",
    ".x { padding: calc(-1.5 * var(--sp-4)); }",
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
    ".x { padding: var(--sp-8) !important; font: inherit !important; }",
    ".x { padding-bottom: env(safe-area-inset-bottom); }",
    ".x { padding-bottom: max(var(--sp-12), env(safe-area-inset-bottom)); }",
    ".x { margin: 0 0 calc(var(--sp-8) + env(safe-area-inset-bottom)); }",
    ".x { margin: calc(var(--sp-4) * -1); }",
    ".x-btn { block-size: var(--h-control); }",
    ".x { line-height: 1.4; }",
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
    assert not bare_button_looks(_styles())
    # And the user agent's own look is switched off.
    base = [dict(d) for s, d in _rules(_styles()) if s == "button"]
    assert len(base) == 1
    assert base[0]["background"] == "none"
    assert base[0]["color"] == "inherit"


@pytest.mark.parametrize("css", [
    "button { background: var(--accent); }",
    "button { color: white !important; }",
    "input, button { background-color: red; }",
    "button, .x { color: var(--ink); }",
    ":where(button) { background: red; }",
    ":is(a, button) { color: red; }",
    "@media (max-width: 40rem) { button { background: red; } }",
])
def test_a_look_on_the_bare_button_is_caught(css: str) -> None:
    assert bare_button_looks(css), css


@pytest.mark.parametrize("css", [
    "input, select, button { font: inherit; }",
    "button { background: none !important; color: inherit; }",
    ".x button { background: red; }",
    "button.primary, button:hover { color: red; }",
    ":is(.x-button) { background: red; }",
])
def test_a_look_on_a_variant_passes(css: str) -> None:
    assert not bare_button_looks(css), css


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
