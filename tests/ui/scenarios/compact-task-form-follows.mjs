// The collapsed new-task form's line follows what is changed elsewhere while it
// is collapsed: a tag, a prompt or a destination renamed or deleted in its
// manager, and another user (vts-esuy).
import { launch } from "../harness.mjs";
import { errorWatcher, json, readJson } from "../journey-kit.mjs";
import { startRecordServer } from "../record-stub.mjs";
import { statusFlags } from "../record-media-fixture.mjs";

export const name = "compact-task-form-follows";

const ADMIN = "tester";
const OTHER = "other@example.com";

// What one user has; `presets` empty is a form filled by hand.
function userData({ presets = true } = {}) {
  return {
    presets: presets ? [{
      source: "user", id: "p1", name: "Meeting", editable: true,
      options: {
        language: "ru", audio_only: false, transcript: true, diarize: false, speaker_no_manual_stop: false,
        prompts: [{ source: "user", id: "b2" }], delivery: [{ deliver_to: "t1" }], tags: ["g1"],
      },
    }] : [],
    prompts: [
      { source: "user", id: "b1", name: "Summary", editable: true, is_system: true },
      { source: "user", id: "b2", name: "Tasks", editable: true },
    ],
    targets: [{ id: "t1", name: "Outline", adapter: "outline", credential_id: "c1", config: {}, adapter_available: true }],
    tags: [{ id: "g1", name: "Work", count: 1 }],
  };
}

async function serve(users) {
  const who = (query) => users[new URLSearchParams(query).get("as_user") || ADMIN];
  return startRecordServer({
    api: {
      "/api/speakers": [], "/api/tasks": [], "/api/tasks/count": { total: 0 },
      "/api/admin/users": { users: [ADMIN, OTHER] },
      "/api/me/default_preset": { source: "user", id: "p1" },
      "/api/delivery-adapters": {
        adapters: [{
          name: "outline", config_schema: { type: "object", properties: {} }, secret_keys: [],
          connection_fields: [], option_fields: [], supports_check: false,
        }],
        incompatible: {}, variants: [],
      },
      "/api/delivery-credentials": [{
        id: "c1", name: "c", adapter: "outline", config: {}, secrets: {}, adapter_available: true, used_by: 1,
      }],
      "/api/status-config": { status_flags: statusFlags() },
    },
    async onRequest(req, res, { path, query }) {
      const actingAs = new URLSearchParams(query).get("as_user") || ADMIN;
      const data = who(query);
      const id = path.split("/").pop();
      if (path === "/api/me") return json(res, { requested_by: ADMIN, acting_as: actingAs, is_admin: true });
      if (path === "/api/presets") return json(res, data.presets);
      if (path === "/api/prompts") {
        // A user's prompts: unreadable, or held until the promise resolves.
        if (data.promptsFail) return json(res, { detail: "down" }, 500);
        await data.promptsGate;
        return json(res, data.prompts);
      }
      if (path === "/api/delivery-targets") return json(res, data.targets);
      if (path === "/api/tags") return json(res, data.tags);
      const change = async (list) => {
        if (req.method === "DELETE") data[list] = data[list].filter((entry) => entry.id !== id);
        else {
          const { name: renamed } = await readJson(req);
          data[list] = data[list].map((entry) => (entry.id === id ? { ...entry, name: renamed } : entry));
        }
        return json(res, data[list].find((entry) => entry.id === id) || {});
      };
      if (path.startsWith("/api/tags/")) return change("tags");
      if (path.startsWith("/api/delivery-targets/")) return change("targets");
      if (path.startsWith("/api/prompts/")) {
        if (req.method === "GET") {
          const found = data.prompts.find((entry) => path.split("/").includes(entry.id));
          return json(res, { ...found, system_prompt: "text" });
        }
        return change("prompts");
      }
      return false;
    },
  });
}

export async function run() {
  const failures = [];
  const browser = await launch();
  const stubs = [];

  async function group(label, users, body) {
    const stub = await serve(users);
    stubs.push(stub);
    const page = await browser.newPage({ viewport: { width: 1100, height: 900 } });
    page.setDefaultTimeout(5000);
    page.on("dialog", (dialog) => dialog.accept());
    const { errors, watch } = errorWatcher();
    watch(page);
    const expectLine = async (when, want) => {
      await page.waitForFunction(
        (w) => document.getElementById("task-settings-summary")?.textContent === w, want, { timeout: 3000 },
      ).catch(() => {});
      const got = await page.locator("#task-settings-summary").textContent();
      if (got !== want) failures.push(`${label}, ${when}: ${JSON.stringify(got)}, wanted ${JSON.stringify(want)}`);
    };
    // The header menu's own buttons, pressed without opening it.
    const open = async (button, dialog) => {
      await page.evaluate((id) => document.getElementById(id).click(), button);
      await page.waitForSelector(`#${dialog}[open]`);
    };
    try {
      await page.goto(stub.baseUrl, { waitUntil: "load" });
      await body({ page, expectLine, open });
      const unexpected = errors.filter((e) => !(users[ADMIN].promptsFail && e.includes("Failed to load prompts")));
      if (unexpected.length) failures.push(`${label}: page errors: ${unexpected.join(" | ")}`);
    } catch (err) {
      failures.push(`${label}: ${String(err.message || err).split("\n")[0]}`);
    } finally {
      await page.close();
    }
  }

  const loaded = "Transcript · Tasks · Delivery: Outline · Russian · Tags: Work";

  try {
    await group("tags", { [ADMIN]: userData() }, async ({ page, expectLine, open }) => {
      await expectLine("on load", loaded);
      await open("tags-btn", "tags-dialog");
      await page.click("#tags-dialog .tag-row-rename");
      await page.fill("#tags-dialog .tag-row-input", "Office");
      await page.press("#tags-dialog .tag-row-input", "Enter");
      await expectLine("a renamed tag", "Transcript · Tasks · Delivery: Outline · Russian · Tags: Office");
      await page.click("#tags-dialog .tag-row-delete");
      await expectLine("a deleted tag", "Transcript · Tasks · Delivery: Outline · Russian");
    });

    await group("prompts", { [ADMIN]: userData() }, async ({ page, expectLine, open }) => {
      await expectLine("on load", loaded);
      await open("prompts-btn", "prompts-dialog");
      await page.locator("#prompts-dialog .mgr-item").filter({ hasText: "Tasks" }).click();
      // The editor is filled once the prompt's text has arrived.
      await page.waitForFunction(() => document.getElementById("prompt-body-input").value === "text");
      await page.fill("#prompt-name-input", "Actions");
      await page.click("#prompt-submit-btn");
      await expectLine("a renamed prompt", "Transcript · Actions · Delivery: Outline · Russian · Tags: Work");
      await page.locator("#prompts-dialog .mgr-item").filter({ hasText: "Actions" }).click();
      await page.click("#prompt-delete-btn");
      await expectLine("a deleted prompt", "Transcript · Delivery: Outline · Russian · Tags: Work");
    });

    const openTargets = async (page, open, label) => {
      await open("delivery-btn", "delivery-dialog");
      await page.click('[data-delivery-tab="targets"]');
      await page.locator("#delivery-targets-list .mgr-item").filter({ hasText: label }).click();
    };
    // With no preset picked nothing else redraws the line after the manager.
    for (const [label, presets] of [["destinations", true], ["destinations without a preset", false]]) {
      await group(label, { [ADMIN]: userData({ presets }) }, async ({ page, expectLine, open }) => {
        const line = (delivery) => (presets
          ? `Transcript · Tasks${delivery} · Russian · Tags: Work`
          : `Transcript · Summary${delivery}`);
        if (!presets) {
          await expectLine("on load", "Transcript · Summary");
          await page.click("#task-settings-toggle");
          await page.click("#delivery-select .prompt-select-toggle");
          await page.click("#delivery-select label:has-text('Outline')");
          await page.click("#task-settings-toggle");
        }
        await expectLine("before", line(" · Delivery: Outline"));
        await openTargets(page, open, "Outline");
        await page.fill("#delivery-target-name", "Wiki");
        await page.click("#delivery-target-submit");
        await expectLine("a renamed destination", line(" · Delivery: Wiki"));
        await page.locator("#delivery-targets-list .mgr-item").filter({ hasText: "Wiki" }).click();
        await page.click("#delivery-target-delete");
        await expectLine("a deleted destination", line(""));
      });
    }

    const theirs = userData();
    theirs.presets[0] = {
      ...theirs.presets[0], name: "Lecture",
      options: { ...theirs.presets[0].options, language: "de", diarize: true, tags: [] },
    };
    await group("another user", { [ADMIN]: userData(), [OTHER]: theirs }, async ({ page, expectLine }) => {
      await expectLine("on load", loaded);
      await page.selectOption("#admin-user-select", OTHER);
      await page.click("#admin-apply-btn");
      await expectLine("after the switch", "Transcript · Speakers · Tasks · Delivery: Outline · German");
    });
    // One user's failed read says nothing about the next one's, still out.
    let deliver;
    const unread = { ...userData({ presets: false }), promptsFail: true };
    const late = { ...userData({ presets: false }), promptsGate: new Promise((r) => { deliver = r; }) };
    await group("another user after a failed read", { [ADMIN]: unread, [OTHER]: late }, async ({ page, expectLine }) => {
      await expectLine("on load", "Transcript · Standard summary");
      await page.selectOption("#admin-user-select", OTHER);
      await page.click("#admin-apply-btn");
      await expectLine("while the other's prompts are read", "Transcript");
      deliver();
      await expectLine("once read", "Transcript · Summary");
    });
  } finally {
    await browser.close();
    for (const stub of stubs) stub.close();
  }
  return failures;
}
