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
const OTHER = "diana@example.com";

// A browser that already has a subscription; headless Chromium has no push service.
function fakePush(endpoint) {
  const sub = {
    endpoint,
    toJSON: () => ({ endpoint, keys: { p256dh: "k", auth: "a" } }),
    unsubscribe: async () => { window.__unsubscribed = true; return true; },
  };
  const reg = { pushManager: { getSubscription: async () => sub, subscribe: async () => sub } };
  Object.defineProperty(navigator, "serviceWorker", {
    value: { ready: Promise.resolve(reg), register: async () => reg, addEventListener() {}, controller: null },
  });
  Object.defineProperty(Notification, "permission", { get: () => "granted" });
}

export async function run() {
  const failures = [];
  let owner = "admin";
  const calls = [];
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
      if (endpoint !== ENDPOINT) failures.push(`${what} names ${JSON.stringify(endpoint)}`);
      if (what !== "status") calls.push(`${what} ${user}`);
      if (what === "subscribe") owner = user;
      if (what === "unsubscribe" && owner === user) owner = "";
      return json(res, { subscribed: owner === user });
    },
  });
  const browser = await launch();
  try {
    const page = await (await browser.newContext({ viewport: { width: 1100, height: 900 } })).newPage();
    await page.addInitScript(fakePush, ENDPOINT);
    await page.goto(stub.baseUrl, { waitUntil: "load" });
    const reads = (on, who) => page.waitForFunction((want) => {
      const b = document.getElementById("push-toggle-btn");
      return !b.classList.contains("hidden") && !b.disabled && b.classList.contains("push-active") === want;
    }, on, { timeout: 5000 }).catch(() => failures.push(`the button does not read ${on ? "on" : "off"} for ${who}`));

    await reads(true, "the subscribed user");
    await page.evaluate((u) => { state.actingAs = u; localStorage.setItem("vts_as_user", u); return refreshAll(); }, OTHER);
    await reads(false, "a user who has not turned them on here");
    await page.evaluate(() => document.getElementById("push-toggle-btn").click());
    await reads(true, "the user who has just turned them on");
    if (JSON.stringify(calls) !== JSON.stringify([`subscribe ${OTHER}`])) failures.push(`the press sent ${JSON.stringify(calls)}`);
    if (await page.evaluate(() => window.__unsubscribed)) failures.push("the press ended the browser's subscription");
    await page.evaluate(() => { state.actingAs = ""; localStorage.removeItem("vts_as_user"); return refreshAll(); });
    await reads(false, "the first user, whose browser subscription was taken over");
  } finally {
    await browser.close();
    stub.close();
  }
  return failures;
}
