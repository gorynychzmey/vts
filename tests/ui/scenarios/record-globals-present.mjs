// The classic-script globals the recording page and the list rows call still
// exist once the expanding card is gone (vts-6ybt, Stage 2 Task 10).
//
// record.js and record/*.js are ES modules that call the classic scripts'
// globals by name; list-rows.js and library.js do the same. A removal that
// takes one of them along fails only when that code path runs — a button
// press, an event — which a scenario aimed at something else may never reach.
// This one asserts every such name is a function on both entry points: the
// recording page (/r/{id}) and the list (/).
import { launch } from "../harness.mjs";
import { startRecordServer, openRecordPage } from "../record-stub.mjs";

export const name = "record-globals-present";

const REC_ID = "0d0d0d0d-1111-4222-8333-dddddddddddd";

const RECORDING = {
  id: REC_ID, source_task_id: null, title: "Weekly sync", title_is_custom: false,
  source_url: "http://x/w", duration_sec: 60, language: "en", tags: [],
  has_transcript: true, state: "complete", has_redacted: false, has_summary: false,
  has_media: false, prompt_results: [],
  created_at: "2026-12-12T10:00:00Z", listed_at: "2026-12-12T10:05:00Z", updated_at: "2026-12-12T10:05:00Z",
};

// Written out, not read from the sources: a list derived from the code would
// shrink along with a removal and still pass.
const KEEP = [
  // status and runtime
  "setTaskStatusAppearance", "displayNameFor", "createRuntime", "resolveActiveStep",
  "computeOverallProgress", "stepText", "statusText", "statusWords", "stepLineText",
  "resolveFailureMessage", "isStepFinishedStatus",
  // formatting and events
  "formatDuration", "buildTagChip", "registerRuntimeView", "onServerEvent", "onEventsResync",
  "connectEvents", "openVoiceDialog", "t", "applyI18n",
  // prompts and tabs
  "selectedPromptRefs", "isSystemPromptRef", "promptTabName", "promptDisplayName",
  "aboutResolvePromptName", "ensurePromptsCache", "localizeLogText",
  "bindTabsScrollHints", "updateTabsScrollHints",
  // recording actions
  "renameRecording", "saveRecordingTags", "downloadMediaFrom",
  "openShareDialog", "archiveRecordingConfirmed",
  "deleteRecordingConfirmed", "cancelRunConfirmed", "markRecordingSeen",
  // tags, menus and About
  "createTagField", "showCardTagsError", "loadTags", "closeAllMenus", "aboutRow", "isHttpUrl",
  "renderRunAbout", "renderAboutSteps", "runWorkSeconds", "renderTaskTags", "appendTagParams", "setTagFilter",
  "tagFilterNames",
  // API and boot
  "api", "apiStatus", "apiErrorText", "apiErrorDetail", "buildPath", "recordPageId",
  "bootstrapCommon", "loadUserContext",
  // the list: rows, paging, row actions
  "pauseTask", "resumeTask", "findTaskEl", "cursorOf", "isNewerThan", "loadTasks",
  "updateHeadTail", "updateSentinel", "refreshTasksCount", "updateQueueWatcherFromDom",
  "renderTaskRow", "renderRecordingRow", "paintRecordingRow",
  "createRuntime", "rowAction", "rowStateLine", "performRunAction", "failureDetail",
];

async function missingGlobals(page) {
  return page.evaluate((names) => {
    const missing = names.filter((n) => typeof globalThis[n] !== "function");
    if (typeof window.statusPred?.inProcessing !== "function") missing.push("statusPred.inProcessing");
    return missing;
  }, KEEP);
}

export async function run() {
  const failures = [];
  const stub = await startRecordServer({
    api: {
      "/api/status-config": { status_flags: {} },
      "/api/tags": [],
      "/api/tasks": [],
      "/api/tasks/count": { total: 0 },
      "/api/recordings": { items: [], total: 0 },
      [`/api/recordings/${REC_ID}`]: RECORDING,
      [`/api/recordings/${REC_ID}/speakers`]: { diarized: false, speakers: [] },
    },
  });
  const browser = await launch();
  try {
    for (const [where, url] of [["recording page", `/r/${REC_ID}`], ["list", "/"]]) {
      const { page, errors } = await openRecordPage(browser, `${stub.baseUrl}${url}`, {
        allowStatus: () => true,
      });
      const missing = await missingGlobals(page);
      if (missing.length) failures.push(`${where}: not a function: ${missing.join(", ")}`);
      const pageErrors = errors.filter((e) => e.startsWith("pageerror"));
      if (pageErrors.length) failures.push(`${where}: ${pageErrors.join("; ")}`);
      await page.close();
    }
  } finally {
    await browser.close();
    stub.close();
  }
  return failures;
}
