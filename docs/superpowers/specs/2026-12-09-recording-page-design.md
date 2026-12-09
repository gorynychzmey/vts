# Recording page — design

Date: 2026-12-09 · Task: vts-0ze3 · Related: vts-6ybt (Processing / Library
tabs), vts-esuy (simpler new-task form), vts-0n03 (ES modules) · Mock-ups:
private artifact https://claude.ai/artifact/V1uSQw7wcpUimBYyKGv5un (option A
chosen)

## Intent and why

A finished recording is shown in three places that barely know about each
other: the expanded task card, the expanded library card, and the
server-rendered `/player/{id}` page. The global UI review (2026-12-06) found
the main result hard to reach (summary shown as raw markdown, card opens on
the raw transcript, 100% progress bars on finished tasks) and the player
feeling like another product (always dark, no header, no way back, no
summary). Victor opens a recording mostly **to read the transcript**. One
page, in the app's own look, replaces all three: media and transcript
together, results beside them, a URL that can be shared.

## Goals

- One recording page inside the app, at its own URL, used for finished AND
  still-processing recordings.
- Transcript first, next to the media: click a sentence to seek, the playing
  sentence highlighted, autoscroll.
- Every result readable as a document (summary, prompt results), not raw
  markdown.
- Remember the last open tab per recording.
- Works on a phone as a first-class layout.

## Non-goals

- The list rows that link to the page (compact card, Processing / Library
  split) — vts-6ybt. This page must work from today's task list and library.
- The new-task form — vts-esuy.
- The MCP Apps player view (`vts/mcp/ui/player_*`) — untouched; it keeps its
  own page and shares `player_core.js` as today.
- Backend changes beyond routing and the two additions under "Decided with
  Victor" (recording media for the session, recording-level speakers).
- Links that other people can open — vts-9rf5.
- Converting the rest of the frontend to modules — vts-0n03.

## Anti-goals (a failure even if it "works")

- A second UI codebase: anything the app already does (tabs, i18n, SSE,
  voice resolution, task menu actions) re-implemented separately for the page.
- Breaking existing citation links `/player/{id}?t=…` (library content
  search, MCP tools, shared links).
- Losing the live view of a running task: the page must update as the
  pipeline runs, as the expanded card does today.

## Constraints

- Frontend stays build-less. The page's code is `vts/static/js/record.js`,
  an **ES module** (`<script type="module">`), the first module in the app;
  it may read the classic scripts' globals (`state`, `t()`, `api()`,
  `buildPath()` …) because modules see the global scope, and it exports
  nothing the classic scripts need at load time.
- `vts/frontend_sources.py` already sees `type="module"` tags; the new file
  must be in `index.html` or `test_every_app_file_is_loaded` fails.
- Transcript rendering goes through `vts/api/_templates/player_core.js`
  (the ONLY transcript renderer; see its header). It must be served to the
  SPA too (today it is inlined into the server-rendered player page).
- Markdown goes through `vts/mcp/ui/markdown.js` (`VtsMarkdown`, DOM +
  textContent, never innerHTML). It must be served to the SPA too.
- Data comes from existing endpoints — `GET /api/recordings/{id}`,
  `/entries` (player blocks), `/subtitles`, `/transcript?variant=`,
  `/results/{source}/{ref}` — plus the two backend additions decided below,
  and, while the task exists, the task endpoints and the SSE stream
  (`/api/events`: `task_status`, `step`, `transcript_segment_text`,
  `transcript_updated`, `segment_summary_text`, `diarize_progress`, …) for a
  running task.
- Light and dark theme, ru / en / de (all strings through i18n keys).
- Developed on a separate branch; rollback = deploy the previous build tag.

## Approaches (Victor picked A)

- **A. A view inside the SPA, new module.** Own URL; the server serves
  `index.html` for it; the app switches from the list view to the page
  view. Reuses everything the app has. Costs a minimal client router. **Picked.**
- B. Extend the server-rendered `/player` page. No routing needed, but tabs,
  i18n, SSE, voice resolution and menus would be duplicated: the two-worlds
  problem the review complained about. Rejected.
- C. As A, but code inside the classic scripts. Saves little, grows the
  hardest part of the code. Rejected.

## Decided with Victor

1. Default tab is the **transcript**; on a later visit the page opens the
   **last tab opened for that recording**.
2. A recording still being processed opens **the same page, filling in
   live**: progress above the media, transcript appearing as it is produced,
   and when the task waits for voice labels, a "Resolve voices (N)" action
   right there.
3. **Layout A** (desktop): title and meta; media under it; tabs under the
   media (transcript, clean text, summary, one tab per prompt result, log);
   a right column with **Speakers · About · Actions**. Phone: the column's
   parts become tabs, the player becomes a sticky mini-player.
4. **No diarization → no speakers column**; media and text take the full
   width.
5. `record.js` is an ES module from the start; separate branch.
6. **Recordings whose task is gone** (detached — the normal library case
   after cleanup) get a full page, not a transcript-only one. Two small
   backend additions:
   - recording media playable with the normal session (today
     `/api/recordings/{id}/media` accepts only the MCP signed link; the SPA
     can only play `/api/tasks/{task_id}/media`), keeping the signed-link
     path for MCP;
   - a recording-level speakers endpoint (names, labels, shares, noise),
     so the column works without the task (today only
     `/api/tasks/{task_id}/speaker-matches` has them).
   The log is task-only and simply has no tab for a detached recording.
   "No diarization" (no speaker data at all → no column) is told apart from
   "diarized, task gone" by that endpoint.
7. **Tabs, not history.** Every recording keeps opening in its **own browser
   tab** (as player links do today), so the list is never duplicated. The
   page has "← Tasks" (go to the list in this tab) and, next to it, an
   explicit **"Close tab"** button. The browser's own Back cannot close a
   tab; in a tab opened from a link it simply has nothing to go back to,
   because the page does NOT push history entries (tab switches use
   `history.replaceState`), which also keeps the tab closable by script.
   "Close tab" calls `window.close()`; if the browser refuses (tab not
   script-closable, e.g. opened by typing the URL), it falls back to "←
   Tasks".
   **Return to the list tab on close (Victor: "would be great"), best
   effort:** Chrome and Firefox already return to the opener when a tab
   opened by a link from it is closed and the user did not switch tabs in
   between. To help, links to `/r/{id}` (same origin) drop `noopener` so
   the page keeps `window.opener`, and "Close tab" calls
   `window.opener?.focus()` before `window.close()`. Browsers may ignore
   focusing another tab, so this is not promised; a tab not opened from the
   list just closes.
8. **Menu actions are refactored to work by id** (task id / recording id)
   instead of reading a card element, so the page and the cards share one
   implementation (rename, tags, download, restart summary, apply prompt,
   archive, delete, share). In scope for vts-0ze3; the expanded cards must
   behave exactly as before.
9. **"Share"** opens the existing share-text dialog (summary, transcript, …
   through the system share), made card-independent by item 8, plus a
   **"Copy link"** entry for the page URL (useful to its owner on another
   device). Links for other people: vts-9rf5.

## Builder's calls already made (Victor may correct)

- **URL:** `/r/{id}`, `id` = recording id **or** task id (resolved like
  `/player/{id}` does today: task id first, then recording id). The page
  canonicalises the address to the recording id once known.
- **Old links:** `/player/{id}` redirects (302) to `/r/{id}`, keeping `?t=`;
  `?t=<seconds>` opens the transcript tab scrolled to and highlighting that
  sentence (same behaviour as the player today).
- **Without a speakers column** (no diarization): "Share" and "⋮" move into
  the title row (as on the phone); "About" becomes a tab.
- **Sticky mini-player on desktop** too, once the video scrolls out of view;
  audio-only recordings use the compact bar from the start.
- **One colour per speaker**, the same in the transcript, the speakers
  column and the player; assigned by speaker order in the recording, from a
  fixed palette of 8 tokens defined for both themes; "noise" and unknown
  voices use the neutral token.
- **Actions:** "Share" visible; the rest in "⋮" (rename, edit tags, download
  media, restart summary, apply a prompt, archive, delete) — the same
  actions and endpoints as today's task / library menus, reused, not
  rewritten. "Apply a prompt…" is a first-level entry, not hidden under
  "Restart summary → final only".
- **Results as documents:** summary and prompt-result tabs render through
  `VtsMarkdown` in the app's prose style (vts-p4s0 sizes). Transcript stays
  the player-core list; clean text and log stay preformatted text (log
  monospace).
- **Processing state:** a progress strip (step N of M, overall bar) above the
  media while the task runs; tabs whose content is not ready yet show a
  one-line "appears after …" message instead of being disabled; the voice
  action shows the number of unresolved voices and opens the existing voice
  resolution dialog.
- **"← Tasks" / "← Library"**: names the view the recording was opened
  from (passed in the link, e.g. `?from=library`), "Tasks" otherwise.
- **Remembered tab:** `localStorage` key per recording id, best effort
  (try/catch), falls back to the transcript; a prompt-result tab that no
  longer exists falls back too.
- **Entry points (until vts-6ybt):** the task card title and its "Open
  player" menu item, the library card title, and library search hits link to
  `/r/{id}` instead of `/player/{id}`, still in a new tab. Expanding a card
  in place keeps working unchanged in this change.
- **After delete / archive on the page:** delete closes the tab (falls back
  to the list); archive stays on the page, which then shows the recording
  without media.

## Layout sketch

```
Desktop (≥ 900px)
┌ app header ───────────────────── ← Tasks  [✕ Close] ┐
│ Title                                               │
│ status · 2:01:00 · 4 speakers · tags                │
├──────────────────────────────────────┬──────────────┤
│ [progress strip, while running]      │ Speakers     │
│ [Resolve voices (2), when waiting]   │ ● Anna   38% │
│ ┌ media ───────────────────────────┐ │ ● Boris  31% │
│ └──────────────────────────────────┘ │ About        │
│ Transcript | Clean | Summary | … |Log│ created, lang│
│ 01:12 Boris  Before we start, …      │ [Share] [⋮]  │
└──────────────────────────────────────┴──────────────┘
Phone: title → sticky mini-player → tabs (Transcript, Summary,
Speakers, About, …) → content.
No diarization: no right column; Share/⋮ in the title row; About is a tab.
```

## What is left to the builder

- The client view switch's exact shape (`/r/{id}` boots the page view
  instead of the list; no list state to restore, since the list lives in
  another tab), and where it hooks into `bootstrap()`.
- Shapes of the two backend additions (item 6), with tests, and keeping
  `as_user` (admin impersonation) working through `/r/` and the redirect.
- How `player_core.js` and `markdown.js` are served to the SPA (static copy,
  route, or moving them under `vts/static/` with the MCP view and the server
  player reading them from there) — whichever keeps a single source.
- Server route for `/r/{id}` (serve `index.html` with the same substitutions
  as `/`) and the `/player` redirect, with tests.
- How SSE events reach the page (subscribe to the app's existing stream and
  filter by task id), reusing the card's patch logic where it fits.
- Tests: Python for the routes/redirect; `tests/ui` scenarios for: opening
  a finished recording on the transcript, the remembered tab, `?t=` deep
  link, a running task filling in via SSE, the voice action, no-diarization
  layout, phone layout, both themes.
