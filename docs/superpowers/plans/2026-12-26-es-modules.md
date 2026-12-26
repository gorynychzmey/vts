# Classic scripts to ES modules — plan

Date: 2026-12-26 · Task: vts-0n03 · Before it: `specs/2026-12-08-app-js-split-design.md`

Move `vts/static/js/*.js` from classic scripts sharing one global scope to
native modules, without a bundler and without any change for the user.

## The dependency picture (measured on the syntax tree)

After steps 1 to 4, 21 app files are still classic, about 10,400 lines, and
`webmcp.js`:

- **One knot of 18 files**, each reaching every other: 261 file-to-name links
  over 170 names. It is task-runtime, task-cards, list-rows, upload,
  task-form, tags, task-submit, task-actions, recording-actions, live-updates,
  session, file-staging, voice-resolution, presets-manager, library, delivery,
  task-form-summary, task-filters.
- **core, task-tabs and push** are outside it: the knot uses them, they use at
  most core. By the rule below they still convert last, with the knot.
- `status-predicates.js`, `shared/player_core.js`, `shared/markdown.js` use
  nothing of the app's. `webmcp.js` uses `api` and `apiStatus`. The service
  worker lists no files, and index.html has no inline handlers.
- No file assigns another's variable, and core uses no other file; two tests
  in `tests/test_frontend_modules.py` keep that.

## The rule: consumers first

A module sees the globals of the classic scripts, `const` and `let` included.
A classic script sees nothing of a module. So a file converts without any
bridge exactly when no classic script uses it any more. Converting the most
used files first (core) would need a `window` export for nearly every name,
and getters for the `let`s.

No `window` bridges: a file that would need one is not ready yet.

## How to convert a file

1. Check that only modules use its names. A listener that must be there before
   the modules run (the form's `submit`) stays in a classic file.
2. `export` what others use; import it with a relative path
   (`import { x } from "../share.js"`). Names of files that are still classic
   stay bare, listed in the header comment, as in `record/*.js`.
3. An import is read-only. For a variable another file assigns, move it to the
   file that owns it, or export a setter (`setSelectedSpeakerId`).
4. In index.html remove the classic tag. Add an import-map entry if any module
   imports the file. Add a `type="module"` tag, before record.js, only if
   nobody but its own cycle imports it, or if it must run before its importer
   (menus-focus). The tag and the map carry the same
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
2. **Done:** menus-focus. Its `submit` and Refresh listeners moved to the
   classic files that define the handlers. It has the first module tag: found
   only through record.js, it ran 130 to 850 ms after the classic scripts, and
   until then a click elsewhere or Escape closed no menu. Now it is 10 to 150.
3. **Done:** start, bootstrap, share-target, tokens. See "Start-up time".
4. **Done, still classic:** core uses no later file; assignments across files
   are setter calls.
5. **Not started:** the rest in one switch. See "The knot".

`shared/*.js` stay classic: the MCP views inline the same files.

## Start-up time

Medians of 9 runs in Chromium, cold cache, stubbed API that answers at once;
from navigation to the first `/api/tasks` request, and to the form having its
data, in ms. "Normal" is 40 ms latency and 20 Mbit/s, "slow" 150 ms and
1.6 Mbit/s.

| | HTTP/2 normal | HTTP/2 slow | HTTP/1.1 normal | HTTP/1.1 slow |
|---|---|---|---|---|
| before step 3 | 581 / 676 | 3184 / 3505 | 712 / 806 | 3275 / 3599 |
| modules only | 645 / 740 | 3371 / 3695 | 813 / 905 | 3582 / 3904 |
| + `modulepreload` | 589 / 683 | 3192 / 3514 | 802 / 897 | 3552 / 3875 |
| + webmcp.js above the modules (as shipped) | 578 / 672 | 3191 / 3514 | 717 / 811 | 3252 / 3574 |

Without a preload link each level of imports costs a round trip. A classic
script below the module tags delayed the start over HTTP/1.1, where few files
load at a time; over HTTP/2 it made no difference. Measure every later step.

## The knot: what one switch takes

Measured on a throwaway conversion of a copy, written by a script (about 60
lines) from the syntax tree: `export` before the names others use, an import
list per file, tags replaced by map entries and preload links. It is not in
the repository; nothing of it is kept.

**Size.** 22 files become modules (the 18, core, task-tabs, push, webmcp), and
the existing modules swap bare globals for imports: 43 files get import
lists, 594 imported names, 292 exports, about 830 changed lines. All of it in
one commit, or a `window` bridge for up to 292 names that a later commit
removes.

**What the copy showed.**

- It starts with no error, from core first and from the old tag order alike:
  no file reads an uninitialised name of another in either order.
- Of the 177 UI scenarios 170 passed with the modules' names put back on the
  page for the test. Six could not run in the copy (it lacked the Python
  package and `scripts/`). The early-submit one failed; see point 1 below.
- Without those names 33 scenarios fail, because they call page globals. The
  harness needs that helper, or the scenarios need imports.
- Start-up time on a cold cache does not change (586 / 680 against 585 / 681,
  HTTP/2 normal). With a warm cache the runs scattered too much to tell.

**What still has to be solved.**

1. **The early submit.** With task-submit.js a module, a submit before the
   modules have run reloads the page and loses what was typed. It needs a
   small classic or inline script that holds the submit back and hands it over
   later. The scenario `new-task-early-submit` covers it; its case waits for
   a classic global and must wait for something else then.
2. **Nothing on the page reacts until everything has loaded.** Today each
   file's listeners work as soon as that file has run. On a slow connection
   the buttons and pickers of a visible form would stay dead for longer.
   Not measured.
3. **The evaluation order** then follows from the import lists, not from the
   tags. In a cycle, an added or reordered import can make a load-time use
   fail that worked before. presets-manager (`createTagField`), delivery and
   file-staging use other files of the knot while loading; move that into
   functions `start.js` calls, before the switch.
4. **Tests** that name the classic files: `tests/test_frontend_modules.py` and
   `tests/test_frontend_sources.py`.

**Risk: medium.** The edit is mechanical and mistakes in links show at load;
strict mode turns an undeclared assignment into an error only where it runs.
What remains is timing (points 1 to 3), which tests see only where a scenario
holds a file back. It also conflicts with every branch that touches these
files, so it needs a quiet moment, and a rollback is all or nothing.

**What it buys.**

- No gain for the user: same behaviour, same start-up time.
- For us: each file states what it uses, a missing or misspelt link fails at
  load instead of at a click, and about 350 of the 645 top-level names become
  private to their file.
- It does not untangle anything: the same 18 files still depend on each other
  in a cycle. Parts of the gain are cheaper without it: the check for names
  no file declares can cover the classic scripts too.

**Recommendation:** do not do it for its own sake. First break the cycle where
work in these files happens anyway: a group that nothing classic uses any more
converts alone, by the rule above. Switch the rest when the knot is small, or
when something needs it (a bundler, types).
