// time-left.js — how long a step takes on this server, and the time a running run has left.
// Classic script: shares the global scope with the files index.html loads before it.
//
// The server measures (GET /api/progress-weights: averages over recent runs,
// per second of the recording for the long steps); this file is the only place
// that turns them into an estimate. The bar's shares (getStepWeight) use the
// same numbers.

// {perAudioSecond, seconds}, each {step: number}; null until loaded.
let serverStepTimings = null;

function setServerStepTimings(data) {
  const map = (value) => (value && typeof value === "object" ? value : {});
  serverStepTimings = {
    perAudioSecond: map(data && data.step_seconds_per_audio_second),
    seconds: map(data && data.step_seconds),
  };
}

// ---- the server's clock ----
//
// A step's start is the server's time, the browser's clock may be minutes off.
// Every API answer carries the server's time in its Date header, to the second.

const CLOCK_TOLERANCE_MS = 2000;
let serverClockAheadMs = 0;

function noteServerClock(dateHeader) {
  const at = Date.parse(dateHeader || "");
  if (!Number.isFinite(at)) return;
  const ahead = at - Date.now();
  serverClockAheadMs = Math.abs(ahead) > CLOCK_TOLERANCE_MS ? ahead : 0;
}

// A server timestamp in ms as this browser's clock would have read it.
function fromServerClock(ms) {
  return ms === null ? null : ms - serverClockAheadMs;
}

// ---- how long a step takes ----

// A step's usual time in seconds for this run's recording; null when it is not
// known (too few runs measured, or the recording's length is not known yet).
function measuredStepSeconds(runtime, stepName) {
  // Not asked for: the step is empty.
  if (stepName === "diarize" && !runtime.diarizeEnabled) return 0;
  if (!serverStepTimings) return null;
  // An uploaded file is there already; only links were measured.
  if (stepName === "download" && runtime.sourceUrl.startsWith("file://")) return 0;
  const name = stepName.startsWith("finalize:") ? "summarize_final" : stepName;
  const perSecond = serverStepTimings.perAudioSecond[name];
  if (Number.isFinite(perSecond)) {
    const length = runtime.stats ? runtime.stats.recordingSeconds : null;
    return length > 0 ? perSecond * length : null;
  }
  const seconds = serverStepTimings.seconds[name];
  return Number.isFinite(seconds) ? seconds : null;
}

// ---- the time left ----

// How far one part of a step (a segment, a window) moves its progress; the
// whole step when it does not count its parts.
function stepPartShare(runtime, step) {
  let parts = 0;
  if (step === "transcribe_segments") parts = runtime.transcribe.total;
  else if (step === "summarize_windows") parts = runtime.summary.total - 1;
  else if (step === "diarize") parts = runtime.diarize.total;
  return parts > 0 ? 1 / parts : 1;
}

// The pace of the step so far corrects the usual time, within these bounds: a
// step that waited half the night for the GPU says nothing about its speed.
const PACE_MIN = 0.5;
const PACE_MAX = 2;
// A step over its time has this share of the overrun ahead of it: the figure
// neither goes below zero nor stands still.
const OVERRUN_SHARE = 0.15;

// What the active step has left, in seconds. `usual`: its usual time;
// `progress`: how far it has got (0..1); `sinceProgress`: seconds since it got
// there (since its start at 0); `elapsed`: seconds it took to get there, null
// when that is not known; `part`: see stepPartShare().
function activeStepSecondsLeft({ usual, progress, sinceProgress, elapsed, part }) {
  let whole = usual;
  if (elapsed !== null && progress > 0 && usual > 0) {
    const pace = Math.min(PACE_MAX, Math.max(PACE_MIN, elapsed / progress / usual));
    // The further it is, the more its own pace counts.
    whole = usual * (progress * pace + 1 - progress);
  }
  const left = (1 - progress) * whole;
  // Between two reports the time runs on, but only through the part at work:
  // the parts after it still take theirs.
  const partSeconds = Math.min(part, 1 - progress) * whole;
  return Math.max(left - Math.min(sinceProgress, partSeconds), OVERRUN_SHARE * sinceProgress);
}

// Rounded to what an estimate can promise: minutes, then 5, 10, 30 of them.
function timeLeftStep(minutes) {
  if (minutes < 10) return 1;
  if (minutes < 60) return 5;
  return minutes < 180 ? 10 : 30;
}

// The minutes to show; 0 means less than one. The figure shown stays until the
// estimate is clearly at another one, so it does not flicker between two.
function roundedMinutesLeft(seconds, shown = null) {
  const minutes = seconds / 60;
  const step = timeLeftStep(minutes);
  if (shown !== null && Math.abs(minutes - shown) <= step * 0.75) return shown;
  return Math.round(minutes / step) * step;
}

function timeLeftText(minutes) {
  if (minutes < 1) return t("time_left.under_minute");
  if (minutes === 1) return t("time_left.minute");
  if (minutes < 60) return t("time_left.minutes", { m: minutes });
  const h = Math.floor(minutes / 60);
  const m = minutes % 60;
  return m ? t("time_left.hours_minutes", { h, m }) : t("time_left.hours", { h });
}

// What a run's estimate remembers between two renders, by run id. Kept here
// and not in the runtime, which every re-read of the run builds anew.
//   key       the step and its attempt
//   progress  how far the step has got, `at` when it got there
//   waitsFrom since when the run is not running (waiting for a slot, paused)
//   shown     the minutes on screen
const timeLeftMemory = new Map();

function rememberActiveStep(memory, runtime, step, partMs, now) {
  const attempt = runtime.stepAttempts[step] || 0;
  const key = `${step}#${attempt}`;
  const { value } = computeActiveStepLocalProgress(runtime, step);
  const running = runtime.currentStepName === step && runtime.stepStatusByName[step] === "running";
  const startedAt = running ? runtime.currentStepStartedAt : null;
  // The same attempt with a later start: an edit ran the step anew.
  if (memory.key !== key || (startedAt !== null && startedAt > memory.at)) {
    memory.key = key;
    memory.progress = value;
    memory.at = now;
    if (startedAt !== null) {
      // A page opened in the middle of a step. The run's row was last written
      // when it got a slot or finished a window, if not at the step's start;
      // and a part takes about its usual time.
      const known = Math.max(startedAt, runtime.updatedAt || 0, value > 0 ? now - partMs : 0);
      memory.at = Math.min(now, known);
    }
  } else if (value !== memory.progress) {
    // Back, too: a total that became known makes it less.
    memory.progress = value;
    memory.at = now;
  }
  // A later attempt goes on from what the first left: its time does not say
  // how long the parts it found done took.
  return startedAt !== null && attempt === 1 ? Math.max(0, (memory.at - startedAt) / 1000) : null;
}

// Seconds the run has left; null when that cannot be said.
function secondsLeft(memory, runtime, now) {
  const active = resolveActiveStep(runtime);
  if (!active) return null;
  let total = 0;
  for (const step of runtime.enabledSteps) {
    if (isStepFinishedStatus(runtime.stepStatusByName[step] || "")) continue;
    const usual = measuredStepSeconds(runtime, step);
    if (usual === null) return null;
    if (step !== active) {
      total += usual;
      continue;
    }
    const part = stepPartShare(runtime, step);
    const elapsed = rememberActiveStep(memory, runtime, step, part * usual * 1000, now);
    total += activeStepSecondsLeft({
      usual,
      progress: memory.progress,
      sinceProgress: Math.max(0, (now - memory.at) / 1000),
      elapsed,
      part,
    });
  }
  return total;
}

// "about 25 min left" for a running run, "" for any other and while it cannot
// be said. Every view calls it on each render and once a second; it goes by
// the clock, so a tab that slept shows the right figure on its next tick.
function runTimeLeftText(runtime, now = Date.now()) {
  // specific status, not a group: a run that is queued, waits for a slot or
  // for names, or is paused or failed is not getting on.
  if (runtime.baseStatus !== "running") {
    const memory = timeLeftMemory.get(runtime.id);
    if (memory && !statusPred.inProcessing(runtime.baseStatus)) timeLeftMemory.delete(runtime.id);
    else if (memory && !memory.waitsFrom) memory.waitsFrom = now;
    return "";
  }
  let memory = timeLeftMemory.get(runtime.id);
  if (!memory) timeLeftMemory.set(runtime.id, memory = { key: "", progress: 0, at: now, waitsFrom: 0, shown: null });
  if (memory.waitsFrom) {
    // The step did not get on meanwhile.
    memory.at += now - memory.waitsFrom;
    memory.waitsFrom = 0;
  }
  const seconds = secondsLeft(memory, runtime, now);
  memory.shown = seconds === null ? null : roundedMinutesLeft(seconds, memory.shown);
  return memory.shown === null ? "" : timeLeftText(memory.shown);
}

// Whether a run waiting for a slot had a figure: its place is kept, or a row
// on a phone would change its height at every segment.
function keepsTimeLeftPlace(runtime) {
  const memory = timeLeftMemory.get(runtime.id);
  return runtime.baseStatus === "waiting" && Boolean(memory) && memory.shown !== null;
}
