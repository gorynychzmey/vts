# Split app.js into section scripts — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Replace the single `vts/static/app.js` with ordered classic scripts in `vts/static/js/`, with no behaviour change.

**Architecture:** Cut the file only between top-level statements, along its existing section headers; load the pieces as plain `<script>` tags in the original order so they share one global scope. Everything that reads the frontend source by path goes through one helper that follows `index.html`'s script tags.

**Tech Stack:** plain browser JS (no build), FastAPI static files, pytest, Playwright `tests/ui`.

**Spec:** `docs/superpowers/specs/2026-12-08-app-js-split-design.md`

## Global Constraints

- No change to the moved code: the pieces, concatenated in load order with their added header stripped, are byte-identical to the pre-split `app.js`.
- Scripts load as `<script src="/static/js/<name>.js?v=__VTS_VERSION__"></script>`, after `status-predicates.js`, before `webmcp.js`.
- No `import`/`export`, no bundler (vts-0n03 does modules later).
- Version bump in `vts/__init__.py` in the shipping commit.

## Review Focus

- A file that uses, AT LOAD TIME, a top-level `const`/`let` declared in a later file throws (TDZ) and kills the page. Byte-identity of order prevents it; the browser smoke test (no `pageerror`) proves it.
- A cut inside a multi-line statement or template string produces a syntax error in two files: `node --check` on every piece.
- Readers that still open `app.js` by path silently test an empty/missing file: the helper raises when it finds no scripts, and grep proves no `"app.js"` path reads remain.
- Stale browser cache: every new tag carries `?v=__VTS_VERSION__`, asserted by test.
- The service worker or cache headers special-casing `app.js`: `tests/test_static_cache_headers.py` switches to a real new file and must pass.

---

### Task 1: One helper for "the frontend's JS source", readers switched

**Files:**
- Create: `vts/frontend_sources.py`
- Modify: `tests/test_i18n_keys.py` (two `app.js` reads), `tests/test_pwa_installability.py:86`, `scripts/gen_ui_inventory.py:155`
- Test: `tests/test_frontend_sources.py`

**Interfaces:**
- Produces: `frontend_script_paths() -> list[pathlib.Path]` — the app's own scripts in `index.html` load order: every `<script src="/static/...">` except `status-predicates.js`, `webmcp.js` and `i18n/*`, resolved under `vts/static`; raises `RuntimeError` if none found or a file is missing. `frontend_js_source() -> str` — their contents joined with `"\n"`.

- [ ] **Step 1: Write the failing test** `tests/test_frontend_sources.py`:
  `test_paths_follow_index_order` (non-empty; every path exists; with today's `index.html` the list is exactly `[vts/static/app.js]`), `test_source_contains_known_functions` (`"function refreshAll"` and `"async function applyPendingSharedFileIfAny"` in `frontend_js_source()`).
- [ ] **Step 2:** `.venv/bin/python -m pytest -q tests/test_frontend_sources.py` → FAIL (module missing).
- [ ] **Step 3:** implement the two functions (regex over `index.html` `<script src>` tags, strip the `?v=` query).
- [ ] **Step 4:** switch the four readers to `frontend_js_source()`; `grep -rn '"app.js"' tests scripts vts --include=*.py` shows no path reads.
- [ ] **Step 5:** `pytest -q tests/test_frontend_sources.py tests/test_i18n_keys.py tests/test_pwa_installability.py` and `scripts/gen_ui_inventory.py --check` → PASS / up to date.
- [ ] **Step 6:** commit (no version bump: tests/scripts only).

### Task 2: Cut app.js into section files

**Files:**
- Create: `vts/static/js/{core,task-tabs,task-progress,task-cards,upload,task-form,tags,tokens,prompts-manager,speaker-registry,person-picker,voice-resolution,presets-manager,library,recording-about,share,restart-final,push,header-menu,boot}.js`
- Delete: `vts/static/app.js`
- Modify: `vts/static/index.html` (script tags), `tests/test_static_cache_headers.py:34,76-79` (`/static/app.js` → `/static/js/core.js`), `tests/test_frontend_sources.py` (expected list), `vts/__init__.py`
- Tool (scratchpad, not committed): `split_app_js.py`

**Interfaces:**
- Consumes: `frontend_script_paths()` from Task 1.
- Produces: the file list above, in that load order.

- [ ] **Step 1: Update the test first:** `test_paths_follow_index_order` expects exactly the 20 files in the order above; add `test_tags_are_cache_busted` (every app script tag in `index.html` ends with `?v=__VTS_VERSION__`). Run → FAIL.
- [ ] **Step 2: Choose cut lines.** For each boundary in the spec's list, take the line where the section header comment (or the first top-level statement of the section) starts; verify with `node` (acorn is not installed — use `node --check` on each piece after cutting) that every piece parses.
- [ ] **Step 3: Cut** with the scratchpad script: piece = original lines `[start, next_start)`, prefixed by a header of exactly two comment lines + one blank line (`// <name>.js — <what it holds>`, `// Classic script: shares the global scope; relies on files loaded before it (see index.html).`).
- [ ] **Step 4: Prove byte-identity:** strip exactly the 3 header lines from each piece, concatenate in order, compare `sha256` with `git show HEAD:vts/static/app.js`. Must match; record both hashes in the commit message.
- [ ] **Step 5:** replace the `app.js` tag in `index.html` with the 20 tags; delete `app.js`; update the cache-headers test path.
- [ ] **Step 6: Verify:** `node --check` all pieces; `pytest -q tests/test_frontend_sources.py tests/test_i18n_keys.py tests/test_pwa_installability.py tests/test_static_cache_headers.py`; `scripts/gen_ui_inventory.py --check`; full `tests/ui` (`node run.mjs`) → `UI VERIFY: PASSED`; full Python suite as CI runs it.
- [ ] **Step 7: Browser smoke:** gallery/stub boot, open Tasks, expand a card, open Library, open the prompts manager — zero `pageerror`/`console.error`.
- [ ] **Step 8:** bump `vts/__init__.py` (patch), commit narrowly, push.
