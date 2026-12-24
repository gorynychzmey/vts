// What happens to a send that takes long or loses its user. A user switch may
// come at any wait; every request is made in the name of whoever is selected
// when it goes out, so nothing may go out after it. A send has no overall time
// limit, but one that gets nowhere ends and gives the form back.
//
// Every case holds some API answers or file reads until it releases them.
import { launch } from "../harness.mjs";
import { startRecordServer, openRecordPage, waitUntil } from "../record-stub.mjs";
import { statusFlags } from "../record-media-fixture.mjs";
import { json } from "../journey-kit.mjs";

export const name = "new-task-sending";

const CLIP = { name: "clip.mp4", mimeType: "video/mp4", buffer: Buffer.from("0123456789") };
const PART = { name: "part.mp4", mimeType: "video/mp4", buffer: Buffer.from("abcdefghij") };
const CHUNKS = { chunked_threshold_bytes: 5, chunk_bytes: 4, max_upload_bytes: 2147483648 };
const WHOLE = { chunked_threshold_bytes: 1000000, chunk_bytes: 4, max_upload_bytes: 2147483648 };
const BUSY_DONE = () => document.getElementById("submit-btn").getAttribute("aria-busy") === "false";

async function startServer({ config = WHOLE } = {}) {
  // calls: every upload or task request, as {method, path, user}.
  const state = { held: new Map(), calls: [], received: new Map(), fault: null };
  const stub = await startRecordServer({
    api: {
      "/api/me": { requested_by: "tester", acting_as: "tester", is_admin: true },
      "/api/admin/users": { users: ["tester", "other"] },
      "/api/tasks": [], "/api/tasks/count": { total: 0 },
      "/api/progress-weights": {}, "/api/push/config": { enabled: false },
      "/api/status-config": { status_flags: statusFlags(), tasks_page_size: 10 },
      "/api/prompts": [], "/api/presets": [], "/api/me/default_preset": {}, "/api/tags": [],
      "/api/delivery-adapters": { adapters: [], incompatible: {}, variants: [] },
      "/api/delivery-credentials": [], "/api/delivery-targets": [],
      "/api/uploads/config": config,
    },
    async onRequest(req, res, { path }) {
      const query = new URL(req.url, "http://x").searchParams;
      const user = query.get("as_user") || "tester";
      const upload = path.startsWith("/api/uploads/") && path !== "/api/uploads/config";
      const sending = upload || (req.method === "POST" && path.startsWith("/api/"));
      let body = Buffer.alloc(0);
      if (sending) {
        const parts = [];
        for await (const chunk of req) parts.push(chunk);
        body = Buffer.concat(parts);
        state.calls.push({ method: req.method, path, user, body: body.toString() });
      }
      const gate = state.held.get(path) || state.held.get(`${user} ${path}`)
        || state.held.get(`${req.method} ${path}`);
      if (gate && (req.method !== "GET" || path !== "/api/tasks")) await gate.promise;
      if (!sending) return false;
      // "drop": no answer at all, as when the network is gone. A number: that status.
      const fault = state.fault?.(req.method, path);
      if (fault === "drop") { req.socket.destroy(); return true; }
      if (fault) return json(res, { detail: "boom" }, fault);
      if (path === "/api/uploads/init") return json(res, { upload_id: "u-1", chunk_size: 4 });
      const part = `u-1/${query.get("index") || 0}`;
      const have = state.received.get(part) || 0;
      if (path === "/api/uploads/u-1/offset") return json(res, { received: have, total_size: 10 });
      if (path === "/api/uploads/u-1") {
        if (Number(query.get("offset")) !== have) return json(res, { detail: "Offset mismatch" }, 409);
        state.received.set(part, have + body.length);
        return json(res, { received: have + body.length });
      }
      return json(res, {});
    },
  });
  state.hold = (...keys) => {
    let release;
    const promise = new Promise((resolve) => { release = resolve; });
    const mine = { promise };
    for (const key of keys) state.held.set(key, mine);
    // A later hold on the same key stays.
    return () => { for (const key of keys) if (state.held.get(key) === mine) state.held.delete(key); release(); };
  };
  return { stub, state };
}

const said = (state) => state.calls.map((c) => `${c.user} ${c.method} ${c.path}`);
const count = (state, method, path) => state.calls.filter((c) => c.method === method && c.path === path).length;
const pressCreate = (page) => page.getByRole("button", { name: "Create task" }).click();
const chooseFiles = async (page, ...files) => {
  await page.getByText("File", { exact: true }).first().click();
  await page.setInputFiles("#file-input", files);
};
const switchTo = async (page, user) => {
  await page.selectOption("#admin-user-select", user);
  await page.locator("#admin-apply-btn").click();
  await page.waitForFunction((u) => state.actingAs === (u === "tester" ? "" : u) && composerGate.done, user, { timeout: 5000 });
};
const errorText = (page) => page.locator("#task-form-error:not(.hidden)").textContent({ timeout: 4000 }).catch(() => "");
const stagedNames = (page) => page.locator("#file-list .file-row").allInnerTexts();
const formIsFree = (page) => page.evaluate(() => {
  const button = document.getElementById("submit-btn");
  return !button.disabled && button.getAttribute("aria-busy") === "false"
    && document.getElementById("task-form-status").classList.contains("hidden")
    && document.getElementById("upload-toast").hidden
    && document.querySelector("#submit-btn .submit-progress").classList.contains("hidden");
});

async function open(browser, stub) {
  const { page, errors } = await openRecordPage(browser, stub.baseUrl + "/", { allowStatus: () => true });
  await page.waitForFunction(() => composerGate.done, null, { timeout: 5000 });
  return { page, errors };
}

// From here on a file read waits for releaseReads().
const holdReads = (page) => page.evaluate(() => {
  const real = Blob.prototype.arrayBuffer;
  const waiting = [];
  Blob.prototype.arrayBuffer = function () {
    return new Promise((resolve) => waiting.push(resolve)).then(() => real.call(this));
  };
  window.readsWaiting = () => waiting.length;
  window.releaseReads = () => waiting.splice(0).forEach((resolve) => resolve());
});

// The message marks the end of the dropped send: the button is free at the
// switch already.
async function switchedIsTold(page, state, fail, before) {
  await page.locator("#task-form-error:not(.hidden)").waitFor({ timeout: 5000 }).catch(() => fail("nothing is said"));
  await page.waitForTimeout(300);
  if (said(state).length !== before) fail(`sent after the switch: ${JSON.stringify(said(state).slice(before))}`);
  const message = await errorText(page);
  if (message !== "You switched users, so the task was not created.") fail(`the message reads ${JSON.stringify(message)}`);
}

// A switch while the files' first bytes are being read.
const switchDuringCheck = (files) => async (browser, stub, state, fail) => {
  const { page, errors } = await open(browser, stub);
  await chooseFiles(page, ...files);
  await holdReads(page);
  await pressCreate(page);
  await page.waitForFunction(() => readsWaiting() > 0, null, { timeout: 4000 });
  await switchTo(page, "other");
  for (let i = 0; i < 6; i += 1) {
    await page.evaluate(() => releaseReads());
    await page.waitForTimeout(100);
  }
  await switchedIsTold(page, state, fail, 0);
  if ((await stagedNames(page)).length !== files.length) fail("the files that were not sent are gone");
  return errors;
};

// A switch while the request `held` is under way: nothing may follow it.
const switchDuringRequest = (files, held) => async (browser, stub, state, fail) => {
  const { page, errors } = await open(browser, stub);
  await chooseFiles(page, ...files);
  const release = state.hold(held);
  await pressCreate(page);
  const [method, path] = held.split(" ");
  if (!(await waitUntil(() => count(state, method, path) > 0, 5000))) return fail(`${held} never went out`);
  await switchTo(page, "other");
  const before = said(state).length;
  release();
  await switchedIsTold(page, state, fail, before);
  return errors;
};

// Presses with a chunked upload and lets the pauses between tries pass.
async function runToTheEnd(page, state, fail, done) {
  await page.clock.install();
  await chooseFiles(page, CLIP);
  await pressCreate(page);
  const deadline = Date.now() + 25_000;
  while (Date.now() < deadline && !(await done())) {
    await page.waitForTimeout(100);
    await page.clock.fastForward(31_000);
  }
}
const ended = (page) => () => page.evaluate(() => document.getElementById("submit-btn").getAttribute("aria-busy") === "false"
  && !document.getElementById("submit-btn").disabled);

const CASES = {
  "switching while one file is checked sends nothing": [{}, switchDuringCheck([CLIP])],
  "switching while several files are checked sends nothing": [{}, switchDuringCheck([CLIP, PART])],
  "switching while a large file is checked sends nothing": [{ config: CHUNKS }, switchDuringCheck([CLIP])],
  "switching while a large file is announced sends no part of it": [{ config: CHUNKS }, switchDuringRequest([CLIP], "POST /api/uploads/init")],
  "switching between the parts of a file stops it": [{ config: CHUNKS }, switchDuringRequest([CLIP], "PATCH /api/uploads/u-1")],
  "switching between the parts of several files stops them": [{}, switchDuringRequest([CLIP, PART], "PATCH /api/uploads/u-1")],

  "switching while a part is read sends it for nobody": [{ config: CHUNKS }, async (browser, stub, state, fail) => {
    const { page, errors } = await open(browser, stub);
    await chooseFiles(page, CLIP);
    await holdReads(page);
    await pressCreate(page);
    await page.waitForFunction(() => readsWaiting() > 0, null, { timeout: 4000 });
    await page.evaluate(() => releaseReads()); // the check
    await page.waitForFunction(() => readsWaiting() > 0, null, { timeout: 4000 }); // the first part
    await switchTo(page, "other");
    const before = said(state).length;
    await page.evaluate(() => releaseReads());
    await switchedIsTold(page, state, fail, before);
    return errors;
  }],

  "an upload that gets nowhere ends and frees the form": [{ config: CHUNKS }, async (browser, stub, state, fail) => {
    state.fault = (method) => (method === "PATCH" ? 500 : null);
    const { page } = await open(browser, stub);
    await runToTheEnd(page, state, fail, ended(page));
    const tries = count(state, "PATCH", "/api/uploads/u-1");
    // The first try and one after each of the seven pauses.
    if (tries !== 8) fail(`${tries} tries`);
    const message = await errorText(page);
    if (message !== "Could not create the task: Server error (500). Please try again later.") fail(`the message reads ${JSON.stringify(message)}`);
    if (!(await formIsFree(page))) fail("the form is not free");
  }],

  "switching during a pause between tries is told at once": [{ config: CHUNKS }, async (browser, stub, state, fail) => {
    state.fault = (method) => (method === "PATCH" ? 500 : null);
    const { page } = await open(browser, stub);
    await page.clock.install();
    await chooseFiles(page, CLIP);
    await pressCreate(page);
    if (!(await waitUntil(() => count(state, "GET", "/api/uploads/u-1/offset") > 0, 5000))) return fail("never tried");
    await page.waitForTimeout(200);
    // The clock stands still, so the pause cannot end by itself.
    await page.clock.pauseAt(Date.now() + 500);
    const tries = count(state, "PATCH", "/api/uploads/u-1");
    await page.selectOption("#admin-user-select", "other");
    await page.locator("#admin-apply-btn").click();
    const message = await errorText(page);
    if (message !== "You switched users, so the task was not created.") fail(`the message reads ${JSON.stringify(message)}`);
    if (count(state, "PATCH", "/api/uploads/u-1") !== tries) fail("tried again after the switch");
  }],

  "progress starts the count of tries again": [{ config: CHUNKS }, async (browser, stub, state, fail) => {
    let failed = 0;
    state.fault = (method) => {
      if (method !== "PATCH") return null;
      if (failed < 5) { failed += 1; return 500; }
      failed = 0;
      return null;
    };
    const { page } = await open(browser, stub);
    await runToTheEnd(page, state, fail, () => count(state, "POST", "/api/uploads/u-1/finalize") > 0);
    if (!count(state, "POST", "/api/uploads/u-1/finalize")) fail(`never finished: ${await errorText(page)}`);
  }],

  "a short network outage is survived": [{ config: CHUNKS }, async (browser, stub, state, fail) => {
    let lost = 0;
    state.fault = (method, path) => {
      if ((method === "PATCH" || path.endsWith("/offset")) && lost < 8) { lost += 1; return "drop"; }
      return null;
    };
    const { page } = await open(browser, stub);
    await runToTheEnd(page, state, fail, () => count(state, "POST", "/api/uploads/u-1/finalize") > 0);
    if (!count(state, "POST", "/api/uploads/u-1/finalize")) fail(`never finished: ${await errorText(page)}`);
  }],

  // A guard: green without the limits too.
  "a long upload that moves on is not cut": [{ config: CHUNKS }, async (browser, stub, state, fail) => {
    const { page, errors } = await open(browser, stub);
    await page.clock.install();
    await chooseFiles(page, CLIP);
    let release = state.hold("PATCH /api/uploads/u-1");
    await pressCreate(page);
    for (let part = 1; part <= 3; part += 1) {
      if (!(await waitUntil(() => count(state, "PATCH", "/api/uploads/u-1") === part, 5000))) return fail(`part ${part} never went out`);
      await page.clock.fastForward(3_600_000);
      const open = release;
      if (part < 3) release = state.hold("PATCH /api/uploads/u-1");
      open();
    }
    if (!(await waitUntil(() => count(state, "POST", "/api/uploads/u-1/finalize") > 0, 5000))) fail("never finished");
    if (await errorText(page)) fail(`says ${await errorText(page)}`);
    return errors;
  }],

  "a link with no answer is given up late, saying to look first": [{}, async (browser, stub, state, fail) => {
    const release = state.hold("POST /api/tasks");
    const { page } = await open(browser, stub);
    await page.clock.install();
    await page.fill("#url", "https://example.com/video");
    await pressCreate(page);
    await waitUntil(() => count(state, "POST", "/api/tasks") > 0, 5000);
    await page.clock.fastForward(60_000);
    await page.waitForTimeout(200);
    if (await errorText(page)) fail("given up within a minute");
    await page.clock.fastForward(600_000);
    const message = await errorText(page);
    if (message !== "The server has not answered. The task may exist already: look in the list before you press “Create task” again.") {
      fail(`the message reads ${JSON.stringify(message)}`);
    }
    if (!(await formIsFree(page))) fail("the form is not free");
    if ((await page.inputValue("#url")) !== "https://example.com/video") fail("the link is gone");
    release();
  }],

  "after a switch the new user's form is free": [{}, async (browser, stub, state, fail) => {
    const release = state.hold("tester /api/tasks");
    const { page, errors } = await open(browser, stub);
    await page.fill("#url", "https://example.com/first");
    await pressCreate(page);
    await waitUntil(() => count(state, "POST", "/api/tasks") > 0, 5000);
    await switchTo(page, "other");
    if (!(await formIsFree(page))) fail("the form is still busy with the previous user's send");
    await page.fill("#url", "https://example.com/second");
    await pressCreate(page);
    if (!(await waitUntil(() => count(state, "POST", "/api/tasks") > 1, 3000))) fail("the new user cannot send");
    release();
    return errors;
  }],

  "the previous user's upload does not touch the new user's one": [{}, async (browser, stub, state, fail) => {
    const releaseFirst = state.hold("tester /api/tasks/upload");
    const releaseSecond = state.hold("other /api/uploads/init");
    const { page, errors } = await open(browser, stub);
    await chooseFiles(page, CLIP);
    await pressCreate(page);
    await waitUntil(() => count(state, "POST", "/api/tasks/upload") > 0, 5000);
    await switchTo(page, "other");
    if (!(await formIsFree(page))) fail("the form is still busy with the previous user's upload");
    await chooseFiles(page, PART);
    await pressCreate(page);
    if (!(await waitUntil(() => count(state, "POST", "/api/uploads/init") > 0, 3000))) return fail("the new user cannot send");
    releaseFirst();
    await page.waitForTimeout(500);
    const still = await page.evaluate(() => ({
      busy: document.getElementById("submit-btn").getAttribute("aria-busy"),
      disabled: document.getElementById("submit-btn").disabled,
      toast: !document.getElementById("upload-toast").hidden,
    }));
    if (JSON.stringify(still) !== JSON.stringify({ busy: "true", disabled: true, toast: true })) fail(`the new upload now shows ${JSON.stringify(still)}`);
    if ((await stagedNames(page)).length !== 2) fail(`files listed ${JSON.stringify(await stagedNames(page))}`);
    releaseSecond();
    return errors;
  }],

  "a link that was sent leaves the form after a switch": [{}, async (browser, stub, state, fail) => {
    const release = state.hold("tester /api/tasks");
    const { page, errors } = await open(browser, stub);
    await page.fill("#url", "https://example.com/first");
    await pressCreate(page);
    await waitUntil(() => count(state, "POST", "/api/tasks") > 0, 5000);
    await switchTo(page, "other");
    release();
    await page.waitForFunction(() => form.url.value === "", null, { timeout: 4000 }).catch(() => fail("the sent link stays in the form"));
    return errors;
  }],

  "files that were sent leave the form after a switch": [{}, async (browser, stub, state, fail) => {
    const release = state.hold("tester /api/tasks/upload");
    const { page, errors } = await open(browser, stub);
    await chooseFiles(page, CLIP);
    await pressCreate(page);
    await waitUntil(() => count(state, "POST", "/api/tasks/upload") > 0, 5000);
    await switchTo(page, "other");
    release();
    await page.waitForFunction(() => !stagedFiles.length && !document.getElementById("file-input").files.length, null, { timeout: 4000 })
      .catch(() => fail("the sent file stays in the form"));
    return errors;
  }],

  "a large file after a switch still waits to be told how to send it": [{ config: CHUNKS }, async (browser, stub, state, fail) => {
    const release = state.hold("/api/uploads/config");
    const { page, errors } = await openRecordPage(browser, stub.baseUrl + "/", { allowStatus: () => true });
    await page.waitForFunction(() => composerGate.done, null, { timeout: 5000 });
    await chooseFiles(page, CLIP);
    await pressCreate(page);
    await page.locator("#task-form-status:not(.hidden)").waitFor({ timeout: 4000 });
    await switchTo(page, "other");
    await pressCreate(page);
    await page.waitForTimeout(500);
    release();
    await waitUntil(() => state.calls.length > 0, 5000);
    if (state.calls[0]?.path !== "/api/uploads/init") fail(`sent ${JSON.stringify(said(state))}`);
    return errors;
  }],
};

// The send button while files go up: held, with its ring showing the share of
// the bytes the server has; at rest again afterwards.
const ringButton = (page) => page.evaluate(() => {
  const button = document.getElementById("submit-btn");
  const ring = button.querySelector(".submit-progress");
  return {
    disabled: button.disabled,
    icon: !button.querySelector(".submit-icon").classList.contains("hidden"),
    ring: !ring.classList.contains("hidden"),
    offset: Number(parseFloat(ring.querySelector(".submit-progress-fill").style.strokeDashoffset).toFixed(2)),
  };
});

// Sends `files` in parts of 4 bytes, holding part `stopAt`, and reads the
// button then; `offset` is what the ring must show at that point.
const ringAt = (files, stopAt, offset) => async (browser, stub, state, fail) => {
  const { page, errors } = await open(browser, stub);
  await chooseFiles(page, ...files);
  let release = state.hold("PATCH /api/uploads/u-1");
  await pressCreate(page);
  for (let part = 1; part <= stopAt; part += 1) {
    if (!(await waitUntil(() => count(state, "PATCH", "/api/uploads/u-1") === part, 5000))) return fail(`part ${part} never went out`);
    if (part === stopAt) break;
    const last = release;
    release = state.hold("PATCH /api/uploads/u-1");
    last();
  }
  const during = await ringButton(page);
  if (JSON.stringify(during) !== JSON.stringify({ disabled: true, icon: false, ring: true, offset })) {
    fail(`during the send: ${JSON.stringify(during)}`);
  }
  release();
  await page.waitForFunction(BUSY_DONE, null, { timeout: 5000 });
  if (!(await formIsFree(page))) fail("the form is not free afterwards");
  const after = await ringButton(page);
  if (!after.icon || after.ring || after.offset !== 56.55) fail(`after the send: ${JSON.stringify(after)}`);
  return errors;
};

CASES["the ring shows how much of a large file is up"] = [{ config: CHUNKS }, ringAt([CLIP], 2, 33.93)];
CASES["the ring counts the bytes of all the files"] = [{}, ringAt([CLIP, PART], 4, 28.27)];

CASES["a file sent in one piece holds the button until the answer"] = [{}, async (browser, stub, state, fail) => {
  const { page, errors } = await open(browser, stub);
  await chooseFiles(page, CLIP);
  const release = state.hold("POST /api/tasks/upload");
  await pressCreate(page);
  if (!(await waitUntil(() => count(state, "POST", "/api/tasks/upload") > 0, 5000))) return fail("never sent");
  const during = await ringButton(page);
  if (!during.disabled || during.icon || !during.ring) fail(`during the send: ${JSON.stringify(during)}`);
  release();
  await page.waitForFunction(BUSY_DONE, null, { timeout: 5000 });
  const after = await ringButton(page);
  if (!after.icon || after.ring || after.offset !== 56.55) fail(`after the send: ${JSON.stringify(after)}`);
  return errors;
}];

export async function run() {
  const browser = await launch();
  const failures = [];
  try {
    for (const [title, [options, walk]] of Object.entries(CASES)) {
      const fail = (msg) => failures.push(`${title}: ${msg}`);
      const { stub, state } = await startServer(options);
      try {
        const errors = await walk(browser, stub, state, fail);
        if (errors?.length) fail("JS errors: " + JSON.stringify(errors));
      } catch (err) {
        fail("threw: " + err.message.split("\n")[0]);
      } finally {
        for (const page of browser.contexts().flatMap((c) => c.pages())) await page.close();
        stub.close();
      }
    }
  } finally {
    await browser.close();
  }
  return failures;
}
