// The new-task form before its data has arrived (vts-kmkv). Prompts, presets,
// destinations and tags are read after the page is on screen. A press on
// "Create task" before that used to send `prompts: []` (no summary), and the
// arriving data wiped typed tags and overwrote chosen settings.
//
// Then the sending itself: pressing again while the request is under way must
// not create a second task, and one hung request must not hold the form for
// ever. And what was asked for one user must not fill the form of the next.
//
// Every case holds some API answers until the case releases them; "nothing was
// sent yet" is judged once the page says it is waiting, never after a sleep.
import { launch, openTaskSettings } from "../harness.mjs";
import { startRecordServer, openRecordPage, waitUntil } from "../record-stub.mjs";
import { statusFlags } from "../record-media-fixture.mjs";
import { json } from "../journey-kit.mjs";

export const name = "new-task-early-submit";

const VENDOR = { source: "user", id: "v1", name: "Summary", is_system: true, editable: true };
const MINE = { source: "user", id: "u1", name: "Memo", is_system: false, editable: true };
const PRESET_OPTIONS = {
  language: "ru", audio_only: false, transcript: true, diarize: false, speaker_no_manual_stop: false,
  prompts: [{ source: "user", id: "u1" }], delivery: [], tags: ["t1"],
};
const PRESET = { source: "user", id: "pr1", name: "Meetings", editable: true, options: PRESET_OPTIONS };
const WAITING = "#task-form-status:not(.hidden)";
const CLIP = { name: "clip.mp4", mimeType: "video/mp4", buffer: Buffer.from("0123456789") };

async function startServer({ fail = [], admin = false } = {}) {
  // Keys are a path, or "<user> <path>" for what one user is answered.
  const state = { held: new Map(), posts: [], fail: new Set(fail), answers: new Map() };
  const stub = await startRecordServer({
    api: {
      "/api/me": { requested_by: "tester", acting_as: "tester", is_admin: admin },
      "/api/admin/users": { users: ["tester", "other"] },
      "/api/tasks": [], "/api/tasks/count": { total: 0 },
      "/api/progress-weights": {}, "/api/push/config": { enabled: false },
      "/api/status-config": { status_flags: statusFlags(), tasks_page_size: 10 },
      "/api/prompts": [VENDOR, MINE],
      "/api/presets": [PRESET], "/api/me/default_preset": { source: "user", id: "pr1" },
      "/api/tags": [{ id: "t1", name: "Work", count: 1 }],
      "/api/delivery-adapters": { adapters: [], incompatible: {}, variants: [] },
      "/api/delivery-credentials": [], "/api/delivery-targets": [],
      "/api/uploads/config": { chunked_threshold_bytes: 1000000, chunk_bytes: 8388608, max_upload_bytes: 2147483648 },
    },
    async onRequest(req, res, { path }) {
      const user = new URL(req.url, "http://x").searchParams.get("as_user") || "tester";
      const own = `${user} ${path}`;
      if (path === "/_share_inbox") {
        res.setHeader("Content-Type", "audio/mp4");
        res.setHeader("X-Share-Filename", "shared.m4a");
        res.end("audio");
        return true;
      }
      if (req.method === "POST" && path.startsWith("/api/")) {
        let body = "";
        for await (const chunk of req) body += chunk;
        state.posts.push({ path, type: req.headers["content-type"] || "", body });
      }
      const gate = state.held.get(path) || state.held.get(own);
      if (gate) await gate.promise;
      if (state.fail.has(path) || state.fail.has(own)) return json(res, { detail: "boom" }, 500);
      if (req.method === "POST" && path.startsWith("/api/")) return json(res, {});
      if (state.answers.has(own)) return json(res, state.answers.get(own));
      return false;
    },
  });
  state.hold = (...paths) => {
    let release;
    const promise = new Promise((resolve) => { release = resolve; });
    for (const path of paths) state.held.set(path, { promise });
    return () => { for (const path of paths) state.held.delete(path); release(); };
  };
  return { stub, state };
}

const orders = (state) => state.posts.filter((p) => ["/api/tasks", "/api/tasks/upload", "/api/uploads/init"].includes(p.path));
const field = (post, key) => {
  const m = new RegExp(`name="${key}"\\r\\n\\r\\n([^\\r]*)`).exec(post.body);
  return m ? m[1] : undefined;
};
const tagChips = (page) => page.locator("#task-tags-field .tag-chip-label").allInnerTexts();

async function open(browser, stub, query = "", allow = () => false) {
  const { page, errors } = await openRecordPage(browser, stub.baseUrl + "/" + query, { allowStatus: allow });
  await openTaskSettings(page);
  return { page, errors };
}

const pressCreate = (page) => page.getByRole("button", { name: "Create task" }).click();

// Waits for the page to say it is waiting; false (and a failure) if it never does.
async function waits(page, state, fail) {
  const said = await page.waitForSelector(WAITING, { timeout: 4000 }).then(() => true, () => false);
  if (!said) fail("an early press is not shown as waiting");
  if (orders(state).length) fail(`sent before the form had loaded: ${orders(state)[0].body.slice(0, 300)}`);
  return said;
}

const presetShown = (page) => page.waitForFunction(() => document.getElementById("preset-pill-label").textContent === "Meetings", null, { timeout: 5000 });
const chooseFile = async (page) => {
  await page.getByText("File", { exact: true }).first().click();
  await page.setInputFiles("#file-input", CLIP);
};
const switchTo = async (page, user) => {
  await page.selectOption("#admin-user-select", user);
  await page.locator("#admin-apply-btn").click();
};

// Presses once, then again while the answer is held, by button and by Enter's
// way (an upload disables the button, not the form).
async function pressTwice(page, state, fail, path) {
  const before = orders(state).length;
  const release = state.hold(path);
  await pressCreate(page);
  if (!(await waitUntil(() => orders(state).length > before, 5000))) fail("the first press sent nothing");
  const said = await page.locator(WAITING).textContent({ timeout: 2000 }).catch(() => null);
  if (said !== "Sending the task…") fail(`while sending the form says ${JSON.stringify(said)}`);
  if ((await page.getAttribute("#submit-btn", "aria-busy")) !== "true") fail("the button is not busy while sending");
  await page.evaluate(() => { document.getElementById("submit-btn").click(); form.requestSubmit(); });
  return async () => {
    release();
    await page.waitForFunction(() => document.getElementById("submit-btn").getAttribute("aria-busy") === "false", null, { timeout: 5000 })
      .catch(() => fail("the button stays busy after the answer"));
    if (await page.locator(WAITING).count()) fail("still says it is sending after the answer");
  };
}

const CASES = {
  async "a second press while the task is being sent does nothing"(browser, stub, state, fail) {
    const { page, errors } = await open(browser, stub);
    await presetShown(page);
    await page.fill("#url", "https://example.com/first");
    await (await pressTwice(page, state, fail, "/api/tasks"))();
    // A later press counts again, and shows that no other one was under way.
    await page.waitForFunction(() => form.url.value === "");
    await page.fill("#url", "https://example.com/second");
    await pressCreate(page);
    await waitUntil(() => orders(state).some((p) => p.body.includes("second")), 5000);
    const urls = orders(state).map((p) => JSON.parse(p.body).url);
    if (JSON.stringify(urls) !== JSON.stringify(["https://example.com/first", "https://example.com/second"])) fail(`ordered ${JSON.stringify(urls)}`);
    return errors;
  },

  async "a second press while a file is being sent does nothing, a failed one can be repeated"(browser, stub, state, fail) {
    const { page } = await open(browser, stub, "", () => true);
    await presetShown(page);
    await chooseFile(page);
    state.fail.add("/api/tasks/upload");
    await (await pressTwice(page, state, fail, "/api/tasks/upload"))();
    await page.waitForSelector("#task-form-error:not(.hidden)", { timeout: 4000 }).catch(() => fail("the failure is not told"));
    if (orders(state).length !== 1) fail(`${orders(state).length} uploads for one task`);
    state.fail.clear();
    await pressCreate(page);
    await waitUntil(() => orders(state).length > 1, 5000);
    if (orders(state).length !== 2) fail(`${orders(state).length} uploads after pressing again`);
  },

  async "a request that never answers does not hold the form for ever"(browser, stub, state, fail) {
    const release = state.hold("/api/prompts");
    const { page, errors } = await open(browser, stub);
    await page.clock.install();
    await page.fill("#url", "https://example.com/video");
    await pressCreate(page);
    await waits(page, state, fail);
    await page.clock.fastForward(60_000);
    const said = await page.locator("#task-form-error:not(.hidden)").textContent({ timeout: 4000 }).catch(() => "");
    for (const part of ["your prompts", "your destinations", "your presets", "Press “Create task” again"]) {
      if (!said.includes(part)) fail(`the message lacks ${JSON.stringify(part)}: ${JSON.stringify(said)}`);
    }
    if (await page.locator(WAITING).count()) fail("still says it is waiting");
    if (orders(state).length) fail("sent without saying anything first");
    await pressCreate(page);
    await waitUntil(() => orders(state).length > 0, 4000);
    const [post] = orders(state);
    if (!post) fail("the second press sent nothing");
    else if ("prompts" in JSON.parse(post.body)) fail(`prompts ${post.body}`);
    release();
    return errors;
  },

  async "what arrives after the limit is used after all"(browser, stub, state, fail) {
    const release = state.hold("/api/prompts");
    const { page, errors } = await open(browser, stub);
    await page.clock.install();
    await page.fill("#url", "https://example.com/video");
    await pressCreate(page);
    await waits(page, state, fail);
    await page.clock.fastForward(60_000);
    await page.locator("#task-form-error:not(.hidden)").waitFor({ timeout: 4000 }).catch(() => fail("nothing says what is missing"));
    release();
    await presetShown(page).catch(() => fail("the preset never arrived"));
    await pressCreate(page);
    await waitUntil(() => orders(state).length > 0, 4000);
    const [post] = orders(state);
    if (!post) return fail("the second press sent nothing");
    const body = JSON.parse(post.body);
    if (JSON.stringify(body.prompts) !== JSON.stringify([{ source: "user", id: "u1" }])) fail(`prompts ${JSON.stringify(body.prompts)}`);
    return errors;
  },

  async "a link does not wait for the upload settings"(browser, stub, state, fail) {
    const release = state.hold("/api/uploads/config");
    const { page, errors } = await open(browser, stub);
    await presetShown(page);
    await page.fill("#url", "https://example.com/video");
    await pressCreate(page);
    if (!(await waitUntil(() => orders(state).length > 0, 3000))) fail("the link waits for the upload settings");
    release();
    return errors;
  },

  async "a file goes out although the upload settings never answer"(browser, stub, state, fail) {
    const release = state.hold("/api/uploads/config");
    const { page, errors } = await open(browser, stub);
    await presetShown(page);
    await page.clock.install();
    await chooseFile(page);
    await pressCreate(page);
    await waits(page, state, fail);
    await page.clock.fastForward(60_000);
    await waitUntil(() => orders(state).length > 0, 4000);
    if (orders(state)[0]?.path !== "/api/tasks/upload") fail(`sent ${JSON.stringify(orders(state).map((p) => p.path))}`);
    // The limit is spent once, not on every file.
    await page.waitForFunction(() => document.getElementById("submit-btn").getAttribute("aria-busy") === "false", null, { timeout: 5000 });
    await chooseFile(page);
    await pressCreate(page);
    if (!(await waitUntil(() => orders(state).length > 1, 4000))) fail("the next file waits for the limit again");
    release();
    return errors;
  },

  async "switching user while a task is being sent leaves the new user's form alone"(browser, stub, state, fail) {
    const { page, errors } = await open(browser, stub);
    await presetShown(page);
    await page.fill("#url", "https://example.com/first");
    const release = state.hold("tester /api/tasks");
    await pressCreate(page);
    await waitUntil(() => orders(state).length > 0, 5000);
    await switchTo(page, "other");
    await page.waitForFunction(() => state.actingAs === "other" && composerGate.done, null, { timeout: 5000 });
    await page.fill("#url", "https://example.com/second");
    release();
    await page.waitForFunction(() => document.getElementById("submit-btn").getAttribute("aria-busy") === "false", null, { timeout: 5000 })
      .catch(() => fail("the button stays busy"));
    const url = await page.inputValue("#url");
    if (url !== "https://example.com/second") fail(`the link typed for the new user became ${JSON.stringify(url)}`);
    return errors;
  },

  async "switching: a late answer for the previous user is ignored, also a failed one"(browser, stub, state, fail) {
    const PATHS = ["/api/tags", "/api/delivery-adapters", "/api/delivery-credentials", "/api/delivery-targets"];
    state.answers.set("other /api/tags", [{ id: "t9", name: "Other's", count: 1 }, { id: "t1", name: "Work", count: 1 }]);
    state.answers.set("other /api/delivery-adapters", { adapters: [], incompatible: {}, variants: ["other-variant"] });
    state.answers.set("other /api/delivery-credentials", [{ id: "c9", name: "Other's", adapter: "x", config: {} }]);
    state.answers.set("other /api/delivery-targets", [{ id: "d9", name: "Other's", adapter: "x", credential_id: "c9", config: {} }]);
    const { page } = await open(browser, stub, "", () => true);
    const seen = () => page.evaluate(() => [
      tagsCache.map((x) => x.id), deliveryState.variants, deliveryState.credentials.map((x) => x.id), deliveryState.targets.map((x) => x.id),
    ]);
    const want = JSON.stringify([["t9", "t1"], ["other-variant"], ["c9"], ["d9"]]);
    for (const failed of [false, true]) {
      await switchTo(page, "tester");
      await page.waitForFunction(() => !state.actingAs && composerGate.done, null, { timeout: 5000 });
      const release = state.hold(...PATHS.map((p) => `tester ${p}`));
      if (failed) PATHS.forEach((p) => state.fail.add(`tester ${p}`));
      await page.evaluate(() => { window.late = Promise.all([loadTags(), loadDeliveryAdapters(), loadDeliveryEntities()]); });
      await switchTo(page, "other");
      await page.waitForFunction(() => state.actingAs === "other" && composerGate.done, null, { timeout: 5000 });
      const before = JSON.stringify(await seen());
      if (before !== want) fail(`the new user's own data reads ${before}`);
      release();
      await page.evaluate(() => window.late);
      const after = JSON.stringify(await seen());
      if (after !== want) fail(`after the ${failed ? "failed " : ""}late answer: ${after}`);
      state.fail.clear();
    }
  },

  async "a URL pressed early is sent once, complete, with what was typed and chosen"(browser, stub, state, fail) {
    const release = state.hold("/api/prompts");
    const { page, errors } = await open(browser, stub);
    await page.fill("#url", "https://example.com/video");
    const tagInput = page.locator("#task-tags-field input");
    await tagInput.fill("alpha");
    await tagInput.press("Enter");
    await tagInput.fill("beta"); // left as text, not yet a chip
    await page.getByRole("checkbox", { name: "Speakers" }).check();
    await pressCreate(page);
    await pressCreate(page);
    await waits(page, state, fail);
    release();
    await waitUntil(() => orders(state).length > 0, 5000);
    await page.waitForSelector(WAITING, { state: "detached", timeout: 4000 }).catch(() => fail("still says it is waiting after sending"));
    const posts = orders(state);
    if (posts.length !== 1) return fail(`${posts.length} tasks were ordered by two presses`);
    const body = JSON.parse(posts[0].body);
    if (body.url !== "https://example.com/video") fail(`url ${body.url}`);
    if (JSON.stringify(body.prompts) !== JSON.stringify([{ source: "user", id: "u1" }])) fail(`prompts ${JSON.stringify(body.prompts)}`);
    if (body.language !== "ru") fail(`language ${JSON.stringify(body.language)}, the default preset says ru`);
    if (body.diarize !== true) fail("the chosen 'Speakers' was overwritten by the preset");
    if (JSON.stringify([...body.tags].sort()) !== JSON.stringify(["Work", "alpha", "beta"])) fail(`tags ${JSON.stringify(body.tags)}`);
    return errors;
  },

  // The modules run after all classic scripts, however long they take to come.
  async "a press before the page's modules have run does not reload it"(browser, stub, state, fail) {
    const release = state.hold("/static/js/menus-focus.js", "/static/js/start.js", "/static/js/record.js");
    const page = await browser.newPage();
    const errors = [];
    let loads = 0;
    page.on("pageerror", (e) => errors.push("pageerror: " + e.message));
    page.on("request", (r) => { if (r.isNavigationRequest()) loads += 1; });
    await page.goto(stub.baseUrl + "/", { waitUntil: "commit" });
    // The last of the classic scripts has run.
    await page.waitForFunction(() => typeof taskMatchesFilters === "function", null, { timeout: 5000 });
    await page.fill("#url", "https://example.com/before-modules");
    await page.locator("#submit-btn").click();
    await page.waitForTimeout(300);
    release();
    await waitUntil(() => orders(state).length > 0, 5000);
    const urls = orders(state).map((p) => JSON.parse(p.body).url);
    if (loads !== 1) fail(`the page was loaded ${loads} times`);
    if (JSON.stringify(urls) !== JSON.stringify(["https://example.com/before-modules"])) fail(`ordered ${JSON.stringify(urls)}`);
    return errors;
  },

  async "a preset that arrives late keeps the settings changed meanwhile"(browser, stub, state, fail) {
    const release = state.hold("/api/presets");
    const { page, errors } = await open(browser, stub);
    await page.locator("#prompt-select .prompt-select-toggle").click();
    await page.getByRole("checkbox", { name: /Memo/ }).check();
    await page.keyboard.press("Escape");
    await page.getByRole("checkbox", { name: "Audio only" }).check();
    const tagInput = page.locator("#task-tags-field input");
    await tagInput.fill("alpha");
    await tagInput.press("Enter");
    release();
    await page.waitForFunction(() => document.getElementById("preset-pill-label").textContent === "Meetings", null, { timeout: 5000 })
      .catch(() => fail("the default preset never arrived"));
    if (!(await page.isChecked("#audio_only"))) fail("'Audio only' was switched off by the late preset");
    const checked = await page.locator("#prompt-select input:checked").evaluateAll((els) => els.map((e) => e.dataset.id).sort());
    if (JSON.stringify(checked) !== JSON.stringify(["u1", "v1"])) fail(`prompts ${JSON.stringify(checked)}, chosen were v1 and u1`);
    if ((await page.inputValue("#language")) !== "ru") fail("an untouched setting did not take the preset's value");
    const chips = (await tagChips(page)).sort();
    if (JSON.stringify(chips) !== JSON.stringify(["Work", "alpha"])) fail(`tags ${JSON.stringify(chips)}`);
    if (!(await page.locator("#preset-dirty-badge").isVisible())) fail("the preset does not read as changed");
    return errors;
  },

  async "a file pressed early waits for the upload settings too"(browser, stub, state, fail) {
    const release = state.hold("/api/uploads/config");
    const { page, errors } = await open(browser, stub);
    await page.getByText("File", { exact: true }).first().click();
    await page.setInputFiles("#file-input", { name: "clip.mp4", mimeType: "video/mp4", buffer: Buffer.from("0123456789") });
    await pressCreate(page);
    await waits(page, state, fail);
    release();
    await waitUntil(() => orders(state).length > 0, 5000);
    const post = orders(state)[0];
    if (!post || post.path !== "/api/tasks/upload") return fail(`sent ${JSON.stringify(orders(state).map((p) => p.path))}`);
    if (field(post, "prompts") !== JSON.stringify([{ source: "user", id: "u1" }])) fail(`prompts field ${field(post, "prompts")}`);
    if (field(post, "language") !== "ru") fail(`language field ${field(post, "language")}`);
    return errors;
  },

  async "a shared file pressed early goes out with the prompts"(browser, stub, state, fail) {
    const release = state.hold("/api/prompts");
    const { page, errors } = await open(browser, stub, "?share_pending=file");
    await page.locator("#file-list .file-row").waitFor({ timeout: 5000 }).catch(() => fail("the shared file is not listed"));
    await pressCreate(page);
    await waits(page, state, fail);
    release();
    await waitUntil(() => orders(state).length > 0, 5000);
    const post = orders(state)[0];
    if (!post) return fail("the shared file was never sent");
    if (field(post, "prompts") !== JSON.stringify([{ source: "user", id: "u1" }])) fail(`prompts field ${field(post, "prompts")}`);
    return errors;
  },

  async "prompts that failed to load: told, then sent without them"(browser, stub, state, fail) {
    state.fail.add("/api/prompts");
    const { page } = await open(browser, stub, "", () => true);
    await page.fill("#url", "https://example.com/video");
    await pressCreate(page);
    const error = page.locator("#task-form-error:not(.hidden)");
    await error.waitFor({ timeout: 4000 }).catch(() => fail("nothing says the prompts are missing"));
    const said = (await error.textContent().catch(() => "")) || "";
    if (!said.includes("your prompts")) fail(`the message reads ${JSON.stringify(said)}`);
    if (orders(state).length) fail("sent without saying anything first");
    if (await page.locator("#preset-dangling-hint").isVisible()) fail("the preset's prompts are reported as deleted");
    await pressCreate(page);
    await waitUntil(() => orders(state).length > 0, 4000);
    const post = orders(state)[0];
    if (!post) return fail("the second press sent nothing");
    const body = JSON.parse(post.body);
    if ("prompts" in body) fail(`prompts ${JSON.stringify(body.prompts)} were sent instead of leaving the server's default`);
    if (body.language !== "ru") fail(`language ${JSON.stringify(body.language)}`);
  },

  async "a file without loaded prompts leaves the field out"(browser, stub, state, fail) {
    state.fail.add("/api/prompts");
    const { page } = await open(browser, stub, "", () => true);
    await page.getByText("File", { exact: true }).first().click();
    await page.setInputFiles("#file-input", { name: "clip.mp4", mimeType: "video/mp4", buffer: Buffer.from("0123456789") });
    await pressCreate(page);
    await page.waitForSelector("#task-form-error:not(.hidden)", { timeout: 4000 }).catch(() => fail("nothing says the prompts are missing"));
    await pressCreate(page);
    await waitUntil(() => orders(state).length > 0, 4000);
    const post = orders(state)[0];
    if (!post) return fail("the second press sent nothing");
    if (field(post, "prompts") !== undefined) fail(`prompts field ${JSON.stringify(field(post, "prompts"))}`);
  },

  async "switching user resets the form and drops a waiting press"(browser, stub, state, fail) {
    const { page, errors } = await open(browser, stub);
    await page.waitForFunction(() => document.getElementById("preset-pill-label").textContent === "Meetings");
    const tagInput = page.locator("#task-tags-field input");
    await tagInput.fill("alpha");
    await tagInput.press("Enter");
    await page.getByRole("checkbox", { name: "Audio only" }).check();
    const switchTo = async (user) => {
      await page.selectOption("#admin-user-select", user);
      await page.locator("#admin-apply-btn").click();
    };
    const release = state.hold("/api/prompts");
    await switchTo("other");
    await page.fill("#url", "https://example.com/video");
    await pressCreate(page);
    await waits(page, state, fail);
    await switchTo("tester");
    release();
    await page.waitForFunction(() => document.getElementById("preset-pill-label").textContent === "Meetings", null, { timeout: 5000 })
      .catch(() => fail("the form did not come back after the switch"));
    await page.waitForSelector(WAITING, { state: "detached", timeout: 4000 }).catch(() => fail("still waiting after the switch"));
    if (orders(state).length) fail("a press made as one user was sent after switching to another");
    await openTaskSettings(page);
    if (await page.isChecked("#audio_only")) fail("the previous user's 'Audio only' survived the switch");
    const chips = await tagChips(page);
    if (JSON.stringify(chips) !== JSON.stringify(["Work"])) fail(`tags after the switch ${JSON.stringify(chips)}`);
    return errors;
  },

  async "reading the prompts again keeps the chosen ones"(browser, stub, state, fail) {
    const { page, errors } = await open(browser, stub);
    await page.waitForFunction(() => document.getElementById("preset-pill-label").textContent === "Meetings");
    await page.locator("#prompt-select .prompt-select-toggle").click();
    await page.getByRole("checkbox", { name: /Summary/ }).check();
    await page.keyboard.press("Escape");
    // What the prompts manager does after a save.
    await page.evaluate(() => loadPrompts());
    const checked = await page.locator("#prompt-select input:checked").evaluateAll((els) => els.map((e) => e.dataset.id).sort());
    if (JSON.stringify(checked) !== JSON.stringify(["u1", "v1"])) fail(`prompts ${JSON.stringify(checked)} after reading them again`);
    return errors;
  },
};

export async function run() {
  const browser = await launch();
  const failures = [];
  try {
    for (const [title, walk] of Object.entries(CASES)) {
      const fail = (msg) => failures.push(`${title}: ${msg}`);
      const { stub, state } = await startServer({ admin: title.startsWith("switching") });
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
