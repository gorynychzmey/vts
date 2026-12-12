// A recording without media still shows its transcript (vts-0ze3; ported
// from player-transcript-only). A recording whose task is gone has no media
// to play, and an archived task's media is archived away, but the recording
// keeps its transcript — and a search hit links to it with ?t=. So the page
// renders the transcript, marks the cited sentence, says the media is not
// available, asks for no media, offers no autoscroll, and a click on a
// sentence throws nothing.
//
// A sentence's text is shown as text: markup in a transcript (ported from
// test_player_page's escaping test) renders literally and runs nothing.
//
// player-transcript-only's third case (a page without the transcript-only
// flag shows nothing but the message) has no counterpart: the recording page
// always shows a recording's transcript.
import { launch } from "../harness.mjs";
import { startRecordServer, openRecordPage } from "../record-stub.mjs";
import { recording, recordApi, answerLookup } from "../record-media-fixture.mjs";

export const name = "record-transcript-only";

const DETACHED_ID = "0d0d0d0d-4444-4222-8333-000000000001";
const ARCHIVED_ID = "0d0d0d0d-4444-4222-8333-000000000002";
const TASK_ID = "7c7c7c7c-0000-4000-8000-000000000001";

const HOSTILE = '<img src=x onerror="window.__pwned=1"><script>window.__pwned=2</script>';
const BLOCKS = [{
  label: "Speaker 1",
  sentences: [[0, 0], [1, 12.5], [2, 30]].map(([i, s]) => ({
    start: s, text: i === 2 ? `sentence 2 ${HOSTILE}` : `sentence ${i}`,
  })),
}];

const TASK = {
  id: TASK_ID, source_url: "http://x/recording.wav", source_title: "Recording", status: "archived",
  awaiting_step: null, options: { transcript: true, diarize: false, prompts: [] }, steps: [],
  capabilities: {}, created_at: "2026-12-12T10:00:00Z", updated_at: "2026-12-12T10:05:00Z",
};

export async function run() {
  const failures = [];
  const api = recordApi(
    [
      recording(DETACHED_ID, { has_media: false }),
      recording(ARCHIVED_ID, { has_media: false, source_task_id: TASK_ID }),
    ],
    { [DETACHED_ID]: BLOCKS, [ARCHIVED_ID]: BLOCKS },
  );
  api[`/api/tasks/${TASK_ID}`] = TASK;
  const stub = await startRecordServer({ api, onRequest: (req, res, { path }) => answerLookup(res, path) });
  const browser = await launch();

  try {
    for (const [label, id] of [["task gone", DETACHED_ID], ["archived task", ARCHIVED_ID]]) {
      const { page, errors } = await openRecordPage(browser, `${stub.baseUrl}/r/${id}?t=13`);
      await page.waitForFunction(() => document.querySelectorAll(".cue").length === 3, null, { timeout: 8000 })
        .catch(() => {});
      await page.waitForFunction(() => document.querySelector(".cue.cited"), null, { timeout: 2000 }).catch(() => {});
      const state = await page.evaluate(() => {
        const visible = (el) => !!el && !el.hidden && el.getClientRects().length > 0;
        const note = document.getElementById("record-media-unavailable");
        return {
          cues: document.querySelectorAll(".cue").length,
          cited: document.querySelector(".cue.cited")?.getAttribute("data-cue") ?? null,
          media: !!document.querySelector("#view-record audio, #view-record video"),
          note: visible(note) ? note.textContent.trim() : null,
          autoscroll: visible(document.getElementById("record-autoscroll")),
          hostile: document.querySelector('.cue[data-cue="2"]')?.textContent ?? null,
          markup: document.querySelectorAll("#record-panel-transcript img, #record-panel-transcript script").length,
          pwned: window.__pwned ?? null,
        };
      });
      const expected = {
        cues: 3, cited: "1", media: false, note: "This media is no longer available.", autoscroll: false,
        hostile: `sentence 2 ${HOSTILE}`, markup: 0, pwned: null,
      };
      if (JSON.stringify(state) !== JSON.stringify(expected)) {
        failures.push(`${label}: expected ${JSON.stringify(expected)}, got ${JSON.stringify(state)}`);
      }
      const mediaAsked = stub.requests.filter((u) => u.split("?")[0] === `/api/recordings/${id}/media`);
      if (mediaAsked.length) failures.push(`${label}: the page asked for media it does not have: ${JSON.stringify(mediaAsked)}`);
      if (state.cues) {
        await page.locator('.cue[data-cue="2"]').click({ timeout: 2000 });
        await page.locator('.cue[data-cue="0"]').press("Enter", { timeout: 2000 });
        await page.waitForTimeout(200);
      }
      if (errors.length) failures.push(`${label}: ${errors.join("; ")}`);
      await page.close();
    }
  } finally {
    await browser.close();
    stub.close();
  }
  return failures;
}
