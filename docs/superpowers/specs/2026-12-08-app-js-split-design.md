# Split `vts/static/app.js` into section scripts — design

Date: 2026-12-08 · Task: vts-r07q · Follow-up: vts-0n03 (ES modules), vts-0ze3 (recording page)

## Intent

`app.js` is ~12,000 lines in one file. Before the recording page (vts-0ze3) is
built on top of it, split it into files with one responsibility each, so the
rework lands in a codebase that is not one pile. Done in `main`; the
recording-page branch starts from the result.

## Goals

- Files by responsibility, each small enough to read in one sitting.
- **No behaviour change.** The split is a move, not a rewrite.
- Everything that reads `app.js` by path keeps working.

## Non-goals

- Explicit module boundaries (`import`/`export`) — that is vts-0n03, step by
  step, easiest files first.
- Any refactor, rename or cleanup of the moved code.
- A build step or bundler.

## Approaches (Victor picked 1)

1. **Classic scripts by section, loaded in order** — files share the global
   scope, so the code moves almost verbatim. Cheap and safe; boundaries are
   by convention, and load order matters. **Picked.**
2. Native ES modules now — real boundaries, but every cross-file reference of
   a 12k-line file with shared mutable state must be made explicit: large,
   risky, no user-visible value. Deferred to vts-0n03.
3. A bundler — adds a build step for what browsers do natively. Rejected.

## Design

- **Location:** `vts/static/js/`, one file per section, loaded by
  `index.html` as plain `<script src="/static/js/<name>.js?v=__VTS_VERSION__">`
  in the original order, in place of the single `app.js` tag (after
  `status-predicates.js`, before `webmcp.js`, as today).
- **Cut points:** only between top-level statements, along the section
  headers the file already has. Proposed files (builder adjusts the exact
  boundaries to the nearest top-level statement):
  - `core.js` — icons, global state, constants/DAG mirror, i18n, `api()` and
    URL helpers (≈ lines 1–470)
  - `task-tabs.js` — log polling, card tabs, prompt-result tabs, copy/share of
    tab content (≈ 470–1195)
  - `task-progress.js` — duration ticker, progress weights, stats and sizes,
    task About dialog, step rendering (≈ 1195–1930)
  - `task-cards.js` — naming, card rendering and runtime, title edit, list
    paging, loadTasks, banners (≈ 1930–3285)
  - `upload.js` — staged files and uploads (≈ 3285–3580)
  - `task-form.js` — prompt multiselect, presets applied to the form, preset
    pill, delivery selectors, form submit (≈ 3580–4293)
  - then one file per existing section header: `tags.js`, `tokens.js`,
    `prompts-manager.js`, `speaker-registry.js`, `person-picker.js`,
    `voice-resolution.js`, `presets-manager.js`, `library.js`,
    `recording-about.js`, `share.js`, `restart-final.js`, `push.js`,
    `header-menu.js`, and `boot.js` for the share-target / notification
    handlers and the bootstrap call at the end.
- **Proof of "no behaviour change":** the files, concatenated in load order
  with their added header comments stripped, are byte-identical to the
  pre-split `app.js`. Checked once, when cutting, against
  `git show HEAD:vts/static/app.js`; both sha256 hashes go into the commit
  message.
- **Readers of `app.js` by path:** of the 16 files that mention it, most do
  so in comments only. The real readers are `tests/test_i18n_keys.py`,
  `tests/test_pwa_installability.py`, `tests/test_static_cache_headers.py`
  and `scripts/gen_ui_inventory.py`. They switch to one Python helper
  (`vts/frontend_sources.py`) that returns the scripts' source in load order,
  read from the `<script>` tags of `index.html` — so a new file is picked up
  without editing every reader. Comments that cite `app.js:<line>` are left
  as they are (non-goal).
- **Load-order trap:** a top-level `const`/`let`/`class` is visible to later
  files, but using it at load time from an EARLIER file throws (TDZ), exactly
  as within one file today. Keeping the original order preserves today's
  behaviour; the byte-identity check guarantees the order.
- **Header per file:** two or three lines saying what the file holds and
  what it relies on from earlier files.
- **`record.js`** (vts-0ze3) will be the first ES module, added later on the
  recording-page branch.

## Verification

- Byte-identity of the concatenation (above).
- Full `tests/ui` suite, Python test suite, `make ui-inventory-check`.
- The app boots in a real browser with no console errors; one smoke pass
  through tasks, library, a dialog.

## Left to the builder

Exact cut lines, final file names within the scheme above, and whether a
section that turns out tiny merges into its neighbour.
