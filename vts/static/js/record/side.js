// record/side.js — the recording page's side column: who speaks (one colour
// per speaker), About, and the slot the actions (Share, ⋮) mount into.
// ES module. It uses the classic scripts' globals (api, t, aboutRow,
// isHttpUrl, formatDuration), which all exist by the time a module runs.
//
// The column is there only on a desktop and only for a diarized recording.
// Otherwise its sections become tabs (record/tabs.js shows what ctx.sideTabs
// lists) and the actions slot moves into the header's title row:
//   desktop, diarized       column: Speakers · About · Actions
//   desktop, no diarization no column; About is a tab
//   phone (< 900px)         no column; Speakers (when diarized) and About
//                           are tabs after the result tabs
// One node per section moves between the column and its tab panel, so
// nothing is built twice and a tab switch keeps what the section shows.

const PALETTE_SIZE = 8;
const WIDE_QUERY = "(min-width: 900px)";

// GET /api/recordings/<id>/speakers -> {diarized, speakers: [...]}, or null
// when it cannot be read: at boot the page then lays out as for a recording
// without diarization rather than failing; a re-read keeps what it had.
export async function loadSpeakers(recordingId) {
  try {
    const view = await api(`/api/recordings/${encodeURIComponent(recordingId)}/speakers`);
    if (!view || typeof view !== "object") return null;
    return { diarized: view.diarized === true, speakers: Array.isArray(view.speakers) ? view.speakers : [] };
  } catch (err) {
    console.warn("speakers failed to load", err);
    return null;
  }
}

function isDiarized(ctx) {
  return Boolean(ctx.speakers && ctx.speakers.diarized);
}

// The colour class of one speaker row: .spk-N by its order in the
// diarization, .spk-neutral for noise.
function rowClass(row) {
  if (!row || row.is_noise) return "spk-neutral";
  const order = Number.isInteger(row.order) && row.order >= 0 ? row.order : 0;
  return `spk-${(order % PALETTE_SIZE) + 1}`;
}

// The colour class of a transcript block. A block carries its raw
// diarization label (`speaker`), which is the key: the shown label is
// numbered over the transcript, which leaves out voices dropped as marginal,
// while the speakers list is numbered over the whole diarization, so the same
// "Speaker 2" text can name two different voices. A block without the raw
// label falls back to the text the list shows. A voice the list does not
// know is neutral; no diarization (or nothing loaded yet) is no class.
export function speakerClass(view, block) {
  if (!view || !view.diarized) return "";
  const rows = view.speakers;
  let row;
  if (block && typeof block.speaker === "string" && block.speaker) {
    row = rows.find((r) => r.label === block.speaker);
  } else {
    const text = String((block && block.label) || "").trim();
    row = rows.find((r) => (r.name || r.display_label) === text) || rows.find((r) => r.display_label === text);
  }
  return rowClass(row);
}

// What the transcript's colours depend on: the transcript is re-rendered when
// this changes (a voice marked as noise, a diarization that arrived).
export function speakersKey(view) {
  if (!view || !view.diarized) return "";
  return view.speakers.map((r) => `${r.label}:${rowClass(r)}`).join("|");
}

function speakerRow(row) {
  const li = document.createElement("li");
  li.className = `record-speaker-row ${rowClass(row)}`;
  li.classList.toggle("is-noise", Boolean(row.is_noise));
  const dot = document.createElement("span");
  dot.className = "record-speaker-dot";
  dot.setAttribute("aria-hidden", "true");
  const name = document.createElement("span");
  name.className = "record-speaker-name";
  // A person's name is the user's text: textContent only.
  name.textContent = String(row.name || row.display_label || row.label || "");
  li.append(dot, name);
  if (row.is_noise) {
    const noise = document.createElement("span");
    noise.className = "record-speaker-noise";
    noise.setAttribute("data-i18n", "record.noise");
    noise.textContent = t("record.noise");
    li.append(noise);
  }
  const share = document.createElement("span");
  share.className = "record-speaker-share mono";
  share.textContent = typeof row.share === "number" ? `${Math.round(row.share * 100)}%` : "";
  li.append(share);
  return li;
}

function aboutRows(recording) {
  const dash = "—";
  const rows = [
    aboutRow(t("about.id"), String(recording.id || "")),
    aboutRow(t("about.created"), recording.created_at ? new Date(recording.created_at).toLocaleString() : dash),
    aboutRow(
      t("about.media"),
      typeof recording.duration_sec === "number" && recording.duration_sec > 0 ? formatDuration(recording.duration_sec) : dash,
    ),
    aboutRow(t("about.language"), recording.language ? String(recording.language).toUpperCase() : dash),
  ];
  const source = String(recording.source_url || "");
  const sourceRow = aboutRow(t("about.source_url"), isHttpUrl(source) ? "" : source || dash);
  if (isHttpUrl(source)) {
    const link = document.createElement("a");
    link.className = "record-about-link";
    link.href = source;
    link.target = "_blank";
    link.rel = "noopener noreferrer";
    link.textContent = source;
    sourceRow.querySelector(".about-value").replaceChildren(link);
  }
  rows.push(sourceRow);
  return rows;
}

// Mount the column into `sideEl` (the fixed markup of index.html);
// ctx = {recording, speakers, tabs, ...}. Sets ctx.sideTabs, the sections
// record/tabs.js shows as tabs, and returns
//   refresh()  render the sections from ctx again and lay the page out
//              (call it before the tabs refresh: it decides their list)
// A crossing of the 900px line lays the page out again on its own and
// refreshes the tabs.
export function mountSide(ctx, sideEl) {
  const layout = document.getElementById("record-body");
  const speakersSection = sideEl.querySelector(".record-side-speakers");
  const aboutSection = sideEl.querySelector(".record-about");
  const actionsHolder = sideEl.querySelector(".record-side-actions");
  const titleActions = document.getElementById("record-title-actions");
  const slot = document.getElementById("record-actions");
  const list = speakersSection.querySelector(".record-speaker-list");
  const grid = aboutSection.querySelector(".record-about-grid");
  const wide = window.matchMedia(WIDE_QUERY);

  function render() {
    const rows = isDiarized(ctx) ? [...ctx.speakers.speakers] : [];
    rows.sort((a, b) => (a.order ?? 0) - (b.order ?? 0));
    list.replaceChildren(...rows.map(speakerRow));
    grid.replaceChildren(...aboutRows(ctx.recording));
  }

  function lay() {
    const diarized = isDiarized(ctx);
    const column = diarized && wide.matches;
    layout.classList.toggle("no-side", !diarized);
    sideEl.hidden = !column;
    if (column) {
      // Back into the column, in order, before the tabs drop their panels.
      sideEl.append(speakersSection, aboutSection, actionsHolder);
      if (slot.parentElement !== actionsHolder) actionsHolder.append(slot);
      ctx.sideTabs = [];
    } else {
      if (slot.parentElement !== titleActions) titleActions.append(slot);
      ctx.sideTabs = [
        ...(diarized ? [{ name: "speakers", labelKey: "record.tab.speakers", node: speakersSection }] : []),
        { name: "about", labelKey: "record.tab.about", node: aboutSection },
      ];
    }
  }

  function refresh() {
    render();
    lay();
  }

  wide.addEventListener("change", () => {
    lay();
    ctx.tabs?.refresh();
  });

  refresh();
  return { refresh };
}
