// library.js — main views (Tasks / Library) and the library.
// Classic script: shares the global scope with the files index.html loads before it.

// ---------- Main views: Tasks and Library ----------
//
// Tasks are JOBS — they run, fail, get restarted. Recordings are what those
// jobs produced, and they outlive them. One list had to speak both vocabularies
// at once; two views let each show only what applies.
//
// The Library shows recordings as two-line rows (renderRecordingRow in
// list-rows.js, vts-6ybt). A row opens the recording page, which reads by
// recording and holds every action; the row itself acts on nothing.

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
const libraryOnlyNew = document.getElementById("library-only-new");

let libraryLoaded = false;
// Whose list the library holds or is loading: the `as_user` it was requested
// with (state.actingAs, "" for oneself), or null when nothing was requested
// since the last reset. refreshAll() compares it to tell a user switch from a
// boot that merely caught up with a load already under way.
let libraryScope = null;
let libraryItems = [];
function setLibraryItems(items) {
  libraryItems = items;
}
// Paged like the task list. Loading everything at once truncated at the
// server's 200-row cap without saying so, and got slower with every recording.
const libraryPaging = {
  pageSize: 30, loading: false, exhausted: false,
  // Cursors {ts, id} on (listed_at, id), the server's order. Paging by offset
  // shifted as soon as a recording was inserted on top, and the next page then
  // repeated a row (vts-lzad). head = top card, tail = last card.
  head: null, tail: null,
  // Recordings that entered the library above the head while the tab was
  // open, each with the lookup keys (run ids, its own id) that found it: the
  // "New recordings (N)" banner counts recordings, not the runs that spoke.
  newIds: new Map(),
  // Lookup keys whose recording is listed but older than the head. Listed order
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

// One recording gone: remove its row in place rather than rebuilding the list,
// which would lose the reader's place (the same reason the task list stopped
// reloading on a delete, 01e2f92).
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
  if (target === "library") {
    if (!libraryLoaded) void loadLibrary();
    else scheduleLibraryCatchUp();
  }
}

mainTabs.forEach((tab) => {
  tab.addEventListener("click", () => showMainView(tab.dataset.view || "tasks"));
});

function renderLibraryList(items) {
  if (!libraryList) return;
  libraryList.textContent = "";
  for (const item of items) {
    libraryList.appendChild(renderRecordingRow(item));
  }
  updateLibraryCount(items);
}

// The row of a run: the one its content came from, or the recording's newest
// run (a rerun in Processing, a failed one parked).
function findLibraryCardForTask(taskId) {
  if (!libraryList || !taskId) return null;
  const id = CSS.escape(String(taskId));
  return libraryList.querySelector(`[data-source-task-id="${id}"], [data-newest-run-id="${id}"]`);
}

function findLibraryCardForRecording(recordingId) {
  if (!libraryList || !recordingId) return null;
  return libraryList.querySelector(`[data-recording-id="${CSS.escape(String(recordingId))}"]`);
}

// Whether any Library filter narrows the list.
function libraryFiltersActive() {
  return Boolean(
    (libraryQ?.value || "").trim() || (libraryFrom?.value || "") || (libraryTo?.value || "")
    || tagFilterNames("library").length || personFilterIds("library").length
    || libraryOnlyNew?.checked
  );
}

function updateLibraryCount(items) {
  if (libraryEmptyState) {
    // Nothing is said under content-search results: the answer to that search
    // is the passages above, and "nothing here yet" beneath them contradicted
    // it. A filter that matched nothing is not an empty library either.
    const searching = libraryHits ? !libraryHits.hidden : false;
    const filteredNow = libraryFiltersActive();
    const key = filteredNow ? "library.no_matches" : "library.empty";
    libraryEmptyState.hidden = items.length > 0 || searching;
    libraryEmptyState.dataset.i18n = key;
    libraryEmptyState.textContent = t(key);
  }
  if (libraryCount) {
    // The server's total, which does not change as you scroll. The filters
    // run on the server, so under a filter it is how many recordings match —
    // the question a filter asks — not how many rows have been loaded.
    const shown = libraryPaging.total || items.length;
    libraryCount.textContent = String(shown);
    libraryCount.classList.toggle("hidden", !shown);
  }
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
  if (libraryOnlyNew?.checked) params.set("only_new", "true");
  return appendPersonParams(appendTagParams(params, "library"), "library");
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
  // With the stream open the fresh list misses nothing; otherwise it catches
  // up once the stream is back.
  if (eventStreamOpen()) libraryMissedEvents = false;
  await loadLibraryPage();
  scheduleLibraryCatchUp();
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
      for (const item of items) libraryList.appendChild(renderRecordingRow(item));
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
// status changes in a row), so the lookup is debounced per key and never runs
// twice at once for the same key; an event that lands during a lookup earns
// one more lookup afterwards, so the last state wins.
//
// A lookup is keyed by what the event names. A task_status event names the
// run's recording (vts-6ybt): the recording is looked up, so a run the row
// does not carry (a new rerun) repaints that row, and a run that is gone (a
// cancelled rerun) still finds it. Other events, and older payloads, name
// only the run: the server finds the recording of any of its runs.
const LIBRARY_LOOKUP_DEBOUNCE_MS = 500;
const libraryLookups = new Map(); // key -> { timer, inFlight, again, byRecording }

function libraryKeyAnnounced(key) {
  if (libraryPaging.newIds.has(key)) return true; // the recording itself
  for (const keys of libraryPaging.newIds.values()) if (keys.has(key)) return true;
  return false;
}

function libraryCardForKey(key, byRecording) {
  return byRecording ? findLibraryCardForRecording(key) : findLibraryCardForTask(key);
}

function scheduleLibraryLookup(taskId, recordingId = "") {
  // Never loaded: the first visit loads it fresh, nothing to announce against.
  // Restarting (filter change, refresh): page 1 will show whatever is there.
  if (!libraryLoaded || !libraryPaging.firstPageLoaded) return;
  const byRecording = Boolean(recordingId);
  const id = String((byRecording ? recordingId : taskId) || "");
  if (!id) return;
  // Already announced and waiting for a click: nothing new to learn.
  if (libraryKeyAnnounced(id)) return;
  // Known to be listed below the head, and not on screen (a card that paging
  // brought in since still takes its state updates).
  if (libraryPaging.olderIds.has(id) && !libraryCardForKey(id, byRecording)) return;
  let entry = libraryLookups.get(id);
  if (!entry) {
    entry = { timer: null, inFlight: false, again: false, byRecording };
    libraryLookups.set(id, entry);
  }
  if (entry.inFlight) {
    entry.again = true;
    return;
  }
  if (entry.timer) clearTimeout(entry.timer);
  entry.timer = setTimeout(() => void runLibraryLookup(id), LIBRARY_LOOKUP_DEBOUNCE_MS);
}

async function runLibraryLookup(key) {
  const entry = libraryLookups.get(key);
  if (!entry) return;
  entry.timer = null;
  entry.inFlight = true;
  const p = libraryPaging;
  const myEpoch = p.epoch;
  const byRecording = entry.byRecording;
  try {
    const params = libraryFilterParams(new URLSearchParams({
      [byRecording ? "recording_id" : "task_id"]: key, limit: "1",
    }));
    // A shown row is asked about without "Only new": a row opened since the
    // load stays until the next one, and its answer must not read as gone.
    if (libraryCardForKey(key, byRecording)) params.delete("only_new");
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
    // A run on neither of the row's attributes (an older run, a new rerun
    // named by an older payload) still belongs to a shown recording: its row
    // repaints, no second row is announced.
    const card = libraryCardForKey(key, byRecording) || (item ? findLibraryCardForRecording(item.id) : null);
    if (!item) {
      // Not listed yet (no text) or outside the filters: nothing to show. For
      // a shown row it may also mean the recording was deleted elsewhere (its
      // page, another tab, MCP) — or only this run was, and the recording
      // lives on under another. Its own read tells the two apart.
      if (card) await dropLibraryRowIfGone(card.dataset.recordingId, myEpoch);
      return;
    }
    if (card) {
      repaintLibraryCard(card, item);
      return;
    }
    // Re-checked after the await, like maybeFlagNewerTask: the recording may
    // have been pulled in by the banner click while this was in flight.
    if (libraryKeyAnnounced(key)) return;
    const recordingId = String(item.id);
    if (p.newIds.has(recordingId)) {
      // Announced already, found again through another run.
      p.newIds.get(recordingId).add(key);
    } else if (isNewerThan(item.listed_at, item.id, p.head)) {
      p.newIds.set(recordingId, new Set([key]));
      showNewRecordingsBanner();
    } else {
      p.olderIds.add(key);
    }
  } finally {
    // While in flight, scheduling only sets `again`, so no timer is pending:
    // drop the entry, and start over if events arrived meanwhile.
    libraryLookups.delete(key);
    if (entry.again) scheduleLibraryLookup(byRecording ? "" : key, byRecording ? key : "");
  }
}

// --- Catching up after a reconnect (vts-vf72) --------------------------------
// Events lost while the stream was down are not sent again. Once it is open
// and the library is visible, the shown rows are read again in place and what
// entered the library above them is announced by the banner; no row moves.
//
// Read only after the stream opened, so that nothing falls between the read
// and the first event, and not at all while the server drops every stream at
// once. A stream that keeps breaking later costs one catch-up per interval.
const LIBRARY_CATCH_UP_INTERVAL_MS = 10000;
let libraryMissedEvents = false;
let libraryCatchUpTimer = null;
let libraryCatchUpRunning = false;
let libraryCaughtUpAt = -Infinity;

function eventStreamOpen() {
  return state.eventSource?.readyState === 1; // EventSource.OPEN
}

// The stream broke: the library may be missing something from now on.
function noteLibraryMissedEvents() {
  libraryMissedEvents = true;
}

function libraryCatchUpDue() {
  // A first page still coming is waited for; one that failed is read again.
  const settled = libraryPaging.firstPageLoaded || !libraryPaging.loading;
  return libraryMissedEvents && eventStreamOpen()
    && libraryLoaded && settled && libraryScope === state.actingAs
    && document.getElementById("view-library")?.hidden === false;
}

// Asked whenever a condition may have become true: the stream opened, the
// library was shown or loaded, a catch-up ended.
function scheduleLibraryCatchUp() {
  if (!libraryCatchUpDue() || libraryCatchUpRunning || libraryCatchUpTimer) return;
  const wait = libraryCaughtUpAt + LIBRARY_CATCH_UP_INTERVAL_MS - performance.now();
  libraryCatchUpTimer = setTimeout(() => {
    libraryCatchUpTimer = null;
    if (libraryCatchUpDue()) void catchUpLibrary();
  }, Math.max(LIBRARY_LOOKUP_DEBOUNCE_MS, wait));
}

async function catchUpLibrary() {
  libraryCatchUpRunning = true;
  libraryMissedEvents = false; // a break from here on earns another catch-up
  libraryCaughtUpAt = performance.now();
  const myEpoch = libraryPaging.epoch;
  // A reset, or a user switch whose reset is still to come.
  const stale = () => myEpoch !== libraryPaging.epoch || libraryScope !== state.actingAs;
  try {
    await rereadLibraryRows(stale);
    if (stale()) return;
    // Nothing on screen to keep: the list loads again.
    if (!libraryItems.length) await loadLibrary();
    else await announceMissedRecordings(stale);
  } catch (err) {
    // Not caught up. The next reconnect or visit to the tab tries again.
    console.warn("catching up the library failed", err);
    if (!stale()) libraryMissedEvents = true;
    return;
  } finally {
    libraryCatchUpRunning = false;
  }
  scheduleLibraryCatchUp();
}

async function readLibraryItems(params) {
  const payload = await api(`/api/recordings?${params.toString()}`);
  if (!payload || !Array.isArray(payload.items)) throw new Error("not a list of recordings");
  return payload;
}

// The rows on screen, by id and without the filters: a row that no longer
// matches them stays until the next load, as it does on an event.
async function rereadLibraryRows(stale) {
  const { pageSize, epoch } = libraryPaging;
  const shown = libraryItems.slice();
  for (let at = 0; at < shown.length; at += pageSize) {
    const asked = shown.slice(at, at + pageSize);
    const params = new URLSearchParams({ limit: String(asked.length) });
    asked.forEach((r) => params.append("recording_id", String(r.id)));
    const { items } = await readLibraryItems(params);
    if (stale()) return;
    const fresh = new Map(items.map((r) => [String(r.id), r]));
    for (const old of asked) {
      const id = String(old.id);
      const item = fresh.get(id);
      if (!item) {
        await dropLibraryRowIfGone(id, epoch);
        if (stale()) return;
        continue;
      }
      // A row an event repainted since is newer than this answer; one that did
      // not change is left alone, with any text selected in it.
      const card = findLibraryCardForRecording(id);
      if (!card || !libraryItems.includes(old) || JSON.stringify(old) === JSON.stringify(item)) continue;
      repaintLibraryCard(card, item);
    }
  }
}

// What is listed above the top row, newest first: when a page cannot be read,
// the newest stay announced and the banner's loads, which go up from the top
// row, pass the unread ones on the way.
async function announceMissedRecordings(stale) {
  const p = libraryPaging;
  const { pageSize, head } = p;
  if (!head) return;
  const before = [...p.newIds.keys()];
  const found = new Set();
  let lowest = null;
  for (;;) {
    const params = libraryFilterParams(new URLSearchParams({
      limit: String(pageSize), order: "desc", after_ts: head.ts, after_id: head.id,
    }));
    if (lowest) {
      params.set("before_ts", lowest.ts);
      params.set("before_id", lowest.id);
    }
    const { items, total } = await readLibraryItems(params);
    if (stale()) return;
    if (Number.isFinite(total)) p.total = total;
    const known = new Set(libraryItems.map((r) => String(r.id)));
    const sizeBefore = found.size;
    for (const item of items) {
      const id = String(item.id);
      found.add(id);
      // Loaded by a click on the banner meanwhile, or announced already.
      if (!known.has(id) && !p.newIds.has(id)) p.newIds.set(id, new Set());
    }
    showNewRecordingsBanner();
    updateLibraryCount(libraryItems);
    lowest = libraryCursorOf(items[items.length - 1]);
    // The second half: a server that repeats rows must not keep this going.
    if (items.length < pageSize || found.size === sizeBefore || !lowest) break;
  }
  // Announced before the break and gone since.
  before.filter((id) => !found.has(id)).forEach((id) => p.newIds.delete(id));
  showNewRecordingsBanner();
}

// A row whose recording the server no longer has (404) leaves the list; any
// other answer, or a failure, keeps it until the next load.
async function dropLibraryRowIfGone(recordingId, epoch) {
  if (!recordingId) return;
  try {
    await api(`/api/recordings/${encodeURIComponent(recordingId)}`);
  } catch (err) {
    if (apiStatus(err) === 404 && epoch === libraryPaging.epoch) {
      dropLibraryCardForTask(recordingId);
    }
  }
}

// A shown row takes the fresh recording in place.
function repaintLibraryCard(card, item) {
  libraryItems = libraryItems.map((r) => (String(r.id) === String(item.id) ? item : r));
  paintRecordingRow(card, item);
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
  // What this load answers for; a recording announced later is not in it.
  const announced = [...p.newIds.keys()];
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
      p.newIds.delete(String(item.id));
      if (known.has(String(item.id))) continue;
      libraryItems.unshift(item);
      libraryList?.prepend(renderRecordingRow(item));
    }
    updateLibraryCursors();
    updateLibraryCount(libraryItems);
    // A full page may have more above it; a short one has brought everything
    // there was when it was asked for (vts-li5u).
    if (fetched.length < p.pageSize) announced.forEach((id) => p.newIds.delete(id));
    showNewRecordingsBanner();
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
  if (libraryClear) {
    libraryClear.classList.toggle("hidden", !libraryFiltersActive());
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
// Under "Only new" a row opened since stays until the next load: the list
// does not reshuffle under the user's hand.
libraryOnlyNew?.addEventListener("change", () => reloadLibraryFiltered(0));

// Content search as an explicit action. Enter still works, but nothing on
// screen said so — a button beside the field is what makes it discoverable.
librarySearchBtn?.addEventListener("click", () => {
  void searchLibraryContent();
});

libraryClear?.addEventListener("click", () => {
  if (libraryQ) libraryQ.value = "";
  if (libraryFrom) libraryFrom.value = "";
  if (libraryTo) libraryTo.value = "";
  if (libraryOnlyNew) libraryOnlyNew.checked = false;
  setTagFilter("library", [], "all");
  setPersonFilter("library", [], "all");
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
    libraryHitsSummary.textContent = t("library.search_no_match", { query });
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

