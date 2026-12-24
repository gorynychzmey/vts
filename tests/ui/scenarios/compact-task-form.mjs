// The new-task form opens with the source, the preset and "+"; the single
// settings are behind "Customize", summed up in one line (vts-esuy).
import { launch } from "../harness.mjs";
import { errorWatcher, readJson } from "../journey-kit.mjs";
import { startRecordServer, waitUntil } from "../record-stub.mjs";
import { statusFlags } from "../record-media-fixture.mjs";

export const name = "compact-task-form";

const WIDTHS = [{ width: 390, height: 844 }, { width: 1200, height: 800 }];
const prompt = (id, label, over) => ({ source: "user", id, name: label, editable: true, ...over });
const PROMPTS = [prompt("b1", "Summary", { is_system: true }), prompt("b2", "Tasks"), prompt("b3", "Decisions")];
const target = (id, label) => ({
  id, name: label, adapter: "outline", credential_id: "c1", config: {}, adapter_available: true,
});
const ref = (p) => ({ source: p.source, id: p.id });
const preset = (over = {}) => ({
  source: "user", id: "p1", name: "Meeting", editable: true,
  options: {
    language: "ru", audio_only: false, transcript: true, diarize: true, speaker_no_manual_stop: false,
    prompts: PROMPTS.map(ref), delivery: [{ deliver_to: "t1" }], tags: [], ...over,
  },
});
const SUMMARY = "Transcript · Speakers · Summary +2 · Delivery: Outline · Russian";
const CHANGED = "Transcript · Summary +2 · Delivery: Outline · Russian · Tags: work";
const NO_PROMPTS_READ = "Transcript · Speakers · Standard summary · Delivery: Outline · Russian";
// A dictionary key shown in place of its text.
const RAW_KEY = /\b(new_task|prompt|preset)\.[a-z_]/;
const LECTURE = {
  source: "user", id: "p2", name: "Lecture", editable: true,
  options: {
    language: "de", audio_only: false, transcript: true, diarize: false, speaker_no_manual_stop: false,
    prompts: [{ source: "user", id: "b2" }], delivery: [{ deliver_to: "t2" }], tags: [],
  },
};
const LONG = "Averyveryveryveryveryveryveryveryveryveryveryveryveryverylongname";
const MARKUP = "<img src=x onerror=window.__injected=1>";

async function serve({ presets = [preset()], prompts = PROMPTS, targets = [target("t1", "Outline")], tags = [] } = {}) {
  const server = {
    posts: [], patches: [], refusal: null, promptsFail: false, presetsGate: null,
    // Dictionaries: held until the promise resolves, or answered with 404.
    dictGate: null, dictFail: "", postGate: null, promptsGate: null, targetsGate: null,
  };
  server.stub = await startRecordServer({
    api: {
      "/api/speakers": [], "/api/tasks/count": { total: 0 },
      "/api/presets": presets, "/api/me/default_preset": { source: "user", id: "p1" },
      "/api/delivery-adapters": {
        adapters: [{
          name: "outline", config_schema: { type: "object", properties: {} }, secret_keys: [],
          connection_fields: [], option_fields: [], supports_check: false,
        }],
        incompatible: {}, variants: [],
      },
      "/api/delivery-credentials": [{ id: "c1", name: "c", adapter: "outline", config: {} }],
      "/api/delivery-targets": targets, "/api/tags": tags, "/api/tasks": [], "/api/prompts": prompts,
      "/api/status-config": { status_flags: statusFlags() },
    },
    async onRequest(req, res, { path }) {
      const send = (body, status = 200) => {
        res.writeHead(status, { "Content-Type": "application/json" });
        res.end(JSON.stringify(body));
        return true;
      };
      if (path.startsWith("/static/i18n/")) {
        if (server.dictFail && path.endsWith(`/${server.dictFail}.js`)) return send({}, 404);
        if (server.dictGate) await server.dictGate;
        return false;
      }
      if (path === "/api/tasks" && req.method === "POST") {
        server.posts.push(await readJson(req));
        if (server.postGate) await server.postGate;
        if (server.refusal) return send({ detail: server.refusal }, 422);
        return send({ id: `00000000-0000-4000-8000-00000000000${server.posts.length}`, status: "queued", options: {}, steps: [] });
      }
      if (path === "/api/tasks/upload" && req.method === "POST") {
        await new Promise((resolve) => { req.on("data", () => {}); req.on("end", resolve); });
        server.posts.push("upload");
        return send({ detail: server.refusal }, 422);
      }
      if (path === "/api/presets/p1" && req.method === "PATCH") {
        server.patches.push(await readJson(req));
        return send({ status: "ok" });
      }
      if (path === "/api/prompts" && server.promptsFail) return send({ detail: "down" }, 500);
      if (path === "/api/prompts" && server.promptsGate) await server.promptsGate;
      if (path === "/api/delivery-targets" && server.targetsGate) await server.targetsGate;
      if (path === "/api/presets" && server.presetsGate) await server.presetsGate;
      return false;
    },
  });
  return server;
}

const shown = (page, sel) => page.locator(sel).isVisible();
const text = async (page, sel) => ((await page.locator(sel).count()) ? (await page.locator(sel).textContent()).trim() : null);
const expanded = (page) => page.locator("#task-settings-toggle").getAttribute("aria-expanded", { timeout: 2000 }).catch(() => null);
const focused = (page) => page.evaluate(() => {
  const el = document.activeElement;
  return el?.id || el?.className || el?.tagName;
});
const sideways = (page) => page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);

// Waits for the summary to read `want`; answers what it reads in the end.
async function summaryIs(page, want) {
  await page.waitForFunction(
    (w) => document.getElementById("task-settings-summary")?.textContent === w, want, { timeout: 3000 },
  ).catch(() => {});
  return text(page, "#task-settings-summary");
}

export async function run() {
  const failures = [];
  const browser = await launch();
  const stubs = [];

  // One check group: its own page, so that one broken part does not hide the others.
  async function group(label, options, viewport, body) {
    const server = await serve(options);
    stubs.push(server.stub);
    const page = await browser.newPage({ viewport });
    page.setDefaultTimeout(5000);
    const { errors, watch } = errorWatcher();
    watch(page);
    const fail = (msg) => failures.push(`${label}: ${msg}`);
    const expect = (what, got, want) => {
      if (JSON.stringify(got) !== JSON.stringify(want)) fail(`${what}: ${JSON.stringify(got)}, wanted ${JSON.stringify(want)}`);
    };
    const toggle = () => page.click("#task-settings-toggle");
    try {
      if (options.before) options.before(server);
      if (options.init) await page.addInitScript(options.init);
      await page.goto(server.stub.baseUrl, { waitUntil: "domcontentloaded" });
      if (!options.before) await page.waitForSelector(`#preset-pill-label:text-is('${options.presets?.[0]?.name || "Meeting"}')`);
      await body({ page, server, fail, expect, toggle });
      const unexpected = errors.filter((e) => !(server.promptsFail && e.includes("Failed to load prompts")));
      if (unexpected.length) fail(`page errors: ${unexpected.join(" | ")}`);
    } catch (err) {
      fail(String(err.message || err).split("\n")[0]);
    } finally {
      await page.close();
    }
  }

  const fillUrl = (page) => page.fill("#url", "https://example.invalid/v");
  const addTag = async (page, tag) => {
    const input = page.locator("#task-tags-field input");
    await input.fill(tag);
    await input.press("Enter");
  };
  const send = async (page, server) => {
    const before = server.posts.length;
    await page.click("#submit-btn");
    await waitUntil(() => server.posts.length > before, 3000);
  };

  try {
    for (const viewport of WIDTHS) {
      await group(`${viewport.width}px`, {}, viewport, async ({ page, server, expect, fail, toggle }) => {
        expect("summary on load", await summaryIs(page, SUMMARY), SUMMARY);
        expect("settings visible on load", await shown(page, "#task-settings"), false);
        expect("aria-expanded on load", await expanded(page), "false");
        expect("aria-controls", await page.getAttribute("#task-settings-toggle", "aria-controls"), "task-settings");
        const height = await page.evaluate(() => document.getElementById("task-form").closest(".card").getBoundingClientRect().height);
        if (viewport.width === 390 && !(height < 320)) fail(`the collapsed card is ${height}px high`);

        await toggle();
        expect("settings after the button", await shown(page, "#task-settings"), true);
        expect("summary while expanded", await shown(page, "#task-settings-summary"), false);
        expect("aria-expanded", await expanded(page), "true");
        expect("toggle text", await text(page, "#task-settings-toggle"), "Collapse");
        expect("focus after the button", await page.evaluate(() => document.activeElement?.id), "task-settings-toggle");
        expect("changed line while clean", await shown(page, "#task-settings-changed"), false);
        await toggle();
        expect("toggle text collapsed", await text(page, "#task-settings-toggle"), "Customize");
        await page.click("#task-settings-summary");
        expect("settings after a click on the summary", await shown(page, "#task-settings"), true);
        expect("focus after the summary", await page.evaluate(() => document.activeElement?.id), "task-settings-toggle");
        expect("summary is no tab stop", await page.getAttribute("#task-settings-summary", "tabindex"), null);

        await page.uncheck("#diarize");
        await addTag(page, "work");
        expect("changed line when changed", await shown(page, "#task-settings-changed"), true);
        await toggle();
        expect("summary of the changes", await summaryIs(page, CHANGED), CHANGED);
        expect("badge", await shown(page, "#preset-dirty-badge"), true);
        expect("changed line while collapsed", await shown(page, "#task-settings-changed"), false);
        expect("sideways scroll", await sideways(page), 0);
        await toggle();
        expect("speakers after expanding", await page.isChecked("#diarize"), false);
        expect("tag after expanding", await text(page, "#task-tags-field .tag-chip-label"), "work");

        // The same settings, sent expanded and then collapsed.
        await page.check("#audio_only");
        await page.selectOption("#language", "de");
        await fillUrl(page);
        await send(page, server);
        await page.waitForFunction(() => !document.getElementById("url").value);
        expect("settings after a sent task", await shown(page, "#task-settings"), false);
        expect("summary after a sent task", await summaryIs(page, SUMMARY), SUMMARY);
        expect("badge after a sent task", await shown(page, "#preset-dirty-badge"), false);
        await toggle();
        await page.uncheck("#diarize");
        await page.check("#audio_only");
        await page.selectOption("#language", "de");
        await addTag(page, "work");
        await toggle();
        await fillUrl(page);
        await send(page, server);
        expect("body sent while collapsed", server.posts[1], server.posts[0]);
        expect("what was sent", [server.posts[1]?.diarize, server.posts[1]?.audio_only, server.posts[1]?.language], [false, true, "de"]);
        expect("tags were sent", server.posts[1]?.tags, ["work"]);
        expect("prompts were sent", server.posts[1]?.prompts, PROMPTS.map(ref));
        expect("delivery was sent", server.posts[1]?.delivery, [{ deliver_to: "t1" }]);

        await page.reload({ waitUntil: "domcontentloaded" });
        await summaryIs(page, SUMMARY);
        expect("settings after a reload", await shown(page, "#task-settings"), false);
      });
    }

    await group("refusals", {}, WIDTHS[0], async ({ page, server, expect, toggle }) => {
      await toggle();
      await page.uncheck("#diarize");
      await toggle();
      await fillUrl(page);
      server.refusal = "Unsupported URL";
      await send(page, server);
      await page.waitForSelector("#task-form-error:not(.hidden)");
      expect("settings after a refusal about the link", await shown(page, "#task-settings"), false);
      expect("changes kept", await page.isChecked("#diarize"), false);
      expect("badge kept", await shown(page, "#preset-dirty-badge"), true);
      server.refusal = "unknown prompt: user:b2";
      await send(page, server);
      await page.waitForSelector("#task-settings", { state: "visible", timeout: 3000 }).catch(() => {});
      expect("settings after a refusal about a setting", await shown(page, "#task-settings"), true);
    });

    await group("refused file", {}, WIDTHS[0], async ({ page, server, expect }) => {
      await page.click(".source-type-radio-group label:has(#source-type-file)");
      await page.setInputFiles("#file-input", { name: "a.mp3", mimeType: "audio/mpeg", buffer: Buffer.alloc(100, 1) });
      server.refusal = "unknown prompt: user:b2";
      await send(page, server);
      await page.waitForSelector("#task-settings", { state: "visible", timeout: 3000 }).catch(() => {});
      expect("settings after a refused upload", await shown(page, "#task-settings"), true);
    });

    const tagged = { presets: [preset({ tags: ["g1"] })], tags: [{ id: "g1", name: "Work", count: 1 }] };
    await group("a preset with tags", tagged, WIDTHS[0], async ({ page, expect }) => {
      expect("summary on load", await summaryIs(page, `${SUMMARY} · Tags: Work`), `${SUMMARY} · Tags: Work`);
    });

    await group("data not loaded", { before: (s) => { s.promptsFail = true; } }, WIDTHS[0], async ({ page, server, expect, toggle }) => {
      await page.waitForSelector("#preset-pill-label:text-is('Meeting')");
      expect("summary without the prompts", await summaryIs(page, NO_PROMPTS_READ), NO_PROMPTS_READ);
      await toggle();
      await page.uncheck("#transcript");
      await toggle();
      const off = "No transcript · Delivery: Outline";
      expect("no prompt part without a transcript", await summaryIs(page, off), off);
      await toggle();
      await page.check("#transcript");
      await toggle();
      await fillUrl(page);
      await page.click("#submit-btn");
      await page.waitForSelector("#task-form-error:not(.hidden)");
      expect("nothing sent", server.posts.length, 0);
      expect("settings shown with the reason", await shown(page, "#task-settings"), true);
    });

    await group("save from the changed line", {}, WIDTHS[0], async ({ page, server, expect, toggle }) => {
      await toggle();
      await page.uncheck("#diarize");
      expect("save label", await text(page, "#task-settings-save"), "Save changes");
      await page.click("#task-settings-save");
      await waitUntil(() => server.patches.length === 1, 3000);
      expect("saved speakers", server.patches[0]?.options?.diarize, false);
    });

    await group("transcript off", { presets: [preset({ speaker_no_manual_stop: true, audio_only: true })] }, WIDTHS[0], async ({ page, expect, toggle }) => {
      const all = "Audio only · Transcript · Speakers · Don't stop for review · Summary +2 · Delivery: Outline · Russian";
      expect("everything on", await summaryIs(page, all), all);
      await toggle();
      await page.uncheck("#diarize");
      await toggle();
      const noSpeakers = "Audio only · Transcript · Summary +2 · Delivery: Outline · Russian";
      expect("no stop without speakers", await summaryIs(page, noSpeakers), noSpeakers);
      await toggle();
      await page.check("#diarize");
      await page.uncheck("#transcript");
      await toggle();
      const off = "Audio only · No transcript · Delivery: Outline";
      expect("transcript off", await summaryIs(page, off), off);
      await page.click(".source-type-radio-group label:has(#source-type-file)");
      const file = "No transcript · Delivery: Outline";
      expect("file source", await summaryIs(page, file), file);
    });

    const hostile = {
      presets: [preset({ prompts: [ref(PROMPTS[0])], delivery: [{ deliver_to: "t1" }, { deliver_to: "t2" }] })],
      prompts: [prompt("b1", LONG + MARKUP, { is_system: false })],
      targets: [target("t1", MARKUP + LONG), target("t2", "Archive")],
    };
    hostile.presets[0].options.prompts = [{ source: "user", id: "b1" }];
    await group("long names", hostile, { width: 375, height: 800 }, async ({ page, expect, toggle }) => {
      await toggle();
      await addTag(page, LONG.slice(0, 60));
      await toggle();
      const want = `Transcript · Speakers · ${LONG}${MARKUP} · Delivery: ${MARKUP}${LONG} +1 · Russian · Tags: ${LONG.slice(0, 60)}`;
      expect("summary", await summaryIs(page, want), want);
      expect("elements inside the summary", await page.locator("#task-settings-summary *").count(), 0);
      expect("sideways scroll", await sideways(page), 0);
    });

    // A German preset name is shown whole beside the button, or above it.
    for (const width of [320, 390]) {
      await group(`German name at ${width}px`, { presets: [{ ...preset(), name: "Besprechung" }] }, { width, height: 844 }, async ({ page, expect, toggle }) => {
        await page.click("#header-menu-btn");
        await page.click("#locale-toggle-btn");
        await page.click("#locale-toggle-btn");
        await page.click("#header-menu-btn");
        await page.waitForSelector("#task-settings-toggle:has-text('Anpassen')");
        await toggle();
        await page.uncheck("#diarize");
        const cut = await page.$eval("#preset-pill-label", (el) => el.scrollWidth - el.clientWidth);
        expect("preset name cut off by", cut, 0);
        expect("sideways scroll", await sideways(page), 0);
      });
    }

    let release;
    await group("slow preset", { before: (s) => { s.presetsGate = new Promise((r) => { release = r; }); } }, WIDTHS[0], async ({ page, fail, expect, toggle }) => {
      await page.waitForSelector("#prompt-select .prompt-row", { state: "attached" });
      await page.evaluate(() => {
        const el = document.getElementById("task-settings-summary");
        window.__seen = [el?.textContent];
        if (el) new MutationObserver(() => window.__seen.push(el.textContent)).observe(el, { childList: true, characterData: true, subtree: true });
      });
      await toggle();
      await page.check("#diarize");
      await page.selectOption("#language", "de");
      await toggle();
      release();
      await page.waitForSelector("#preset-pill-label:text-is('Meeting')");
      const want = "Transcript · Speakers · Summary +2 · Delivery: Outline · German";
      expect("summary after the preset arrived", await summaryIs(page, want), want);
      for (const seen of await page.evaluate(() => window.__seen)) {
        if (/undefined|null|^\s*·|·\s*$|·\s*·/.test(seen || "") || RAW_KEY.test(seen || "")) fail(`the summary read ${JSON.stringify(seen)}`);
      }
    });

    await group("typed tag", {}, WIDTHS[0], async ({ page, server, expect, toggle }) => {
      await toggle();
      await page.locator("#task-tags-field input").fill("typed");
      await toggle();
      const want = `${SUMMARY} · Tags: typed`;
      expect("summary", await summaryIs(page, want), want);
      await fillUrl(page);
      await send(page, server);
      expect("tags sent", server.posts[0]?.tags, ["typed"]);
    });

    await group("language switch", {}, WIDTHS[0], async ({ page, expect }) => {
      await page.click("#header-menu-btn");
      await page.click("#locale-toggle-btn");
      const want = "Транскрипт · Спикеры · Сводка +2 · Доставка: Outline · Русский";
      expect("summary in ru", await summaryIs(page, want), want);
      expect("toggle in ru", await text(page, "#task-settings-toggle"), "Настроить");
      await page.click("#locale-toggle-btn");
      const german = "Transkript · Sprecher · Zusammenfassung +2 · Zustellung: Outline · Russisch";
      expect("summary in de", await summaryIs(page, german), german);
    });
    // Every text the line ever had, from before the scripts run.
    const watchSummary = () => {
      window.__seen = [];
      new MutationObserver(() => {
        const el = document.getElementById("task-settings-summary");
        if (el) window.__seen.push(el.textContent);
      }).observe(document, { childList: true, characterData: true, subtree: true });
    };
    const rawSeen = (page) => page.evaluate((source) => window.__seen.filter((s) => new RegExp(source).test(s)), RAW_KEY.source);

    let arrive;
    const slowDictionary = {
      init: watchSummary,
      before: (s) => { s.dictGate = new Promise((r) => { arrive = r; }); },
    };
    await group("slow dictionary", slowDictionary, WIDTHS[0], async ({ page, expect, toggle }) => {
      await page.waitForSelector("#task-settings-summary", { state: "attached" });
      expect("summary before the dictionary", await text(page, "#task-settings-summary"), "");
      // Opened and closed while the dictionary is still on its way.
      await toggle();
      expect("button before the dictionary", await text(page, "#task-settings-toggle"), "Customize");
      await toggle();
      expect("summary after two presses", await text(page, "#task-settings-summary"), "");
      arrive();
      expect("summary once loaded", await summaryIs(page, SUMMARY), SUMMARY);
      expect("raw keys in the line", await rawSeen(page), []);
    });

    const noGerman = {
      init: () => localStorage.setItem("vts_locale", "de"),
      before: (s) => { s.dictFail = "de"; },
    };
    await group("a dictionary that fails", noGerman, WIDTHS[0], async ({ page, expect }) => {
      expect("summary in the fallback language", await summaryIs(page, SUMMARY), SUMMARY);
    });

    await group("focus: save changes", {}, { width: 390, height: 500 }, async ({ page, server, expect, toggle }) => {
      await page.addStyleTag({ content: "body { min-height: 4000px; }" });
      await toggle();
      await page.uncheck("#diarize");
      // The button that will take the focus is scrolled out of the window.
      await page.evaluate(() => {
        const save = document.getElementById("task-settings-save");
        save.focus();
        window.scrollTo(0, window.scrollY + save.getBoundingClientRect().top - 20);
      });
      const at = await page.evaluate(() => window.scrollY);
      expect("the toggle is out of the window", await page.$eval("#task-settings-toggle", (el) => el.getBoundingClientRect().bottom < 0), true);
      await page.keyboard.press("Enter");
      await waitUntil(() => server.patches.length === 1, 3000);
      await page.waitForSelector("#task-settings-changed", { state: "hidden" });
      expect("focus after the save", await focused(page), "task-settings-toggle");
      expect("scroll position", await page.evaluate(() => window.scrollY), at);
    });

    await group("focus: elsewhere when the line hides", {}, WIDTHS[1], async ({ page, expect, toggle }) => {
      await toggle();
      await page.uncheck("#diarize");
      await page.check("#diarize");
      await page.waitForSelector("#task-settings-changed", { state: "hidden" });
      expect("focus stays on the setting", await focused(page), "diarize");
      await page.uncheck("#diarize");
      await page.focus("#url");
      await page.evaluate(() => document.getElementById("task-settings-save").click());
      await page.waitForSelector("#task-settings-changed", { state: "hidden" });
      expect("focus stays on the link", await focused(page), "url");
    });

    await group("focus: collapsed without moving it", {}, WIDTHS[1], async ({ page, expect, toggle }) => {
      await toggle();
      await page.focus("#diarize");
      // As assistive technology presses a button: the focus stays where it is.
      await page.evaluate(() => document.getElementById("task-settings-toggle").click());
      expect("focus", await focused(page), "task-settings-toggle");
    });

    const settingsToHold = {
      "a checkbox": "#diarize",
      "the prompt picker": "#prompt-select .prompt-select-toggle",
      "the delivery picker": "#delivery-select .prompt-select-toggle",
    };
    for (const [what, selector] of Object.entries(settingsToHold)) {
      await group(`focus: sent with ${what} focused`, {}, WIDTHS[1], async ({ page, server, expect, toggle }) => {
        let answer;
        server.postGate = new Promise((r) => { answer = r; });
        await toggle();
        await fillUrl(page);
        await send(page, server);
        await page.focus(selector);
        answer();
        await page.waitForSelector("#task-settings", { state: "hidden" });
        expect("focus", await focused(page), "task-settings-toggle");
      });
    }

    await group("focus: sent with the toggle scrolled away", {}, { width: 390, height: 500 }, async ({ page, server, expect, toggle }) => {
      // Scroll anchoring off: only the focus could move the page.
      await page.addStyleTag({ content: "body { min-height: 4000px; } * { overflow-anchor: none; }" });
      let answer;
      server.postGate = new Promise((r) => { answer = r; });
      await toggle();
      await fillUrl(page);
      await send(page, server);
      await page.evaluate(() => {
        const picker = document.querySelector("#delivery-select .prompt-select-toggle");
        picker.focus({ preventScroll: true });
        window.scrollTo(0, window.scrollY + picker.getBoundingClientRect().top - 20);
      });
      const at = await page.evaluate(() => window.scrollY);
      expect("the toggle is out of the window", await page.$eval("#task-settings-toggle", (el) => el.getBoundingClientRect().bottom < 0), true);
      answer();
      await page.waitForSelector("#task-settings", { state: "hidden" });
      expect("focus", await focused(page), "task-settings-toggle");
      expect("scroll position", await page.evaluate(() => window.scrollY), at);
    });

    await group("focus: sent from the link", {}, WIDTHS[1], async ({ page, server, expect, toggle }) => {
      await toggle();
      await fillUrl(page);
      await page.press("#url", "Enter");
      await waitUntil(() => server.posts.length === 1, 3000);
      await page.waitForSelector("#task-settings", { state: "hidden" });
      expect("focus", await focused(page), "url");
    });

    // Still on their way is not failed: no standard summary is announced.
    let deliver;
    const slowPrompts = { before: (s) => { s.promptsGate = new Promise((r) => { deliver = r; }); } };
    await group("slow prompts", slowPrompts, WIDTHS[0], async ({ page, expect }) => {
      const waiting = "Transcript";
      expect("summary while the prompts are read", await summaryIs(page, waiting), waiting);
      deliver();
      expect("summary with the prompts", await summaryIs(page, SUMMARY), SUMMARY);
    });

    // The failure shows at once, not only when something else redraws the line.
    let connect;
    const failedFirst = {
      before: (s) => { s.promptsFail = true; s.targetsGate = new Promise((r) => { connect = r; }); },
    };
    await group("prompts failed, the rest on its way", failedFirst, WIDTHS[0], async ({ page, expect }) => {
      const want = "Transcript · Standard summary";
      expect("summary", await summaryIs(page, want), want);
      connect();
    });

    // The line says what the form holds, whatever changed it.
    await group("preset switch", { presets: [preset(), LECTURE], targets: [target("t1", "Outline"), target("t2", "Archive")] }, WIDTHS[0], async ({ page, expect }) => {
      expect("summary on load", await summaryIs(page, SUMMARY), SUMMARY);
      await page.click("#preset-pill");
      await page.click("#preset-menu-list .pick-row:has-text('Lecture')");
      const want = "Transcript · Tasks · Delivery: Archive · German";
      expect("summary of the other preset", await summaryIs(page, want), want);
    });

    await group("pickers", { targets: [target("t1", "Outline"), target("t2", "Archive")] }, WIDTHS[1], async ({ page, expect, toggle }) => {
      const pick = async (picker, row) => {
        await toggle();
        await page.click(`${picker} .prompt-select-toggle`);
        await page.click(`${picker} label:has-text('${row}')`);
        await toggle();
      };
      await pick("#prompt-select", "Summary");
      const prompts = "Transcript · Speakers · Tasks +1 · Delivery: Outline · Russian";
      expect("after the prompt picker", await summaryIs(page, prompts), prompts);
      await pick("#delivery-select", "Archive");
      const both = "Transcript · Speakers · Tasks +1 · Delivery: Outline +1 · Russian";
      expect("after the delivery picker", await summaryIs(page, both), both);
    });
  } finally {
    await browser.close();
    for (const stub of stubs) stub.close();
  }
  return failures;
}
