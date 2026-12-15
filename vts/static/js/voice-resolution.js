// voice-resolution.js — voice-resolution dialog and the card's speaker panel.
// Classic script: shares the global scope with the files index.html loads before it.

// ---------- Voice-resolution dialog (vts-80i, task 14) ----------
//
// Opened by the "Доработать" button on an awaiting_input task. Fetches
// GET /api/tasks/{id}/speaker-matches (speaker_matches.json) and GET
// /api/speakers (ALL of the user's speakers, for the dropdown — not just the
// matched candidates, per spec: truncating to top-N would push a user whose
// person isn't in the first N into creating a duplicate, feeding vts-552).
// One row per speaker_label: a status glyph, a preview <audio> (best-effort —
// no task-preview-audio route exists yet, see report), and ONE <select> that
// lists every speaker sorted by distance plus "<Add new person>". Saving
// POSTs all resolutions in one transaction via POST /api/tasks/{id}/speakers.
//
// No task preview-audio route exists (checked against vts/api/main.py): the
// brief explicitly allows shipping without it rather than blocking, so the
// preview <audio> renders with no src and a "preview unavailable" label.

const voiceDialog = document.getElementById("voice-resolution-dialog");
const voiceListEl = document.getElementById("voice-list");
const voiceListEmptyEl = document.getElementById("voice-list-empty");
const voiceSaveBtn = document.getElementById("voice-save");
const voiceSaveContinueBtn = document.getElementById("voice-save-continue");
const voiceCancelBtn = document.getElementById("voice-cancel");
const voiceDialogErrorEl = document.getElementById("voice-dialog-error");

const NEW_PERSON_VALUE = "__new__";

let voiceDialogState = null; // { taskId, rows: [...], dirty }

// True while a save is on the wire. A save embeds every voice's clip through
// the diarization sidecar and re-renders + re-indexes the transcript before it
// answers; on prod (2026-10-11) that took ~11 s. With nothing on screen saying
// so, the button was clicked four more times, every click a whole new save —
// which is how each voice of that task collected 3–4 identical fragments, and
// why "Save & continue" looked broken while the dialog closed on the first
// answer. The server now serialises saves of one task; this makes the wait
// visible and refuses to start a second one from the same dialog.
let voiceSaveInFlight = false;

function setVoiceSaveBusy(busy, pressedBtn) {
  voiceSaveInFlight = busy;
  [voiceSaveBtn, voiceSaveContinueBtn, voiceCancelBtn].forEach((btn) => {
    if (btn) btn.disabled = busy;
  });
  // The pressed button says what it is doing; the label comes back from its
  // own i18n key, so a locale change mid-save cannot leave a stale string.
  if (pressedBtn) {
    pressedBtn.textContent = busy
      ? t("voices.dialog.saving")
      : t(pressedBtn.dataset.i18n);
  }
  voiceDialog?.setAttribute("aria-busy", busy ? "true" : "false");
}

function showVoiceDialogError(message) {
  if (!voiceDialogErrorEl) return;
  voiceDialogErrorEl.textContent = message || "";
  voiceDialogErrorEl.classList.toggle("hidden", !message);
}

// One row's mutable UI state, seeded from speaker_matches.json.
// ---------------------------------------------------------------------------
// Speakers panel in the task card (redesign v2).
//
// The bindings existed only inside the voice-resolution dialog, so who is in a
// recording — and who they were bound to — was invisible until you went looking
// for it. The panel shows that in the card, and each row is a way into the
// existing speaker picker rather than a second implementation of it.
//
// Loaded lazily on first expand: /speaker-matches is a real request, and most
// cards are never expanded.

async function loadSpeakerPanel(taskEl, taskId) {
  const box = taskEl.querySelector(".speaker-box");
  if (!box || taskEl._speakerPanelLoading) return;
  taskEl._speakerPanelLoading = true;
  try {
    const [matches, speakers] = await Promise.all([
      api(`/api/tasks/${encodeURIComponent(taskId)}/speaker-matches`),
      api("/api/speakers"),
    ]);
    const allSpeakers = Array.isArray(speakers) ? speakers : [];
    const labels = Object.keys(matches || {}).sort();
    // Reuse buildVoiceRow: the "which person is this bound to" logic is subtle
    // (a saved decision outranks the auto-match, an anonymous decision stands)
    // and duplicating it here would let the panel and the dialog disagree.
    taskEl._speakerRows = labels
      .map((label) => buildVoiceRow(label, matches[label] || {}, allSpeakers))
      .sort((a, b) => b.share - a.share);
    renderSpeakerPanel(taskEl, taskId);
  } catch (err) {
    console.error("Failed to load speakers for the task panel", err);
    // Leave the panel hidden rather than showing an empty shell: a card with no
    // diarization legitimately has nothing here.
  } finally {
    taskEl._speakerPanelLoading = false;
  }
}



function renderSpeakerPanel(taskEl, taskId) {
  const box = taskEl.querySelector(".speaker-box");
  const list = box?.querySelector(".speaker-box-list");
  const countEl = box?.querySelector(".speaker-box-count");
  const rows = Array.isArray(taskEl._speakerRows) ? taskEl._speakerRows : [];
  if (!box || !list) return;

  // Shown whenever diarization produced speakers — not only while the task is
  // waiting on input (Victor's call).
  box.classList.toggle("hidden", rows.length === 0);
  if (!rows.length) return;

  // Count what is LEFT TO DO, not what is done: "2 still to bind" says what to
  // do next, while "1 of 3 bound" makes the reader subtract to find that out.
  // It also disappears on its own once everything is bound. A voice marked as
  // noise is settled, so it is not pending.
  const pending = rows.filter(
    (r) => !r.noise && !(r.decidedSpeakerId || (r.outcome === "auto" && r.matchedSpeakerId)),
  ).length;
  if (countEl) {
    countEl.textContent = pending
      ? t("speakers.panel.pending", { count: pending })
      : t("speakers.panel.count", { count: rows.length });
    countEl.classList.toggle("is-pending", pending > 0);
  }

  list.textContent = "";
  const play = makePreviewPlayer(list, () => taskId);
  for (const row of rows) {
    list.appendChild(
      buildSpeakerRow(row, {
        variant: "panel",
        playPreview: play,
        // A chip binds straight away; the action opens the picker.
        onPickPerson: (r, speakerId) => {
          if (speakerId) void bindSpeakerRow(taskEl, taskId, r, speakerId);
          else openSpeakerPanelPicker(taskEl, taskId, r);
        },
        // Marking noise is a decision like any other, so it saves immediately —
        // the panel has no Save button to defer it to.
        onNoiseChange: (r) => {
          void bindSpeakerRow(taskEl, taskId, r, r.selection === NEW_PERSON_VALUE ? null : r.selection);
        },
      })
    );
  }
}

// One row -> the existing picker, including "new person". It used to offer
// existing people only, on the grounds that naming belonged to the registry
// dialog; in practice that left a voice nobody had met yet with no way to be
// named from the card, which is where people go looking (reported 2026-10-11).
// The person is created by the same save that binds it (`bind_new`), so the
// server writes person, fragment and decision in one transaction — never a
// named person with nothing attached when the save fails.
// Mirrors speaker_match_max_distance_candidate in vts/core/config.py: past this
// the matcher does not treat it as a candidate at all, so neither should we.
const SPEAKER_CANDIDATE_MAX_DISTANCE = 0.55;

// Shared by the picker dialog and the similarity chips: both end in the same
// whole-set resubmit, and two copies of that payload would drift apart.
async function bindSpeakerRow(taskEl, taskId, row, speakerId, opts = {}) {
  // `newName`: bind this row to a person who does not exist yet.
  const newName = String(opts.newName || "").trim();
  const previous = row.selection;
  const previousNoise = row.noise;
  row.selection = speakerId || NEW_PERSON_VALUE;
  // Binding a person clears noise (the panel's equivalent of what
  // onVoiceRowRebind does for the dialog): "not a person" and "is Anna" cannot
  // both hold, and the resolution below would carry both.
  if (speakerId || newName) row.noise = false;
  const rows = Array.isArray(taskEl._speakerRows) ? taskEl._speakerRows : [row];
  const resolutions = rows.map((r) => {
    const chosen = r.options.find((o) => o.speaker_id === r.selection);
    const base = {
      speaker_label: r.label,
      outcome: r.outcome,
      distance: chosen && typeof chosen.distance === "number" ? chosen.distance : r.matchedDistance,
      is_noise: r.noise,
    };
    if (r === row && newName) {
      // A new person is a hand-made binding by definition — the matcher had
      // nobody to offer — so its clip is exactly the fragment worth keeping.
      return { ...base, action: "bind_new", new_name: newName, add_fragment: true };
    }
    if (r.selection === NEW_PERSON_VALUE) {
      return { ...base, action: "leave_anonymous", add_fragment: false };
    }
    if (r.outcome === "auto" && r.selection === r.matchedSpeakerId) {
      // Confirming the auto-match adds nothing: the person was recognised BY an
      // existing fragment, so a new one from this clip is a near-duplicate of it.
      // Skipping it is also what keeps the registry from growing forever — see
      // the add_fragment note below.
      return { ...base, action: "accept_auto", speaker_id: r.selection, add_fragment: false };
    }
    // A hand-made binding means the matcher did NOT recognise this voice, so the
    // clip covers something the registry is missing and is worth keeping
    // (vts-k5va). The panel used to hard-code false here, so binding from the
    // card created the person but never any fragment — "персоны есть, а
    // фрагментов у них нет".
    //
    // This grows the registry without a prune, which is safe precisely because
    // it is gated on a MANUAL binding: every fragment raises the chance the next
    // meeting resolves to `auto` above, which adds nothing. The loop damps
    // itself. Matching takes MIN(cosine_distance) over a person's fragments, so
    // extra samples widen coverage (a different mic, a noisier room) rather than
    // dilute an average.
    return { ...base, action: "bind_existing", speaker_id: r.selection, add_fragment: true };
  });
  // A task parked in awaiting_input is waiting for exactly this: once no voice
  // is left undecided, binding the last one should let it carry on rather than
  // making the user find the dialog just to press Continue. A voice marked as
  // noise counts as decided — it is not a person and never will be.
  const stillUndecided = rows.some(
    (r) => !r.noise && r.selection === NEW_PERSON_VALUE && !r.hasDecision && !(r === row && newName),
  );
  const awaiting = taskEl._runtime?.baseStatus === "awaiting_input";
  const continueTask = awaiting && !stillUndecided;

  try {
    await api(`/api/tasks/${encodeURIComponent(taskId)}/speakers`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ resolutions, continue_task: continueTask }),
    });
  } catch (err) {
    // Not the console alone: from the card that read as a chip that does
    // nothing — the same "it doesn't work" the dialog's silent catch produced.
    console.error("Failed to bind the speaker", err);
    row.selection = previous;
    row.noise = previousNoise;
    window.alert(t("voices.dialog.save_failed", { error: err?.message || String(err) }));
    return;
  }
  if (!taskEl.classList.contains("list-row")) await loadSpeakerPanel(taskEl, taskId);
  if (continueTask) {
    // Same in-place refresh the dialog uses: loadTasks() would rebuild the list
    // and collapse the card the user is working in (bug #3, vts-552).
    await refreshTaskInPlace(taskId);
  }
}

function openSpeakerPanelPicker(taskEl, taskId, row) {
  const candidates = row.options
    .filter((o) => o.speaker_id !== NEW_PERSON_VALUE)
    .map((o) => ({ id: o.speaker_id, name: o.name, distance: o.distance }));
  openSpeakerPicker({
    title: t("speakers.panel.pick_title", { label: row.displayLabel }),
    candidates,
    allowNew: true,
    emptyText: t("speakers.panel.pick_empty"),
    onPick: async (item) => {
      if (item.isNew) {
        const name = window.prompt(t("speakers.registry.move_new_name_prompt"));
        // Cancelled or blank: leave the picker open, nothing was decided.
        if (!name || !name.trim()) return;
        closeSpeakerPicker();
        await bindSpeakerRow(taskEl, taskId, row, null, { newName: name });
        return;
      }
      closeSpeakerPicker();
      await bindSpeakerRow(taskEl, taskId, row, item.id);
    },
  });
}

function buildVoiceRow(label, match, allSpeakers) {
  const outcome = match.outcome === "auto" || match.outcome === "grey" || match.outcome === "miss"
    ? match.outcome
    : "miss";
  const candidates = Array.isArray(match.candidates) ? match.candidates : [];
  const candidateIds = new Set(candidates.map((c) => String(c.speaker_id)));
  // Sort ALL speakers by distance: matched candidates first (already ranked
  // by the matcher), then speakers absent from candidates (no comparable
  // distance — matching had zero fragments to compare, not "infinitely far"),
  // by name so the tail is at least stable/scannable.
  const unmatched = allSpeakers
    .filter((sp) => !candidateIds.has(String(sp.id)))
    .slice()
    .sort((a, b) => String(a.name).localeCompare(String(b.name)));
  const ranked = candidates
    .slice()
    .sort((a, b) => (Number(a.distance) || 0) - (Number(b.distance) || 0))
    .map((c) => ({ speaker_id: String(c.speaker_id), name: c.name, distance: c.distance }));
  const options = ranked.concat(
    unmatched.map((sp) => ({ speaker_id: String(sp.id), name: sp.name, distance: null }))
  );
  // A saved decision wins over the auto-match: reopening the dialog shows what
  // the operator bound (bug #1, vts-552). decided_speaker_id is the person they
  // chose; if it's still a selectable option, preselect it. A decision that
  // left the label anonymous (decided_speaker_id null but a decision exists) is
  // NOT auto-preselected to a candidate — the operator's "anonymous" stands, so
  // it falls through to "add new". Otherwise fall back to the auto-match rule.
  const decidedSpeakerId = match.decided_speaker_id ? String(match.decided_speaker_id) : null;
  const hasDecision = match.decided_is_noise !== null && match.decided_is_noise !== undefined;
  const decidedIsSelectable = decidedSpeakerId && options.some((o) => o.speaker_id === decidedSpeakerId);
  let initialSelection;
  if (decidedIsSelectable) {
    initialSelection = decidedSpeakerId;
  } else if (hasDecision) {
    // Decided anonymous (or the bound person was deleted) -> leave as "add new".
    initialSelection = NEW_PERSON_VALUE;
  } else {
    initialSelection = outcome !== "miss" && options.length > 0
      ? options[0].speaker_id
      : NEW_PERSON_VALUE;
  }
  return {
    label,
    outcome,
    // The transcript-consistent "Голос N" / name label shown to the operator,
    // instead of the raw SPEAKER_NN tag (bug #2, vts-552). Falls back to the
    // technical tag if the backend didn't supply one.
    displayLabel: typeof match.display_label === "string" && match.display_label
      ? match.display_label
      : label,
    matchedSpeakerId: match.speaker_id ? String(match.speaker_id) : null,
    // Exposed for the card's speakers panel, which must tell an operator's saved
    // decision apart from the dialog's pre-fill (see the `bound` check there).
    decidedSpeakerId,
    hasDecision,
    matchedDistance: typeof match.distance === "number" ? match.distance : null,
    options,
    selection: initialSelection,
    initialSelection,
    newName: "",
    addFragment: outcome !== "miss", // default ON for grey/auto; irrelevant (hidden) for miss's initial "add new"
    // Set once the user actually changes the dropdown away from a bound
    // candidate that had a fragment saved by THIS task in a prior save of
    // this same dialog session — drives the rollback confirm. Real backend
    // rollback keys off source_task_id; the UI only needs to know whether
    // the previous save's resolution for this label bound a candidate and
    // added a fragment, tracked via savedBinding below.
    savedBinding: null, // { speaker_id, addedFragment: bool } after a "Save" for this label
    // Noise flag (vts-552): the operator's saved decision wins over the
    // matcher's auto-detection when a decision exists (bug #1), so a reopened
    // dialog reflects what they chose. noiseAuto still records the MATCHER's
    // suggestion (drives the "auto" hint); noiseInitial is the dirty baseline;
    // noise is the live value.
    noise: hasDecision ? Boolean(match.decided_is_noise) : Boolean(match.noise),
    noiseInitial: hasDecision ? Boolean(match.decided_is_noise) : Boolean(match.noise),
    noiseAuto: Boolean(match.noise),
    share: typeof match.share === "number" ? match.share : 0,
    seconds: typeof match.seconds === "number" ? match.seconds : 0,
  };
}

function isVoiceRowDirty(row) {
  if (row.selection !== row.initialSelection) return true;
  if (row.selection === NEW_PERSON_VALUE && row.newName.trim()) return true;
  const defaultAddFragment = row.outcome !== "miss";
  if (row.selection !== NEW_PERSON_VALUE && row.addFragment !== defaultAddFragment) return true;
  if (row.noise !== row.noiseInitial) return true;
  return false;
}

function isVoiceDialogDirty() {
  if (!voiceDialogState) return false;
  return voiceDialogState.rows.some(isVoiceRowDirty);
}

function glyphForOutcome(outcome) {
  if (outcome === "auto") return "🟢";
  if (outcome === "grey") return "🟡";
  return "🔴";
}

// ---------------------------------------------------------------------------
// One speaker row, used by BOTH the resolution dialog and the card panel.
//
// These started as two implementations of the same thing and immediately began
// to drift — the panel had chips and a play button the dialog lacked, the
// dialog had a noise checkbox and a fragment option the panel lacked, and each
// had its own idea of what "bound" meant. One builder, two variants of the same
// markup, so a fix lands in both places at once.
//
// variant "dialog": the full row — select, new-name input, add-fragment.
// variant "panel":  the compact row — bound name or a pick action.
// Both get the play control, the similarity chips and the noise toggle.
function buildSpeakerRow(row, opts) {
  const { variant, onRebind, onPickPerson, onNoiseChange, playPreview } = opts;
  const li = document.createElement("li");
  li.className = "tokens-row voice-row";
  if (variant === "panel") li.classList.add("voice-row-compact");
  li.dataset.speakerLabel = row.label;

  // Outcome glyph: auto / grey / miss at a glance. Dialog only — the panel says
  // the same thing through the bound name or the "pick" action.
  if (variant === "dialog") {
    // A dot, not an emoji: the emoji rendered as tofu wherever the emoji font is
    // missing, and it could not follow the theme. Same vocabulary the task card
    // uses for status.
    const glyph = document.createElement("span");
    glyph.className = `voice-glyph outcome-${row.outcome}`;
    glyph.title = t(`voices.status.${row.outcome}`);
    glyph.setAttribute("aria-label", t(`voices.status.${row.outcome}`));
    li.appendChild(glyph);
  }

  // Play/stop the preview clip. Stop rather than pause: the clips are a few
  // seconds long, so resuming from the middle is never what you want.
  const play = document.createElement("button");
  play.type = "button";
  play.className = "voice-play-btn";
  play.setAttribute("aria-label", t("voices.row.play"));
  play.setAttribute("data-tooltip", t("voices.row.play"));
  play.innerHTML = '<svg viewBox="0 0 24 24" aria-hidden="true"><path class="play-icon" d="m9 7 9 5-9 5z"/><rect class="stop-icon hidden" x="8" y="8" width="8" height="8" rx="1.5"/></svg>';
  play.addEventListener("click", () => playPreview(row, play));
  li.appendChild(play);

  const body = document.createElement("div");
  body.className = "voice-row-body";

  const head = document.createElement("div");
  head.className = "voice-row-head";

  const labelEl = document.createElement("span");
  labelEl.className = "voice-row-label";
  // The transcript-consistent "Голос N" / name label, not the raw technical
  // SPEAKER_NN tag (bug #2, vts-552).
  labelEl.textContent = row.displayLabel;
  head.appendChild(labelEl);

  // Share display (vts-552): "13% · 2:05". row.seconds is the REAL diarized
  // speaking time — not share * media length, which over-states it because the
  // media includes silence. Falls back to percent alone for older tasks.
  const shareEl = document.createElement("span");
  shareEl.className = "voice-row-share";
  const percent = Math.round(row.share * 100);
  shareEl.textContent = row.seconds > 0
    ? t("voices.row.share", { percent, duration: formatDuration(row.seconds) })
    : t("voices.row.share_percent_only", { percent });
  head.appendChild(shareEl);

  // Noise: not a person and never will be, so a row marked as noise is settled.
  const noiseWrap = document.createElement("label");
  noiseWrap.className = "voice-row-noise-toggle";
  const noiseBox = document.createElement("input");
  noiseBox.type = "checkbox";
  noiseBox.checked = row.noise;
  noiseBox.addEventListener("change", () => {
    row.noise = noiseBox.checked;
    // Marking noise clears the binding: the two are mutually exclusive, and
    // sending both would be a contradictory resolution. Unchecking does NOT
    // restore the old person — the row simply goes back to undecided, because
    // guessing which binding to revive is worse than asking again.
    if (row.noise && row.selection !== NEW_PERSON_VALUE) {
      row.selection = NEW_PERSON_VALUE;
      if (select) select.value = NEW_PERSON_VALUE;
      nameInput?.classList.remove("hidden");
      fragmentLabel?.classList.add("hidden");
    }
    li.classList.toggle("voice-row-noise", row.noise);
    onNoiseChange?.(row, noiseBox.checked);
  });
  const noiseText = document.createElement("span");
  noiseText.textContent = t("voices.row.noise");
  noiseWrap.append(noiseBox, noiseText);
  head.appendChild(noiseWrap);

  let select = null;
  let nameInput = null;
  let fragmentLabel = null;

  if (variant === "dialog") {
    select = document.createElement("select");
    select.className = "voice-select";
    const addNewOption = () => {
      const opt = document.createElement("option");
      opt.value = NEW_PERSON_VALUE;
      opt.textContent = t("voices.row.new_person");
      return opt;
    };
    // miss: "<Add new person>" at the TOP (the model missed; the person list
    // still follows in case the user recognises the voice by ear anyway).
    if (row.outcome === "miss") select.appendChild(addNewOption());
    row.options.forEach((option) => {
      const el = document.createElement("option");
      el.value = option.speaker_id;
      el.textContent = option.name;
      select.appendChild(el);
    });
    // grey/auto: "<Add new person>" at the BOTTOM — a candidate is likelier.
    if (row.outcome !== "miss") select.appendChild(addNewOption());
    select.value = row.selection;
    head.appendChild(select);
  } else {
    // Panel: the answer to the row, or the way to give one.
    const bound = row.options.find((o) => o.speaker_id === row.selection)
      && row.selection !== NEW_PERSON_VALUE
      && (row.decidedSpeakerId || (row.outcome === "auto" && row.matchedSpeakerId));
    const action = document.createElement("button");
    action.type = "button";
    action.className = "btn-link voice-row-action";
    action.textContent = bound
      ? (row.options.find((o) => o.speaker_id === row.selection) || {}).name
      : t("speakers.panel.pick");
    action.addEventListener("click", () => onPickPerson(row));
    head.appendChild(action);
    if (!bound) li.classList.add("voice-row-unbound");
  }

  body.appendChild(head);

  if (variant === "dialog") {
    nameInput = document.createElement("input");
    nameInput.type = "text";
    nameInput.className = "voice-new-name";
    nameInput.maxLength = 255;
    nameInput.placeholder = t("voices.row.name_placeholder");
    nameInput.value = row.newName;
    nameInput.classList.toggle("hidden", row.selection !== NEW_PERSON_VALUE);
    body.appendChild(nameInput);

    fragmentLabel = document.createElement("label");
    fragmentLabel.className = "voice-add-fragment";
    const fragmentCheckbox = document.createElement("input");
    fragmentCheckbox.type = "checkbox";
    fragmentCheckbox.checked = row.addFragment;
    fragmentLabel.appendChild(fragmentCheckbox);
    fragmentLabel.appendChild(document.createTextNode(t("voices.row.add_fragment")));
    // Only meaningful when binding to an existing candidate; hidden while "add
    // new" is selected, where the first fragment is implied rather than optional.
    fragmentLabel.classList.toggle("hidden", row.selection === NEW_PERSON_VALUE);
    body.appendChild(fragmentLabel);

    select.addEventListener("change", () => {
      const previousSelection = row.selection;
      onRebind(row, select.value, previousSelection);
      nameInput.classList.toggle("hidden", row.selection !== NEW_PERSON_VALUE);
      fragmentLabel.classList.toggle("hidden", row.selection === NEW_PERSON_VALUE);
      if (row.selection === NEW_PERSON_VALUE) nameInput.focus();
    });
    nameInput.addEventListener("input", () => { row.newName = nameInput.value; });
    fragmentCheckbox.addEventListener("change", () => { row.addFragment = fragmentCheckbox.checked; });
  }

  // Similarity chips: the matcher's nearest candidates, one click from binding.
  // Only for rows nobody is bound to — anything inside the auto threshold was
  // already decided, so listing candidates there restates a decision instead of
  // helping make one.
  const settled = row.decidedSpeakerId || (row.outcome === "auto" && row.matchedSpeakerId);
  if (!settled) {
    const near = row.options
      .filter((o) => typeof o.distance === "number" && o.distance <= SPEAKER_CANDIDATE_MAX_DISTANCE)
      .slice(0, 3);
    if (near.length) {
      const hints = document.createElement("div");
      hints.className = "voice-row-hints";
      const caption = document.createElement("span");
      caption.className = "voice-row-hints-label";
      caption.textContent = t("speakers.panel.looks_like");
      hints.appendChild(caption);
      for (const cand of near) {
        const chip = document.createElement("button");
        chip.type = "button";
        chip.className = "speaker-chip";
        const chipName = document.createElement("span");
        chipName.textContent = cand.name;
        const chipPct = document.createElement("span");
        chipPct.className = "speaker-chip-pct";
        // Cosine distance -> readable similarity. The metric really is 0..1
        // (speaker_match_max_distance_* in vts/core/config.py), so 1 - d is
        // honest rather than a curve invented for the display.
        chipPct.textContent = `${Math.round((1 - cand.distance) * 100)}%`;
        chip.append(chipName, chipPct);
        chip.addEventListener("click", () => {
          if (variant === "dialog") {
            onRebind(row, cand.speaker_id, row.selection);
            if (select) select.value = row.selection;
            nameInput?.classList.toggle("hidden", row.selection !== NEW_PERSON_VALUE);
            fragmentLabel?.classList.toggle("hidden", row.selection === NEW_PERSON_VALUE);
          } else {
            onPickPerson(row, cand.speaker_id);
          }
        });
        hints.appendChild(chip);
      }
      body.appendChild(hints);
    }
  }

  // Auto-detected-noise hint: only when the matcher set the flag.
  if (row.noiseAuto) {
    const hint = document.createElement("span");
    hint.className = "voice-row-noise-hint";
    hint.textContent = t("voices.row.noise_auto_hint");
    body.appendChild(hint);
  }

  li.classList.toggle("voice-row-noise", row.noise);
  li.appendChild(body);
  return li;
}

// One <audio> per surface, created on first use. Stopping the previous clip
// before starting another is the point: comparing voices means hearing them in
// turn, not at once.
function makePreviewPlayer(host, getTaskId) {
  return (row, btn) => {
    if (!host._previewAudio) {
      host._previewAudio = new Audio();
      host._previewAudio.preload = "none";
    }
    const audio = host._previewAudio;
    const stopAll = () => {
      host.querySelectorAll(".voice-play-btn.playing").forEach((el) => {
        el.classList.remove("playing");
        el.querySelector(".play-icon")?.classList.remove("hidden");
        el.querySelector(".stop-icon")?.classList.add("hidden");
      });
    };
    const playingThis = host._previewLabel === row.label && !audio.paused;
    audio.pause();
    stopAll();
    if (playingThis) {
      host._previewLabel = null;
      return;
    }
    // buildPath, not a bare URL: an admin viewing another user's task has
    // state.actingAs set, and the endpoint needs that param to authorize the
    // fetch — without it the request 404s (vts-552).
    audio.src = buildPath(
      `/api/tasks/${encodeURIComponent(getTaskId())}/speaker-previews/${encodeURIComponent(row.label)}/0/audio`
    );
    host._previewLabel = row.label;
    btn.classList.add("playing");
    btn.querySelector(".play-icon")?.classList.add("hidden");
    btn.querySelector(".stop-icon")?.classList.remove("hidden");
    const reset = () => {
      btn.classList.remove("playing");
      btn.querySelector(".play-icon")?.classList.remove("hidden");
      btn.querySelector(".stop-icon")?.classList.add("hidden");
    };
    audio.onended = reset;
    audio.onerror = () => {
      reset();
      btn.classList.add("no-preview");
      btn.setAttribute("data-tooltip", t("voices.row.preview_unavailable"));
    };
    void audio.play().catch(reset);
  };
}

function renderVoiceList() {
  if (!voiceListEl || !voiceDialogState) return;
  voiceListEl.innerHTML = "";
  const rows = voiceDialogState.rows;
  voiceListEmptyEl?.classList.toggle("hidden", rows.length > 0);
  voiceListEl.classList.toggle("hidden", rows.length === 0);

  const play = makePreviewPlayer(voiceListEl, () => voiceDialogState.taskId);
  rows.forEach((row) => {
    voiceListEl.appendChild(
      buildSpeakerRow(row, {
        variant: "dialog",
        onRebind: onVoiceRowRebind,
        playPreview: play,
      })
    );
  });
}

// Rebind-with-fragment-rollback confirm (spec "Откат фрагмента при
// перепривязке"): fires only when overriding a binding that THIS dialog
// session already saved with a fragment for this task. The actual rollback
// (deleting the VoiceSample whose source_task_id == this task) happens
// server-side keyed off source_task_id; this is only the UI confirmation.
function onVoiceRowRebind(row, newValue, previousValue) {
  // Picking a person clears the noise flag — the same exclusivity, from the
  // other side. Handled here so both the <select> and the similarity chips get
  // it, since both route through this function.
  if (newValue !== NEW_PERSON_VALUE && row.noise) {
    row.noise = false;
    const li = voiceListEl?.querySelector(`[data-speaker-label="${CSS.escape(row.label)}"]`);
    li?.classList.remove("voice-row-noise");
    const box = li?.querySelector(".voice-row-noise-toggle input");
    if (box) box.checked = false;
  }

  if (
    row.savedBinding &&
    row.savedBinding.addedFragment &&
    row.savedBinding.speaker_id === previousValue &&
    newValue !== previousValue
  ) {
    const prevName = (row.options.find((o) => o.speaker_id === previousValue) || {}).name || previousValue;
    if (!window.confirm(t("voices.confirm.rollback", { name: prevName }))) {
      // Revert the <select> back to its previous value without applying the change.
      const selectEl = voiceListEl?.querySelector(
        `[data-speaker-label="${CSS.escape(row.label)}"] .voice-select`
      );
      if (selectEl) selectEl.value = previousValue;
      return;
    }
  }
  row.selection = newValue;
}

// Maps outcome + prior/current binding to the MatchDecision.outcome the
// backend expects (see the spec's "Исходы" table). Mirrors it exactly so the
// calibration data the backend accumulates is meaningful.
function resolveOutcomeCode(row) {
  const boundExisting = row.selection !== NEW_PERSON_VALUE;
  if (row.outcome === "miss") {
    return boundExisting ? "manual_match" : "left_anonymous";
  }
  if (row.outcome === "auto") {
    // matchedSpeakerId is the auto-bound candidate; unchanged selection = accepted.
    return boundExisting && row.selection === row.matchedSpeakerId ? "auto_accepted" : "auto_overridden";
  }
  // grey
  if (!boundExisting) return "left_anonymous";
  return row.selection === row.options[0]?.speaker_id ? "confirmed" : "rejected";
}

function buildResolutions() {
  return voiceDialogState.rows.map((row) => {
    const bindingNew = row.selection === NEW_PERSON_VALUE;
    const outcomeCode = resolveOutcomeCode(row);
    const distance = row.options.find((o) => o.speaker_id === row.selection);
    const base = {
      speaker_label: row.label,
      outcome: outcomeCode,
      distance: distance && typeof distance.distance === "number" ? distance.distance : row.matchedDistance,
      is_noise: row.noise,
    };
    if (bindingNew) {
      if (row.newName.trim()) {
        return { ...base, action: "bind_new", new_name: row.newName.trim(), add_fragment: true };
      }
      return { ...base, action: "leave_anonymous", add_fragment: false };
    }
    if (row.outcome === "auto" && row.selection === row.matchedSpeakerId) {
      return { ...base, action: "accept_auto", speaker_id: row.selection, add_fragment: row.addFragment };
    }
    return { ...base, action: "bind_existing", speaker_id: row.selection, add_fragment: row.addFragment };
  });
}

function anyVoiceLeftAnonymous() {
  return voiceDialogState.rows.some(
    (row) => row.selection === NEW_PERSON_VALUE && !row.newName.trim()
  );
}

// Edit-after-summarization confirm (spec "Правка после начала суммаризации"):
// fires only if the task's summary has already started/finished. Reuses the
// same task list the main render loop already fetched rather than a fresh
// request — the dialog is opened from a rendered task row.
function taskSummaryStarted(taskId) {
  const taskEl = findTaskEl(taskId);
  const runtime = taskEl && taskEl._runtime;
  if (!runtime) return false;
  if (runtime.summaryReady) return true;
  const currentStep = String(runtime.currentStepName || "");
  return currentStep.startsWith("summarize") || currentStep.startsWith("finalize");
}

async function submitVoiceResolutions(continueTask) {
  if (!voiceDialogState || voiceSaveInFlight) return;
  // Capture before closeVoiceDialog nulls voiceDialogState — used to re-fetch
  // the transcript tab after the save so renamed/noise speakers re-render.
  const voiceTaskId = voiceDialogState.taskId;
  if (continueTask && anyVoiceLeftAnonymous()) {
    if (!window.confirm(t("voices.confirm.anonymous"))) return;
  }
  // Only warn about post-summarization edits when this dialog is reopened on
  // a task that already has a saved binding from a prior visit (i.e. this is
  // truly an edit, not the first-time resolution before anything downstream ran).
  const hadPriorSave = voiceDialogState.rows.some((row) => row.savedBinding !== null);
  if (hadPriorSave && taskSummaryStarted(voiceDialogState.taskId)) {
    if (!window.confirm(t("voices.confirm.edit_after_summary"))) return;
  }
  const resolutions = buildResolutions();
  const pressedBtn = continueTask ? voiceSaveContinueBtn : voiceSaveBtn;
  showVoiceDialogError("");
  setVoiceSaveBusy(true, pressedBtn);
  try {
    await api(`/api/tasks/${encodeURIComponent(voiceDialogState.taskId)}/speakers`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ resolutions, continue_task: continueTask }),
    });
  } catch (err) {
    // It used to end here, in the console only: the dialog simply stayed put,
    // which reads exactly like a button that does nothing.
    console.error("Failed to save voice resolutions", err);
    setVoiceSaveBusy(false, pressedBtn);
    showVoiceDialogError(t("voices.dialog.save_failed", { error: err?.message || String(err) }));
    return;
  }
  setVoiceSaveBusy(false, pressedBtn);
  // Record what was just saved so a later rebind in the same session (dialog
  // reopened without a page reload) can detect the rollback case, and reset
  // dirty tracking to the just-saved state.
  voiceDialogState.rows.forEach((row) => {
    row.savedBinding = row.selection !== NEW_PERSON_VALUE
      ? { speaker_id: row.selection, addedFragment: row.addFragment }
      : null;
    row.initialSelection = row.selection;
  });
  closeVoiceDialog({ skipConfirm: true });
  // Refresh this task IN PLACE (not loadTasks(), which rebuilds the whole list
  // and collapses the card — bug #3, vts-552). Preserves the expanded card and
  // its active tab.
  await refreshTaskInPlace(voiceTaskId);
  // Re-render the raw transcript for this task if it's the active tab, so the
  // just-saved speaker names / noise flags take effect without a manual reload.
  const found = findTaskEl(voiceTaskId);
  // A Processing row has no tabs and no speakers panel (vts-6ybt).
  const taskEl = found && !found.classList.contains("list-row") ? found : null;
  if (taskEl && getActiveTabName(taskEl) === "transcript") {
    await loadTabContent(taskEl, voiceTaskId, "transcript");
  }
  // The card's speakers panel shows the same bindings this dialog just changed.
  // Without this the two disagree on screen until the card is collapsed and
  // reopened. Only reload a panel that has already been populated — an untouched
  // card should stay lazy.
  if (taskEl && taskEl._speakerRows) {
    await loadSpeakerPanel(taskEl, voiceTaskId);
  }
}

function closeVoiceDialog(opts = {}) {
  // Not while a save is on the wire: closing would null voiceDialogState under
  // the pending request, and the user would be left not knowing whether it
  // landed. The save path closes the dialog itself once it has answered.
  if (voiceSaveInFlight && !opts.skipConfirm) return;
  if (!opts.skipConfirm && isVoiceDialogDirty()) {
    if (!window.confirm(t("voices.confirm.discard"))) return;
  }
  voiceDialogState = null;
  if (voiceDialog?.open) voiceDialog.close();
}

async function openVoiceDialog(taskId, paused) {
  if (!voiceDialog) return;
  showVoiceDialogError("");
  let matches;
  let speakers;
  try {
    [matches, speakers] = await Promise.all([
      api(`/api/tasks/${encodeURIComponent(taskId)}/speaker-matches`),
      api("/api/speakers"),
    ]);
  } catch (err) {
    console.error("Failed to load voice matches", err);
    return;
  }
  const allSpeakers = Array.isArray(speakers) ? speakers : [];
  const labels = Object.keys(matches || {}).sort();
  voiceDialogState = {
    taskId,
    paused: Boolean(paused),
    // Rows sorted by speaking share, loudest first (vts-552).
    rows: labels
      .map((label) => buildVoiceRow(label, matches[label] || {}, allSpeakers))
      .sort((a, b) => b.share - a.share),
  };
  renderVoiceList();
  if (typeof voiceDialog.showModal === "function") {
    voiceDialog.showModal();
  } else {
    voiceDialog.setAttribute("open", "");
  }
  // "Save & continue" only makes sense on a paused (awaiting_input) task —
  // hide it when resolving/editing on a task that isn't waiting (vts-552).
  if (voiceSaveContinueBtn) {
    voiceSaveContinueBtn.classList.toggle("hidden", !voiceDialogState.paused);
  }
}

voiceSaveBtn?.addEventListener("click", () => {
  void submitVoiceResolutions(false);
});
voiceSaveContinueBtn?.addEventListener("click", () => {
  void submitVoiceResolutions(true);
});
voiceCancelBtn?.addEventListener("click", () => {
  closeVoiceDialog();
});
document.getElementById("voice-close-btn")?.addEventListener("click", () => {
  closeVoiceDialog();
});
voiceDialog?.addEventListener("cancel", (event) => {
  // Esc fires the native `cancel` event before closing; intercept so the
  // dirty-check confirm runs (backdrop click and the close button already go
  // through closeVoiceDialog via their own handlers, but Esc bypasses those).
  event.preventDefault();
  closeVoiceDialog();
});

