// speaker-registry.js — voice registry dialog.
// Classic script: shares the global scope with the files index.html loads before it.

// ---------- Speaker voice registry dialog ----------

const speakerRegistryDialog = document.getElementById("speaker-registry-dialog");
const speakerListEl = document.getElementById("speaker-list");
const speakerSamplesEl = document.getElementById("speaker-samples");
const speakerSamplesEmptyEl = document.getElementById("speaker-samples-empty");
const speakerCreateForm = document.getElementById("speaker-create-form");
const speakerCreateNameInput = document.getElementById("speaker-create-name");

const speakerPickerDialog = document.getElementById("speaker-picker-dialog");
const speakerPickerTitleEl = document.getElementById("speaker-picker-title");
const speakerPickerListEl = document.getElementById("speaker-picker-list");
const speakerPickerEmptyEl = document.getElementById("speaker-picker-empty");
const speakerPickerSortEl = document.getElementById("speaker-picker-sort");
const speakerPickerSortDistanceBtn = document.getElementById("speaker-picker-sort-distance");
const speakerPickerSortAlphaBtn = document.getElementById("speaker-picker-sort-alpha");
const speakerPickerCloseBtn = document.getElementById("speaker-picker-close-btn");
const speakerPickerCancelBtn = document.getElementById("speaker-picker-cancel");

let speakerRegistryCache = [];
let selectedSpeakerId = "";
// Picker state: candidates as loaded, how they are currently ordered, and what
// to do once one is chosen. Shared by "move fragment" and "merge persons".
let speakerPickerCandidates = [];
let speakerPickerSort = "distance";
let speakerPickerOnPick = null;
let speakerPickerAllowNew = false;

function speakerRowById(id) {
  return speakerListEl?.querySelector(`[data-speaker-id="${CSS.escape(String(id))}"]`);
}

function renderSpeakers(list) {
  speakerRegistryCache = Array.isArray(list) ? list : [];
  if (!speakerListEl) return;
  speakerListEl.innerHTML = "";
  if (!speakerRegistryCache.length) {
    const empty = document.createElement("p");
    empty.className = "tokens-empty";
    empty.textContent = t("speakers.registry.empty");
    speakerListEl.appendChild(empty);
    return;
  }
  for (const speaker of speakerRegistryCache) {
    // A block, not a bare row: the person's fragments expand INSIDE it
    // (redesign v2). The two-column layout put a person's fragments on the far
    // side of the dialog from the person, and left that side empty until
    // something was selected.
    const block = document.createElement("div");
    block.className = "person-block";
    block.dataset.speakerId = speaker.id;

    const row = document.createElement("div");
    row.className = "tokens-row speaker-row person-row";
    row.dataset.speakerId = speaker.id;
    if (speaker.id === selectedSpeakerId) row.classList.add("selected");

    const avatar = document.createElement("span");
    avatar.className = "avatar lg";
    avatar.setAttribute("aria-hidden", "true");
    avatar.textContent = registryInitials(speaker.name);
    row.appendChild(avatar);

    const meta = document.createElement("div");
    meta.className = "tokens-meta speaker-meta person-row-body";

    const nameEl = document.createElement("b");
    nameEl.className = "tokens-name speaker-name";
    nameEl.textContent = speaker.name;
    meta.appendChild(nameEl);

    const nameInput = document.createElement("input");
    nameInput.type = "text";
    nameInput.className = "speaker-name-input hidden";
    nameInput.maxLength = 255;
    nameInput.value = speaker.name;
    meta.appendChild(nameInput);

    row.appendChild(meta);

    // The fragment count doubles as the disclosure: the number IS the reason to
    // open it, so a separate chevron would be a second control for one idea.
    const count = document.createElement("button");
    count.type = "button";
    count.className = "sample-count";
    count.setAttribute("aria-expanded", String(speaker.id === selectedSpeakerId));
    count.setAttribute("data-tooltip", t("speakers.registry.samples"));
    count.setAttribute("aria-label", t("speakers.registry.samples"));
    count.innerHTML =
      '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M4 10v4M8 7v10M12 5v14M16 8v8M20 11v2"/></svg>' +
      `<span>${Number(speaker.sample_count ?? 0)}</span>`;
    if (speaker.id === selectedSpeakerId) count.classList.add("active");
    count.addEventListener("click", (event) => {
      event.stopPropagation();
      // Toggle: clicking the open person's count closes it again.
      selectSpeaker(speaker.id === selectedSpeakerId ? null : speaker.id);
    });
    row.appendChild(count);

    row.addEventListener("click", (event) => {
      if (row.classList.contains("editing")) return;
      if (event.target.closest(".speaker-actions")) return;
      selectSpeaker(speaker.id === selectedSpeakerId ? null : speaker.id);
    });

    const actions = document.createElement("div");
    actions.className = "speaker-actions";

    const renameBtn = document.createElement("button");
    renameBtn.type = "button";
    renameBtn.className = "icon-btn ghost";
    renameBtn.setAttribute("data-tooltip", t("speakers.registry.rename"));
    renameBtn.setAttribute("aria-label", t("speakers.registry.rename"));
    renameBtn.innerHTML = ICON_EDIT;
    renameBtn.addEventListener("click", () => enterSpeakerRename(row, speaker));
    actions.appendChild(renameBtn);

    const delBtn = document.createElement("button");
    delBtn.type = "button";
    delBtn.className = "icon-btn ghost danger";
    delBtn.setAttribute("data-tooltip", t("speakers.registry.delete"));
    delBtn.setAttribute("aria-label", t("speakers.registry.delete"));
    delBtn.innerHTML = ICON_DELETE;
    delBtn.addEventListener("click", () => deleteSpeaker(speaker));
    actions.appendChild(delBtn);

    row.appendChild(actions);
    block.appendChild(row);

    // Where the fragments land when this person is open. Merge moved in here as
    // a <select> (redesign v2) — it is a property of the open person rather
    // than a toolbar action, and it names the target instead of opening a
    // second picker to choose one.
    if (speaker.id === selectedSpeakerId) {
      const panel = document.createElement("div");
      panel.className = "speaker-samples-list";
      panel.id = "speaker-samples";
      block.appendChild(panel);
    }

    speakerListEl.appendChild(block);
  }
}

function registryInitials(name) {
  const parts = String(name || "").trim().split(/\s+/).filter(Boolean);
  if (!parts.length) return "?";
  // Only words that start with a letter or digit: "Игорь (ООО «Вектор»)" gave
  // "И(" — the bracket of a parenthetical is not an initial.
  const words = parts.filter((w) => /^[\p{L}\p{N}]/u.test(w));
  if (!words.length) return parts[0][0].toUpperCase();
  return words.slice(0, 2).map((w) => w[0].toUpperCase()).join("");
}

function enterSpeakerRename(row, speaker) {
  const nameEl = row.querySelector(".speaker-name");
  const nameInput = row.querySelector(".speaker-name-input");
  if (!nameEl || !nameInput) return;
  row.classList.add("editing");
  nameEl.classList.add("hidden");
  nameInput.classList.remove("hidden");
  nameInput.value = speaker.name;
  nameInput.focus();
  nameInput.select();

  const commit = async () => {
    nameInput.removeEventListener("keydown", onKeydown);
    nameInput.removeEventListener("blur", commit);
    const value = nameInput.value.trim();
    if (!value || value === speaker.name) {
      cancel();
      return;
    }
    nameInput.disabled = true;
    try {
      await api(`/api/speakers/${encodeURIComponent(speaker.id)}`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ name: value }),
      });
      await refreshSpeakerRegistry();
    } catch (err) {
      console.error("speaker rename failed", err);
      cancel();
    }
  };

  const cancel = () => {
    nameInput.removeEventListener("keydown", onKeydown);
    nameInput.removeEventListener("blur", commit);
    row.classList.remove("editing");
    nameEl.classList.remove("hidden");
    nameInput.classList.add("hidden");
  };

  function onKeydown(event) {
    if (event.key === "Enter") {
      event.preventDefault();
      commit();
    } else if (event.key === "Escape") {
      event.preventDefault();
      cancel();
    }
  }

  nameInput.addEventListener("keydown", onKeydown);
  nameInput.addEventListener("blur", commit);
}

async function deleteSpeaker(speaker) {
  const count = Number(speaker.sample_count) || 0;
  const confirmed = window.confirm(
    t("speakers.registry.delete_confirm", { name: speaker.name, count })
  );
  if (!confirmed) return;
  try {
    await api(`/api/speakers/${encodeURIComponent(speaker.id)}`, { method: "DELETE" });
  } catch (err) {
    console.error("speaker delete failed", err);
    return;
  }
  if (selectedSpeakerId === speaker.id) {
    selectedSpeakerId = "";
    renderSamples([]);
  }
  await refreshSpeakerRegistry();
}

async function selectSpeaker(speakerId) {
  selectedSpeakerId = speakerId;
  // Re-render the list: the open person's block grows a samples panel, and the
  // previously open one loses its own. Cheap — this list is a handful of rows.
  renderSpeakers(speakerRegistryCache);
  if (speakerId) await refreshSpeakerSamples(speakerId);
}

function renderSamples(samples) {
  // Resolved at call time, not captured at load: the panel belongs to whichever
  // person is currently open and is created with that person's block.
  const panel = speakerListEl?.querySelector(
    `.person-block[data-speaker-id="${CSS.escape(String(selectedSpeakerId || ""))}"] .speaker-samples-list`
  );
  if (!panel) return;
  const list = Array.isArray(samples) ? samples : [];
  panel.innerHTML = "";

  if (!list.length) {
    const empty = document.createElement("p");
    empty.className = "speaker-samples-empty";
    empty.textContent = t("speakers.registry.samples_empty");
    panel.appendChild(empty);
    appendMergeRow(panel);
    return;
  }

  for (const sample of list) {
    // Compact row (redesign v2): a play button rather than a full <audio>
    // widget, because five stacked players made the panel a wall of controls.
    const row = document.createElement("div");
    row.className = "sample-row";

    const play = document.createElement("button");
    play.type = "button";
    play.className = "play-btn sm";
    play.setAttribute("aria-label", t("speakers.registry.play_sample"));
    play.setAttribute("data-tooltip", t("speakers.registry.play_sample"));
    play.innerHTML = '<svg viewBox="0 0 24 24" aria-hidden="true"><path class="play-icon" d="m8 6 10 6-10 6z"/><rect class="stop-icon hidden" x="8" y="8" width="8" height="8" rx="1.5"/></svg>';
    play.addEventListener("click", () => playRegistrySample(panel, sample, play));
    row.appendChild(play);

    const name = document.createElement("span");
    name.className = "sample-row-name";
    // The source recording is the useful identity of a fragment ("where did
    // this voice come from"): its name tells two fragments of one person apart,
    // and it stays a link while the recording exists. The sample outlives the
    // recording, so a deleted one reads as such instead of as a dead link.
    if (sample.source_recording_id) {
      const label =
        displayNameFor(sample.source_recording_title, sample.source_recording_url) ||
        t("library.no_title");
      const link = document.createElement("a");
      link.href = `/r/${encodeURIComponent(sample.source_recording_id)}`;
      // A new tab like every recording link; "opener" keeps the page's Close tab.
      link.target = "_blank";
      link.rel = "opener";
      link.className = "speaker-sample-source-link";
      link.textContent = label;
      // The full name only when the row cut it short.
      link.addEventListener("pointerenter", () => {
        if (link.scrollWidth > link.clientWidth) link.title = label;
        else link.removeAttribute("title");
      });
      name.appendChild(link);
      const when = sample.source_recorded_at ? new Date(sample.source_recorded_at) : null;
      if (when && !Number.isNaN(when.getTime())) {
        const date = document.createElement("span");
        date.className = "sample-row-date";
        date.textContent = when.toLocaleDateString();
        name.appendChild(date);
      }
    } else {
      name.textContent = t("speakers.registry.from_recording_gone");
    }
    row.appendChild(name);

    const dur = document.createElement("span");
    dur.className = "sample-row-dur mono";
    dur.textContent = formatDuration(sample.duration_sec || 0);
    row.appendChild(dur);

    const moveBtn = document.createElement("button");
    moveBtn.type = "button";
    moveBtn.className = "btn-link";
    moveBtn.textContent = t("speakers.registry.move_sample");
    moveBtn.addEventListener("click", () => moveSample(sample));
    row.appendChild(moveBtn);

    const delBtn = document.createElement("button");
    delBtn.type = "button";
    delBtn.className = "icon-btn ghost danger sample-row-delete";
    delBtn.setAttribute("data-tooltip", t("speakers.registry.delete_sample"));
    delBtn.setAttribute("aria-label", t("speakers.registry.delete_sample"));
    delBtn.innerHTML = ICON_DELETE;
    delBtn.addEventListener("click", () => deleteSample(sample));
    row.appendChild(delBtn);

    panel.appendChild(row);
  }
  appendMergeRow(panel);
}

// Merge as a property of the open person rather than a toolbar action: it names
// the target inline instead of opening a second picker to choose one.
function appendMergeRow(panel) {
  const source = speakerRegistryCache.find((sp) => sp.id === selectedSpeakerId);
  const others = speakerRegistryCache.filter((sp) => sp.id !== selectedSpeakerId);
  if (!source || !others.length) return;

  const wrap = document.createElement("div");
  wrap.className = "merge-row";
  const label = document.createElement("span");
  label.textContent = t("speakers.registry.merge_into");
  wrap.appendChild(label);

  const select = document.createElement("select");
  select.className = "field";
  const placeholder = document.createElement("option");
  placeholder.value = "";
  placeholder.textContent = t("speakers.registry.merge_choose");
  select.appendChild(placeholder);
  for (const other of others) {
    const opt = document.createElement("option");
    opt.value = other.id;
    opt.textContent = other.name;
    select.appendChild(opt);
  }
  select.addEventListener("change", () => {
    const target = others.find((o) => o.id === select.value);
    select.value = "";
    if (target) mergeSpeakerInto(source, target);
  });
  wrap.appendChild(select);
  panel.appendChild(wrap);
}

// One <audio> for the panel, so starting a second fragment stops the first.
function playRegistrySample(panel, sample, btn) {
  if (!panel._audio) {
    panel._audio = new Audio();
    panel._audio.preload = "none";
  }
  const audio = panel._audio;
  const reset = (el) => {
    el.classList.remove("playing");
    el.querySelector(".play-icon")?.classList.remove("hidden");
    el.querySelector(".stop-icon")?.classList.add("hidden");
  };
  const playingThis = panel._audioId === sample.id && !audio.paused;
  audio.pause();
  panel.querySelectorAll(".play-btn.playing").forEach(reset);
  if (playingThis) {
    panel._audioId = null;
    return;
  }
  audio.src = buildPath(`/api/speakers/samples/${encodeURIComponent(sample.id)}/audio`);
  panel._audioId = sample.id;
  btn.classList.add("playing");
  btn.querySelector(".play-icon")?.classList.add("hidden");
  btn.querySelector(".stop-icon")?.classList.remove("hidden");
  audio.onended = () => reset(btn);
  audio.onerror = () => reset(btn);
  void audio.play().catch(() => reset(btn));
}

async function deleteSample(sample) {
  const confirmed = window.confirm(t("speakers.registry.delete_sample_confirm"));
  if (!confirmed) return;
  try {
    await api(
      `/api/speakers/${encodeURIComponent(selectedSpeakerId)}/samples/${encodeURIComponent(sample.id)}`,
      { method: "DELETE" }
    );
  } catch (err) {
    console.error("speaker sample delete failed", err);
    return;
  }
  await refreshSpeakerSamples(selectedSpeakerId);
  await refreshSpeakerRegistry({ keepSamples: true });
}

