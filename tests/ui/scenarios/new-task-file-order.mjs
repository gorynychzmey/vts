// vts-porp: the order of several files goes to the server only when the person
// arranged them by hand. An untouched set carries none, so the server sorts it;
// a dragged one carries it; and the next set starts untouched again.
import { launch } from "../harness.mjs";
import { startRecordServer, waitUntil } from "../record-stub.mjs";
import { statusFlags } from "../record-media-fixture.mjs";
import { errorWatcher, json, readJson } from "../journey-kit.mjs";

export const name = "new-task-file-order";

const AUTOMATIC = "sorted automatically";
const BY_HAND = "joined in this order";

export async function run() {
  const failures = [];
  const inits = [];
  const stub = await startRecordServer({
    api: {
      "/api/tasks": [], "/api/tasks/count": { total: 0 }, "/api/recordings": { items: [], total: 0 },
      "/api/presets": [], "/api/me/default_preset": {}, "/api/delivery-adapters": { adapters: [] },
      "/api/delivery-credentials": [], "/api/delivery-targets": [], "/api/speakers": [],
      "/api/status-config": { status_flags: statusFlags(), tasks_page_size: 10 },
      "/api/uploads/config": { chunked_threshold_bytes: 1, chunk_bytes: 8388608, max_upload_bytes: 2147483648 },
    },
    async onRequest(req, res, { path }) {
      if (path === "/api/uploads/init" && req.method === "POST") {
        inits.push(await readJson(req));
        // Refused on purpose: the form keeps its files, and no task follows.
        return json(res, { detail: "not this time" }, 422);
      }
      return false;
    },
  });
  const browser = await launch();
  const { errors, watch } = errorWatcher();
  try {
    const page = await browser.newPage({ viewport: { width: 1100, height: 900 } });
    watch(page);
    await page.goto(stub.baseUrl, { waitUntil: "load" });
    await page.waitForSelector("#url", { timeout: 8000 });
    await page.locator("label:has(#source-type-file)").click();

    const pick = (names) => page.locator("#file-input").setInputFiles(
      names.map((n, i) => ({ name: n, mimeType: "audio/ogg", buffer: Buffer.alloc(10 + i, 1) })));
    const submit = async (label, wantNames, wantOrder, wantFoot) => {
      const foot = await page.locator("#file-foot").innerText();
      if (!foot.includes(wantFoot)) failures.push(`${label}: the footer says ${JSON.stringify(foot)}`);
      const before = inits.length;
      await page.getByRole("button", { name: "Create task" }).click();
      await waitUntil(() => inits.length > before, 5000);
      const body = inits[before] || {};
      const names = (body.files || []).map((f) => f.filename).join("|");
      if (names !== wantNames) failures.push(`${label}: files ${names}, wanted ${wantNames}`);
      const order = "order" in body ? JSON.stringify(body.order) : "absent";
      if (order !== wantOrder) failures.push(`${label}: order ${order}, wanted ${wantOrder}`);
    };
    const row = (n) => page.locator("#file-list .file-row").nth(n);
    const removeAll = async () => {
      while (await page.locator("#file-list .file-row").count()) {
        await row(0).getByRole("button", { name: "Remove file" }).click();
      }
    };

    await pick(["a.ogg", "b.ogg"]);
    await submit("untouched", "a.ogg|b.ogg", "absent", AUTOMATIC);

    await row(1).dragTo(row(0));
    await submit("dragged", "b.ogg|a.ogg", "[0,1]", BY_HAND);

    // A file added afterwards goes to the end of the order the person set.
    await pick(["c.ogg"]);
    await submit("added after a move", "b.ogg|a.ogg|c.ogg", "[0,1,2]", BY_HAND);

    await removeAll();
    await pick(["d.ogg", "e.ogg"]);
    await submit("a new set", "d.ogg|e.ogg", "absent", AUTOMATIC);

    const unexpected = errors.filter((e) => !e.includes("422"));
    if (unexpected.length) failures.push("JS errors: " + JSON.stringify(unexpected));
  } finally {
    await browser.close();
    stub.close();
  }
  return failures;
}
