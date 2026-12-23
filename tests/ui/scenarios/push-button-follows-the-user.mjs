// The notifications button must say whether THIS user gets notifications in
// this browser (vts-4rz8). The browser keeps one push subscription whoever is
// signed in. The button read only that, so after a user switch it said "on"
// while the notifications went to the previous user, and a press turned them
// off instead of on for the user who pressed.
import { launch } from "../harness.mjs";
import { json, readJson } from "../journey-kit.mjs";
import { startRecordServer } from "../record-stub.mjs";
import { statusFlags } from "../record-media-fixture.mjs";

export const name = "push-button-follows-the-user";

const ENDPOINT = "https://push.example/send/abc";
const FRESH = "https://push.example/send/fresh";
const OTHER = "diana@example.com";

// A browser that already has a subscription; headless Chromium has no push service.
function fakePush([first, fresh]) {
  window.__unsubscribed = 0;
  let current = null;
  const make = (endpoint) => ({
    endpoint,
    toJSON: () => ({ endpoint, keys: { p256dh: "k", auth: "a" } }),
    unsubscribe: async () => { window.__unsubscribed += 1; current = null; return true; },
  });
  current = make(first);
  const reg = { pushManager: {
    getSubscription: async () => current,
    subscribe: async () => (current = current || make(fresh)),
  } };
  Object.defineProperty(navigator, "serviceWorker", {
    value: { ready: Promise.resolve(reg), register: async () => reg, addEventListener() {}, controller: null },
  });
  Object.defineProperty(Notification, "permission", { get: () => "granted" });
}

export async function run() {
  const failures = [];
  const owners = { [ENDPOINT]: "admin" };
  let calls = [];
  let statusFails = false;
  let refuse = "";
  let holdStatusOf = "";
  let releaseHeld = () => {};
  const stub = await startRecordServer({
    api: {
      "/api/prompts": [], "/api/presets": [], "/api/speakers": [], "/api/tasks": [], "/api/tasks/count": { total: 0 },
      "/api/admin/users": { users: ["admin", OTHER] },
      "/api/delivery-adapters": { adapters: [] }, "/api/delivery-credentials": [], "/api/delivery-targets": [],
      "/api/status-config": { status_flags: statusFlags(), tasks_page_size: 10 },
      "/api/push/config": { enabled: true, public_key: "BAAA" },
    },
    async onRequest(req, res, { path, query }) {
      const user = new URLSearchParams(query).get("as_user") || "admin";
      if (path === "/api/me") return json(res, { requested_by: "admin", acting_as: user, is_admin: true });
      if (!path.startsWith("/api/push/") || req.method !== "POST") return false;
      const { endpoint } = await readJson(req);
      const what = path.split("/").pop();
      if (what !== "status") calls.push(`${what} ${user} ${endpoint === ENDPOINT ? "first" : "fresh"}`);
      const fail = (status) => { res.writeHead(status, { "Content-Type": "application/json" }); res.end("{}"); return true; };
      if (what === "status" && statusFails) return fail(500);
      if (what === "subscribe" && endpoint === refuse) return fail(409);
      if (what === "subscribe") owners[endpoint] = user;
      if (what === "unsubscribe" && owners[endpoint] === user) delete owners[endpoint];
      const answer = { subscribed: owners[endpoint] === user };
      if (what === "status" && user === holdStatusOf) await new Promise((r) => { releaseHeld = r; });
      return json(res, answer);
    },
  });
  const browser = await launch();
  try {
    const page = await (await browser.newContext({ viewport: { width: 1100, height: 900 } })).newPage();
    await page.addInitScript(fakePush, [ENDPOINT, FRESH]);
    await page.goto(stub.baseUrl, { waitUntil: "load" });
    const reads = (on, who) => page.waitForFunction((want) => {
      const b = document.getElementById("push-toggle-btn");
      return !b.classList.contains("hidden") && !b.disabled && b.classList.contains("push-active") === want;
    }, on, { timeout: 5000 }).catch(() => failures.push(`the button does not read ${on ? "on" : "off"} for ${who}`));

    const switchTo = (u) => page.evaluate((who) => {
      state.actingAs = who;
      if (who) localStorage.setItem("vts_as_user", who); else localStorage.removeItem("vts_as_user");
      return refreshAll();
    }, u);
    const press = () => page.evaluate(() => document.getElementById("push-toggle-btn").click());
    const sent = (want, when) => {
      if (JSON.stringify(calls) !== JSON.stringify(want)) failures.push(`${when}: sent ${JSON.stringify(calls)}, expected ${JSON.stringify(want)}`);
      calls = [];
    };
    const unsubscribed = async (want, when) => {
      const got = await page.evaluate(() => window.__unsubscribed);
      if (got !== want) failures.push(`${when}: the browser dropped its subscription ${got} times, expected ${want}`);
    };

    await reads(true, "the subscribed user");
    await switchTo(OTHER);
    await reads(false, "a user who has not turned them on here");

    // No answer about the state: a press must not end the first user's subscription.
    statusFails = true;
    await switchTo(OTHER);
    await reads(false, "a user whose state is unknown");
    statusFails = false;
    await press();
    await reads(true, "the user who has just turned them on");
    sent([`subscribe ${OTHER} first`], "turning on");
    await unsubscribed(0, "turning on");
    await switchTo("");
    await reads(false, "the first user, whose browser subscription was taken over");

    // A late answer about one user must not paint over the next one's.
    holdStatusOf = OTHER;
    await switchTo(OTHER);
    await switchTo("");
    await reads(false, "the first user again");
    holdStatusOf = "";
    releaseHeld();
    await page.waitForTimeout(300);
    await reads(false, "the first user after a late answer about the other");

    // Turning off ends it on the server and in the browser.
    await switchTo(OTHER);
    await reads(true, "the subscribed other user");
    await press();
    await reads(false, "the user who has just turned them off");
    sent([`unsubscribe ${OTHER} first`], "turning off");
    await unsubscribed(1, "turning off");

    // An address the server holds for somebody else with other keys: the
    // browser gets a fresh one instead of being refused at every press.
    refuse = FRESH;
    await press();
    await page.waitForFunction(() => window.__unsubscribed === 2, null, { timeout: 5000 }).catch(() => {});
    refuse = "";
    await reads(false, "a user refused twice");
    sent([`subscribe ${OTHER} fresh`, `subscribe ${OTHER} fresh`], "a refused address");
    await press();
    await reads(true, "the user after the address was given up");
    calls = [];
  } finally {
    await browser.close();
    stub.close();
  }
  return failures;
}
