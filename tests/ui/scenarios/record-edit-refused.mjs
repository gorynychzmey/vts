// A change to a running run that the worker could not apply (vts-6ybt). The
// dialog's Start was answered 202, so the refusal comes with a task_status
// event: {status, recording_id, edit_refused: <code>}. The recording page
// that follows the run shows it once as a toast, in en, ru and de; the
// re-read the event causes does not show it again, and a refusal of another
// recording's run, or of another run of this recording, shows nothing. A
// "shows nothing" is checked after a second event, which the page reacts to
// visibly (a re-read), has been handled: events arrive in order, so the
// refusal before it was handled too.
import { launch } from "../harness.mjs";
import { startRecordServer, openRecordPage, waitUntil } from "../record-stub.mjs";
import { silentWav, recording, recordApi, answerLookup } from "../record-media-fixture.mjs";

export const name = "record-edit-refused";

const REC = "0a0a0a0a-7777-4222-8333-000000000001";
const RUN = "0a0a0a0a-7777-4222-8333-0000000000a1";
const OTHER = "0a0a0a0a-7777-4222-8333-0000000000ff";
// Another run of the same recording, one the page does not follow.
const SIBLING = "0a0a0a0a-7777-4222-8333-0000000000a2";

const SAYS = {
  en: {
    apply_failed: "Your changes were not applied: internal error",
    unknown_prompt: "Your changes were not applied: One of the prompts no longer exists. Pick the prompts again.",
  },
  ru: {
    apply_failed: "Изменения не применены: внутренняя ошибка",
    unknown_prompt: "Изменения не применены: Одного из промптов больше нет. Выберите промпты заново.",
  },
  de: {
    apply_failed: "Die Änderungen wurden nicht übernommen: interner Fehler",
    unknown_prompt: "Die Änderungen wurden nicht übernommen: Einer der Prompts existiert nicht mehr. Wählen Sie die Prompts neu.",
  },
};

export async function run() {
  const failures = [];
  const fail = (msg) => failures.push(msg);
  const run1 = { id: RUN, status: "running", options: { transcript: true }, steps: [], stats: {}, created_at: "2026-12-12T10:00:00Z", capabilities: {} };
  const stub = await startRecordServer({
    api: {
      ...recordApi([recording(REC, { source_task_id: RUN, state: "processing" })]),
      [`/api/tasks/${RUN}`]: run1,
      [`/api/recordings/${REC}/runs`]: [run1],
    },
    media: { [`/api/recordings/${REC}/media`]: silentWav(4) },
    onRequest: (req, res, { path }) => answerLookup(res, path),
  });
  const browser = await launch();
  const reads = () => stub.requests.filter((u) => u === `/api/recordings/${REC}`).length;
  try {
    for (const [locale, texts] of Object.entries(SAYS)) {
      const { page, errors } = await openRecordPage(browser, `${stub.baseUrl}/r/${REC}`, {
        viewport: { width: 375, height: 700 }, clock: true, allowStatus: (p, s) => s === 404 && p.startsWith("/api/"),
        init: `try { localStorage.setItem("vts_locale", "${locale}"); } catch {}`,
      });
      const ready = await page.waitForFunction(() => document.getElementById("record-progress")?.hidden === false, null, { timeout: 8000, polling: 50 })
        .then(() => true, () => false);
      if (!ready) fail(`${locale}: the page does not follow the run`);
      const push = (task, data) => stub.push("task_status", { task_id: task, data });
      const toast = () => page.evaluate(() => {
        const el = document.getElementById("app-toast");
        const r = el.getBoundingClientRect();
        return { text: el.hidden ? null : el.textContent, left: r.left, right: r.right, wide: document.documentElement.scrollWidth };
      });
      const flush = () => page.evaluate(() => fetch("/api/me").then((r) => r.text()));
      // Push an event the page answers with a re-read, and wait for the re-read.
      const handled = async (label) => {
        const before = reads();
        push(RUN, { status: "running", recording_id: REC });
        await flush();
        await page.clock.runFor(400);
        if (!(await waitUntil(() => reads() > before, 4000))) fail(`${locale} ${label}: the marker event was not handled`);
        await flush();
      };
      push(OTHER, { status: "running", recording_id: OTHER, edit_refused: "apply_failed" });
      await handled("another recording");
      if ((await toast()).text !== null) fail(`${locale}: another recording's refusal shows ${JSON.stringify(await toast())}`);
      // Another run of THIS recording makes the page re-read, and says nothing.
      {
        const before = reads();
        push(SIBLING, { status: "running", recording_id: REC, edit_refused: "apply_failed" });
        await flush();
        await page.clock.runFor(400);
        if (!(await waitUntil(() => reads() > before, 4000))) fail(`${locale}: a sibling run's event caused no re-read`);
        await handled("sibling");
        if ((await toast()).text !== null) fail(`${locale}: another run of the recording shows ${JSON.stringify(await toast())}`);
      }
      for (const [code, want] of Object.entries(texts)) {
        const before = reads();
        push(RUN, { status: "running", recording_id: REC, edit_refused: code });
        await page.waitForFunction((w) => document.getElementById("app-toast").textContent === w, want, { timeout: 3000, polling: 50 }).catch(() => null);
        const got = await toast();
        if (got.text !== want) fail(`${locale} ${code}: the toast reads ${JSON.stringify(got.text)}, expected ${JSON.stringify(want)}`);
        if (got.left < 0 || got.right > 375 || got.wide > 375) fail(`${locale} ${code}: the toast does not fit 375 px: ${JSON.stringify(got)}`);
        if (!(await waitUntil(() => reads() > before, 4000))) fail(`${locale} ${code}: no re-read after the event`);
        // It goes by itself, and nothing brings it back.
        await page.clock.runFor(6000);
        push(RUN, { status: "running", recording_id: REC });
        const again = reads();
        await flush();
        await page.clock.runFor(400);
        if (!(await waitUntil(() => reads() > again, 4000))) fail(`${locale} ${code}: no second re-read`);
        await flush();
        if ((await toast()).text !== null) fail(`${locale} ${code}: the toast came back on a re-read`);
      }
      // The refusal answers "Changes will apply after the current step": it
      // takes that line's place, as the dialog's Start (202) left it.
      await page.evaluate((id) => showToast("pending line", { key: `edit:${id}` }), RUN);
      push(RUN, { status: "running", recording_id: REC, edit_refused: "apply_failed" });
      const replaced = await page.waitForFunction((w) => {
        const shown = Array.from(document.querySelectorAll("#app-toast .app-toast-line"), (n) => n.textContent);
        return JSON.stringify(shown) === JSON.stringify([w]);
      }, texts.apply_failed, { timeout: 3000, polling: 50 }).then(() => true, () => false);
      if (!replaced) fail(`${locale}: the refusal stands beside the pending line: ${JSON.stringify((await toast()).text)}`);
      if (errors.length) fail(`${locale}: ${errors.join("; ")}`);
      await page.close();
    }
  } finally {
    await browser.close();
    stub.close();
  }
  return failures;
}
