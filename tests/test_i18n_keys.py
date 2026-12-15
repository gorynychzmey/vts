from __future__ import annotations

import json
import re
from pathlib import Path

from vts.frontend_sources import frontend_js_source

STATIC = Path(__file__).resolve().parents[1] / "vts" / "static"

# Keys assigned to element.title via an intermediate variable, which the
# line-based extractor below cannot see (the push-toggle label in push.js).
EXTRA_TITLE_KEYS = {"action.disable_notifications"}

# Static aria-label= fallbacks in index.html are deliberately NOT locked to
# en.js here: data-i18n-aria-label overwrites them at runtime, and short
# accessible names are preferable for screen readers even where the visual
# tooltip is a longer result-explaining sentence.


def _load_locale(name: str) -> dict[str, str]:
    src = (STATIC / "i18n" / f"{name}.js").read_text(encoding="utf-8")
    match = re.search(r"window\.__VTS_I18N\.\w+ = (\{.*\});", src, re.S)
    assert match, f"cannot locate the dictionary literal in {name}.js"
    return json.loads(match.group(1))


LOCALES = {name: _load_locale(name) for name in ("ru", "en", "de")}


# Every i18n attribute index.html localises. data-i18n-title is checked on its
# own below (it also pulls keys out of app.js); the rest are covered together by
# test_every_index_i18n_key_exists_in_all_locales, which is what catches a key
# that was used in the markup but never added to the dictionaries — the button
# then renders the key itself, e.g. a literal "delivery.credentials.new".
_I18N_ATTRS = (
    "data-i18n",
    "data-i18n-placeholder",
    "data-i18n-aria-label",
    "data-i18n-title",
)


def _keys_from_index(attr: str) -> set[str]:
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    # The negative lookbehind keeps `data-i18n="..."` from also matching the
    # tail of `data-i18n-title="..."` and friends.
    return set(re.findall(rf'(?<![-\w]){attr}="([^"]+)"', html))


def _tooltip_keys_from_index() -> set[str]:
    return _keys_from_index("data-i18n-title")


def _tooltip_keys_from_app_js() -> set[str]:
    js = frontend_js_source()
    keys: set[str] = set()
    for line in js.splitlines():
        if re.search(r'\.title\s*=|setAttribute\("title"', line):
            keys.update(re.findall(r't\("([a-z0-9_.]+)"\)', line))
    return keys


def test_every_tooltip_key_exists_in_all_locales() -> None:
    keys = _tooltip_keys_from_index() | _tooltip_keys_from_app_js() | EXTRA_TITLE_KEYS
    assert len(keys) > 20, f"extractor found only {len(keys)} keys — regressed?"
    missing = {
        locale: sorted(key for key in keys if key not in dictionary)
        for locale, dictionary in LOCALES.items()
    }
    missing = {locale: keys_ for locale, keys_ in missing.items() if keys_}
    assert not missing, f"tooltip keys missing from locale dictionaries: {missing}"


def test_every_index_i18n_key_exists_in_all_locales() -> None:
    """Every key the markup localises must exist in ru, en and de.

    A missing key is not a silent fallback: applyI18n writes the key itself
    into the element, so the user reads "delivery.credentials.new" where a
    button label belongs (vts-pvcd). The tooltip test above covers the same
    ground for data-i18n-title only, which is why four delivery keys shipped
    unnoticed.
    """
    per_attr = {attr: _keys_from_index(attr) for attr in _I18N_ATTRS}
    keys = set().union(*per_attr.values())
    assert len(keys) > 100, f"extractor found only {len(keys)} keys — regressed?"
    # Guard each attribute separately too: a rename of any single attribute
    # would otherwise hide behind the healthy total above.
    for attr, found in per_attr.items():
        assert found, f"no {attr} keys found in index.html — regressed?"
    missing = {
        locale: sorted(key for key in keys if key not in dictionary)
        for locale, dictionary in LOCALES.items()
    }
    missing = {locale: keys_ for locale, keys_ in missing.items() if keys_}
    assert not missing, f"i18n keys missing from locale dictionaries: {missing}"


def test_static_title_fallbacks_match_en() -> None:
    """Elements carrying both a static title= fallback and data-i18n-title
    must keep the fallback equal to the en.js value, so the pre-i18n first
    paint shows the same wording English users get after i18n applies."""
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    en = LOCALES["en"]
    mismatches: list[tuple[str, str, str]] = []
    for tag in re.finditer(r"<[a-zA-Z][^>]*>", html, re.S):
        text = tag.group(0)
        title_match = re.search(r'(?<!-)\btitle="([^"]*)"', text)
        key_match = re.search(r'data-i18n-title="([^"]+)"', text)
        if not (title_match and key_match):
            continue
        expected = en.get(key_match.group(1))
        if expected is not None and title_match.group(1) != expected:
            mismatches.append((key_match.group(1), title_match.group(1), expected))
    assert not mismatches, (
        "static title= fallbacks out of sync with en.js "
        f"(key, fallback, en): {mismatches}"
    )


def _literal_keys_from_app_js() -> set[str]:
    js = frontend_js_source()
    # Only literal keys: `t("a.b")` or `t("a.b", {...})`. Keys assembled at
    # runtime (template strings, statusText's `status.${s}`) are out of reach
    # of a static check and are deliberately allowed to fall back.
    return set(re.findall(r'(?<![\w.])t\("([a-z0-9_.]+)"\s*[,)]', js))


def test_every_literal_app_js_key_exists_in_all_locales() -> None:
    """A literal t("key") in app.js with no dictionary entry renders the key
    itself: the tokens dialog showed "tokens.last_used_at" where the last-use
    time belongs, and formatRelativeTime's four time.* keys were waiting to do
    the same the moment that one was fixed (vts-561w). The tests above only
    looked at index.html and title assignments, so neither was caught."""
    keys = _literal_keys_from_app_js()
    assert len(keys) > 150, f"extractor found only {len(keys)} keys — regressed?"
    missing = {
        locale: sorted(key for key in keys if key not in dictionary)
        for locale, dictionary in LOCALES.items()
    }
    missing = {locale: keys_ for locale, keys_ in missing.items() if keys_}
    assert not missing, f"app.js i18n keys missing from locale dictionaries: {missing}"


# ---- Stage 2 polish (vts-6ybt) ----------------------------------------------


def _duplicate_keys(name: str) -> list[str]:
    """Keys a dictionary file defines more than once (the later one silently wins)."""
    src = (STATIC / "i18n" / f"{name}.js").read_text(encoding="utf-8")
    match = re.search(r"window\.__VTS_I18N\.\w+ = (\{.*\});", src, re.S)
    assert match, f"cannot locate the dictionary literal in {name}.js"
    seen: set[str] = set()
    dupes: list[str] = []

    def collect(pairs: list[tuple[str, object]]) -> dict:
        for key, _ in pairs:
            if key in seen:
                dupes.append(key)
            seen.add(key)
        return dict(pairs)

    json.loads(match.group(1), object_pairs_hook=collect)
    return dupes


def test_no_dictionary_defines_a_key_twice() -> None:
    # library.no_matches was defined twice with two meanings (the filter message
    # and the content-search message with a {query}); the second one won and the
    # filter message rendered a raw "{query}".
    dupes = {name: _duplicate_keys(name) for name in LOCALES}
    assert dupes == {"ru": [], "en": [], "de": []}


def test_library_filter_message_has_no_query_placeholder() -> None:
    for name, dictionary in LOCALES.items():
        assert "{query}" not in dictionary["library.no_matches"], name
        assert "{query}" in dictionary["library.search_no_match"], name


def test_library_js_uses_the_right_key_for_each_message() -> None:
    js = (STATIC / "js" / "library.js").read_text(encoding="utf-8")
    assert 't("library.search_no_match", { query })' in js
    assert 't("library.no_matches", { query })' not in js


def test_german_queue_statuses_capitalise_the_noun() -> None:
    de = LOCALES["de"]
    for key in ("status.queued", "status.queued_pos", "progress.queued", "progress.queue_pos"):
        assert "Warteschlange" in de[key], (key, de[key])
        assert "warteschlange" not in de[key], (key, de[key])
    assert de["progress.working"] == "in Bearbeitung"


def test_russian_queue_position_reads_like_the_other_statuses() -> None:
    ru = LOCALES["ru"]
    assert ru["status.queued_pos"] == "в очереди №{position}"
    assert ru["progress.queue_pos"] == "в очереди №{position}"


def test_failure_messages_name_no_removed_controls_and_stay_in_language() -> None:
    # The failed row's button is Retry and the log lives in About processing;
    # "Resume" and "Log" no longer name anything on that row.
    for name, dictionary in LOCALES.items():
        for key in ("failure.generic", "failure.download_live_not_started"):
            assert "Resume" not in dictionary[key], (name, key)
            assert "Log" not in dictionary[key], (name, key)
    for name in ("ru", "de"):
        for key in ("failure.generic", "failure.with_error", "failure.download_live_not_started"):
            value = LOCALES[name][key]
            # English words never belong in ru/de (a placeholder is not a word).
            words = re.findall(r"[A-Za-z]{3,}", re.sub(r"\{\w+\}|YouTube", "", value))
            if name == "ru":
                assert not words, (name, key, words)
            else:
                # German has its own words; none of the dropped English ones.
                assert not {"Resume", "Log", "Failed", "Technical", "detail"} & set(words), (name, key, words)
    de = LOCALES["de"]
    for key in ("failure.generic", "failure.with_error", "failure.download_live_not_started"):
        assert not re.search(r"koennen|spaeter|verfuegbar|fuer|Aenderung", de[key]), de[key]
    assert LOCALES["en"]["failure.generic"] == "Failed"
    assert LOCALES["en"]["failure.with_error"] == "{message}: {error}"
    assert LOCALES["ru"]["failure.generic"] == "Ошибка"
    assert LOCALES["de"]["failure.generic"] == "Fehlgeschlagen"


def test_processing_list_heading_uses_the_processing_wording() -> None:
    expected = {
        "en": ("Processing", "No more runs"),
        "ru": ("Обработка", "Больше запусков нет"),
        "de": ("Verarbeitung", "Keine weiteren Läufe"),
    }
    for name, (title, no_more) in expected.items():
        assert LOCALES[name]["processing.title"] == title
        assert LOCALES[name]["processing.no_more"] == no_more
        assert "tasks.title" not in LOCALES[name]
        assert "tasks.no_more" not in LOCALES[name]
    new_above = {"en": "New runs ↑", "ru": "Новые запуски ↑", "de": "Neue Läufe ↑"}
    for name, text in new_above.items():
        assert LOCALES[name]["processing.new_above"] == text
        assert "tasks.new_above" not in LOCALES[name]
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    assert 'data-i18n="processing.new_above"' in html
    assert 'data-i18n="processing.title"' in html
    assert 'data-i18n="processing.no_more"' in html
