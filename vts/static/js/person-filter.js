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

/** Refresh peopleCache; a failed or odd answer keeps the previous one. True
 *  when the registry was read. */
async function loadPeople() {
  // An answer that was asked for another user is dropped (vts-kmkv).
  const gate = composerGate;
  try {
    const list = await api("/api/speakers");
    return gate === composerGate && setPeopleCache(list);
  } catch {
    return false;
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
  // On focus: somebody chosen may have been deleted or merged elsewhere. A new
  // name is the field's to paint: chips made anew each time would hold up the
  // keyboard at the first one.
  load: async () => {
    if (await loadPeople()) dropMissingPeople({ repaint: false }).forEach(reloadPersonFiltered);
  },
  freeText: false,
};

const personListFilter = createListFilter({
  scopes: personFilters, param: "person", segment: "people", labelKey: "people.label", vocab: PEOPLE_VOCAB,
});

function personFilterIds(scope) {
  return personListFilter.values(scope);
}

function setPersonFilter(scope, ids, match) {
  personListFilter.set(scope, ids, match);
}

function appendPersonParams(params, scope) {
  return personListFilter.appendParams(params, scope);
}

// Ids are one user's: a switch keeps none of them, whatever can be read after.
function clearPersonFilters() {
  setPersonFilter("tasks", [], "all");
  setPersonFilter("library", [], "all");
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
 *  names, without `repaint` only where one was dropped. Returns the scopes that
 *  lost one. */
function dropMissingPeople({ repaint = true } = {}) {
  if (!peopleLoadedOk) return [];
  return ["tasks", "library"].filter((scope) => {
    const ids = personFilterIds(scope);
    const kept = ids.filter((id) => PEOPLE_VOCAB.find(id));
    if (!repaint && kept.length === ids.length) return false;
    // Setting the field empties its input, and this may answer a focus while a
    // name is being typed.
    const input = personFilters[scope].field?.input;
    const typed = input?.value;
    setPersonFilter(scope, kept, personFilters[scope].match);
    if (input) input.value = typed;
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

personListFilter.build("tasks", "filter-people", () => onFilterChanged());
personListFilter.build("library", "library-people", () => reloadLibraryFiltered(0));
