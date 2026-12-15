// library.js — main views (Tasks / Library) and the library.
// Classic script: shares the global scope with the files index.html loads before it.

// ---------- Main views: Tasks and Library ----------
//
// Tasks are JOBS — they run, fail, get restarted. Recordings are what those
// jobs produced, and they outlive them. One list had to speak both vocabularies
// at once; two views let each show only what applies.
//
// The Library reuses renderTaskCard rather than growing a second card
// implementation. The card is marked `data-card-kind="recording"` and reads
// its content from /api/recordings/{id}/… (cardContentUrl), so it works after
// its task is gone; task-addressed actions use the recording's source_task_id.
// What belongs to a job (progress, status, log, restart, diarize) is hidden by
// that marker instead of being reimplemented.

const mainTabs = document.querySelectorAll(".main-tab");
const libraryList = document.getElementById("library-list");
const libraryCount = document.getElementById("library-count");
const libraryQ = document.getElementById("library-q");
const libraryHits = document.getElementById("library-hits");
const libraryHitsList = document.getElementById("library-hits-list");
const libraryHitsSummary = document.getElementById("library-hits-summary");
const libraryHitsClear = document.getElementById("library-hits-clear");
const libraryEmptyState = document.getElementById("library-empty-state");
const libraryRefreshBtn = document.getElementById("library-refresh-btn");
const librarySearchBtn = document.getElementById("library-search-btn");
const libraryFrom = document.getElementById("library-from");
const libraryTo = document.getElementById("library-to");
const libraryClear = document.getElementById("library-clear");

let libraryLoaded = false;
// Whose list the library holds or is loading: the `as_user` it was requested
// with (state.actingAs, "" for oneself), or null when nothing was requested
// since the last reset. refreshAll() compares it to tell a user switch from a
// boot that merely caught up with a load already under way.
let libraryScope = null;
let libraryItems = [];
// Paged like the task list. Loading everything at once truncated at the
// server's 200-row cap without saying so, and got slower with every recording.
const libraryPaging = {
  pageSize: 30, loading: false, exhausted: false,
  // Cursors {ts, id} on (listed_at, id), the server's order. Paging by offset
  // shifted as soon as a recording was inserted on top, and the next page then
  // repeated a row (vts-lzad). head = top card, tail = last card.
  head: null, tail: null,
  // Task ids whose recording entered the library above the head while the tab
  // was open: what the "New recordings (N)" banner counts.
  newIds: new Set(),
  // Task ids whose recording is listed but older than the head. Listed order
  // never changes (listed_at is set once), so such a task is never newer and
  // is not looked up again until the list restarts. Not-yet-listed tasks are
  // NOT cached: their first text can come with any later event.
  olderIds: new Set(),
  // Whether the current epoch's first page has arrived. Until it has, the list
  // has no head, "newer than nothing" is true for everything, and a lookup
  // would announce a recording page 1 is about to show.
  firstPageLoaded: false,
  // What the SERVER says the library holds. The count next to the heading was
  // showing how many rows were on screen, so it climbed as you scrolled — a
  // paging artefact reported as a number about your library.
  total: 0,
  // Bumped on every reset. A page requested for the previous user that lands
  // after a switch must be discarded, not appended to the new user's list —
  // the same guard the task list keeps.
  epoch: 0,
};

function resetLibraryState() {
  libraryPaging.epoch += 1;
  libraryPaging.loading = false;
  libraryPaging.exhausted = false;
  libraryPaging.total = 0;
  libraryItems = [];
  updateLibraryCursors();
  libraryLoaded = false;
  libraryScope = null;
  libraryPaging.firstPageLoaded = false;
  libraryPaging.olderIds.clear();
  clearNewRecordingsBanner();
  if (libraryList) libraryList.textContent = "";
  updateLibraryCount(libraryItems);
}

// One recording gone: remove its card in place rather than rebuilding the list,
// which would collapse whatever the user has open — the reason removeTask stopped
// reloading the task list (01e2f92).
function dropLibraryCardForTask(taskId) {
  const id = String(taskId);
  const before = libraryItems.length;
  libraryItems = libraryItems.filter(
    (r) => String(r.source_task_id || "") !== id && String(r.id) !== id,
  );
  const dropped = before - libraryItems.length;
  if (!dropped) return;
  const sel = `[data-source-task-id="${CSS.escape(id)}"], [data-recording-id="${CSS.escape(id)}"]`;
  libraryList?.querySelectorAll(sel).forEach((el) => el.remove());
  libraryPaging.total = Math.max(0, (libraryPaging.total || 0) - dropped);
  // Paging is by cursor, so a gone row shifts nothing; only the cursors move
  // if it was the top or last card.
  updateLibraryCursors();
  updateLibraryCount(libraryItems);
}

function showMainView(view) {
  const target = view === "library" ? "library" : "tasks";
  mainTabs.forEach((tab) => {
    const on = tab.dataset.view === target;
    tab.classList.toggle("active", on);
    tab.setAttribute("aria-selected", on ? "true" : "false");
  });
  const tasksView = document.getElementById("view-tasks");
  const libraryView = document.getElementById("view-library");
  if (tasksView) tasksView.hidden = target !== "tasks";
  if (libraryView) libraryView.hidden = target !== "library";
  try {
    localStorage.setItem("vts.mainView", target);
  } catch {
    // Private mode or blocked storage: the choice just does not persist.
  }
  if (target === "library" && !libraryLoaded) {
    void loadLibrary();
  }
}

mainTabs.forEach((tab) => {
  tab.addEventListener("click", () => showMainView(tab.dataset.view || "tasks"));
});

// A recording, shaped like the task the card expects. Only the fields
// createRuntime actually reads are supplied; everything job-shaped is left
// absent on purpose, so a card cannot show progress for something that is not
// running.
function recordingAsTask(recording) {
  return {
    // Task-addressed actions go through this id, the task's when there is
    // one; content and the player go through recording_id (vts-lzad).
    id: recording.source_task_id || recording.id,
    recording_id: recording.id,
    source_url: recording.source_url || "",
    source_title: displayNameFor(recording.title, recording.source_url),
    status: "completed",
    created_at: recording.created_at,
    updated_at: recording.updated_at,
    steps: [],
    // The card decides which tabs exist from these. A recording has whatever
    // its artifacts say it has — probed server-side, since archiving removes
    // the media while the transcript stays.
    transcript_path: recording.has_transcript ? "present" : null,
    // The processed transcript is its own artifact and its own tab; without
    // this the tab sat disabled even for recordings that have one.
    redacted_path: recording.has_redacted ? "present" : null,
    summary_path: recording.has_summary ? "present" : null,
    media_path: recording.has_media ? "present" : null,
    // A user prompt's result ("Memo") is a tab too. These are snapshotted onto
    // the recording, so they are here even when the task is long gone.
    options: {
      prompts: (recording.prompt_results || []).map((r) => ({ source: r.source, id: r.id })),
      prompt_results: recording.prompt_results || [],
    },
    capabilities: {},
    progress: {},
    stats: {},
    tags: recording.tags || [],
  };
}

function buildLibraryCard(item) {
  // renderTaskCard returns the card ELEMENT itself, so the marker goes on it
  // — not on something inside it.
  const root = renderTaskCard(recordingAsTask(item), { kind: "recording" });
  root.dataset.recordingId = String(item.id || "");
  root._recording = item;
  // A recording is not a task, and must not answer to a task's id: several
  // lookups key off data-task-id, and a library card carrying one made the
  // task list think it was already rendered. The id it needs for artifact
  // URLs lives on _runtime, which is unaffected.
  if (item.source_task_id) {
    root.dataset.sourceTaskId = String(item.source_task_id);
  }
  root.removeAttribute("data-task-id");
  if (!item.source_task_id) {
    // The task is gone. The content stays readable through the recording, but
    // nothing that acts on the task is offered.
    root.dataset.detached = "1";
  }
  applyLibraryMeta(root, item);
  return root;
}

function renderLibraryList(items) {
  if (!libraryList) return;
  libraryList.textContent = "";
  for (const item of items) {
    libraryList.appendChild(buildLibraryCard(item));
  }
  updateLibraryCount(items);
}

function findLibraryCardForTask(taskId) {
  if (!libraryList || !taskId) return null;
  return libraryList.querySelector(`[data-source-task-id="${CSS.escape(String(taskId))}"]`);
}

function updateLibraryCount(items) {
  if (libraryEmptyState) {
    // Nothing is said under content-search results: the answer to that search
    // is the passages above, and "nothing here yet" beneath them contradicted
    // it. A filter that matched nothing is not an empty library either.
    const searching = libraryHits ? !libraryHits.hidden : false;
    const filteredNow = Boolean(
      (libraryQ?.value || "").trim() || (libraryFrom?.value || "") || (libraryTo?.value || "")
      || tagFilterNames("library").length
    );
    const key = filteredNow ? "library.no_matches" : "library.empty";
    libraryEmptyState.hidden = items.length > 0 || searching;
    libraryEmptyState.dataset.i18n = key;
    libraryEmptyState.textContent = t(key);
  }
  if (libraryCount) {
    // Unfiltered: the library's size, which does not change as you scroll.
    // Filtered: how many rows match, since that is the question a filter asks —
    // and the filter runs over what has been loaded, so say so rather than
    // implying it searched everything.
    const filtered = Boolean(
      (libraryQ?.value || "").trim() || (libraryFrom?.value || "") || (libraryTo?.value || "")
      || tagFilterNames("library").length
    );
    const shown = filtered ? items.length : (libraryPaging.total || items.length);
    libraryCount.textContent = String(shown);
    libraryCount.classList.toggle("hidden", !shown);
  }
}

// Duration, language and what the recording still has — the facts a library
// row is scanned by, and the ones that survive the media being archived.
function applyLibraryMeta(root, item) {
  const holder = root.querySelector(".task-meta-row") || root.querySelector(".task-header-row");
  if (!holder) return;
  // Also the live repaint of a shown card (vts-lzad): replace, never stack.
  root.querySelectorAll(".library-meta").forEach((el) => el.remove());
  const meta = document.createElement("div");
  meta.className = "library-meta";
  const parts = [];
  if (typeof item.duration_sec === "number" && item.duration_sec > 0) {
    parts.push(formatDuration(item.duration_sec));
  }
  if (item.language) parts.push(String(item.language).toUpperCase());
  if (item.state === "processing") parts.push(t("library.state_processing"));
  else if (item.state === "incomplete") parts.push(t("library.state_incomplete"));
  if (!item.source_task_id) parts.push(t("library.detached"));
  meta.textContent = parts.join(" · ");
  if (parts.length) holder.appendChild(meta);
}

function updateLibrarySentinel() {
  const sentinel = document.getElementById("library-sentinel");
  if (!sentinel) return;
  const p = libraryPaging;
  sentinel.hidden = false;
  const spinner = sentinel.querySelector(".task-sentinel-spinner");
  if (spinner) spinner.hidden = !p.loading;
  const end = sentinel.querySelector(".task-sentinel-end");
  if (end) end.hidden = !p.exhausted || !libraryItems.length;
  const more = sentinel.querySelector("#library-load-more");
  // The button is the fallback for a list too short to scroll — with compact
  // cards that is ordinary, and then the observer never fires at all.
  if (more) more.hidden = p.exhausted || p.loading;
}

// The library's filters as query parameters. Every request that lists
// recordings sends them — the pages, the load-newer fetch and the per-task
// lookup — so a recording the filters exclude is neither shown nor announced.
function libraryFilterParams(params) {
  // Filters go to the SERVER. Filtering the loaded page instead answers
  // "not among the ones you have", which a user cannot tell apart from
  // "does not exist" — the recording they want may be on page 2.
  const needle = (libraryQ?.value || "").trim();
  const from = (libraryFrom?.value || "").trim();
  const to = (libraryTo?.value || "").trim();
  if (needle) params.set("q", needle);
  if (from) params.set("created_from", `${from}T00:00:00Z`);
  // Through the END of the "to" day: the input is a date, so a recording
  // made that afternoon must match rather than be cut off at midnight.
  if (to) params.set("created_to", `${to}T23:59:59Z`);
  return appendTagParams(params, "library");
}

// A recording's position in the library's order. null for one without a
// listed_at (a server that predates it): sending "undefined" as a cursor would
// be rejected, and no cursor at all is the honest fallback.
function libraryCursorOf(item) {
  if (!item || !item.listed_at) return null;
  return { ts: item.listed_at, id: String(item.id) };
}

function updateLibraryCursors() {
  libraryPaging.head = libraryCursorOf(libraryItems[0]);
  libraryPaging.tail = libraryCursorOf(libraryItems[libraryItems.length - 1]);
}

async function loadLibrary() {
  if (!libraryList) return;
  libraryScope = state.actingAs;
  const p = libraryPaging;
  // A new query (filter change, refresh) restarts the list, and must be able
  // to interrupt a page still in flight for the old one rather than be blocked
  // by it — the epoch bump makes that page's answer land nowhere, the same
  // ownership the task list's loadFirstPage keeps.
  p.epoch += 1;
  p.loading = false;
  p.exhausted = false;
  p.firstPageLoaded = false;
  p.olderIds.clear();
  libraryItems = [];
  updateLibraryCursors();
  clearNewRecordingsBanner();
  await loadLibraryPage();
}

async function loadLibraryPage() {
  const p = libraryPaging;
  if (p.loading || p.exhausted) return;
  const myEpoch = p.epoch;
  p.loading = true;
  updateLibrarySentinel();
  try {
    const firstPage = libraryItems.length === 0;
    if (!firstPage && !p.tail) {
      // No cursor to continue from (an item without listed_at): asking again
      // without one would return page 1 forever.
      p.exhausted = true;
      return;
    }
    const params = libraryFilterParams(new URLSearchParams({ limit: String(p.pageSize) }));
    if (!firstPage) {
      params.set("before_ts", p.tail.ts);
      params.set("before_id", p.tail.id);
    }
    const payload = await api(`/api/recordings?${params.toString()}`);
    if (myEpoch !== p.epoch) return; // the user switched while this was in flight
    const fetched = payload && Array.isArray(payload.items) ? payload.items : [];
    if (payload && Number.isFinite(payload.total)) {
      libraryPaging.total = payload.total;
    }
    // A recording prepended from the banner can come round again on a later
    // page only if the server's order disagrees with ours; never show it twice.
    const known = new Set(libraryItems.map((r) => String(r.id)));
    const items = fetched.filter((r) => !known.has(String(r.id)));
    libraryItems = libraryItems.concat(items);
    updateLibraryCursors();
    // A short page means the end. Comparing against the requested size rather
    // than a total keeps this correct if recordings are added while paging.
    // A page that brought nothing new ends it too, so a server that repeats
    // rows cannot keep the sentinel fetching forever.
    p.exhausted = fetched.length < p.pageSize || (!firstPage && items.length === 0);
    libraryLoaded = true;
    p.firstPageLoaded = true;
    if (firstPage) {
      applyLibraryFilter();
    } else {
      // Later pages are appended: rebuilding the list would collapse the
      // cards the user has open above.
      for (const item of items) libraryList.appendChild(buildLibraryCard(item));
      updateLibraryCount(libraryItems);
    }
  } catch {
    if (myEpoch !== p.epoch) return; // a failure from before the reset is not news
    // A failed load must not read as "you have nothing".
    if (libraryEmptyState && !libraryItems.length) {
      libraryEmptyState.dataset.i18n = "library.load_failed";
      libraryEmptyState.textContent = t("library.load_failed");
      libraryEmptyState.hidden = false;
    }
  } finally {
    // A stale call must not clear `loading` for the load that replaced it.
    if (myEpoch === p.epoch) {
      p.loading = false;
      updateLibrarySentinel();
    }
  }
}

// --- Live library (vts-lzad) ------------------------------------------------
// The library behaves like the task list: a recording that enters it while the
// tab is open is announced by a banner, and a shown recording repaints its
// state mark in place. There is no library event on the server: the task
// events are the signal, and the page asks for that task's recording.

function clearNewRecordingsBanner() {
  libraryPaging.newIds.clear();
  const b = document.getElementById("new-recordings-banner");
  if (b) b.hidden = true;
}

function showNewRecordingsBanner() {
  const b = document.getElementById("new-recordings-banner");
  const c = document.getElementById("new-recordings-count");
  if (!b) return;
  const n = libraryPaging.newIds.size;
  if (n === 0) { b.hidden = true; return; }
  if (c) c.textContent = `(${n})`;
  b.hidden = false;
}

// Task events come in bursts (a transcript segment every few seconds, several
// status changes in a row), so the lookup is debounced per task and never runs
// twice at once for the same task; an event that lands during a lookup earns
// one more lookup afterwards, so the last state wins.
const LIBRARY_LOOKUP_DEBOUNCE_MS = 500;
const libraryLookups = new Map(); // taskId -> { timer, inFlight, again }

function scheduleLibraryLookup(taskId) {
  // Never loaded: the first visit loads it fresh, nothing to announce against.
  // Restarting (filter change, refresh): page 1 will show whatever is there.
  if (!libraryLoaded || !libraryPaging.firstPageLoaded || !taskId) return;
  const id = String(taskId);
  // Already announced and waiting for a click: nothing new to learn.
  if (libraryPaging.newIds.has(id)) return;
  // Known to be listed below the head, and not on screen (a card that paging
  // brought in since still takes its state updates).
  if (libraryPaging.olderIds.has(id) && !findLibraryCardForTask(id)) return;
  let entry = libraryLookups.get(id);
  if (!entry) {
    entry = { timer: null, inFlight: false, again: false };
    libraryLookups.set(id, entry);
  }
  if (entry.inFlight) {
    entry.again = true;
    return;
  }
  if (entry.timer) clearTimeout(entry.timer);
  entry.timer = setTimeout(() => void runLibraryLookup(id), LIBRARY_LOOKUP_DEBOUNCE_MS);
}

async function runLibraryLookup(taskId) {
  const entry = libraryLookups.get(taskId);
  if (!entry) return;
  entry.timer = null;
  entry.inFlight = true;
  const p = libraryPaging;
  const myEpoch = p.epoch;
  try {
    const params = libraryFilterParams(new URLSearchParams({ task_id: taskId, limit: "1" }));
    let payload;
    try {
      payload = await api(`/api/recordings?${params.toString()}`);
    } catch {
      return;
    }
    // A reset (filter change, refresh, user switch) while this was in flight:
    // the answer describes a list that is no longer on screen.
    if (myEpoch !== p.epoch || !libraryLoaded || !p.firstPageLoaded) return;
    const item = payload && Array.isArray(payload.items) ? payload.items[0] : null;
    if (!item) return; // not listed (no text yet) or outside the filters
    const card = findLibraryCardForTask(taskId);
    if (card) {
      repaintLibraryCard(card, item);
      return;
    }
    // Re-checked after the await, like maybeFlagNewerTask: the recording may
    // have been pulled in by the banner click while this was in flight.
    if (p.newIds.has(taskId)) return;
    if (isNewerThan(item.listed_at, item.id, p.head)) {
      p.newIds.add(taskId);
      showNewRecordingsBanner();
    } else {
      p.olderIds.add(taskId);
    }
  } finally {
    // While in flight, scheduling only sets `again`, so no timer is pending:
    // drop the entry, and start over if events arrived meanwhile.
    libraryLookups.delete(taskId);
    if (entry.again) scheduleLibraryLookup(taskId);
  }
}

// A shown card takes the fresh recording without being rebuilt: rebuilding
// would collapse an open card and lose its tab and scroll.
function repaintLibraryCard(card, item) {
  card._recording = item;
  libraryItems = libraryItems.map((r) => (String(r.id) === String(item.id) ? item : r));
  applyLibraryMeta(card, item);
  if (card._runtime) card._runtime.tags = tagList(item.tags);
  renderTaskTags(card);
}

// Banner click: what entered the library above the top card, newest on top,
// inserted card by card so the ones already there (and whatever is open in
// them) stay as they are. Then scrolls to the top like the task list's
// loadNewer, so what was asked for is in view; loaded pages stay loaded.
async function loadNewerRecordings() {
  const p = libraryPaging;
  if (p.loading) return;
  if (!p.head) {
    // Nothing loaded to keep: an empty library just loads.
    await loadLibrary();
    return;
  }
  const myEpoch = p.epoch;
  p.loading = true;
  try {
    const params = libraryFilterParams(new URLSearchParams({
      limit: String(p.pageSize),
      order: "asc",
      after_ts: p.head.ts,
      after_id: p.head.id,
    }));
    let payload;
    try {
      payload = await api(`/api/recordings?${params.toString()}`);
    } catch {
      return;
    }
    if (myEpoch !== p.epoch) return;
    const fetched = payload && Array.isArray(payload.items) ? payload.items : [];
    if (Number.isFinite(payload?.total)) p.total = payload.total;
    const known = new Set(libraryItems.map((r) => String(r.id)));
    // Ascending from the server: each one goes on top of the previous.
    for (const item of fetched) {
      p.newIds.delete(String(item.source_task_id || item.id));
      if (known.has(String(item.id))) continue;
      libraryItems.unshift(item);
      libraryList?.prepend(buildLibraryCard(item));
    }
    updateLibraryCursors();
    updateLibraryCount(libraryItems);
    // A full page may have more above it; a short one has brought everything.
    if (fetched.length < p.pageSize) {
      clearNewRecordingsBanner();
    } else {
      showNewRecordingsBanner();
    }
    window.scrollTo({ top: 0, behavior: "smooth" });
  } finally {
    if (myEpoch === p.epoch) {
      p.loading = false;
      updateLibrarySentinel();
    }
  }
}

document.getElementById("new-recordings-banner")
  ?.addEventListener("click", () => void loadNewerRecordings());

// Typing filters by name. It is deliberately not the content search: that one
// costs an embedding round-trip, so it waits for Enter.
function applyLibraryFilter() {
  // The rows now arrive already filtered, so this only renders them and
  // reflects whether a filter is active. Re-filtering here would reintroduce
  // the bug it used to cause: the client can only ever see loaded pages.
  const needle = (libraryQ?.value || "").trim();
  const from = (libraryFrom?.value || "").trim();
  const to = (libraryTo?.value || "").trim();
  if (libraryClear) {
    libraryClear.classList.toggle("hidden", !needle && !from && !to && !tagFilterNames("library").length);
  }
  renderLibraryList(libraryItems);
}

// Changing a filter changes the QUERY, so the list restarts from offset 0
// rather than being narrowed in place. Debounced: without it every keystroke
// is a round trip, and the answers can arrive out of order.
let libraryFilterTimer = null;
function reloadLibraryFiltered(delay = 250) {
  if (libraryFilterTimer) clearTimeout(libraryFilterTimer);
  libraryFilterTimer = setTimeout(() => {
    libraryFilterTimer = null;
    loadLibrary();
  }, delay);
}

libraryQ?.addEventListener("input", () => {
  // Debounced, because the name filter is now a server round trip.
  reloadLibraryFiltered();
});

libraryQ?.addEventListener("keydown", (event) => {
  if (event.key === "Enter") {
    event.preventDefault();
    void searchLibraryContent();
  }
});

libraryFrom?.addEventListener("change", () => reloadLibraryFiltered(0));
libraryTo?.addEventListener("change", () => reloadLibraryFiltered(0));

// Content search as an explicit action. Enter still works, but nothing on
// screen said so — a button beside the field is what makes it discoverable.
librarySearchBtn?.addEventListener("click", () => {
  void searchLibraryContent();
});

libraryClear?.addEventListener("click", () => {
  if (libraryQ) libraryQ.value = "";
  if (libraryFrom) libraryFrom.value = "";
  if (libraryTo) libraryTo.value = "";
  setTagFilter("library", [], "all");
  if (libraryHits) libraryHits.hidden = true;
  reloadLibraryFiltered(0);
});

libraryRefreshBtn?.addEventListener("click", () => {
  libraryLoaded = false;
  void loadLibrary();
});

libraryHitsClear?.addEventListener("click", () => {
  if (libraryHits) libraryHits.hidden = true;
  if (libraryQ) libraryQ.value = "";
  reloadLibraryFiltered(0);
});

// Semantic search over what was SAID. Returns passages, and an empty result is
// an answer — the corpus does not cover the question — so it is stated rather
// than left as a blank area.
async function searchLibraryContent() {
  const query = (libraryQ?.value || "").trim();
  if (!query || !libraryHits) return;
  libraryHits.hidden = false;
  updateLibraryCount(libraryItems);
  if (libraryHitsSummary) libraryHitsSummary.textContent = t("library.searching");
  if (libraryHitsList) libraryHitsList.textContent = "";
  try {
    const payload = await api(`/api/search?q=${encodeURIComponent(query)}&limit=20`);
    const hits = payload && Array.isArray(payload.hits) ? payload.hits : [];
    renderLibraryHits(query, hits);
  } catch {
    if (libraryHitsSummary) libraryHitsSummary.textContent = t("library.search_failed");
  }
}

// The passage around a hit, as timed lines. Rendered from the RECORDING's
// transcript, so it works whether or not the task still exists.
function renderHitContext(container, payload, hit) {
  container.textContent = "";
  const entries = payload && Array.isArray(payload.entries) ? payload.entries : [];
  if (!entries.length) {
    container.textContent = t("library.context_empty");
    return;
  }
  for (const entry of entries) {
    const line = document.createElement("p");
    line.className = "library-context-line";
    // The hit's own line is marked, so the quote is findable in its context
    // rather than the reader having to scan for it.
    const isHit = typeof hit.start_sec === "number"
      && entry.start_sec <= hit.start_sec + 0.01
      && entry.end_sec >= hit.start_sec - 0.01;
    if (isHit) line.classList.add("is-hit");

    const time = document.createElement("span");
    time.className = "library-context-time";
    time.textContent = formatDuration(entry.start_sec || 0);
    line.append(time);

    if (entry.speaker) {
      const who = document.createElement("span");
      who.className = "library-context-speaker";
      who.textContent = entry.speaker;
      line.append(who);
    }
    const text = document.createElement("span");
    text.textContent = entry.text || "";
    line.append(text);
    container.append(line);
  }
}

function renderLibraryHits(query, hits) {
  if (!libraryHitsList || !libraryHitsSummary) return;
  libraryHitsList.textContent = "";
  if (!hits.length) {
    // Not a failure: the recordings do not cover this.
    libraryHitsSummary.textContent = t("library.no_matches", { query });
    return;
  }
  libraryHitsSummary.textContent = t("library.matches", { count: hits.length, query });
  for (const hit of hits) {
    const row = document.createElement("div");
    row.className = "library-hit";

    const head = document.createElement("div");
    head.className = "library-hit-head";
    const title = document.createElement("span");
    title.className = "library-hit-title";
    title.textContent = hit.title || t("library.no_title");
    head.append(title);

    const when = document.createElement("span");
    when.className = "library-hit-time";
    when.textContent = formatDuration(hit.start_sec || 0);
    head.append(when);
    row.append(head);

    const text = document.createElement("p");
    text.className = "library-hit-text";
    text.textContent = hit.text || "";
    row.append(text);

    // Expand the passage IN PLACE, from the recording. Linking only to the
    // old task-addressed player was the obvious move and the wrong one: it 404'd once
    // the task was deleted, which made a library result depend on a job that
    // may be long gone. The transcript belongs to the recording, so that is
    // where it is read from.
    // Icon buttons rather than two differently-shaped text links: they are two
    // ways of following the same hit, so they belong in one row of equals.
    const actions = document.createElement("div");
    actions.className = "library-hit-actions";

    const expand = document.createElement("button");
    expand.type = "button";
    expand.className = "icon-btn ghost library-hit-expand";
    expand.title = t("library.show_context");
    expand.setAttribute("aria-label", t("library.show_context"));
    expand.innerHTML =
      '<svg viewBox="0 0 24 24" aria-hidden="true">' +
      '<path d="M4 6h16M4 12h10M4 18h13" /><path d="M17 15l3 3-3 3" /></svg>';
    const context = document.createElement("div");
    context.className = "library-hit-context";
    context.hidden = true;
    expand.addEventListener("click", async () => {
      if (!context.hidden) {
        context.hidden = true;
        expand.title = t("library.show_context");
        expand.setAttribute("aria-label", t("library.show_context"));
        expand.classList.remove("active");
        return;
      }
      expand.title = t("library.loading_context");
      try {
        const payload = await api(
          `/api/recordings/${encodeURIComponent(hit.recording_id)}/transcript` +
          `?around_sec=${encodeURIComponent(String(hit.start_sec || 0))}&window_sec=45`
        );
        renderHitContext(context, payload, hit);
        context.hidden = false;
        expand.title = t("library.hide_context");
        expand.setAttribute("aria-label", t("library.hide_context"));
        expand.classList.add("active");
      } catch {
        context.textContent = t("library.context_failed");
        context.hidden = false;
        expand.title = t("library.show_context");
      }
    });
    actions.append(expand);
    // Watching the moment sits beside the expander. The recording page is
    // opened by the RECORDING (vts-lzad): it plays the media while there is
    // some and shows the transcript with the cited sentence marked either
    // way, so the link never dies. from=library makes its way back name the
    // Library (vts-0ze3).
    if (hit.recording_id) {
      const link = document.createElement("a");
      link.className = "icon-btn ghost library-hit-link";
      // The hit's own start, to the millisecond: the page marks the last
      // sentence starting at or before ?t=, so a start floored to the second
      // named the sentence before the hit (vts-f7cz).
      const at = Math.round((Number(hit.start_sec) || 0) * 1000) / 1000;
      link.href = buildPath(
        `/r/${encodeURIComponent(hit.recording_id)}?t=${encodeURIComponent(String(at))}&from=library`
      );
      // A new tab, like every other recording link in the app: following a
      // citation should not throw away the search you ran to find it. The tab
      // keeps window.opener for the page's "Close tab".
      link.target = "_blank";
      link.rel = "opener";
      link.title = t("tasks.open_recording");
      link.setAttribute("aria-label", t("tasks.open_recording"));
      link.innerHTML =
        '<svg viewBox="0 0 24 24" aria-hidden="true">' +
        '<path d="M8 5v14l11-7z" /></svg>';
      actions.append(link);
    }
    row.append(actions, context);
    libraryHitsList.append(row);
  }
}

// Not on a recording page: it shows no list, and showing the library would
// load it.
try {
  const saved = localStorage.getItem("vts.mainView");
  if (saved === "library" && !recordPageId()) showMainView("library");
} catch {
  // No stored preference; Tasks stays the default.
}

