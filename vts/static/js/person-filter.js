// person-filter.js — the people filter of the task list and the library.
// Classic script: shares the global scope with the files index.html loads before it.

// ---------- People filter (vts-tjn4) ----------
// The tag field over the voice registry: chips and suggestions show names, the
// filter holds person ids (two people may share a name). Who features a person
// is decided by the server alone; task payloads do not say.

// The registry as last read, [{id, name}].
let peopleCache = [];
// False until GET /api/speakers has answered with a list: only then does a
// missing id mean the person is gone.
let peopleLoadedOk = false;

const personFilters = {
  tasks: { field: null, match: "all" },
  library: { field: null, match: "all" },
};

function setPeopleCache(list) {
  if (!Array.isArray(list)) return false;
  peopleCache = list
    .filter((p) => p && p.id && typeof p.name === "string")
    .map((p) => ({ id: String(p.id), name: p.name }));
  peopleLoadedOk = true;
  return true;
}

// A new user context starts from nothing.
function resetPeople() {
  peopleCache = [];
  peopleLoadedOk = false;
}

/** Refresh peopleCache; a failed or odd answer keeps the previous one. */
async function loadPeople() {
  // An answer that was asked for another user is dropped (vts-kmkv).
  const gate = composerGate;
  try {
    const list = await api("/api/speakers");
    if (gate === composerGate) setPeopleCache(list);
  } catch {
    // keep the old list
  }
}

// For the user context: chosen ids need their names, and a check that they are
// still in this user's registry.
async function loadChosenPeople() {
  if (personFilterIds("tasks").length || personFilterIds("library").length) await loadPeople();
}

const personEntry = (person) => ({ value: person.id, label: person.name });

const PEOPLE_VOCAB = {
  entries: () => peopleCache.map(personEntry),
  find: (value) => {
    const person = peopleCache.find((p) => p.id === value);
    return person ? personEntry(person) : null;
  },
  load: () => loadPeople(),
  freeText: false,
};

function personFilterIds(scope) {
  const field = personFilters[scope].field;
  return field ? field.getNames() : [];
}

function personMatchSeg(scope) {
  return document.getElementById(scope === "tasks" ? "filter-people-match" : "library-people-match");
}

function syncPersonMatch(scope) {
  const seg = personMatchSeg(scope);
  if (!seg) return;
  seg.classList.toggle("hidden", personFilterIds(scope).length < 2);
  seg.querySelectorAll("button[data-match]").forEach((btn) => {
    const on = btn.dataset.match === personFilters[scope].match;
    btn.classList.toggle("active", on);
    btn.setAttribute("aria-pressed", String(on));
  });
}

// Sets the filter without firing its change (a restore, a reset, a repaint).
function setPersonFilter(scope, ids, match) {
  const f = personFilters[scope];
  f.match = match === "any" ? "any" : "all";
  if (f.field) f.field.setNames(ids);
  syncPersonMatch(scope);
}

/** The people filter as query params: one `person` per chosen id and, with two
 *  or more, `person_match`. */
function appendPersonParams(params, scope) {
  const ids = personFilterIds(scope);
  ids.forEach((id) => params.append("person", id));
  if (ids.length >= 2) params.set("person_match", personFilters[scope].match);
  return params;
}

/** Whether a task's recording passes the task list's people filter. The task
 *  payload cannot tell, so the server is asked, through the recordings list:
 *  voices are named after the transcript exists, which lists the recording. */
async function featuresChosenPeople(task) {
  if (!personFilterIds("tasks").length) return true;
  if (!task?.recording_id) return false;
  const params = new URLSearchParams({ recording_id: String(task.recording_id), limit: "1" });
  try {
    const body = await api(`/api/recordings?${appendPersonParams(params, "tasks").toString()}`);
    return Number(body?.total) > 0;
  } catch {
    return false;
  }
}

function reloadPersonFiltered(scope) {
  if (scope === "tasks") onFilterChanged();
  else reloadLibraryFiltered(0);
}

/** Drop chosen people who are not in the registry any more (deleted, or
 *  another user's after a switch) and repaint the rest under their current
 *  names. Returns the scopes that lost one. */
function dropMissingPeople() {
  if (!peopleLoadedOk) return [];
  return ["tasks", "library"].filter((scope) => {
    const ids = personFilterIds(scope);
    const kept = ids.filter((id) => PEOPLE_VOCAB.find(id));
    setPersonFilter(scope, kept, personFilters[scope].match);
    return kept.length !== ids.length;
  });
}

// After the user's context loaded; silent, the lists are about to load.
function prunePersonFilters() {
  dropMissingPeople();
  saveFilters();
  syncFilterChrome();
}

// The voice registry was re-read (opened, or after a change made in it).
function onPeopleListed(list) {
  if (setPeopleCache(list)) dropMissingPeople().forEach(reloadPersonFiltered);
}

// `sourceId` was merged into `targetId`: a filter naming either of them holds
// the target now, whose recordings are both people's.
function onPeopleMerged(sourceId, targetId) {
  for (const scope of ["tasks", "library"]) {
    const ids = personFilterIds(scope);
    if (!ids.includes(sourceId) && !ids.includes(targetId)) continue;
    setPersonFilter(scope, ids.map((id) => (id === sourceId ? targetId : id)), personFilters[scope].match);
    reloadPersonFiltered(scope);
  }
}

function buildPersonFilter(scope, hostId, onChange) {
  const host = document.getElementById(hostId);
  if (!host) return;
  const f = personFilters[scope];
  f.field = createTagField({
    container: host,
    allowCreate: false,
    vocab: PEOPLE_VOCAB,
    onChange: () => {
      syncPersonMatch(scope);
      onChange();
    },
  });
  for (const attr of ["data-i18n-placeholder", "data-i18n-aria-label"]) {
    f.field.input.setAttribute(attr, "people.label");
  }
  f.field.input.placeholder = t("people.label");
  f.field.input.setAttribute("aria-label", t("people.label"));
  personMatchSeg(scope)?.querySelectorAll("button[data-match]").forEach((btn) => {
    btn.addEventListener("click", () => {
      if (f.match === btn.dataset.match) return;
      f.match = btn.dataset.match;
      syncPersonMatch(scope);
      onChange();
    });
  });
  syncPersonMatch(scope);
}

buildPersonFilter("tasks", "filter-people", () => onFilterChanged());
buildPersonFilter("library", "library-people", () => reloadLibraryFiltered(0));
