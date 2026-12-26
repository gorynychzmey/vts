// What happened to the library while the live stream was down is seen once the
// stream is back, without a reload and without another event (vts-vf72):
//
//  a. New recordings are announced by the banner, all of them (more than a
//     page); a changed row is repainted, a deleted one leaves. The other rows
//     stay the same nodes, a row in view keeps its place, a text selected in
//     it stays selected, and the banner brings the new ones.
//  b. The filters stay and apply: a recording they exclude is not announced, a
//     shown row that no longer matches stays.
//  c. A hidden library is not read until it is shown.
//  d. While the server ends every stream at once, nothing is read.
//  e. A user switch during the catch-up: nothing of the previous user.
//  f. An empty library fills.
//  g. A recording announced before the break and deleted during it is no
//     longer counted.
import { launch, clickReal } from "../harness.mjs";
import {
  recording, startLibraryLiveServer, fullLoads, waitUntil, openLibrary,
} from "../library-live-stub.mjs";

export const name = "library-catches-up-after-reconnect";

const pad = (n) => String(n).padStart(12, "0");
const rec = (n) => `aaaaaaaa-0000-0000-0000-${pad(n)}`;
const runId = (n) => `bbbbbbbb-0000-0000-0000-${pad(n)}`;
// Recording n is listed n minutes after midnight: a higher n is newer.
const listed = (n, title = `talk-${n}`) => recording(
  rec(n), runId(n), new Date(Date.UTC(2026, 7, 20, 0, n)).toISOString(), title,
);
const range = (from, to) => Array.from({ length: to - from + 1 }, (_, i) => from + i);
const RECONNECT_MS = 8000;

export async function run() {
  const failures = [];
  const fail = (m) => failures.push(m);
  const browser = await launch();

  async function step(label, library, opts, body) {
    const srv = await startLibraryLiveServer(library, opts);
    const { page, errors } = await openLibrary(browser, srv.baseUrl, { width: 1100, height: 500 });
    const rows = () => page.$$eval("#library-list .task", (els) => els.map((el) => Number(el.dataset.recordingId.slice(-12))));
    const t = {
      srv, page, rows,
      until: (fn, arg, ms = 5000) => page.waitForFunction(fn, arg, { timeout: ms }).then(() => true, () => false),
      async rowsAre(what, want) {
        const ok = await t.until(
          (w) => JSON.stringify([...document.querySelectorAll("#library-list .task")].map((el) => el.dataset.recordingId)) === w,
          JSON.stringify(want.map(rec)),
        );
        if (!ok) fail(`${label} ${what}: rows ${JSON.stringify(await rows())}, expected ${JSON.stringify(want)}`);
        return ok;
      },
      // The banner's count, null while it is hidden.
      async bannerIs(what, want) {
        const read = () => {
          const b = document.getElementById("new-recordings-banner");
          return b.hidden ? null : document.getElementById("new-recordings-count").textContent;
        };
        const ok = await t.until(`(${read})() === ${JSON.stringify(want)}`);
        if (!ok) fail(`${label} ${what}: the banner reads ${JSON.stringify(await page.evaluate(read))}, expected ${JSON.stringify(want)}`);
        return ok;
      },
      // `meanwhile` happens while no stream is open.
      async breakStream(meanwhile) {
        const before = srv.eventConnections();
        srv.dropEvents();
        meanwhile?.();
        srv.requests.length = 0;
        if (!(await waitUntil(() => srv.eventConnections() > before && srv.connected(), RECONNECT_MS))) {
          throw new Error("the page did not reconnect");
        }
      },
    };
    try {
      if (!(await waitUntil(srv.connected, 5000))) throw new Error("setup: no event stream");
      await body(t);
      // The 404 that confirms a deletion is logged by the browser itself.
      const bad = errors.filter((e) => !/status of 404/.test(e));
      if (bad.length) fail(`${label}: ${bad.join("; ")}`);
    } catch (err) {
      fail(`${label} threw: ${err.message.split("\n")[0]}`);
    } finally {
      await page.close();
      srv.server.closeAllConnections?.();
      srv.server.close();
    }
  }

  try {
    const a = range(1, 45).map((n) => listed(n));
    await step("a", a, {}, async ({ srv, page, until, rowsAre, bannerIs, breakStream }) => {
      const first = range(16, 45).reverse();
      if (!(await rowsAre("at first", first))) return;
      // Two pages loaded, the reader somewhere in the middle.
      await page.evaluate(() => document.getElementById("library-sentinel").scrollIntoView());
      const all = range(1, 45).reverse();
      if (!(await rowsAre("second page", all))) return;
      const watched = rec(20);
      const place = await page.evaluate((id) => {
        document.querySelectorAll("#library-list .task").forEach((el) => { el.dataset.marker = "before"; });
        const el = document.querySelector(`#library-list [data-recording-id="${id}"]`);
        el.scrollIntoView({ block: "center" });
        getSelection().selectAllChildren(el.querySelector(".list-row-title"));
        return el.getBoundingClientRect().top;
      }, watched);
      if ((await page.evaluate(() => window.scrollY)) <= 0) fail("a setup: the page does not scroll");

      await breakStream(() => {
        a.push(...range(46, 80).map((n) => listed(n))); // more than a page
        a.find((r) => r.id === rec(18)).title = "renamed";
        a.splice(a.findIndex((r) => r.id === rec(44)), 1);
      });
      await bannerIs("after the reconnect", "(35)");
      if (!(await until((id) => document.querySelector(`#library-list [data-recording-id="${id}"] .list-row-title`)?.textContent === "renamed", rec(18)))) {
        fail("a: a row renamed during the break was not repainted");
      }
      const kept = all.filter((n) => n !== 44);
      await rowsAre("after the reconnect", kept);
      const now = await page.evaluate((id) => ({
        rebuilt: [...document.querySelectorAll("#library-list .task")].filter((el) => el.dataset.marker !== "before").length,
        top: document.querySelector(`#library-list [data-recording-id="${id}"]`).getBoundingClientRect().top,
        selected: getSelection().toString().trim(),
        count: document.getElementById("library-count").textContent,
      }), watched);
      if (now.rebuilt) fail(`a: ${now.rebuilt} rows were rebuilt`);
      if (Math.abs(now.top - place) > 1) fail(`a: the row in view moved from ${place} to ${now.top}`);
      if (now.selected !== "talk-20") fail(`a: the selection reads ${JSON.stringify(now.selected)}, expected "talk-20"`);
      if (now.count !== "79") fail(`a: the count reads ${now.count}, expected 79`);
      if (fullLoads(srv.requests).length) fail("a: the list was loaded from scratch");
      await page.click("#new-recordings-banner");
      await bannerIs("after one click", "(5)");
      await page.click("#new-recordings-banner");
      await bannerIs("after two clicks", null);
      await rowsAre("after two clicks", [...range(46, 80).reverse(), ...kept]);
    });

    const b = [listed(1, "cat one"), listed(2, "dog two"), listed(3, "cat three")];
    await step("b", b, {}, async ({ srv, page, rowsAre, bannerIs, breakStream, until }) => {
      await page.fill("#library-q", "cat");
      if (!(await rowsAre("filtered", [3, 1]))) return;
      await breakStream(() => {
        b[0].title = "horse one";
        b.push(listed(4, "dog four"), listed(5, "cat five"));
      });
      await bannerIs("after the reconnect", "(1)");
      if (!(await until((id) => document.querySelector(`#library-list [data-recording-id="${id}"] .list-row-title`)?.textContent === "horse one", rec(1)))) {
        fail("b: the renamed row was not repainted");
      }
      await rowsAre("after the reconnect", [3, 1]);
      if ((await page.inputValue("#library-q")) !== "cat") fail("b: the filter was dropped");
      if (fullLoads(srv.requests).length) fail("b: the list was loaded from scratch");
      await page.click("#new-recordings-banner");
      await rowsAre("after the click", [5, 3, 1]);
    });

    const c = [listed(1)];
    await step("c", c, {}, async ({ srv, page, rowsAre, bannerIs, breakStream }) => {
      if (!(await rowsAre("at first", [1]))) return;
      await page.click("#main-tab-tasks");
      await breakStream(() => c.push(listed(2)));
      await page.waitForTimeout(1500); // nothing is to happen: no condition to wait for
      if (srv.requests.length) fail(`c: a hidden library was read ${srv.requests.length} times`);
      await page.click("#main-tab-library");
      await bannerIs("once shown", "(1)");
      await rowsAre("once shown", [1]);
    });

    const d = [listed(1)];
    await step("d", d, {}, async ({ srv, rowsAre, bannerIs }) => {
      if (!(await rowsAre("at first", [1]))) return;
      srv.requests.length = 0;
      const before = srv.eventConnections();
      srv.dropEvents(true);
      d.push(listed(2));
      if (!(await waitUntil(() => srv.eventConnections() >= before + 3, 12000))) fail("d: the page stopped reconnecting");
      if (srv.requests.length) fail(`d: ${srv.requests.length} library requests while every stream was ended at once`);
      srv.dropEvents(false);
      await bannerIs("once a stream holds", "(1)");
      // One read of the rows and one of what is above them.
      if (srv.requests.length !== 2) fail(`d: catching up took ${srv.requests.length} requests, expected 2`);
    });

    const e = [listed(1), listed(2)];
    let release = null;
    let hold = false;
    await step("e", e, {
      libraryOf: () => [listed(7, "hers")],
      answers: {
        "/api/me": { requested_by: "admin", acting_as: "admin", is_admin: true },
        "/api/admin/users": { users: ["admin", "diana@example.com"] },
      },
      holdAnswer: (p) => (hold && p.get("after_ts") ? new Promise((r) => { release = r; }) : null),
    }, async ({ page, rowsAre, bannerIs, breakStream }) => {
      if (!(await rowsAre("at first", [2, 1]))) return;
      hold = true;
      await breakStream(() => { e[0].title = "changed"; e.push(listed(3)); });
      if (!(await waitUntil(() => Boolean(release), 5000))) { fail("e: what is new was not asked for"); return; }
      hold = false;
      await page.selectOption("#admin-user-select", "diana@example.com");
      await clickReal(page, "#admin-apply-btn");
      await rowsAre("after the switch", [7]);
      const answered = page.waitForResponse((r) => r.url().includes("after_ts="), { timeout: 5000 });
      release();
      await (await answered).finished();
      await page.evaluate(() => new Promise((r) => setTimeout(r, 0)));
      await rowsAre("after the late answer", [7]);
      await bannerIs("after the late answer", null);
    });
    release?.();

    const f = [];
    await step("f", f, {}, async ({ page, rowsAre, breakStream, until }) => {
      if (!(await until(() => document.getElementById("library-empty-state")?.offsetParent))) { fail("f setup: the library is not empty"); return; }
      await breakStream(() => f.push(listed(1)));
      await rowsAre("after the reconnect", [1]);
      if (await page.isVisible("#library-empty-state")) fail("f: the empty text stayed");
    });

    const g = [listed(1)];
    await step("g", g, {}, async ({ srv, rowsAre, bannerIs, breakStream }) => {
      if (!(await rowsAre("at first", [1]))) return;
      g.push(listed(2), listed(3));
      for (const n of [2, 3]) srv.emit("task_status", { task_id: runId(n), data: { status: "completed" } });
      if (!(await bannerIs("two announced", "(2)"))) return;
      await breakStream(() => g.splice(1, 1));
      await bannerIs("after the reconnect", "(1)");
    });
  } finally {
    await browser.close();
  }
  return failures;
}
