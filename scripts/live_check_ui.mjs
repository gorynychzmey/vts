// The browser part of scripts/live_check.py; not meant to be started by hand.
//
// It walks the web app the way a person does: puts a link (or a file) into the
// new-task form, watches it in Processing, opens it from the Library, reads
// the transcript, copies it, saves it, looks at Share, and does the same on
// the Summary tab. What Copy and Save give is compared with the text the API
// returns.
//
// In: one JSON object on stdin {base, token, marker, label, link, file,
// timeoutMs, outputDir}. Out: one JSON object per line on stdout:
//   {type: "created", task_id}                          delete this afterwards
//   {type: "ok", name, seconds, detail}
//   {type: "failed", kind, name, seconds, expected, seen, screenshot}
//     kind: broken | late (time is up) | config
//   {type: "end"}                                       every step was done
//
// The token. Every request to the server's own origin gets it in a header.
// Playwright keeps such a header when that request is redirected elsewhere, so
// the browser is started unable to reach anything but the server's host and
// port: any other name or address fails to resolve, redirects included.
import fs from "fs";
import path from "path";
import { createRequire } from "module";

const STEP_MS = 30_000; // what a person would call "it does not react"
const POLL_MS = 3_000;
const QUEUED = new Set(["queued", "waiting"]);
const DEAD = new Set(["failed", "canceled", "paused", "awaiting_input", "archived"]);

const say = (event) => process.stdout.write(JSON.stringify(event) + "\n");

class Failure extends Error {
  constructor(kind, expected, seen = "") {
    super(expected);
    Object.assign(this, { kind, expected, seen: String(seen) });
  }
}
const broken = (expected, seen) => new Failure("broken", expected, seen);

function resolverRules(origin) {
  const url = new URL(origin);
  const port = url.port || (url.protocol === "https:" ? "443" : "80");
  // The first rule that matches wins: the server maps to itself, the rest of
  // the world to nothing.
  return `MAP ${url.hostname}:${port} ${url.hostname}:${port}, MAP * ~NOTFOUND`;
}

function difference(want, got) {
  if (typeof got !== "string") return "nothing";
  let at = 0;
  while (at < want.length && at < got.length && want[at] === got[at]) at += 1;
  const part = (text) => JSON.stringify(text.slice(Math.max(0, at - 20), at + 40));
  return `${got.length} characters instead of ${want.length}, different from character ${at}: ${part(got)} instead of ${part(want)}`;
}

// Where a task stands, for a run that gave up on it. "waiting": the worker has
// taken it, and another recording holds the slot it needs, so it still queues.
function place(task, line) {
  if (task.status === "queued") {
    return `still in the queue${task.queue_position ? ` at position ${task.queue_position}` : ""}`;
  }
  if (task.status === "waiting") {
    const where = [task.queue, task.queue_position && `position ${task.queue_position}`].filter(Boolean).join(", ");
    return `still in the queue behind another recording${where ? ` (${where})` : ""}`;
  }
  return `${task.status}: ${line}`;
}

async function readStdin() {
  let data = "";
  for await (const chunk of process.stdin) data += chunk;
  return JSON.parse(data);
}

function loadPlaywright() {
  try {
    return createRequire(new URL("../tests/ui/package.json", import.meta.url))("playwright");
  } catch (err) {
    throw new Failure("config", "Playwright to be installed (npm ci in tests/ui)", String(err.message).split("\n")[0]);
  }
}

async function walk(order, browser, step, shown) {
  const { base, token, marker } = order;
  const until = Date.now() + order.timeoutMs;
  const headers = { authorization: `Bearer ${token}` };

  const get = async (where, accept = "application/json") => {
    const response = await fetch(base + where, { headers: { ...headers, accept }, redirect: "manual" });
    if (!response.ok) throw broken(`GET ${where} to answer 200`, `${response.status} ${(await response.text()).slice(0, 200)}`);
    return accept === "application/json" ? response.json() : response.text();
  };

  const context = await browser.newContext({
    viewport: { width: 1280, height: 900 },
    locale: "en-US", // the labels below are the English ones
    serviceWorkers: "block", // its requests would bypass the route, unauthenticated
    acceptDownloads: true,
  });
  await context.grantPermissions(["clipboard-read", "clipboard-write"], { origin: base });
  await context.route("**/*", (route) => {
    const request = route.request();
    if (new URL(request.url()).origin !== base) return route.continue();
    return route.continue({ headers: { ...request.headers(), ...headers } });
  });

  // An error thrown in the page is a defect even when the walk gets through.
  const pageErrors = [];
  let taskId = null;
  context.on("page", (page) => {
    shown.page = page;
    page.setDefaultTimeout(STEP_MS);
    page.on("pageerror", (err) => pageErrors.push(err.message));
  });
  // Every answer that creates a task is reported, whatever the walk makes of
  // it: the caller deletes by these ids.
  const created = new Promise((resolve) => {
    context.on("response", async (response) => {
      const request = response.request();
      const where = new URL(response.url());
      if (request.method() !== "POST" || where.origin !== base || !response.ok()) return;
      if (!/^\/api\/(tasks|tasks\/upload|uploads\/[^/]+\/finalize)$/.test(where.pathname)) return;
      const body = await response.json().catch(() => null);
      if (!body || !body.id) return;
      say({ type: "created", task_id: body.id });
      resolve(String(body.id));
    });
  });

  const page = await context.newPage();

  // What the form is still waiting for: its own API requests, not the event
  // stream, which stays open for as long as the page does.
  const loading = new Set();
  const loaded = new Set();
  const ownApi = (request) => {
    const where = new URL(request.url());
    return where.origin === base && where.pathname.startsWith("/api/") && where.pathname !== "/api/events"
      ? where.pathname : null;
  };
  page.on("request", (request) => { if (ownApi(request)) loading.add(request); });
  const settle = (request) => {
    if (loading.delete(request)) loaded.add(ownApi(request));
  };
  page.on("requestfinished", settle);
  page.on("requestfailed", settle);

  await step("open the new-task form", async () => {
    const response = await page.goto(base + "/", { waitUntil: "load" });
    if (!response.ok() || new URL(page.url()).pathname !== "/") {
      throw broken("the start page", `${response.status()} at ${new URL(page.url()).pathname}`);
    }
    await page.getByRole("button", { name: "Create task" }).waitFor();
    // The settings are behind a button; a server from before it shows them all.
    const customize = page.getByRole("button", { name: "Customize" });
    if (await customize.count()) await customize.click();
  });

  // The button is there at once; the prompts, the preset and the tags load
  // after it, and the tag list resets the tag field. A person waits until the
  // prompt control names what it holds. Nothing is typed before that.
  await step("wait for the form to load", async () => {
    const quietFor = 400;
    let quietSince = null;
    const limit = Date.now() + STEP_MS;
    for (;;) {
      if (!loading.size && loaded.has("/api/prompts") && loaded.has("/api/presets")) {
        quietSince ??= Date.now();
        if (Date.now() - quietSince >= quietFor) break;
      } else {
        quietSince = null;
      }
      if (Date.now() > limit) {
        throw broken("the new-task form to finish loading", `still asking for ${[...loading].map(ownApi).join(", ") || "its prompts and presets"}`);
      }
      await page.waitForTimeout(50);
    }
    const control = page.locator("#prompt-select .prompt-select-summary");
    const shown = ((await control.count()) ? await control.first().innerText() : "").trim();
    if (!shown.includes("Summary")) {
      throw broken("the Summary prompt to be ticked by default in the new-task form",
        shown ? `the prompt control says ${JSON.stringify(shown)}` : "there is no prompt control with a prompt in it");
    }
  });

  await step(order.file ? "choose the file and create the task" : "paste the link and create the task", async () => {
    if (order.file) {
      await page.locator(".source-type-radio-group label").filter({ hasText: "File" }).click();
      await page.locator("#file-input").setInputFiles(order.file);
    } else {
      await page.locator("#url").fill(order.link);
    }
    await page.locator("#task-tags-field").getByRole("textbox").fill(marker);
    await page.getByRole("button", { name: "Create task" }).click();
    const refused = page.locator("#task-form-error:not(.hidden)");
    taskId = await Promise.race([
      created,
      // Its timeout is the time to give up: a file takes longer to send.
      refused.waitFor({ timeout: order.file ? 5 * STEP_MS : STEP_MS }).then(() => null, () => null),
    ]);
    if (!taskId) {
      const why = (await refused.count()) ? await refused.innerText() : "no answer";
      throw broken("the server to accept it", why);
    }
  });

  // What the server took is what was asked: without the marker the cleanup
  // cannot find the run's data by tag (it still deletes this task by id), and
  // without a prompt there is no summary to walk.
  await step("the task carries the marker and a prompt", async () => {
    const made = await get(`/api/tasks/${taskId}`);
    const names = (made.tags || []).map((tag) => tag.name);
    if (!names.includes(marker)) throw broken(`the task to carry the tag ${marker}`, `its tags: ${JSON.stringify(names)}`);
    const prompts = (made.options && made.options.prompts) || [];
    if (!prompts.length) throw broken("the task to ask for a prompt (the Summary)", "its options carry no prompts");
  });

  const row = page.locator(`#task-list [data-task-id="${taskId}"]`);
  await step("follow it in Processing until it is done", async () => {
    const began = Date.now();
    // Time the task stood still: from each look that found it queued or
    // waiting to the next one. It may wait more than once.
    let queuedMs = 0;
    let stoodSince = null;
    const inQueue = () => `${Math.round(queuedMs / 1000)}s of it in the queue`;
    let sawRow = false;
    for (;;) {
      const task = await get(`/api/tasks/${taskId}`);
      if (!sawRow && await row.isVisible()) sawRow = true;
      const now = Date.now();
      if (stoodSince !== null) queuedMs += now - stoodSince;
      stoodSince = QUEUED.has(task.status) ? now : null;
      if (task.status === "completed") break;
      if (!sawRow && Date.now() - began > STEP_MS) throw broken("a row for the task in Processing", "none");
      const line = sawRow ? await row.innerText({ timeout: 1000 }).catch(() => "") : "";
      if (DEAD.has(task.status)) {
        throw broken("the task to be completed", `${task.status}: ${task.error_message || line}`);
      }
      if (Date.now() > until) {
        throw new Failure("late", "the task to finish in time", `${place(task, line)}; ${inQueue()}`);
      }
      await new Promise((resolve) => setTimeout(resolve, POLL_MS));
    }
    await row.waitFor({ state: "detached" }).catch(() => {
      throw broken("a finished task to leave Processing", "its row is still there");
    });
    return inQueue();
  });

  const recording = await get(`/api/recordings/by-task/${taskId}`);
  const task = await get(`/api/tasks/${taskId}`);
  let tab;
  await step("open it from the Library", async () => {
    await page.getByRole("tab", { name: "Library" }).click();
    const link = page.locator(`#library-list a[href*="/r/${recording.id}"]`);
    await link.first().waitFor().catch(() => { throw broken("the recording in the Library", "it is not listed"); });
    [tab] = await Promise.all([context.waitForEvent("page", { timeout: STEP_MS }), link.first().click()]);
    await tab.getByRole("tab", { name: "Transcript" }).waitFor();
  });

  await step("read the transcript", async () => {
    const { blocks } = await get(`/api/recordings/${recording.id}/entries`);
    const flat = (text) => text.replace(/\s+/g, " ").trim();
    const sentences = blocks.flatMap((block) => block.sentences.map((one) => flat(one.text))).filter(Boolean);
    if (!sentences.length) throw broken("a transcript with text", "it is empty; does the recording contain speech?");
    const panel = tab.locator("#record-panel-transcript");
    await panel.getByText(sentences[0]).first().waitFor().catch(() => {});
    const text = flat(await panel.innerText());
    const lacking = sentences.filter((one) => !text.includes(one));
    if (lacking.length) {
      throw broken("every sentence of the transcript on the page",
        `${lacking.length} of ${sentences.length} missing, the first: ${JSON.stringify(lacking[0].slice(0, 80))}`);
    }
    return `${sentences.length} sentences`;
  });

  await results(context, tab, step, "Transcript", "Verbatim transcript",
    await get(`/api/recordings/${recording.id}/text/raw`, "text/plain"));

  // The form's "Summary" is the user's own copy of the vendor prompt, so its
  // result is stored like any other prompt's; the page shows it as the Summary tab.
  const made = (recording.prompt_results || []).find((one) => one.status === "completed");
  if (made) {
    const label = made.source === "system" ? "Summary" : made.name;
    const summary = await get(
      `/api/recordings/${recording.id}/results/${made.source}/${encodeURIComponent(made.id)}`, "text/plain");
    await step(`open the ${label} tab`, async () => {
      const wanted = tab.getByRole("tab", { name: label, exact: true });
      await wanted.waitFor().catch(async () => {
        const there = await tab.locator("#record-tabs").getByRole("tab").allInnerTexts();
        throw broken(`a ${label} tab: the task produced that result`, `only the tabs ${there.join(", ")}`);
      });
      await wanted.click();
      // Rendered as a document, so only its first long word is looked for.
      const word = (summary.match(/[\p{L}\p{N}]{4,}/u) || [""])[0];
      await tab.locator("#record-panels [role=tabpanel]:visible").getByText(word).first().waitFor()
        .catch(() => { throw broken("the summary on the page", "its text is not shown"); });
    });
    await results(context, tab, step, label, label, summary);
  } else {
    await step("open the Summary tab", () => { throw broken("a completed summary: the task asked for one", "there is none"); });
  }

  await step("no error in the page", () => {
    if (pageErrors.length) throw broken("no JavaScript error", pageErrors.join(" | "));
  });
}

// Copy, Save and Share for the open tab.
async function results(context, tab, step, name, shareLabel, want) {
  await step(`${name}: Copy`, async () => {
    if (!await tab.evaluate(() => window.isSecureContext)) {
      // The page then uses its fallback, and there is no clipboard to read
      // back; that the button works is all that can be seen.
      await tab.getByRole("button", { name: /^Copy/ }).click();
      await tab.getByText("Copied", { exact: true }).first().waitFor();
      return "text not compared: the address is not https";
    }
    await tab.evaluate(() => navigator.clipboard.writeText("before Copy"));
    await tab.getByRole("button", { name: /^Copy/ }).click();
    const until = Date.now() + STEP_MS;
    let got;
    do {
      await tab.waitForTimeout(200);
      got = await tab.evaluate(() => navigator.clipboard.readText());
    } while (got === "before Copy" && Date.now() < until);
    if (got !== want) throw broken("the clipboard to hold the text the API returns", got === "before Copy" ? "nothing was copied" : difference(want, got));
    return `${got.length} characters`;
  });

  await step(`${name}: Save`, async () => {
    const [download] = await Promise.all([
      tab.waitForEvent("download").catch(() => { throw broken("a file to be downloaded", "none"); }),
      tab.getByRole("button", { name: /^Save/ }).click(),
    ]);
    const got = fs.readFileSync(await download.path(), "utf8");
    if (got !== want) throw broken("the file to hold the text the API returns", difference(want, got));
    return download.suggestedFilename();
  });

  await step(`${name}: Share`, async () => {
    await tab.getByRole("button", { name: "Share" }).first().click();
    const dialog = tab.locator("#share-dialog");
    await dialog.waitFor();
    await dialog.locator(".share-option").filter({ hasText: shareLabel }).first().click();
    const submit = dialog.locator("#share-submit-btn");
    await tab.waitForFunction(() => !document.getElementById("share-submit-btn").disabled)
      .catch(() => { throw broken("Share to become available for this text", "its button stays disabled"); });
    const supported = await tab.evaluate(() => {
      try {
        return Boolean(navigator.share && navigator.canShare
          && navigator.canShare({ files: [new File(["x"], "probe.txt", { type: "text/plain" })] }));
      } catch { return false; }
    });
    const note = await dialog.locator("#share-note").isVisible();
    if (note === supported) {
      throw broken("the dialog to say whether this browser can share files", supported ? "it says it cannot, but it can" : "it does not say that it cannot");
    }
    if (supported) {
      // Pressing it opens the system's own window, which a script cannot use.
      await dialog.locator("#share-close-btn").click();
      return "offered";
    }
    const [download] = await Promise.all([
      tab.waitForEvent("download").catch(() => { throw broken("a file instead of sharing", "none"); }),
      submit.click(),
    ]);
    const got = fs.readFileSync(await download.path(), "utf8");
    if (got !== want) throw broken("the file to hold the text the API returns", difference(want, got));
    return "this browser cannot share; the file is downloaded instead";
  });
}

async function main() {
  const order = await readStdin();
  const shown = { page: null };
  let browser = null;

  async function step(name, action) {
    const began = Date.now();
    const seconds = () => (Date.now() - began) / 1000;
    try {
      const detail = await action();
      say({ type: "ok", name, seconds: seconds(), detail: detail || "" });
    } catch (err) {
      let screenshot = null;
      if (order.outputDir && shown.page) {
        const file = `${new Date().toISOString().replace(/[:.]/g, "-")}-${order.label}-${name}`.replace(/[^\w.-]+/g, "_");
        screenshot = path.join(order.outputDir, `${file.slice(0, 120)}.png`);
        await shown.page.screenshot({ path: screenshot, timeout: 10_000 }).catch(() => { screenshot = null; });
      }
      const failure = err instanceof Failure ? err : broken("the step to go through", String(err.message || err).split("\n")[0]);
      say({
        type: "failed", kind: failure.kind, name, seconds: seconds(),
        expected: failure.expected, seen: failure.seen, screenshot,
      });
      failure.reported = true;
      throw failure;
    }
  }

  try {
    await step("start the browser", async () => {
      const { chromium } = loadPlaywright();
      browser = await chromium.launch({
        args: [`--host-resolver-rules=${resolverRules(order.base)}`, "--no-proxy-server"],
      }).catch((err) => {
        throw new Failure("config", "Chromium to start (npx playwright install chromium)", String(err.message).split("\n")[0]);
      });
    });
    await walk(order, browser, step, shown);
    say({ type: "end" });
  } catch (err) {
    // Steps report themselves; this is a request between two of them.
    if (!(err instanceof Failure) || !err.reported) {
      await step("between two steps", () => { throw err; }).catch(() => {});
    }
  } finally {
    if (browser) await browser.close().catch(() => {});
  }
}

await main();
// Playwright may still hold a timer for a wait that lost its race.
process.stdout.write("", () => process.exit(0));
