// tags.js — tags: cache, chips, filters, editing on cards.
// Classic script: shares the global scope with the files index.html loads before it.

// ---------- Tags (vts-qwcj) ----------

// The display form the server stores: trimmed, inner whitespace collapsed.
function normalizeTagName(name) {
  return String(name || "").normalize("NFC").trim().replace(/\s+/g, " ");
}

// Client-side stand-in for the server's name_key (normalised + casefold). JS
// has no casefold, so this is an approximation used only to dedupe chips and
// to tell existing tags from new ones; the server decides what is the same tag.
function tagKey(name) {
  return normalizeTagName(name).toLowerCase();
}

// In code points, as the server counts (MAX_TAG_NAME_LENGTH).
const TAG_NAME_MAX = 64;

// Keep `input` to TAG_NAME_MAX characters, as maxlength would. That counts
// UTF-16 units, in which an emoji is two (vts-1qvg). What does not fit goes
// from the text just put in, before the caret, not from the end.
function limitTagInput(input) {
  const cut = (event) => {
    if (event.isComposing) return;
    const over = Array.from(input.value).length - TAG_NAME_MAX;
    if (over <= 0) return;
    const caret = input.selectionStart ?? input.value.length;
    const before = Array.from(input.value.slice(0, caret)).slice(0, -over).join("");
    input.value = before + input.value.slice(caret);
    input.setSelectionRange(before.length, before.length);
  };
  input.addEventListener("input", cut);
  input.addEventListener("compositionend", cut);
}

/** Refresh tagsCache. Suggestions are a convenience, so a failed or odd answer
 *  keeps the previous list instead of reporting anything. */
async function loadTags() {
  // An answer that was asked for another user is dropped (vts-kmkv).
  const gate = composerGate;
  try {
    const list = await api("/api/tags");
    if (gate !== composerGate) return tagsCache;
    if (Array.isArray(list)) {
      setTagsCache(list.filter((tag) => tag && tag.id && typeof tag.name === "string"));
      setTagsLoadedOk(true);
    }
  } catch {
    // keep the old list
  }
  return tagsCache;
}

function findCachedTag(name) {
  const key = tagKey(name);
  return tagsCache.find((tag) => tagKey(tag.name) === key) || null;
}

// A preset stores tag ids so a rename follows; the field works in names. An id
// the cache does not know (deleted meanwhile) is skipped.
function tagNamesForIds(ids) {
  if (!Array.isArray(ids)) return [];
  return ids
    .map((id) => tagsCache.find((tag) => String(tag.id) === String(id)))
    .filter(Boolean)
    .map((tag) => tag.name);
}

/** Ids for `names`, creating the tags that do not exist yet. A 409 means the
 *  tag was created elsewhere since the cache was read: its body carries that
 *  tag, which is used as it is. Any other failure is thrown to the caller. */
async function tagIdsForNames(names) {
  const ids = [];
  for (const name of names) {
    let tag = findCachedTag(name);
    if (!tag) {
      try {
        const made = await api("/api/tags", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ name }),
        });
        if (made && made.id) {
          tag = { id: made.id, name: made.name || name, count: 0 };
          setTagsCache([...tagsCache, tag]);
        }
      } catch (err) {
        if (apiStatus(err) !== 409) throw err;
        // The 409 body names the tag in the way; no second lookup by name.
        const existing = apiErrorBody(err).tag;
        if (!existing || !existing.id) throw err;
        tag = { id: existing.id, name: existing.name || name, count: 0 };
        setTagsCache([...tagsCache, tag]);
      }
    }
    if (tag && tag.id && !ids.includes(String(tag.id))) ids.push(String(tag.id));
  }
  return ids;
}

// [{id, name}] from a server answer, tolerating rows written before tags existed.
function tagList(value) {
  return Array.isArray(value)
    ? value
      .filter((tag) => tag && typeof tag.name === "string")
      .map((tag) => ({ id: String(tag.id || ""), name: tag.name }))
    : [];
}

/** One chip. With `onRemove` it gets a × button; a chip for a name that is
 *  not an existing tag says so (`tag-chip--new` plus a "new" mark). */
function buildTagChip(name, { isNew = false, onRemove = null } = {}) {
  const chip = document.createElement("span");
  chip.className = isNew ? "tag-chip tag-chip--new" : "tag-chip";
  const label = document.createElement("span");
  label.className = "tag-chip-label";
  label.textContent = name;
  chip.appendChild(label);
  if (isNew) {
    const mark = document.createElement("span");
    mark.className = "tag-chip-mark";
    mark.setAttribute("data-i18n", "tags.new");
    mark.textContent = t("tags.new");
    chip.appendChild(mark);
  }
  if (onRemove) {
    const remove = document.createElement("button");
    remove.type = "button";
    remove.className = "tag-chip-remove";
    remove.setAttribute("aria-label", `${name} ×`);
    remove.textContent = "×";
    // Keep focus in the input: a click that blurred it would read as leaving
    // the field, which saves a card's tags before the removal is done.
    remove.addEventListener("mousedown", (event) => event.preventDefault());
    remove.addEventListener("click", (event) => {
      event.stopPropagation();
      onRemove();
    });
    chip.appendChild(remove);
  }
  return chip;
}

// What a tag field picks from. Entries are {value, label}: tags go by name,
// the people filter brings its own vocabulary of ids. `freeText`: typed text is
// itself a value (commas separate, the tag name limit applies).
const TAG_VOCAB = {
  entries: () => tagsCache.map((tag) => ({ value: tag.name, label: tag.name })),
  find: (value) => {
    const tag = findCachedTag(value);
    return tag ? { value: tag.name, label: tag.name } : null;
  },
  load: () => loadTags(),
  freeText: true,
};

/** The tag field: chips for the chosen tags and an input with suggestions
 *  from tagsCache, filtered by the typed text (by key). Enter, comma or a
 *  suggestion click adds; arrows move through the suggestions; × or Backspace
 *  on an empty input removes; a duplicate by key is ignored.
 *
 *  `allowCreate: false` only accepts existing tags (a filter picker).
 *  Hooks for an inline editor: `onSubmit` (Enter on an empty input),
 *  `onCancel` (Esc), `onLeave` (focus left the field). */
function createTagField({
  container,
  initial = [],
  onChange = null,
  allowCreate = true,
  onSubmit = null,
  onCancel = null,
  onLeave = null,
  vocab = TAG_VOCAB,
} = {}) {
  const root = document.createElement("div");
  root.className = "tag-field";
  const chipsEl = document.createElement("span");
  chipsEl.className = "tag-field-chips";
  const input = document.createElement("input");
  input.type = "text";
  input.className = "tag-field-input";
  input.autocomplete = "off";
  input.setAttribute("data-i18n-placeholder", "tags.placeholder");
  input.placeholder = t("tags.placeholder");
  input.setAttribute("data-i18n-aria-label", "tags.label");
  input.setAttribute("aria-label", t("tags.label"));
  const list = document.createElement("ul");
  list.className = "tag-suggestions hidden";
  list.setAttribute("role", "listbox");
  // A press on the list must not blur the input (see buildTagChip).
  list.addEventListener("mousedown", (event) => event.preventDefault());
  root.append(chipsEl, input, list);
  if (container) container.replaceChildren(root);

  let names = [];
  let shown = [];
  let active = -1;

  const has = (name) => names.some((n) => tagKey(n) === tagKey(name));
  const changed = () => {
    if (onChange) onChange(names.slice());
  };

  // Which chips read as new depends on tagsCache; repaint only when that
  // changes, so a refresh does not swap a chip out from under the pointer.
  let paintedAs = "";
  // A value the vocabulary does not know: a new tag, or a person not read yet.
  const labelOf = (value) => vocab.find(value)?.label ?? (vocab.freeText ? value : "…");
  const chipState = () => names.map((n) => `${n}\u0000${labelOf(n)}\u0000${vocab.find(n) ? 0 : 1}`).join("\u0001");

  function renderChips() {
    paintedAs = chipState();
    // The chips are made anew: one that has the keyboard focus hands it on
    // first, or it would fall out of the field.
    if (chipsEl.contains(document.activeElement)) input.focus();
    chipsEl.replaceChildren(
      ...names.map((name) =>
        buildTagChip(labelOf(name), {
          isNew: vocab.freeText && !vocab.find(name),
          onRemove: () => {
            names = names.filter((n) => n !== name);
            renderChips();
            changed();
            if (!list.classList.contains("hidden")) openSuggestions();
          },
        })
      )
    );
  }

  function add(raw) {
    const name = normalizeTagName(raw);
    if (!name || (vocab.freeText && Array.from(name).length > TAG_NAME_MAX)) return false;
    const existing = vocab.find(name);
    if (!existing && !allowCreate) return false;
    // An existing tag is shown under its stored spelling.
    const display = existing ? existing.value : name;
    if (has(display)) return true; // a duplicate is consumed, not added
    names.push(display);
    renderChips();
    changed();
    return true;
  }

  function closeSuggestions() {
    list.classList.add("hidden");
    active = -1;
  }

  function paintActive() {
    [...list.children].forEach((li, i) => li.classList.toggle("active", i === active));
    if (active >= 0) list.children[active]?.scrollIntoView({ block: "nearest" });
  }

  function openSuggestions() {
    const query = tagKey(input.value);
    shown = vocab.entries().filter((e) => !has(e.value) && (!query || tagKey(e.label).includes(query)));
    active = -1;
    list.replaceChildren(
      ...shown.map((entry) => {
        const li = document.createElement("li");
        li.className = "tag-suggestion";
        li.setAttribute("role", "option");
        li.textContent = entry.label;
        li.addEventListener("click", () => {
          add(entry.value);
          input.value = "";
          openSuggestions();
        });
        return li;
      })
    );
    list.classList.toggle("hidden", !shown.length);
  }

  // Adds whatever is typed but not yet a chip. True when the input was empty.
  function commitPending() {
    if (!normalizeTagName(input.value)) {
      input.value = "";
      return true;
    }
    if (add(input.value)) input.value = "";
    return false;
  }

  input.addEventListener("input", () => {
    const value = input.value;
    if (vocab.freeText && value.includes(",")) {
      // A pasted "a, b" adds both; whatever follows the last comma stays typed.
      const parts = value.split(",");
      input.value = parts.pop();
      parts.forEach((part) => add(part));
    }
    openSuggestions();
  });
  // After the split above: the limit is one name's, not a pasted list's.
  if (vocab.freeText) limitTagInput(input);

  input.addEventListener("keydown", (event) => {
    // An IME is still composing: Enter or comma belongs to it, not to us.
    if (event.isComposing) return;
    if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      event.preventDefault();
      if (list.classList.contains("hidden")) openSuggestions();
      if (!shown.length) return;
      active = event.key === "ArrowDown"
        ? Math.min(active + 1, shown.length - 1)
        : Math.max(active - 1, -1);
      paintActive();
    } else if (event.key === "Enter") {
      // Never submit the surrounding form from here.
      event.preventDefault();
      // A picker that only takes existing tags reads partial text as "the
      // first match", since the text itself can never become a tag.
      const pick = active >= 0 ? shown[active]
        : (!allowCreate && normalizeTagName(input.value) && !vocab.find(input.value)
          ? shown.find((e) => tagKey(e.label) === tagKey(input.value)) || shown[0] : null);
      if (pick) {
        add(pick.value);
        input.value = "";
        openSuggestions();
      } else if (commitPending()) {
        if (onSubmit) onSubmit();
      } else {
        openSuggestions();
      }
    } else if (event.key === "," && vocab.freeText) {
      event.preventDefault();
      commitPending();
      openSuggestions();
    } else if (event.key === "Escape") {
      // The open list goes first — not the editor, not the dialog around the
      // field; a second Esc then cancels.
      if (!list.classList.contains("hidden")) {
        event.preventDefault();
        event.stopPropagation();
        closeSuggestions();
      } else if (onCancel) {
        event.preventDefault();
        event.stopPropagation();
        onCancel();
      }
    } else if (event.key === "Backspace" && !input.value && names.length) {
      names = names.slice(0, -1);
      renderChips();
      changed();
    }
  });

  // Suggestions follow the server: re-read the list when the field is entered.
  root.addEventListener("focusin", (event) => {
    if (event.relatedTarget instanceof Node && root.contains(event.relatedTarget)) return;
    openSuggestions();
    void vocab.load().then(() => {
      if (chipState() !== paintedAs) renderChips();
      if (root.contains(document.activeElement)) openSuggestions();
    });
  });

  root.addEventListener("focusout", (event) => {
    if (event.relatedTarget instanceof Node && root.contains(event.relatedTarget)) return;
    closeSuggestions();
    if (allowCreate) commitPending();
    if (onLeave) onLeave();
  });

  // A press anywhere in the field but the input (a chip, the gaps) must not
  // blur the input — leaving the field saves a card's editor — so the focus
  // stays, and the click hands it to the input if it was elsewhere.
  root.addEventListener("mousedown", (event) => {
    if (event.target !== input) event.preventDefault();
  });
  root.addEventListener("click", (event) => {
    if (event.target instanceof Element && event.target.closest("button, .tag-suggestions")) return;
    input.focus();
  });

  const field = {
    el: root,
    input,
    getNames: () => names.slice(),
    setNames(values) {
      names = [];
      (Array.isArray(values) ? values : []).forEach((name) => {
        const clean = normalizeTagName(name);
        if (clean && !has(clean)) names.push(clean);
      });
      input.value = "";
      renderChips();
    },
    addNames(values) {
      let any = false;
      (Array.isArray(values) ? values : []).forEach((name) => {
        if (!has(name) && add(name)) any = true;
      });
      return any;
    },
    // A tag renamed (`to` a name) or deleted (`to` null) elsewhere. Returns
    // whether the field held it; the caller decides whether that is a change.
    replaceName(from, to) {
      const i = names.findIndex((n) => tagKey(n) === tagKey(from));
      if (i < 0) return false;
      const elsewhere = to !== null && names.some((n, j) => j !== i && tagKey(n) === tagKey(to));
      if (to === null || elsewhere) names.splice(i, 1);
      else names[i] = to;
      renderChips();
      return true;
    },
    removeNames(values) {
      const keys = new Set((Array.isArray(values) ? values : []).map(tagKey));
      const kept = names.filter((n) => !keys.has(tagKey(n)));
      if (kept.length === names.length) return;
      names = kept;
      renderChips();
      changed();
    },
    commitPending,
    focus: () => input.focus(),
  };
  field.setNames(initial);
  return field;
}

// The new-task form's field. Built at load so bootstrap's preset apply finds it.
const formTagField = document.getElementById("task-tags-field")
  ? createTagField({
      container: document.getElementById("task-tags-field"),
      onChange: () => refreshTaskSettingsSummary(),
    })
  : null;

// The names the last applied preset put into the form (not those the user
// already had). Choosing another preset takes these back out first, so the
// form never carries one preset's tags into another's "Save changes".
let presetTagContribution = [];
function setPresetTagContribution(names) {
  presetTagContribution = names;
}

// Swap the previous preset's contribution for this preset's tags.
function applyPresetTags(ids) {
  if (!formTagField) return;
  formTagField.removeNames(presetTagContribution);
  const incoming = tagNamesForIds(ids);
  const had = new Set(formTagField.getNames().map(tagKey));
  formTagField.addNames(incoming);
  presetTagContribution = incoming.filter((name) => !had.has(tagKey(name)));
}

// A user preset's tags, by current name; system presets carry none.
function presetTagNames(preset) {
  if (!preset || preset.source !== "user") return [];
  return tagNamesForIds(preset.options && preset.options.tags);
}

// After a create the field starts over from the chosen preset's tags, the way
// the preset filled it in the first place.
function resetFormTags() {
  if (!formTagField) return;
  presetTagContribution = presetTagNames(findPreset(selectedPresetRef));
  formTagField.setNames(presetTagContribution);
}

// ---- list filters over a tag field (task list and library) ----
// The tag field limited to what exists, plus an all/any choice that only shows
// once two or more are chosen (with one they mean the same). The tag filter and
// the people filter (person-filter.js) are both made of this. `scopes` holds
// {field, match} per list; `param` names the query params, `segment` the ids of
// the choice, `labelKey` the field's label.
function createListFilter({ scopes, param, segment, labelKey, vocab }) {
  const matchSeg = (scope) =>
    document.getElementById(`${scope === "tasks" ? "filter" : "library"}-${segment}-match`);

  const values = (scope) => {
    const field = scopes[scope].field;
    return field ? field.getNames() : [];
  };

  function syncMatch(scope) {
    const seg = matchSeg(scope);
    if (!seg) return;
    seg.classList.toggle("hidden", values(scope).length < 2);
    seg.querySelectorAll("button[data-match]").forEach((btn) => {
      const on = btn.dataset.match === scopes[scope].match;
      btn.classList.toggle("active", on);
      btn.setAttribute("aria-pressed", String(on));
    });
  }

  // Sets the filter without firing its change (a restore, a reset, a repaint).
  function set(scope, chosen, match) {
    const f = scopes[scope];
    f.match = match === "any" ? "any" : "all";
    if (f.field) f.field.setNames(chosen);
    syncMatch(scope);
  }

  // One `param` per chosen value and, with two or more, `<param>_match`.
  function appendParams(params, scope) {
    const chosen = values(scope);
    chosen.forEach((value) => params.append(param, value));
    if (chosen.length >= 2) params.set(`${param}_match`, scopes[scope].match);
    return params;
  }

  function build(scope, hostId, onChange) {
    const host = document.getElementById(hostId);
    if (!host) return;
    const f = scopes[scope];
    f.field = createTagField({
      container: host,
      allowCreate: false,
      vocab,
      onChange: () => {
        syncMatch(scope);
        onChange();
      },
    });
    // A filter picks from what exists, so it is labelled "Tags", not "Add a tag".
    for (const attr of ["data-i18n-placeholder", "data-i18n-aria-label"]) {
      f.field.input.setAttribute(attr, labelKey);
    }
    f.field.input.placeholder = t(labelKey);
    f.field.input.setAttribute("aria-label", t(labelKey));
    matchSeg(scope)?.querySelectorAll("button[data-match]").forEach((btn) => {
      btn.addEventListener("click", () => {
        if (f.match === btn.dataset.match) return;
        f.match = btn.dataset.match;
        syncMatch(scope);
        onChange();
      });
    });
    syncMatch(scope);
  }

  return { values, syncMatch, set, appendParams, build };
}

const tagListFilter = createListFilter({
  scopes: tagFilters, param: "tag", segment: "tags", labelKey: "tags.label", vocab: TAG_VOCAB,
});

function tagFilterNames(scope) {
  return tagListFilter.values(scope);
}

function syncTagMatch(scope) {
  tagListFilter.syncMatch(scope);
}

function setTagFilter(scope, names, match) {
  tagListFilter.set(scope, names, match);
}

/** The tag filter as query params. Every request of that list sends it, like q
 *  and dates. */
function appendTagParams(params, scope) {
  return tagListFilter.appendParams(params, scope);
}

tagListFilter.build("tasks", "filter-tags", () => onFilterChanged());
tagListFilter.build("library", "library-tags", () => reloadLibraryFiltered(0));

// After the user's tags loaded: drop filter tags that no longer exist (deleted,
// or another user's after a switch) and repaint the rest under their stored
// spelling — chips restored before the list arrived painted as new. Silent:
// the caller is about to load the lists anyway.
function pruneTagFilters() {
  if (!tagsLoadedOk) return;
  for (const scope of ["tasks", "library"]) {
    const f = tagFilters[scope];
    if (!f.field) continue;
    const kept = f.field.getNames().map(findCachedTag).filter(Boolean).map((tag) => tag.name);
    setTagFilter(scope, kept, f.match);
  }
  saveFilters();
  syncFilterChrome();
}

// ---- tags on cards ----

function renderTaskTags(taskEl) {
  if (!taskEl) return;
  const row = taskEl.querySelector(".task-tags");
  if (!row) return;
  // A Library row has no runtime: its tags are the recording's (vts-6ybt).
  const tags = (taskEl._runtime ? taskEl._runtime.tags : taskEl._recording?.tags) || [];
  // A row repaints on every progress event; the same tag names are left as
  // they are (no rebuild, no refit).
  const key = tags.map((tag) => tag.name).join("\u0000");
  if (row._tagsKey === key) return;
  row._tagsKey = key;
  row.replaceChildren(...tags.map((tag) => buildTagChip(tag.name)));
  row.classList.toggle("hidden", !tags.length);
  // A list row has one line for them: show the chips that fit whole.
  if (taskEl.classList.contains("list-row")) fitRowTags(row);
}

// A card's tags changed: its runtime, and for a library card the recording the
// list holds, or the next repaint or re-render would bring the old ones back.
function setCardTags(card, tags) {
  if (!card) return;
  if (card._runtime) card._runtime.tags = tags;
  if (card._recording) {
    card._recording = { ...card._recording, tags };
    const id = String(card._recording.id);
    setLibraryItems(libraryItems.map((r) => (String(r.id) === id ? card._recording : r)));
  }
  renderTaskTags(card);
}

// The card editor's inline error, kept under the field so it dies with it.
function showCardTagsError(host, text) {
  let el = host.querySelector(".tag-row-error");
  if (!el) {
    if (!text) return;
    el = document.createElement("p");
    el.className = "tag-row-error hidden";
    el.setAttribute("role", "alert");
    host.appendChild(el);
  }
  showInlineError(el, text);
}
