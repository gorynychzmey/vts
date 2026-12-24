// A prompt or a destination that is deleted while the new-task form has it
// selected leaves the form, and that is no change to the picked preset
// (vts-2seh). The last destination used to stay ticked in the hidden field and
// went out with the next task, which the server then refused.
import { launch, openTaskSettings } from "../harness.mjs";
import { errorWatcher, json, readJson } from "../journey-kit.mjs";
import { startRecordServer, waitUntil } from "../record-stub.mjs";
import { statusFlags } from "../record-media-fixture.mjs";

export const name = "deleted-choice-leaves-the-form";

const prompt = (id, label, over) => ({ source: "user", id, name: label, editable: true, ...over });
const target = (id, label) => ({
  id, name: label, adapter: "outline", credential_id: "c1", config: {}, adapter_available: true,
});
const PRESET = {
  source: "user", id: "p1", name: "Lecture", editable: true,
  options: {
    language: "de", audio_only: false, transcript: true, diarize: false, speaker_no_manual_stop: false,
    prompts: [{ source: "system", id: "summary" }, { source: "user", id: "b2" }],
    delivery: [{ deliver_to: "t1" }], tags: [],
  },
};

export async function run() {
  const failures = [];
  const PROMPTS = [prompt("b1", "Summary", { is_system: true }), prompt("b2", "Action items")];
  const TARGETS = [target("t1", "Wiki"), target("t2", "Archive")];
  let prompts = PROMPTS;
  let targets = TARGETS;
  let targetsFail = false;
  const posts = [];
  const stub = await startRecordServer({
    api: {
      "/api/speakers": [], "/api/tasks": [], "/api/tasks/count": { total: 0 },
      "/api/presets": [PRESET], "/api/me/default_preset": { source: "user", id: "p1" },
      "/api/delivery-adapters": {
        adapters: [{
          name: "outline", config_schema: { type: "object", properties: {} }, secret_keys: [],
          connection_fields: [], option_fields: [], supports_check: false,
        }],
        incompatible: {}, variants: [{ value: "raw", label: "delivery.variant.raw" }],
      },
      "/api/delivery-credentials": [{
        id: "c1", name: "Outline", adapter: "outline", config: {}, secrets: {}, adapter_available: true, used_by: 1,
      }],
      "/api/status-config": { status_flags: statusFlags(), tasks_page_size: 10 },
    },
    async onRequest(req, res, { path }) {
      const id = path.split("/").pop();
      if (path === "/api/prompts") return json(res, prompts);
      if (path.startsWith("/api/prompts/") && req.method === "DELETE") {
        // A vendor prompt is made anew from its file, under a new id.
        prompts = id === "b1"
          ? [prompt("b9", "Summary", { is_system: true }), ...prompts.slice(1)]
          : prompts.filter((p) => p.id !== id);
        return json(res, {});
      }
      if (path.startsWith("/api/prompts/") && path.endsWith("/text")) return json(res, { system_prompt: "text" });
      const asked = path === `/api/prompts/${id}` && prompts.find((p) => p.id === id);
      if (asked) return json(res, { ...asked, system_prompt: "text" });
      if (path === "/api/delivery-targets") {
        if (targetsFail) { res.writeHead(500); res.end(); return true; }
        return json(res, targets);
      }
      if (path.startsWith("/api/delivery-targets/") && req.method === "DELETE") {
        targets = targets.filter((entry) => entry.id !== id);
        return json(res, {});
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
    page.setDefaultTimeout(8000);
    page.on("dialog", (dialog) => dialog.accept());
    const expectForm = async (want, when) => {
      const wanted = JSON.stringify(want);
      let got = "";
      for (let i = 0; i < 30; i += 1) {
        got = JSON.stringify(await page.evaluate(() => ({
          prompts: getSelectedPrompts().map((p) => p.id),
          delivery: selectedDeliveryRefs(deliverySelect).map((d) => d.deliver_to),
          changed: !document.getElementById("preset-dirty-badge").classList.contains("hidden"),
        })));
        if (got === wanted) return;
        await page.waitForTimeout(100);
      }
      failures.push(`${when}: the form is ${got}, expected ${wanted}`);
    };
    // The mark is judged anew at every edit: made and undone, it leaves none.
    const editAndUndo = async (want, when) => {
      await page.evaluate(() => form.audio_only.click());
      await expectForm({ ...want, changed: true }, `${when}, after an edit`);
      await page.evaluate(() => form.audio_only.click());
      await expectForm(want, `${when}, after the edit was undone`);
    };
    const deletePrompt = async (label) => {
      await page.evaluate(() => document.getElementById("prompts-btn").click());
      await page.waitForSelector("#prompts-dialog[open]");
      await page.locator("#prompts-dialog .mgr-item").filter({ hasText: label }).click();
      await page.locator("#prompt-delete-btn").click();
    };
    const deleteTarget = async (label) => {
      await page.evaluate(() => document.getElementById("delivery-btn").click());
      await page.waitForSelector("#delivery-dialog[open]");
      await page.locator('[data-delivery-tab="targets"]').click();
      await page.locator("#delivery-targets-list .mgr-item").filter({ hasText: label }).click();
      await page.locator("#delivery-target-delete").click();
    };

    await page.goto(stub.baseUrl, { waitUntil: "load" });
    await openTaskSettings(page);
    let want = { prompts: ["b1", "b2"], delivery: ["t1"], changed: false };
    await expectForm(want, "at first");

    await deletePrompt("Action items");
    want = { ...want, prompts: ["b1"] };
    await expectForm(want, "a deleted prompt");
    await page.locator("#prompts-close-btn").click();
    await editAndUndo(want, "a deleted prompt");

    await deletePrompt("Summary");
    want = { ...want, prompts: ["b9"] };
    await expectForm(want, "a restored system prompt");
    await page.locator("#prompts-close-btn").click();
    await editAndUndo(want, "a restored system prompt");

    // No answer is not an empty list: nothing leaves the form.
    targetsFail = true;
    await page.evaluate(() => refreshDeliveryManager());
    await expectForm(want, "destinations that could not be read");
    targetsFail = false;
    await page.evaluate(() => refreshDeliveryManager());

    await deleteTarget("Wiki");
    want = { ...want, delivery: [] };
    await expectForm(want, "a deleted destination");
    await page.locator("#delivery-close-btn").click();
    await editAndUndo(want, "a deleted destination");

    // One ticked by hand is a change, and goes with its destination.
    await page.evaluate(() => deliverySelect.querySelector('input[data-target-id="t2"]').click());
    await expectForm({ ...want, delivery: ["t2"], changed: true }, "a destination ticked by hand");
    await deleteTarget("Archive");
    await expectForm(want, "the last destination deleted");
    await page.locator("#delivery-close-btn").click();
    if (await page.locator("#delivery-select").isVisible()) failures.push("the empty delivery field is still shown");

    await page.fill("#url", "https://example.com/watch?v=abc");
    await page.getByRole("button", { name: "Create task" }).click();
    await waitUntil(() => posts.length > 0, 5000);
    if (JSON.stringify(posts[0]?.delivery ?? null) !== "[]") {
      failures.push("the task was sent with delivery " + JSON.stringify(posts[0]?.delivery));
    }

    // Destinations that could not be read at first arrive as the preset has them.
    prompts = PROMPTS;
    targets = TARGETS;
    targetsFail = true;
    await page.goto(stub.baseUrl, { waitUntil: "load" });
    await openTaskSettings(page);
    await expectForm({ prompts: ["b1", "b2"], delivery: [], changed: false }, "without the destinations");
    targetsFail = false;
    await page.evaluate(() => refreshDeliveryManager());
    await expectForm({ prompts: ["b1", "b2"], delivery: ["t1"], changed: false }, "destinations read later");

    // One ticked by hand outlives a failed reading and the reprocess dialog, and
    // is still a change to the preset.
    await page.evaluate(() => deliverySelect.querySelector('input[data-target-id="t2"]').click());
    targetsFail = true;
    await page.evaluate(() => refreshDeliveryManager());
    await page.evaluate(() => restoreComposer(composerSnapshot()));
    targetsFail = false;
    await page.evaluate(() => refreshDeliveryManager());
    await expectForm({ prompts: ["b1", "b2"], delivery: ["t1", "t2"], changed: true }, "a choice by hand, read again");
    await page.evaluate(() => deliverySelect.querySelector('input[data-target-id="t2"]').click());

    // The reprocess dialog borrows the form. What is deleted meanwhile is not
    // in the form it gives back, and the dialog hears that its settings changed.
    await page.evaluate(() => {
      window.kept = composerSnapshot();
      window.told = 0;
      form.addEventListener("reprocess-settings-change", () => { window.told += 1; });
      form.classList.add("reprocess-mode");
    });
    prompts = [prompt("b9", "Summary", { is_system: true })];
    await page.evaluate(() => loadPrompts());
    targets = [];
    await page.evaluate(() => refreshDeliveryManager());
    const told = await page.evaluate(() => window.told);
    if (told !== 2) failures.push(`the dialog heard of ${told} changes, expected 2`);
    await page.evaluate(() => {
      form.classList.remove("reprocess-mode");
      restoreComposer(window.kept);
    });
    want = { prompts: ["b9"], delivery: [], changed: false };
    await expectForm(want, "given back by the dialog");
    await editAndUndo(want, "given back by the dialog");

    const real = errors.filter((e) => !/500|Failed to load/.test(e));
    if (real.length) failures.push("JS errors: " + JSON.stringify(real));
  } finally {
    await browser.close();
    stub.close();
  }
  return failures;
}
