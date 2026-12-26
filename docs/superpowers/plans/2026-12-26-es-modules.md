# Classic scripts to ES modules — plan

Date: 2026-12-26 · Task: vts-0n03 · Before it: `specs/2026-12-08-app-js-split-design.md`

Move `vts/static/js/*.js` from classic scripts sharing one global scope to
native modules, without a bundler and without any change for the user.

## The dependency picture (1.15.11, measured on the syntax tree)

31 classic app files, about 12,200 lines.

- **One knot of 21 files** (10,400 lines): core, task-tabs, task-runtime,
  task-cards, list-rows, upload, task-form, tags, task-submit, task-actions,
  recording-actions, live-updates, session, file-staging, voice-resolution,
  presets-manager, library, push, delivery, task-form-summary, task-filters.
  Each reaches every other: 411 file-to-name links over 220 names, 14
  cross-file assignments to 9 `let`s.
- **Ten files on top of it**, which the knot never uses: header-menu,
  prompts-manager, share, speaker-registry + person-picker (a pair),
  menus-focus, tokens, share-target, bootstrap, start.
- `status-predicates.js`, `shared/player_core.js`, `shared/markdown.js` use
  nothing of the app's. `webmcp.js` uses `api` and `apiStatus`. The service
  worker lists no files, and index.html has no inline handlers.
- 33 UI scenarios use 52 names of the knot as page globals.

## The rule: consumers first

A module sees the globals of the classic scripts, `const` and `let` included.
A classic script sees nothing of a module. So a file converts without any
bridge exactly when no classic script uses it any more. Converting the most
used files first (core) would need a `window` export for nearly every name,
and getters for the `let`s.

No `window` bridges: a file that would need one is not ready yet.

## How to convert a file

1. Check that only modules use its names. Load-time use counts through calls:
   `start.js` calls `bootstrap()`, so whatever that uses is needed at load.
2. `export` what others use; import it with a relative path
   (`import { x } from "../share.js"`). Names of files that are still classic
   stay bare, listed in the header comment, as in `record/*.js`.
3. An import is read-only. For a variable another file assigns, move it to the
   file that owns it, or export a setter (`setSelectedSpeakerId`).
4. In index.html remove the classic tag. Add an import-map entry if any module
   imports the file. Add a `type="module"` tag, before record.js, only if
   nobody but its own cycle imports it. The tag and the map carry the same
   `?v=__VTS_VERSION__` URL; two URLs would run the module twice.
5. In a cycle of imports, no file may use the other's names while loading.
6. A UI scenario reaches the module with `await import("/static/js/x.js")`.

`tests/test_frontend_modules.py` finds a missing export, import or map entry, a
classic script using a module's name, and an assignment to an import. Modules
are strict code and run after all classic scripts. A `typeof name ===
"function"` guard hides a missing link at run time; the test still reports it.

## Order

1. **Done:** header-menu, prompts-manager, share, speaker-registry +
   person-picker.
2. **Start-up** (~450 lines): start, bootstrap, share-target, tokens,
   together. The start tag goes first among the module tags; record.js imports
   `bootstrapCommon`. Blocker to check: the first request for the list then
   waits for these modules, so compare start-up time on a cold cache.
3. **menus-focus** (170 lines): first move its last two lines (the `submit` and
   Refresh listeners) to task-submit.js. As a module they would attach later,
   and an early submit would reload the page.
4. **Prepare the knot**, still classic: move `apiStatus`, `apiErrorDetail`,
   `apiErrorBody`, `paintRecordingRow` and `aboutResolvePromptName` so that
   core uses no later file (the knot drops to 18 files); replace the 14
   cross-file assignments with setters; check what runs at load in task-form,
   file-staging, presets-manager, library, delivery and task-filters.
5. **The knot in one switch**, with webmcp and status-predicates: 21 files,
   about 400 imported names, written by a script from the syntax tree and
   reviewed as such. Step by step it would need up to 220 bridged names that
   the last step deletes again. Blocker: the 33 scenarios; give the harness one
   helper that puts the modules' names on the page for tests only.

`shared/*.js` stay classic: the MCP views inline the same files.
