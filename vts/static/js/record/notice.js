// record/notice.js — the notice under the recording page's header: the run
// the page follows has stopped, why, and the button that continues it
// (vts-6ybt).
// ES module. It uses the classic scripts' globals: the Processing row's own
// parts (createRuntime, rowAction, rowStateLine, performRunAction,
// ROW_ACTION_ICONS), failureDetail and t — all defined by the time a module
// runs.
//
// The page follows one run, ctx.task (record/task-state.js). When that run
// waits for a Retry (it failed) or for Resume (it is paused), the row in the
// Processing list offers exactly that, and so does the notice: the same
// action, label, confirmation and refusals. A failed rerun says that the
// recording shows its previous version again. Whatever continues the run, on
// this page or elsewhere, the re-read it causes takes the notice away.
//
// Otherwise it tells that a result did not reach a destination and offers to
// send it again (vts-zhg6): the newest delivery to each destination counts,
// whichever run made it.
import { deletingRun } from "./actions.js";
import { retryDeliveries, standingFailures } from "./deliveries.js";

const TITLES = { parked: "record.notice.rerun_failed", failed: "record.notice.failed" };

// Mount the notice, once per page; ctx = {recording, task, runs, live,
// refresh, ...}. Returns
//   refresh()  show what ctx.task calls for now
export function mountNotice(ctx) {
  const el = document.getElementById("record-notice");
  const title = el.querySelector(".record-notice-title");
  const detail = el.querySelector(".record-notice-detail");
  const button = el.querySelector(".record-notice-action");
  const icon = button.querySelector(".record-notice-icon");
  const label = button.querySelector(".record-notice-label");
  let busy = false;
  // What the button does now, with the runtime it was offered for.
  let offer = null;
  // Or the failed deliveries it sends again, when the run asks for nothing.
  let failures = [];

  function showFailedDeliveries() {
    failures = ctx.deleted ? [] : standingFailures(ctx.runs);
    el.hidden = !failures.length || Boolean(deletingRun(ctx));
    if (el.hidden) return;
    title.textContent = t("record.notice.delivery_failed", {
      name: [...new Set(failures.map((f) => t("delivery.quoted_name", { name: f.name })))].join(", "),
    });
    // Several destinations fail for their own reasons: About processing
    // lists them.
    detail.textContent = failures.length === 1 ? failures[0].reason : "";
    detail.hidden = !detail.textContent;
    el.classList.add("is-failed");
    button.hidden = false;
    button.disabled = busy;
    icon.innerHTML = ROW_ACTION_ICONS.retry;
    label.textContent = t("action.retry");
  }

  function refresh() {
    const task = ctx.deleted ? null : ctx.task;
    const runtime = task ? createRuntime(task) : null;
    const action = runtime ? rowAction(runtime) : null;
    offer = action && (action.kind === "retry" || action.kind === "resume") ? { runtime, action } : null;
    // "Deleting…" says all there is to say.
    if (!offer) {
      showFailedDeliveries();
      return;
    }
    failures = [];
    el.hidden = Boolean(deletingRun(ctx));
    if (el.hidden) return;
    const failed = action.kind === "retry";
    const newest = ctx.recording.newest_run;
    const parked = Boolean(newest && newest.parked && String(newest.id) === String(task.id));
    title.textContent = failed ? t(TITLES[parked ? "parked" : "failed"]) : rowStateLine(runtime).text;
    detail.textContent = failed ? failureDetail(runtime) : "";
    detail.hidden = !detail.textContent;
    el.classList.toggle("is-failed", failed);
    // A delete that did not finish leaves its mark, and the server resumes no
    // run that has it: the ⋮ menu's "Cancel processing" is the way.
    button.hidden = Boolean(task.options && task.options.delete_requested);
    button.disabled = busy;
    icon.innerHTML = ROW_ACTION_ICONS[action.kind];
    label.textContent = action.label;
  }

  button.addEventListener("click", async () => {
    if (busy || (!offer && !failures.length)) return;
    const taken = offer;
    busy = true;
    button.disabled = true;
    try {
      if (!taken) {
        await retryDeliveries(ctx, failures);
        return;
      }
      const { runtime, action } = taken;
      await performRunAction(runtime, action, {
        refresh: async () => {
          try {
            await ctx.refresh();
          } catch (err) {
            // The live re-reads try again by themselves.
            console.warn("re-reading the recording after continuing its run failed", err);
            ctx.live?.resync();
          }
        },
      });
    } finally {
      busy = false;
      refresh();
    }
  });

  refresh();
  return { refresh };
}
