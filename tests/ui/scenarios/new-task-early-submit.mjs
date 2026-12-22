// The new-task form before its data has arrived (vts-kmkv). Prompts, presets,
// destinations and tags are read after the page is on screen. A press on
// "Create task" before that used to send `prompts: []` (no summary), and the
// arriving data wiped typed tags and overwrote chosen settings.
//
// Every case holds some API answers until the case releases them; "nothing was
// sent yet" is judged once the page says it is waiting, never after a sleep.
import { launch } from "../harness.mjs";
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

async function startServer({ fail = [], admin = false } = {}) {
  const state = { held: new Map(), posts: [], fail: new Set(fail) };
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
        return json(res, {});
      }
      const gate = state.held.get(path);
      if (gate) await gate.promise;
      if (state.fail.has(path)) return json(res, { detail: "boom" }, 500);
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

const CASES = {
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
