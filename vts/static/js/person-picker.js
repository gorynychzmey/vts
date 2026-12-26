// person-picker.js — person picker (move fragment / merge persons).
// ES module; its own <script type="module"> tag in index.html loads it, and with
// it speaker-registry.js. It uses the classic scripts' globals (t, api), which
// exist by the time a module runs.
import {
  renderSamples,
  renderSpeakers,
  selectSpeaker,
  selectedSpeakerId,
  setSelectedSpeakerId,
  speakerListEl,
  speakerRegistryCache,
} from "./speaker-registry.js";

// ---------- Person picker (move fragment / merge persons) ----------

const speakerRegistryDialog = document.getElementById("speaker-registry-dialog");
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

// Picker state: candidates as loaded, how they are currently ordered, and what
// to do once one is chosen. Shared by "move fragment" and "merge persons".
let speakerPickerCandidates = [];
let speakerPickerSort = "distance";
let speakerPickerOnPick = null;
let speakerPickerAllowNew = false;

function closeSpeakerPicker() {
  speakerPickerOnPick = null;
  speakerPickerCandidates = [];
  speakerPickerDialog?.close();
}

function sortedPickerCandidates() {
  const list = speakerPickerCandidates.slice();
  if (speakerPickerSort === "alpha") {
    list.sort((a, b) => String(a.name).localeCompare(String(b.name)));
    return list;
  }
  // Distance order: the server already ranked these, but a candidate with no
  // comparable fragment carries distance null and must sink to the bottom
  // rather than sorting as if it were nearest.
  list.sort((a, b) => {
    const da = a.distance === null || a.distance === undefined ? Infinity : Number(a.distance);
    const db = b.distance === null || b.distance === undefined ? Infinity : Number(b.distance);
    if (da === db) return String(a.name).localeCompare(String(b.name));
    return da - db;
  });
  return list;
}

function renderSpeakerPicker() {
  if (!speakerPickerListEl) return;
  speakerPickerListEl.innerHTML = "";

  const rows = [];
  if (speakerPickerAllowNew) {
    // "Create new" stays first in BOTH orderings — it is an action, not a
    // candidate, so it must not drift into the middle of the sorted list.
    rows.push({ id: "", name: t("speakers.registry.move_new_person"), isNew: true });
  }
  rows.push(...sortedPickerCandidates());

  const hasCandidates = speakerPickerCandidates.length > 0;
  speakerPickerEmptyEl?.classList.toggle("hidden", hasCandidates);
  speakerPickerSortEl?.classList.toggle("hidden", !hasCandidates);

  for (const item of rows) {
    const row = document.createElement("li");
    row.className = "tokens-row speaker-picker-row";
    if (item.isNew) row.classList.add("speaker-picker-new");
    row.dataset.speakerId = item.id || "";

    const meta = document.createElement("div");
    meta.className = "tokens-meta";

    const nameEl = document.createElement("span");
    nameEl.className = "tokens-name";
    nameEl.textContent = item.name;
    meta.appendChild(nameEl);

    if (!item.isNew) {
      const dist = document.createElement("span");
      dist.className = "speaker-picker-distance";
      dist.textContent =
        item.distance === null || item.distance === undefined
          ? t("speakers.registry.no_distance")
          : Number(item.distance).toFixed(3);
      meta.appendChild(dist);
    }

    row.appendChild(meta);
    row.addEventListener("click", () => {
      const handler = speakerPickerOnPick;
      if (handler) handler(item);
    });
    speakerPickerListEl.appendChild(row);
  }
}

function openSpeakerPicker({ title, candidates, allowNew, emptyText, onPick }) {
  speakerPickerCandidates = Array.isArray(candidates) ? candidates : [];
  speakerPickerAllowNew = !!allowNew;
  speakerPickerOnPick = onPick;
  speakerPickerSort = "distance";
  if (speakerPickerTitleEl) speakerPickerTitleEl.textContent = title;
  if (speakerPickerEmptyEl) speakerPickerEmptyEl.textContent = emptyText || "";
  speakerPickerSortDistanceBtn?.classList.add("active");
  speakerPickerSortAlphaBtn?.classList.remove("active");
  renderSpeakerPicker();
  if (speakerPickerDialog && !speakerPickerDialog.open) speakerPickerDialog.showModal();
}

speakerPickerSortDistanceBtn?.addEventListener("click", () => {
  speakerPickerSort = "distance";
  speakerPickerSortDistanceBtn.classList.add("active");
  speakerPickerSortAlphaBtn?.classList.remove("active");
  renderSpeakerPicker();
});

speakerPickerSortAlphaBtn?.addEventListener("click", () => {
  speakerPickerSort = "alpha";
  speakerPickerSortAlphaBtn.classList.add("active");
  speakerPickerSortDistanceBtn?.classList.remove("active");
  renderSpeakerPicker();
});

speakerPickerCloseBtn?.addEventListener("click", closeSpeakerPicker);
speakerPickerCancelBtn?.addEventListener("click", closeSpeakerPicker);

export async function moveSample(sample) {
  let candidates = [];
  try {
    candidates = await api(
      `/api/speakers/${encodeURIComponent(selectedSpeakerId)}/samples/${encodeURIComponent(sample.id)}/move-candidates`
    );
  } catch (err) {
    console.error("Failed to load move candidates", err);
    return;
  }

  openSpeakerPicker({
    title: t("speakers.registry.move_title"),
    candidates,
    allowNew: true,
    emptyText: t("speakers.registry.move_empty"),
    onPick: async (item) => {
      let targetId = item.id;
      let targetName = item.name;

      if (item.isNew) {
        const name = window.prompt(t("speakers.registry.move_new_name_prompt"));
        if (!name || !name.trim()) return;
        try {
          const created = await api("/api/speakers", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ name: name.trim() }),
          });
          targetId = created.id;
          targetName = created.name;
        } catch (err) {
          console.error("speaker create failed", err);
          return;
        }
      } else if (!window.confirm(t("speakers.registry.move_confirm", { name: targetName }))) {
        return;
      }

      try {
        await api(
          `/api/speakers/${encodeURIComponent(selectedSpeakerId)}/samples/${encodeURIComponent(sample.id)}/move`,
          {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ target_speaker_id: targetId }),
          }
        );
      } catch (err) {
        console.error("sample move failed", err);
        return;
      }
      closeSpeakerPicker();
      await refreshSpeakerRegistry();
    },
  });
}

// The inline <select> already names the target, so this is the merge without
// the picker step. mergeSpeaker() (picker-based) stays for any caller that has
// no target in hand.
export async function mergeSpeakerInto(source, target) {
  const confirmed = window.confirm(
    t("speakers.registry.merge_confirm", { source: source.name, target: target.name })
  );
  if (!confirmed) return;
  try {
    await api(`/api/speakers/${encodeURIComponent(source.id)}/merge`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ target_id: target.id }),
    });
  } catch (err) {
    console.error("speaker merge failed", err);
    return;
  }
  onPeopleMerged(source.id, target.id);
  // The source is gone; follow the data to the target so the panel stays open
  // on the person the fragments now belong to.
  if (selectedSpeakerId === source.id) setSelectedSpeakerId(target.id);
  await refreshSpeakerRegistry();
  if (selectedSpeakerId) await refreshSpeakerSamples(selectedSpeakerId);
}

async function mergeSpeaker(source) {
  const others = speakerRegistryCache.filter((s) => s.id !== source.id);
  openSpeakerPicker({
    title: t("speakers.registry.merge_title", { name: source.name }),
    // Merge targets an EXISTING person: "create new" makes no sense here,
    // and distance ranking needs a fragment, which a person-level merge has not.
    candidates: others.map((s) => ({ id: s.id, name: s.name, distance: null })),
    allowNew: false,
    emptyText: t("speakers.registry.merge_empty"),
    onPick: async (item) => {
      const confirmed = window.confirm(
        t("speakers.registry.merge_confirm", { source: source.name, target: item.name })
      );
      if (!confirmed) return;
      try {
        await api(`/api/speakers/${encodeURIComponent(source.id)}/merge`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ target_id: item.id }),
        });
      } catch (err) {
        console.error("speaker merge failed", err);
        return;
      }
      onPeopleMerged(source.id, item.id);
      closeSpeakerPicker();
      // The source is gone; if it was selected, follow the data to the target.
      if (selectedSpeakerId === source.id) {
        setSelectedSpeakerId(item.id);
      }
      await refreshSpeakerRegistry();
      if (selectedSpeakerId) await refreshSpeakerSamples(selectedSpeakerId);
    },
  });
}

export async function refreshSpeakerSamples(speakerId) {
  if (!speakerId) {
    renderSamples([]);
    return;
  }
  try {
    const samples = await api(`/api/speakers/${encodeURIComponent(speakerId)}/samples`);
    renderSamples(samples);
  } catch (err) {
    console.error("Failed to load speaker samples", err);
    renderSamples([]);
  }
}

export async function refreshSpeakerRegistry(options = {}) {
  if (!speakerListEl) return;
  try {
    // An answer that was asked for another user is dropped (vts-kmkv).
    const gate = composerGate;
    const speakers = await api("/api/speakers");
    if (gate !== composerGate) return;
    renderSpeakers(speakers);
    onPeopleListed(speakers);
    if (selectedSpeakerId && !speakers.some((s) => s.id === selectedSpeakerId)) {
      setSelectedSpeakerId("");
      renderSamples([]);
    } else if (selectedSpeakerId && !options.keepSamples) {
      await refreshSpeakerSamples(selectedSpeakerId);
    }
  } catch (err) {
    console.error("Failed to load speakers", err);
  }
}

async function openSpeakerRegistry() {
  if (!speakerRegistryDialog) return;
  setSelectedSpeakerId("");
  if (speakerCreateNameInput) speakerCreateNameInput.value = "";
  renderSamples([]);
  await refreshSpeakerRegistry();
  if (typeof speakerRegistryDialog.showModal === "function") {
    speakerRegistryDialog.showModal();
  } else {
    speakerRegistryDialog.setAttribute("open", "");
  }
}

document.getElementById("speaker-registry-btn")?.addEventListener("click", () => {
  openSpeakerRegistry();
});

document.getElementById("speaker-registry-close-btn")?.addEventListener("click", () => {
  speakerRegistryDialog?.close();
});

speakerCreateForm?.addEventListener("submit", async (event) => {
  event.preventDefault();
  const name = (speakerCreateNameInput?.value || "").trim();
  if (!name) return;
  try {
    const speaker = await api("/api/speakers", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name }),
    });
    if (speakerCreateNameInput) speakerCreateNameInput.value = "";
    await refreshSpeakerRegistry({ keepSamples: true });
    if (speaker?.id) await selectSpeaker(speaker.id);
  } catch (err) {
    console.error("Failed to create speaker", err);
  }
});

