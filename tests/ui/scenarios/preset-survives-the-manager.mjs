// Closing an edit in "Manage presets" must not change what the new-task form
// was set to (vts-8qlj). Every change in the manager reads the presets again,
// and that applied the default preset over the one the person had picked;
// opening the manager reads the prompts, and that ticked the default prompt
// again. The task then ran with settings nobody had chosen.
import { launch } from "../harness.mjs";
import { errorWatcher, json, readJson } from "../journey-kit.mjs";
import { startRecordServer, waitUntil } from "../record-stub.mjs";
import { statusFlags } from "../record-media-fixture.mjs";

export const name = "preset-survives-the-manager";

const VENDOR = { source: "user", id: "b1", name: "Summary", editable: true, is_system: true };
const OWN = { source: "user", id: "b2", name: "Action items", editable: true };
const preset = (id, label, options) => ({
  source: "user", id, name: label, editable: true,
  options: { language: "", audio_only: false, transcript: true, diarize: false, speaker_no_manual_stop: false, prompts: [], delivery: [], tags: [], ...options },
});

export async function run() {
  const failures = [];
  let defaultRef = { source: "user", id: "p-default" };
  const presets = [
    preset("p-default", "Everyday", { prompts: [{ source: "system", id: "summary" }] }),
    preset("p-lecture", "Lecture", { diarize: true, language: "de", prompts: [{ source: OWN.source, id: OWN.id }] }),
    preset("p-other", "Other", {}),
  ];
  const posts = [];
  let promptsFail = false;
  let presetsFail = false;
  const stub = await startRecordServer({
    api: {
      "/api/prompts": [VENDOR, OWN], "/api/speakers": [], "/api/tasks": [], "/api/tasks/count": { total: 0 },
      "/api/delivery-adapters": { adapters: [] }, "/api/delivery-credentials": [], "/api/delivery-targets": [],
      "/api/status-config": { status_flags: statusFlags(), tasks_page_size: 10 },
    },
    async onRequest(req, res, { path }) {
      if (path === "/api/prompts" && promptsFail) { res.writeHead(500); res.end(); return true; }
      if (path === "/api/presets" && presetsFail && req.method === "GET") { res.writeHead(500); res.end(); return true; }
      if (path === "/api/presets" && req.method === "GET") return json(res, presets);
      if (path === "/api/me/default_preset") {
        if (req.method === "PUT") defaultRef = await readJson(req);
        return json(res, defaultRef);
      }
      if (path.startsWith("/api/presets/") && ["PATCH", "PUT"].includes(req.method)) {
        const hit = presets.find((p) => path.endsWith(p.id));
        Object.assign(hit, await readJson(req));
        return json(res, hit);
      }
      if (path === "/api/tasks" && req.method === "POST") {
        posts.push(await readJson(req));
        return json(res, {});
      }
      return false;
    },
  });
  const browser = await launch();
  const { errors, watch } = errorWatcher();
  try {
    const page = await (await browser.newContext({ viewport: { width: 1100, height: 900 } })).newPage();
    watch(page);
    const open = async () => {
      await page.goto(stub.baseUrl, { waitUntil: "load" });
      await expectForm("Everyday", { prompts: ["b1"] }, "at first");
    };
    const read = () => page.evaluate(() => ({
      pill: document.getElementById("preset-pill-label").textContent.trim(),
      changed: !document.getElementById("preset-dirty-badge").classList.contains("hidden"),
      language: form.language.value, diarize: form.diarize.checked, audio_only: form.audio_only.checked,
      prompts: getSelectedPrompts().map((p) => p.id),
    }));
    const expectForm = async (pill, over, when) => {
      const want = JSON.stringify({ pill, changed: false, language: "", diarize: false, audio_only: false, prompts: [], ...over });
      let got = "";
      for (let i = 0; i < 20; i += 1) {
        got = JSON.stringify(await read());
        if (got === want) return;
        await page.waitForTimeout(100);
      }
      failures.push(`${when}: the form is ${got}, expected ${want}`);
    };
    const pick = async (label) => {
      await page.locator("#preset-pill").click();
      await page.locator("#preset-menu-list .pick-row").filter({ hasText: label }).click();
    };
    // Every reading the action caused is over: the manager reads the presets,
    // then the form does.
    const reads = async (action) => {
      let seen = 0;
      const count = (r) => { if (r.url().split("?")[0].endsWith("/api/me/default_preset") && r.request().method() === "GET") seen += 1; };
      page.on("response", count);
      await action();
      await waitUntil(() => seen >= 2, 5000);
      page.off("response", count);
      await page.waitForTimeout(200);
    };
    const manage = async (label, action) => {
      await page.evaluate(() => document.getElementById("presets-btn").click());
      await page.waitForSelector("#presets-dialog[open]");
      await page.locator("#presets-list .mgr-item").filter({ hasText: label }).click();
      await reads(action);
      await page.locator("#presets-close-btn").click();
    };
    const save = () => page.locator("#preset-submit-btn").click();
    const LECTURE = { language: "de", diarize: true, prompts: ["b2"] };

    await open();
    await pick("Lecture");
    await expectForm("Lecture", LECTURE, "after picking a preset");

    await page.evaluate(() => document.getElementById("presets-btn").click());
    await page.waitForSelector("#presets-dialog[open]");
    await page.locator("#presets-close-btn").click();
    await expectForm("Lecture", LECTURE, "after only opening the manager");

    await manage("Other", save);
    await expectForm("Lecture", LECTURE, "after saving another preset");

    await manage("Other", () => page.locator("#preset-default-pill").click());
    if (defaultRef.id !== "p-other") failures.push("the default preset was not set");
    await expectForm("Lecture", LECTURE, "after another preset became the default");

    // Settings changed by hand on top of the preset stay as well.
    await page.evaluate(() => form.audio_only.click());
    await manage("Other", save);
    await expectForm("Lecture", { ...LECTURE, audio_only: true, changed: true }, "after a change by hand");
    await page.evaluate(() => form.audio_only.click());

    // The picked preset itself was edited: the form follows the new settings.
    await manage("Lecture", async () => {
      await page.evaluate(() => document.getElementById("preset-edit-diarize").click());
      await save();
    });
    await expectForm("Lecture", { ...LECTURE, diarize: false }, "after editing the picked preset");

    // After a task is sent, the form is what its pill says.
    await page.fill("#url", "https://example.com/watch?v=abc");
    await page.getByRole("button", { name: "Create task" }).click();
    await waitUntil(() => posts.length > 0, 5000);
    await page.waitForFunction(() => !document.getElementById("url").value, null, { timeout: 5000 })
      .catch(() => failures.push("the form was not cleared after sending"));
    await expectForm("Lecture", { ...LECTURE, diarize: false }, "after sending a task");

    // Prompts that could not be read at first arrive as the preset wants them.
    promptsFail = true;
    await page.goto(stub.baseUrl, { waitUntil: "load" });
    await page.waitForFunction(() => document.querySelectorAll("#preset-menu-list .pick-row").length === 3, null, { timeout: 5000 });
    await pick("Lecture");
    promptsFail = false;
    await page.evaluate(() => loadPrompts());
    await expectForm("Lecture", { ...LECTURE, diarize: false }, "after the prompts arrived late");

    // A form whose settings nobody has touched follows a new default, a pasted
    // link or not.
    defaultRef = { source: "user", id: "p-default" };
    await open();
    await page.fill("#url", "https://example.com/watch?v=def");
    await page.locator("#url").blur();
    await manage("Lecture", () => page.locator("#preset-default-pill").click());
    await expectForm("Lecture", { ...LECTURE, diarize: false }, "untouched, after the default changed");

    // A save whose re-read of the presets fails leaves the form as it was
    // saved: the list the page holds still has the old settings.
    const saveFails = async (button, when) => {
      await open();
      await pick("Lecture");
      await page.evaluate(() => form.audio_only.click());
      presetsFail = true;
      const reread = page.waitForResponse((r) => r.url().split("?")[0].endsWith("/api/presets") && r.status() === 500);
      await button();
      await reread;
      await page.waitForTimeout(200);
      if (!(await page.evaluate(() => form.audio_only.checked))) failures.push(`${when}: the form went back to the old settings`);
      presetsFail = false;
    };
    defaultRef = { source: "user", id: "p-default" };
    await saveFails(async () => {
      await page.locator("#preset-pill").click();
      await page.locator("#preset-save-btn").click();
    }, "Save changes with the presets unreadable");

    // The same for "Save without them" on a preset that names a deleted prompt.
    presets[1].options = { ...presets[1].options, audio_only: false, prompts: [{ source: "user", id: "gone" }] };
    await saveFails(() => page.locator("#preset-resave-btn").click(), "re-save with the presets unreadable");

    const real = errors.filter((e) => !/500|Failed to load/.test(e));
    if (real.length) failures.push("JS errors: " + JSON.stringify(real));
  } finally {
    await browser.close();
    stub.close();
  }
  return failures;
}
