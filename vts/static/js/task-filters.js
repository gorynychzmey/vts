// task-filters.js — task list filters.
// Classic script: shares the global scope with the files index.html loads before it.

// Task list filters — name / date / type (vts-rhx, VOS-84b)
//
// The filters narrow the same server-side cursor query the list already pages
// over, so filtering and infinite scroll compose: changing a filter resets
// paging (via the existing epoch mechanism) and every subsequent page carries
// the same filters.
//
// Kept in sessionStorage, not localStorage: a filter should survive a page
// reload (Victor, 2026-08-04) but a fresh tab must start unfiltered, so a
// half-empty list is never a mystery left over from days ago.
// ---------------------------------------------------------------------------

function currentFilters() {
  return {
    q: (filterInputs.q?.value || "").trim(),
    source_type: filterInputs.type?.value || "",
    created_from: filterInputs.from?.value || "",
    created_to: filterInputs.to?.value || "",
    tags: tagFilterNames("tasks"),
    tag_match: tagFilters.tasks.match,
    persons: personFilterIds("tasks"),
    person_match: personFilters.tasks.match,
  };
}

// A match mode alone narrows nothing, so it does not count (the server agrees).
function hasActiveFilters() {
  const f = currentFilters();
  return Boolean(
    f.q || f.source_type || f.created_from || f.created_to || f.tags.length || f.persons.length
  );
}

/** The moments the date filters stand for, "" for one that is not set.
 *
 * A <input type="date"> yields "YYYY-MM-DD". `to` is pushed to the END of that
 * day, otherwise picking the same day for both bounds matches only tasks
 * created exactly at midnight — which reads as "the filter is broken". The day
 * is a UTC one, as in the Library. Both the list query and taskMatchesFilters()
 * go by these, so the banner announces only what the list will hold (vts-i340).
 */
function filterDayBounds(f) {
  return {
    from: f.created_from ? `${f.created_from}T00:00:00Z` : "",
    to: f.created_to ? `${f.created_to}T23:59:59Z` : "",
  };
}

const tasksCountEl = document.getElementById("tasks-count");

/** Total matching the current filters (all tasks when none are set).
 *
 *  Cannot be derived from the rendered list: it is paginated, so counting cards
 *  would show one page's worth and creep upward as the user scrolls. The count
 *  comes from the server with the SAME filter params the list used
 *  (appendFilterParams), so the two cannot disagree.
 *
 *  `epoch` is the paging epoch at request time; a response that arrives after
 *  the filters changed again is dropped rather than shown against the new list.
 */
let tasksCountSeq = 0;

async function refreshTasksCount(epoch) {
  if (!tasksCountEl) return;
  // Only the newest request may write the pill: an older answer arriving last
  // would show a stale total.
  const seq = ++tasksCountSeq;
  try {
    const params = appendFilterParams(new URLSearchParams());
    const body = await api(`/api/tasks/count?${params.toString()}`);
    if (seq !== tasksCountSeq) return;
    if (epoch !== undefined && epoch !== state.taskPaging.epoch) return;
    const total = Number(body && body.total);
    if (!Number.isFinite(total)) {
      tasksCountEl.classList.add("hidden");
      return;
    }
    tasksCountEl.textContent = String(total);
    tasksCountEl.classList.remove("hidden");
  } catch (err) {
    // A failed count must not look like "you have 0 tasks": hide the pip and
    // leave the list, which is the real content, speaking for itself.
    if (seq !== tasksCountSeq) return;
    console.error("Failed to load task count", err);
    tasksCountEl.classList.add("hidden");
  }
}

/** Append the active filters to a task-list query. */
function appendFilterParams(params) {
  // The task list is the Processing tab: only runs still being processed.
  params.set("view", "processing");
  const f = currentFilters();
  if (f.q) params.set("q", f.q);
  if (f.source_type) params.set("source_type", f.source_type);
  const day = filterDayBounds(f);
  if (day.from) params.set("created_from", day.from);
  if (day.to) params.set("created_to", day.to);
  return appendPersonParams(appendTagParams(params, "tasks"), "tasks");
}

function saveFilters() {
  try {
    if (!hasActiveFilters()) {
      window.sessionStorage.removeItem(FILTERS_STORAGE_KEY);
    } else {
      // The chosen people are the viewed user's: saved with whose they are.
      const saved = { ...currentFilters(), persons_of: state.actingAs };
      window.sessionStorage.setItem(FILTERS_STORAGE_KEY, JSON.stringify(saved));
    }
  } catch {
    // Private mode / storage disabled: filtering still works, it just does
    // not survive a reload. Never break the list over this.
  }
}

function restoreFilters() {
  let saved = null;
  try {
    saved = JSON.parse(window.sessionStorage.getItem(FILTERS_STORAGE_KEY) || "null");
  } catch {
    saved = null;
  }
  if (saved && typeof saved === "object") {
    if (filterInputs.q) filterInputs.q.value = saved.q || "";
    if (filterInputs.type) filterInputs.type.value = saved.source_type || "";
    if (filterInputs.from) filterInputs.from.value = saved.created_from || "";
    if (filterInputs.to) filterInputs.to.value = saved.created_to || "";
    // Names only for now; pruneTagFilters() checks them once the tags load.
    setTagFilter(
      "tasks",
      Array.isArray(saved.tags) ? saved.tags.filter((n) => typeof n === "string") : [],
      saved.tag_match
    );
    // Ids; prunePersonFilters() checks them once the registry loads.
    setPersonFilter(
      "tasks",
      Array.isArray(saved.persons) && saved.persons_of === state.actingAs
        ? saved.persons.filter((id) => typeof id === "string") : [],
      saved.person_match
    );
    // Same reason as the clear button: a restored filter has to show up on the
    // segmented skin, and .value assignment fires no event.
    renderFilterTypeSegments();
  }
  syncFilterChrome();
}

function syncFilterChrome() {
  const clearBtn = document.getElementById("filter-clear");
  if (clearBtn) clearBtn.classList.toggle("hidden", !hasActiveFilters());
}

/** Show "nothing matches" only when a filter is what emptied the list —
 *  an empty Processing list is not a filtering problem. */
function updateEmptyState() {
  const empty = document.getElementById("task-empty");
  if (!empty) return;
  const noCards = !taskList.querySelector(".task");
  // Two different empties. A filter that matched nothing says so; a list with
  // nothing being processed says so and points to the Library — it used to
  // see only the paging footer, "no more tasks", under nothing.
  let key = "";
  if (noCards && hasActiveFilters()) key = "filters.no_matches";
  else if (noCards && state.taskPaging?.exhausted) key = "processing.empty";
  empty.hidden = !key;
  if (key) {
    // Through data-i18n, so a locale switch re-renders the right sentence.
    empty.dataset.i18n = key;
    empty.textContent = t(key);
  }
}

/** Does this task belong in the list as currently filtered?
 *
 * SSE delivers events for EVERY task of the user, so without this a task
 * excluded by the filter would pop into a filtered list on its next update.
 * Mirrors the server's predicates; the server stays the authority for what a
 * page contains.
 *
 * The task does not say whom its recording features. With people chosen the
 * answer is no, unless the caller has asked the server (`peopleChecked`).
 */
function taskMatchesFilters(task, { peopleChecked = false } = {}) {
  const f = currentFilters();
  if (f.persons.length && !peopleChecked) return false;
  if (f.source_type) {
    const isFile = String(task.source_url || "").startsWith("file://");
    if (f.source_type === "file" && !isFile) return false;
    if (f.source_type === "url" && isFile) return false;
  }
  if (f.q) {
    const needle = f.q.toLowerCase();
    const has = (text) => String(text || "").toLowerCase().includes(needle);
    if (!has(task.source_title) && !has(task.source_url)) return false;
  }
  if (task.created_at) {
    const created = new Date(task.created_at);
    const day = filterDayBounds(f);
    if (day.from && created < new Date(day.from)) return false;
    if (day.to && created > new Date(day.to)) return false;
  }
  if (f.tags.length) {
    const have = new Set(tagList(task.tags).map((tag) => tagKey(tag.name)));
    const want = f.tags.map(tagKey);
    const hit = f.tags.length >= 2 && f.tag_match === "any"
      ? want.some((key) => have.has(key))
      : want.every((key) => have.has(key));
    if (!hit) return false;
  }
  return true;
}

let filterDebounceTimer = null;

function applyFilters() {
  saveFilters();
  syncFilterChrome();
  // loadFirstPage() bumps the epoch, which discards any page fetch already in
  // flight for the previous filter set — reusing that instead of inventing a
  // second reset path.
  void loadFirstPage();
}

function onFilterChanged({ debounce = false } = {}) {
  if (filterDebounceTimer) window.clearTimeout(filterDebounceTimer);
  if (!debounce) {
    applyFilters();
    return;
  }
  // Typing must not fire a request per keystroke.
  filterDebounceTimer = window.setTimeout(applyFilters, 300);
}

// Segmented source-type filter: a skin over the hidden #filter-type <select>.
// Buttons are built FROM the select's options, so the labels follow
// applyI18nToPage() (each option carries its own data-i18n) and a new option
// needs no change here. The select keeps being the source of truth — writing to
// it and dispatching `change` is exactly what the native control did.
const filterTypeSeg = document.getElementById("filter-type-seg");

function renderFilterTypeSegments() {
  const select = filterInputs.type;
  if (!select || !filterTypeSeg) return;
  filterTypeSeg.textContent = "";
  for (const option of Array.from(select.options)) {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.textContent = option.textContent;
    btn.dataset.value = option.value;
    const active = option.value === select.value;
    btn.className = active ? "active" : "";
    btn.setAttribute("aria-pressed", String(active));
    btn.addEventListener("click", () => {
      if (select.value === option.value) return;
      select.value = option.value;
      // Programmatic .value does NOT fire change, so dispatch it: every filter
      // path (fetch, persistence, URL state) hangs off that event.
      select.dispatchEvent(new Event("change", { bubbles: true }));
    });
    filterTypeSeg.appendChild(btn);
  }
}

// Keep the buttons in step whenever the select moves for any other reason:
// restore-from-storage, the clear button, or a future programmatic filter.
filterInputs.type?.addEventListener("change", renderFilterTypeSegments);

filterInputs.q?.addEventListener("input", () => onFilterChanged({ debounce: true }));
filterInputs.type?.addEventListener("change", () => onFilterChanged());
filterInputs.from?.addEventListener("change", () => onFilterChanged());
filterInputs.to?.addEventListener("change", () => onFilterChanged());

document.getElementById("filter-clear")?.addEventListener("click", () => {
  if (filterInputs.q) filterInputs.q.value = "";
  if (filterInputs.type) filterInputs.type.value = "";
  if (filterInputs.from) filterInputs.from.value = "";
  if (filterInputs.to) filterInputs.to.value = "";
  setTagFilter("tasks", [], "all");
  setPersonFilter("tasks", [], "all");
  // Assigning .value does not fire `change`, so the segmented skin would keep
  // showing the cleared filter as active.
  renderFilterTypeSegments();
  onFilterChanged();
});

