// The recording page's actions (vts-0ze3, spec items 8 and 9): a visible
// "Share" and a "⋮" menu whose entries follow the action matrix.
//
//  1. The matrix. A finished recording with a task offers Rename, Edit tags,
//     Download media, Restart summary, Apply a prompt…, Archive and Delete; a
//     running one Rename, Edit tags, Download media, Cancel processing and
//     Delete; a detached one Rename, Edit tags, Download media, Archive and
//     Delete (archive and delete are the recording's, vts-6ybt).
//  2. Share lists the page's result tabs (no log): Verbatim transcript,
//     Subtitles right after it, Summary; "Copy link" copies /r/<recording id>
//     without the query the page was opened with.
//  3. Rename sends one PATCH {display_name} and the header shows the new name.
//  4. Edit tags sends PUT {names} and the meta line shows the saved tag.
//  5. Restart summary sends {mode: "full"}; Apply a prompt… opens the
//     rebuild dialog.
//  6. Archive: one archive call for the recording; after the re-read
//     (has_media false, archived_at set, task archived) the media element is
//     gone, the transcript is still there, and the menu offers Rename, Edit
//     tags, Delete. A rename then still sends exactly one PATCH (the actions
//     are mounted once).
//  9. Archive follows the server's recording rule: refused only while a run
//     is queued, running, waiting or paused, so a recording whose run was
//     canceled or awaits input is offered it (vts-6ybt; a canceled TASK was
//     not archivable, vts-06ea). Download follows the page's own media rule
//     (mediaAvailable): not for a canceled task.
//  8. Restart and Apply follow the task's capabilities, as on the cards: a
//     finished task whose capabilities say no offers neither (but still
//     Archive). A rename the server refuses keeps the editor open and says
//     why under it.
//  7. Delete confirmed on a tab opened directly: one DELETE of the recording
//     (/api/recordings/<id>, which takes every run), then the list at "/".
import { launch } from "../harness.mjs";
import { startRecordServer, waitUntil } from "../record-stub.mjs";
import { silentWav, recording, recordApi, statusFlags } from "../record-media-fixture.mjs";

export const name = "record-actions";

const DONE_ID = "0e0e0e0e-3333-4222-8333-000000000001";
const RUN_ID = "0e0e0e0e-3333-4222-8333-000000000002";
const DET_ID = "0e0e0e0e-3333-4222-8333-000000000003";
const DONE_TASK = "0e0e0e0e-3333-4222-8333-0000000000a1";
const RUN_TASK = "0e0e0e0e-3333-4222-8333-0000000000a2";
const NOCAP_ID = "0e0e0e0e-3333-4222-8333-000000000004";
const NOCAP_TASK = "0e0e0e0e-3333-4222-8333-0000000000a4";
const CANCEL_ID = "0e0e0e0e-3333-4222-8333-000000000005";
const CANCEL_TASK = "0e0e0e0e-3333-4222-8333-0000000000a5";
const WAIT_ID = "0e0e0e0e-3333-4222-8333-000000000006";
const WAIT_TASK = "0e0e0e0e-3333-4222-8333-0000000000a6";
const NO_RESTART = { can_restart_summary: false, can_restart_final_summary: false };

const ALL = ["rename", "tags", "download", "restart", "apply", "archive", "delete"];

function blocks() {
  return [0, 1, 2].map((b) => ({
    label: `Speaker ${(b % 2) + 1}`,
    speaker: `SPEAKER_0${b % 2}`,
    sentences: [{ start: b * 2, end: b * 2 + 2, text: `sentence ${b}` }],
  }));
}

function readBody(req) {
  return new Promise((resolve) => {
    let data = "";
    req.on("data", (chunk) => { data += chunk; });
    req.on("end", () => {
      try { resolve(JSON.parse(data || "null")); } catch { resolve(data); }
    });
  });
}

function json(res, body, status = 200) {
  res.statusCode = status;
  res.setHeader("Content-Type", "application/json");
  res.end(JSON.stringify(body));
}

export async function run() {
  const failures = [];
  const fail = (msg) => failures.push(msg);
  const writes = []; // {method, path, body}

  // The finished recording changes under the actions: renamed, tagged,
  // archived (which takes its media away).
  const done = recording(DONE_ID, { source_task_id: DONE_TASK, title: "Board meeting", has_summary: true });
  let doneTaskStatus = "completed";
  const doneTask = () => {
    const can = doneTaskStatus === "completed";
    return {
      id: DONE_TASK, status: doneTaskStatus, options: {},
      capabilities: { can_restart_summary: can, can_restart_final_summary: can },
    };
  };

  const api = recordApi(
    [
      done, recording(RUN_ID, { source_task_id: RUN_TASK, state: "processing" }), recording(DET_ID),
      recording(NOCAP_ID, { source_task_id: NOCAP_TASK }),
      recording(CANCEL_ID, { source_task_id: CANCEL_TASK }),
      recording(WAIT_ID, { source_task_id: WAIT_TASK }),
    ],
    {
      [DONE_ID]: blocks(), [RUN_ID]: blocks(), [DET_ID]: blocks(), [NOCAP_ID]: blocks(),
      [CANCEL_ID]: blocks(), [WAIT_ID]: blocks(),
    },
  );
  // The flags the server serves (vts/services/task_status.py).
  api["/api/status-config"] = { status_flags: statusFlags() };
  api["/api/presets"] = [];
  api[`/api/tasks/${RUN_TASK}`] = { id: RUN_TASK, status: "running", options: {}, capabilities: NO_RESTART };
  // Finished, yet nothing to restart: the capabilities and "finished" disagree.
  api[`/api/tasks/${NOCAP_TASK}`] = { id: NOCAP_TASK, status: "completed", options: {}, capabilities: NO_RESTART };
  api[`/api/tasks/${CANCEL_TASK}`] = { id: CANCEL_TASK, status: "canceled", options: {}, capabilities: NO_RESTART };
  api[`/api/tasks/${WAIT_TASK}`] = { id: WAIT_TASK, status: "awaiting_input", options: {}, capabilities: NO_RESTART };
  // Each recording's runs are its one task (About processing, Cancel, Archive).
  for (const [rec, task] of [[RUN_ID, RUN_TASK], [NOCAP_ID, NOCAP_TASK], [CANCEL_ID, CANCEL_TASK], [WAIT_ID, WAIT_TASK]]) {
    api[`/api/recordings/${rec}/runs`] = [api[`/api/tasks/${task}`]];
  }
  api[`/api/recordings/${DONE_ID}/text/raw`] = "the raw transcript";
  api[`/api/recordings/${DONE_ID}/text/summary`] = "the summary";
  api[`/api/recordings/${DONE_ID}/subtitles`] = "WEBVTT";
  api[`/api/tasks/${DONE_TASK}/log`] = "log";

  const wav = silentWav(10);
  const stub = await startRecordServer({
    api,
    media: Object.fromEntries([DONE_ID, RUN_ID, DET_ID, CANCEL_ID, WAIT_ID].map((id) => [`/api/recordings/${id}/media`, wav])),
    async onRequest(req, res, { path }) {
      if (path === "/api/recordings" && req.method === "GET") {
        json(res, { items: [], total: 0 });
        return true;
      }
      if (req.method === "GET" && path === `/api/recordings/${DONE_ID}`) {
        json(res, done);
        return true;
      }
      if (req.method === "GET" && path === `/api/tasks/${DONE_TASK}`) {
        json(res, doneTask());
        return true;
      }
      if (req.method === "GET" && path === `/api/recordings/${DONE_ID}/runs`) {
        json(res, [doneTask()]);
        return true;
      }
      if (req.method === "GET") return false;
      const body = await readBody(req);
      writes.push({ method: req.method, path, body });
      if (req.method === "PATCH" && path === `/api/recordings/${NOCAP_ID}`) {
        json(res, { detail: "Name is too long" }, 422);
        return true;
      }
      if (req.method === "PATCH" && path === `/api/recordings/${DONE_ID}`) {
        done.title = body.display_name;
        done.title_is_custom = true;
        json(res, done);
        return true;
      }
      if (req.method === "PUT" && path === `/api/recordings/${DONE_ID}/tags`) {
        done.tags = body.names.map((n, i) => ({ id: `tag${i}`, name: n }));
        json(res, done.tags);
        return true;
      }
      if (req.method === "POST" && path === `/api/recordings/${DONE_ID}/archive`) {
        doneTaskStatus = "archived";
        done.has_media = false;
        done.archived_at = "2026-12-14T10:00:00Z";
        json(res, { status: "archived" });
        return true;
      }
      if (req.method === "DELETE" && path.startsWith("/api/recordings/")) {
        json(res, { status: "deleted" });
        return true;
      }
      if (req.method === "DELETE" && path === "/api/tasks") {
        json(res, { results: Object.fromEntries(body.task_ids.map((id) => [id, "deleted"])) });
        return true;
      }
      json(res, { status: "queued" });
      return true;
    },
  });
  const browser = await launch();

  async function newPage(context) {
    const page = await context.newPage();
    const errors = [];
    page.on("pageerror", (e) => errors.push("pageerror: " + e.message));
    // Confirms are accepted; an alert is the page reporting a failed action.
    page.on("dialog", (d) => {
      if (d.type() === "alert") errors.push(`alert: ${d.message()}`);
      d.accept();
    });
    return { page, errors };
  }

  async function ready(page, label) {
    const ok = await page.waitForFunction(() => {
      const strip = document.querySelector("#record-tabs .tab-btn[aria-selected='true']");
      return strip && document.getElementById("record-panel-transcript")?.textContent.includes("sentence 0");
    }, null, { timeout: 8000 }).then(() => true, () => false);
    if (!ok) fail(`${label}: the page never came up with its transcript`);
    return ok;
  }

  async function openMenu(page, label) {
    const ok = await page.click("#record-actions .record-menu-btn", { timeout: 2000 }).then(() => true, () => false);
    if (!ok) {
      fail(`${label}: no ⋮ button in #record-actions`);
      return false;
    }
    const open = await page.waitForFunction(() => document.querySelector("#record-actions .btn-menu.open"), null, { timeout: 2000 })
      .then(() => true, () => false);
    if (!open) fail(`${label}: ⋮ did not open the menu`);
    return open;
  }

  const visibleEntries = (page) => page.evaluate(() =>
    [...document.querySelectorAll("#record-actions .btn-menu.open [data-action]")]
      .filter((el) => el.getClientRects().length > 0)
      .map((el) => el.dataset.action));

  async function checkMatrix(page, label, want) {
    if (!(await openMenu(page, label))) return;
    const got = await visibleEntries(page);
    if (JSON.stringify(got) !== JSON.stringify(want)) {
      fail(`${label}: expected entries ${JSON.stringify(want)}, got ${JSON.stringify(got)}`);
    }
    await page.keyboard.press("Escape");
  }

  async function choose(page, label, action) {
    if (!(await openMenu(page, label))) return false;
    const ok = await page.click(`#record-actions .btn-menu.open [data-action="${action}"]`, { timeout: 2000 })
      .then(() => true, () => false);
    if (!ok) fail(`${label}: no "${action}" entry to click`);
    return ok;
  }

  const count = (method, path) => writes.filter((w) => w.method === method && w.path === path).length;

  try {
    // ---- 1-6: the finished recording ----
    {
      const context = await browser.newContext({
        viewport: { width: 1100, height: 800 },
        permissions: ["clipboard-read", "clipboard-write"],
      });
      const { page, errors } = await newPage(context);
      await page.goto(`${stub.baseUrl}/r/${DONE_ID}?from=library`, { waitUntil: "load" });
      if (await ready(page, "finished")) {
        await checkMatrix(page, "finished", ALL);

        // 2. Share
        const shareOk = await page.click("#record-actions .record-share-btn", { timeout: 2000 }).then(() => true, () => false);
        if (!shareOk) fail("finished: no Share button in #record-actions");
        const opened = await page.waitForFunction(() => document.getElementById("share-dialog")?.open, null, { timeout: 2000 })
          .then(() => true, () => false);
        if (!opened) fail("finished: Share did not open the share dialog");
        else {
          const labels = await page.evaluate(() =>
            [...document.querySelectorAll("#share-options .share-option span")].map((s) => s.textContent));
          const want = ["Verbatim transcript", "Subtitles", "Summary"];
          if (JSON.stringify(labels) !== JSON.stringify(want)) {
            fail(`share options: expected ${JSON.stringify(want)}, got ${JSON.stringify(labels)}`);
          }
          await page.click("#share-copy-link-btn", { timeout: 2000 }).catch(() => fail("share: no Copy link button"));
          await page.waitForFunction(() => !document.getElementById("share-link-status")?.hidden, null, { timeout: 2000 })
            .then(() => true, () => false);
          const clip = await page.evaluate(() => navigator.clipboard.readText()).catch((e) => "threw: " + e.message);
          const wantLink = `${stub.baseUrl}/r/${DONE_ID}`;
          if (clip !== wantLink) fail(`Copy link: expected ${JSON.stringify(wantLink)}, got ${JSON.stringify(clip)}`);
          await page.evaluate(() => document.getElementById("share-dialog").close());
        }

        // 3. Rename
        if (await choose(page, "rename", "rename")) {
          const input = "#record-name-input";
          const shown = await page.waitForSelector(input, { state: "visible", timeout: 2000 }).then(() => true, () => false);
          if (!shown) fail("rename: no name input appeared");
          else {
            await page.fill(input, "Quarterly review");
            await page.press(input, "Enter");
            const renamed = await page.waitForFunction(
              () => document.getElementById("record-title")?.textContent === "Quarterly review"
                && !document.getElementById("record-title").hidden,
              null, { timeout: 3000 }).then(() => true, () => false);
            if (!renamed) fail(`rename: header shows ${JSON.stringify(await page.textContent("#record-title"))}`);
            const patch = writes.filter((w) => w.method === "PATCH");
            if (patch.length !== 1 || JSON.stringify(patch[0].body) !== '{"display_name":"Quarterly review"}') {
              fail(`rename: expected one PATCH {display_name}, got ${JSON.stringify(patch)}`);
            }
            if ((await page.title()) !== "Quarterly review") fail(`rename: tab title is ${JSON.stringify(await page.title())}`);
          }
        }

        // 4. Edit tags
        if (await choose(page, "tags", "tags")) {
          const field = "#record-tags-edit .tag-field-input";
          const shown = await page.waitForSelector(field, { state: "visible", timeout: 2000 }).then(() => true, () => false);
          if (!shown) fail("tags: no tag field appeared");
          else {
            await page.fill(field, "budget");
            await page.press(field, "Enter");
            await page.press(field, "Enter");
            const chip = await page.waitForFunction(
              () => [...document.querySelectorAll("#record-meta .tag-chip")].map((c) => c.textContent.trim()).join(",") === "budget",
              null, { timeout: 3000 }).then(() => true, () => false);
            if (!chip) fail("tags: the meta line does not show the saved tag");
            const put = writes.filter((w) => w.method === "PUT");
            if (put.length !== 1 || put[0].path !== `/api/recordings/${DONE_ID}/tags` || JSON.stringify(put[0].body) !== '{"names":["budget"]}') {
              fail(`tags: expected one PUT {names:["budget"]}, got ${JSON.stringify(put)}`);
            }
          }
        }

        // 5. Restart summary, Apply a prompt…
        if (await choose(page, "restart", "restart")) {
          const path = `/api/tasks/${DONE_TASK}/restart_summary`;
          await waitUntil(() => count("POST", path) === 1, 3000);
          const sent = writes.filter((w) => w.path === path);
          if (sent.length !== 1 || JSON.stringify(sent[0].body) !== '{"mode":"full"}') {
            fail(`restart: expected one POST {mode:"full"}, got ${JSON.stringify(sent)}`);
          }
        }
        if (await choose(page, "apply", "apply")) {
          const dlg = await page.waitForFunction(() => document.getElementById("restart-final-dialog")?.open, null, { timeout: 3000 })
            .then(() => true, () => false);
          if (!dlg) fail("apply: the rebuild dialog did not open");
          await page.evaluate(() => document.getElementById("restart-final-dialog")?.close());
        }

        // 6. Archive
        if (await choose(page, "archive", "archive")) {
          const gone = await page.waitForFunction(
            // The archived note says why the media went, in place of "no
            // longer available".
            () => !document.querySelector("#record-media-slot audio, #record-media-slot video")
              && !document.getElementById("record-archived").hidden
              && document.getElementById("record-media-unavailable").hidden,
            null, { timeout: 4000 }).then(() => true, () => false);
          if (!gone) fail("archive: the media element is still there after the re-read");
          const archivePath = `/api/recordings/${DONE_ID}/archive`;
          if (count("POST", archivePath) !== 1) fail(`archive: expected one archive call, got ${count("POST", archivePath)}`);
          if (count("POST", "/api/tasks/archive") !== 0) fail("archive: the page archived the task, not the recording");
          const transcript = await page.textContent("#record-panel-transcript");
          if (!transcript.includes("sentence 2")) fail("archive: the transcript is gone");
          await checkMatrix(page, "archived", ["rename", "tags", "delete"]);
          if (await choose(page, "rename again", "rename")) {
            await page.fill("#record-name-input", "Archived review").catch(() => fail("rename again: no input"));
            await page.press("#record-name-input", "Enter", { timeout: 2000 }).catch(() => fail("rename again: could not press Enter"));
            await waitUntil(() => count("PATCH", `/api/recordings/${DONE_ID}`) >= 2, 3000);
            await new Promise((r) => setTimeout(r, 300));
            const n = count("PATCH", `/api/recordings/${DONE_ID}`);
            if (n !== 2) fail(`rename after archive: expected 2 PATCH in total, got ${n}`);
          }
        }
      }
      if (errors.length) fail(`finished: ${errors.join("; ")}`);
      await context.close();
    }

    // ---- 1: running and detached ----
    for (const [id, label, want] of [
      [RUN_ID, "running", ["rename", "tags", "download", "cancel", "delete"]],
      [DET_ID, "detached", ["rename", "tags", "download", "archive", "delete"]],
      [NOCAP_ID, "finished, no restart", ["rename", "tags", "download", "archive", "delete"]],
      // The server archives the recording unless a run is in progress, so a
      // canceled run and one awaiting input do not stop it (vts-6ybt). A
      // canceled task's page says its media is not available, so the menu
      // does not offer to download it (vts-w76h). A run awaiting input is
      // still in Processing: it can be cancelled.
      [CANCEL_ID, "canceled", ["rename", "tags", "archive", "delete"]],
      [WAIT_ID, "awaiting input", ["rename", "tags", "download", "cancel", "archive", "delete"]],
    ]) {
      const context = await browser.newContext({ viewport: { width: 1100, height: 800 } });
      const { page, errors } = await newPage(context);
      await page.goto(`${stub.baseUrl}/r/${id}`, { waitUntil: "load" });
      if (await ready(page, label)) {
        await checkMatrix(page, label, want);
        if (id === NOCAP_ID && (await choose(page, "refused rename", "rename"))) {
          await page.fill("#record-name-input", "x".repeat(20), { timeout: 2000 }).catch(() => fail("refused rename: no input"));
          await page.press("#record-name-input", "Enter", { timeout: 2000 }).catch(() => fail("refused rename: could not press Enter"));
          const said = await page.waitForFunction(
            () => document.getElementById("record-name-error")?.textContent === "Name is too long"
              && !document.getElementById("record-name-error").hidden,
            null, { timeout: 3000 }).then(() => true, () => false);
          if (!said) fail("refused rename: the server's reason is not shown under the name");
          if (await page.isHidden("#record-name-input")) fail("refused rename: the editor closed");
        }
      }
      if (errors.length) fail(`${label}: ${errors.join("; ")}`);
      await context.close();
    }

    // ---- 7: delete on a tab opened directly ----
    {
      const context = await browser.newContext({ viewport: { width: 1100, height: 800 } });
      const { page, errors } = await newPage(context);
      // A page before the recording page: the tab is not script-closable, as
      // one opened by typing the URL is not.
      await page.goto(`${stub.baseUrl}/static/favicon.svg`, { waitUntil: "load" });
      await page.goto(`${stub.baseUrl}/r/${RUN_ID}`, { waitUntil: "load" });
      if (await ready(page, "delete") && (await choose(page, "delete", "delete"))) {
        const arrived = await page.waitForURL((u) => u.pathname === "/", { timeout: 4000 }).then(() => true, () => false);
        if (!arrived) fail(`delete: expected the list at "/", at ${page.url()}`);
        const del = writes.filter((w) => w.method === "DELETE");
        // The page's Delete removes the recording with every run of it
        // (vts-6ybt); DELETE /api/tasks would forget one run and keep it.
        if (del.length !== 1 || del[0].path !== `/api/recordings/${RUN_ID}`) {
          fail(`delete: expected one DELETE /api/recordings/${RUN_ID}, got ${JSON.stringify(del)}`);
        }
      }
      if (errors.length) fail(`delete: ${errors.join("; ")}`);
      await context.close();
    }
  } finally {
    await browser.close();
    stub.close();
  }
  return failures;
}
