// record.js — the recording page (/r/{id}, vts-0ze3): the entry module.
// The page is the same shell as the task list; start.js skips the list's
// bootstrap() on a record address and this module boots instead. It uses the
// classic scripts' globals (state, api, loadUserContext, connectEvents,
// recordPageId, …), which all exist by the time a module runs; nothing in the
// classic scripts depends on this module.
import { bootstrapCommon } from "./bootstrap.js";
import { resolveRecording, reloadRecording, loadRuns, followedTask, RecordNotFound } from "./record/load.js";
import { initHeaderControls, renderHeader } from "./record/header.js";
import { mediaAvailable, mountMedia } from "./record/media.js";
import { mountTabs } from "./record/tabs.js";
import { loadSpeakers, mountSide } from "./record/side.js";
import { mountActions } from "./record/actions.js";
import { mountTabTools } from "./record/tools.js";
import { mountLive } from "./record/live.js";
import { mountNotice } from "./record/notice.js";
// Wires the reprocess dialog's close and submit guards; the dialog opens
// through openReprocessDialog().
import "./record/reprocess-dialog.js";

// Everything that belongs to the list views.
const LIST_VIEWS = ["#view-tasks", "#view-library", ".main-tabs", "#task-form"];

function hideListViews() {
  LIST_VIEWS.forEach((selector) => {
    document.querySelectorAll(selector).forEach((el) => {
      el.hidden = true;
    });
  });
  const view = document.getElementById("view-record");
  if (view) view.hidden = false;
}

// An admin's link to another user's recording carries ?as_user=…; it applies
// to this tab only, so it goes into state and not into storage (which the
// list in other tabs reads).
function adoptActingUser() {
  const asUser = new URLSearchParams(window.location.search).get("as_user");
  if (asUser) state.actingAs = asUser;
}

function setRegions({ found }) {
  document.getElementById("record-header").hidden = !found;
  document.getElementById("record-body").hidden = !found;
  document.getElementById("record-not-found").hidden = found;
}

// Render the page from ctx = {recording, task, runs, speakers, media, side,
// tabs, actions, live, notice, sideTabs, deleted, refresh, render}. The other record/*.js modules
// hang their parts off this; refresh() re-reads the recording, its task, its
// runs and its speakers into the same ctx object and renders again; render() renders
// what ctx holds. With reload: false nothing is read again (the recording is
// gone: its transcript and the open tab stay as they are).
export function mountRecordPage(ctx, { reload = true } = {}) {
  setRegions({ found: true });
  renderHeader(ctx);
  document.getElementById("record-deleted").hidden = !ctx.deleted;
  // The media and the player are built once; a re-read tells them whether
  // the recording has media now (gone: archived, deleted; there: a running
  // task downloaded it) and reloads the transcript.
  // Without a reload, what ctx says about the media is as old as the page.
  if (!ctx.media) {
    ctx.media = mountMedia(ctx, document.getElementById("record-media-slot"));
  } else if (reload) {
    ctx.media.setMediaAvailable(mediaAvailable(ctx));
  }
  if (reload) void ctx.media.loadTranscript();
  // The side column decides which of its sections are tabs, so it goes
  // before the strip.
  if (!ctx.side) {
    ctx.side = mountSide(ctx, document.getElementById("record-side"));
  } else {
    ctx.side.refresh();
  }
  // The strip is built once too; a re-read adds the tabs whose results
  // appeared, drops the ones that went away and reloads the open one.
  if (!ctx.tabs) {
    ctx.tabs = mountTabs(ctx, document.getElementById("record-tabs"), document.getElementById("record-panels"));
  } else {
    ctx.tabs.refresh(undefined, { reload });
  }
  // Share and ⋮: wired once; a re-read only changes which entries show.
  if (!ctx.actions) {
    ctx.actions = mountActions(ctx, document.getElementById("record-actions"));
  } else {
    ctx.actions.refresh();
  }
  // Copy and Save for the open result tab; the tabs tell when it changes.
  if (!ctx.tools) {
    ctx.tools = mountTabTools(ctx, document.getElementById("record-tab-tools"));
    ctx.onTabState = () => ctx.tools.refresh();
  }
  ctx.tools.refresh();
  // The running task's strip and voice action, and the live events.
  if (!ctx.live) {
    ctx.live = mountLive(ctx);
  } else {
    ctx.live.refresh();
  }
  // Why the run stopped, with Retry or Resume.
  if (!ctx.notice) {
    ctx.notice = mountNotice(ctx);
  } else {
    ctx.notice.refresh();
  }
  markSeenIfDue(ctx);
}

// The owner looking at a recording that is no longer processing has seen it
// (vts-6ybt): it stops being New. Checked after every render, so a run that
// completes while the owner watches marks it then (the live re-read renders
// again). Not for an admin acting as the owner, nor once the page has
// marked it for the run it shows; nor while the newest run is still in
// Processing — a failed one included: it waits for Retry, and what the retry
// brings must reach the Library New. The mark is per run: a rerun that
// completes makes the recording New again on the server, and the owner
// watching it finish has seen that too. These checks come before the latch,
// so a render they turn away does not use it up. A failed POST, or one the
// server refused (it answers seen_at null), is tried again on the next
// render.
function markSeenIfDue(ctx) {
  const recording = ctx.recording;
  if (ctx.deleted || state.actingAs) return;
  if (!recording || recording.seen_at || recording.state === "processing") return;
  const newest = Array.isArray(ctx.runs) ? ctx.runs[0] : null;
  if (newest && statusPred.inProcessing(String(newest.status || ""))) return;
  const runId = String((newest && newest.id) || recording.source_task_id || "");
  if (ctx.seenMarkedFor === runId) return;
  ctx.seenMarkedFor = runId;
  const release = () => {
    if (ctx.seenMarkedFor === runId) ctx.seenMarkedFor = null;
  };
  markRecordingSeen(recording.id).then((answer) => {
    if (!answer || !answer.seen_at) release();
  }, (err) => {
    console.warn("marking the recording seen failed", err);
    release();
  });
}

// The recording is unknown (or not this account's), or loading it failed.
// The back link stays: it is outside the regions this hides.
function showFailure(err) {
  setRegions({ found: false });
  const block = document.getElementById("record-not-found");
  const title = block.querySelector(".record-not-found-title");
  const hint = block.querySelector(".record-not-found-hint");
  if (err instanceof RecordNotFound) {
    title.setAttribute("data-i18n", "record.not_found");
    title.textContent = t("record.not_found");
    hint.textContent = t("record.not_found_hint");
    hint.hidden = false;
  } else {
    // A server error or no network: say that, not "not found".
    title.removeAttribute("data-i18n");
    title.textContent = apiErrorText(err);
    hint.hidden = true;
  }
}

function makeContext(found) {
  const ctx = {
    recording: found.recording,
    task: found.task,
    // Every run of the recording, newest first (About processing).
    runs: found.runs || [],
    speakers: found.speakers,
    media: null,
    side: null,
    tabs: null,
    actions: null,
    live: null,
    notice: null,
    sideTabs: [],
    // A re-read found the recording gone (deleted elsewhere).
    deleted: false,
    // The run the page has told the server the owner saw the recording
    // for (or is telling it now); null for none.
    seenMarkedFor: null,
    // Bumped by every render and every re-read: a re-read whose answer comes
    // back after either is older than what the page shows and is dropped
    // (a task deleted while the read was in flight stays deleted).
    generation: 0,
    render(options) {
      ctx.generation += 1;
      mountRecordPage(ctx, options);
    },
    async refresh() {
      const mine = ++ctx.generation;
      let fresh;
      let speakers;
      let runs;
      try {
        [fresh, speakers, runs] = await Promise.all([
          reloadRecording(ctx.recording.id),
          loadSpeakers(ctx.recording.id),
          // A failed read of the runs keeps the ones shown, as for the
          // speakers: the recording itself was read.
          loadRuns(ctx.recording.id).catch((err) => {
            console.warn("re-reading the recording's runs failed", err);
            return null;
          }),
        ]);
      } catch (err) {
        // Only the API's own 404 (load.js): anything else is thrown to
        // live.js, which reads again later.
        if (!(err instanceof RecordNotFound)) throw err;
        if (mine !== ctx.generation) return;
        // The recording went with its task: keep what the page shows,
        // readable, rather than a "not found" page, say it was deleted and
        // take the actions away; and stop re-reading it on every event.
        ctx.live?.markGone();
        ctx.task = null;
        ctx.runs = [];
        ctx.deleted = true;
        // Its media went with it.
        ctx.media?.setMediaAvailable(false);
        mountRecordPage(ctx, { reload: false });
        return;
      }
      // The run to follow: known once the runs are (a parked rerun is not
      // the recording's own run); the one followed so far when they could
      // not be read.
      const task = await followedTask(fresh, runs, ctx.task);
      if (mine !== ctx.generation) return;
      ctx.recording = fresh.recording;
      ctx.task = task;
      if (runs) ctx.runs = runs;
      // A re-read that cannot read the speakers keeps the ones shown: losing
      // them would drop the column and repaint the transcript on a blip.
      if (speakers) ctx.speakers = speakers;
      mountRecordPage(ctx);
    },
  };
  return ctx;
}

// A locale switch re-texts only [data-i18n] nodes (and resets the tab title);
// the header's status and title are built in JS, so render them again, and
// so is the vendor prompt's tab label.
// applyI18nToPage() sets <html lang> on every switch.
function followLocale(ctx) {
  new MutationObserver(() => {
    renderHeader(ctx);
    ctx.side?.refresh();
    ctx.tabs?.refresh();
    ctx.live?.refresh();
    ctx.notice?.refresh();
  })
    .observe(document.documentElement, { attributes: true, attributeFilter: ["lang"] });
}

// The stream opens before the page reads the recording, its task and its
// speakers, but record/live.js adds its handlers only once the page is drawn:
// an event in between (the task finishing while the speakers load) would be
// lost, and the page would show the task as it was read (vts-14qn). This
// notes which tasks had such events; stop() removes its listeners and returns
// them. boot() calls it on every way out, a throw included: a page without a
// task would otherwise note every task's events for its whole life.
function noteEarlyEvents() {
  const seen = new Set();
  const offs = ["task_status", "step", "transcript_updated", "delivery"].map((type) =>
    onServerEvent(type, (payload) => {
      if (payload && payload.task_id) seen.add(String(payload.task_id));
    }));
  return {
    stop() {
      offs.splice(0).forEach((off) => off());
      return seen;
    },
  };
}

async function boot(id) {
  adoptActingUser();
  hideListViews();
  // Before bootstrapCommon(): its applyI18nToPage() then translates the back
  // link under the key chosen here.
  initHeaderControls();
  await bootstrapCommon();
  await loadUserContext();
  const early = noteEarlyEvents();
  connectEvents();
  // Whatever way boot ends — drawn, not found, or a throw while drawing —
  // the early listeners come off (stop() is idempotent).
  try {
    await drawPage(id, early);
  } finally {
    early.stop();
  }
}

// The rest of boot(): read the recording and draw the page. `early` notes the
// events that came while it loaded (noteEarlyEvents).
async function drawPage(id, early) {
  let found;
  try {
    found = await resolveRecording(id);
  } catch (err) {
    showFailure(err);
    return;
  }
  // One address per recording, whichever id the link carried. Replaced, not
  // pushed: the page adds no history entries (spec: tabs, not history).
  history.replaceState(null, "", "/r/" + found.recording.id + location.search + location.hash);
  // The progress strip's shares and its time left. The page does not wait for
  // them: the server may have to measure first.
  const weights = loadProgressWeights();
  // The speakers decide the layout (column or not, which tabs), so they are
  // read before the first render: the page does not jump under the reader.
  // So are the runs: a remembered "About processing" tab opens at once.
  [found.speakers, found.runs] = await Promise.all([
    loadSpeakers(found.recording.id),
    loadRuns(found.recording.id).catch((err) => {
      // The page reads without its history; the next re-read tries again.
      console.warn("reading the recording's runs failed", err);
      return [];
    }),
  ]);
  // A failed read of the followed run keeps the recording's own: the next
  // re-read tries again.
  found.task = await followedTask(found, found.runs).catch((err) => {
    console.warn("reading the followed run failed", err);
    return found.task;
  });
  const ctx = makeContext(found);
  mountRecordPage(ctx);
  void weights.then(() => ctx.live?.refresh());
  // A task changed while the page was loading — the followed one, another
  // run, or a rerun started meanwhile that the page has not read: read it
  // again, through the same coalesced re-read the events use. One read
  // whichever tasks they were (another recording's included).
  if (early.stop().size) ctx.live.resync();
  followLocale(ctx);
  // Events missed while the stream was down (a transcript that grew, media
  // that went away) are caught up by reading the recording again.
  // Through live.js's scheduler, so a resync and an event burst make one
  // re-read; its errors are caught there.
  onEventsResync(() => ctx.live.resync());
}

const recordId = recordPageId();
if (recordId) {
  boot(recordId).catch((err) => {
    console.warn("recording page failed to load", err);
    showFailure(err);
  });
}
