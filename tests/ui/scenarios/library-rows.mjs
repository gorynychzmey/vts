// The Library tab (vts-6ybt, spec Goals 2-3, decisions 5-7): recordings as
// two-line rows that never expand. Line 1: the title (a link to the
// recording page, new tab, stretched over the row) and the "New" chip while
// the owner has not opened it. Line 2: date · duration · speakers · one note
// (processing / incomplete / archived), then the tags. No "task deleted":
// the row carries no task actions, and a recording with runs is not one.
// "Only new" is a server-side filter like the others.
import { launch } from "../harness.mjs";
import { recording, startLibraryLiveServer, openLibrary, waitUntil } from "../library-live-stub.mjs";

export const name = "library-rows";

function rid(n) {
  return `aaaaaaaa-7777-4000-8000-${String(n).padStart(12, "0")}`;
}

function dataset() {
  const at = (h) => `2026-12-1${h}T10:00:00Z`;
  return [
    // unseen, incomplete, four speakers, 125 s, a tag
    {
      ...recording(rid(1), "t-1", at(4), "Fresh"), seen_at: null, duration_sec: 125,
      state: "incomplete", speaker_names: ["Anna", "Boris", "Clara", "Dan"],
      tags: [{ id: 1, name: "work" }],
    },
    // seen, task gone: never "task deleted"
    { ...recording(rid(2), null, at(3), "Seen"), seen_at: at(3), speaker_names: [] },
    // archived wins over the state
    {
      ...recording(rid(3), "t-3", at(2), "Archived"), seen_at: at(2), state: "incomplete",
      archived_at: at(2), speaker_names: ["Anna"],
    },
    // unseen, still processing: opening it does not mark it seen
    { ...recording(rid(4), "t-4", at(1), "Running"), seen_at: null, state: "processing", speaker_names: [] },
  ];
}

const row = (n) => `#library-list [data-recording-id="${rid(n)}"]`;
const hasChip = (page, n) => page.evaluate((sel) => {
  const chip = document.querySelector(`${sel} .list-row-new`);
  return Boolean(chip && !chip.hidden && chip.getClientRects().length);
}, row(n));

export async function run() {
  const failures = [];
  const browser = await launch();
  const servers = [];
  try {
    const s = await startLibraryLiveServer(dataset());
    servers.push(s);
    const { page, errors } = await openLibrary(browser, s.baseUrl);
    const ok = await page.waitForSelector(row(4), { timeout: 8000 }).then(() => true, () => false);
    if (!ok) {
      failures.push("setup: the library never showed the four recordings");
      return failures;
    }

    // (a) rows, not cards
    const shape = await page.evaluate(() => Array.from(document.querySelectorAll("#library-list > .task")).map((el) => ({
      row: el.classList.contains("list-row"), body: !!el.querySelector(".task-body"),
      taskId: el.getAttribute("data-task-id"),
      height: Math.round(el.getBoundingClientRect().height),
    })));
    if (shape.length !== 4) failures.push(`(a) the library shows ${shape.length} rows, expected 4`);
    shape.forEach((r, i) => {
      if (!r.row) failures.push(`(a) row ${i} is not a .list-row`);
      if (r.body) failures.push(`(a) row ${i} has a .task-body (an expanding card)`);
      if (r.taskId !== null) failures.push(`(a) row ${i} carries data-task-id=${r.taskId}`);
      if (r.height > 72) failures.push(`(a) row ${i} is ${r.height}px tall, expected at most 72`);
    });
    const buttons = await page.$$eval(`${row(1)} button`, (els) => els.length);
    if (buttons !== 0) failures.push(`(a) a library row holds ${buttons} button(s), expected none`);

    // (b) New on the unseen row only
    if (!(await hasChip(page, 1))) failures.push("(b) the unseen recording shows no \"New\" chip");
    if (await hasChip(page, 2)) failures.push("(b) a seen recording shows \"New\"");
    const chipText = await page.$eval(`${row(1)} .list-row-new`, (el) => el.textContent.trim()).catch(() => null);
    if (chipText !== "New") failures.push(`(b) the chip reads ${JSON.stringify(chipText)}, expected "New"`);

    // (c) line 2
    const meta = (n) => page.$eval(`${row(n)} .list-row-meta`, (el) => el.textContent.trim()).catch(() => null);
    const m1 = await meta(1);
    const date1 = await page.evaluate(() => new Date("2026-12-14T10:00:00Z").toLocaleDateString(state.locale));
    for (const part of [date1, "2:05", "Anna, Boris, Clara +1", "incomplete"]) {
      if (!(m1 || "").includes(part)) failures.push(`(c) line 2 ${JSON.stringify(m1)} lacks ${JSON.stringify(part)}`);
    }
    if (!(m1 || "").includes(" · ")) failures.push(`(c) line 2 ${JSON.stringify(m1)} is not joined with " · "`);
    const tags1 = await page.$$eval(`${row(1)} .task-tags .tag-chip`, (els) => els.map((e) => e.textContent.trim()));
    if (JSON.stringify(tags1) !== JSON.stringify(["work"])) failures.push(`(c) tags read ${JSON.stringify(tags1)}, expected ["work"]`);

    // (d) never "task deleted"
    const all = await page.$eval("#library-list", (el) => el.textContent);
    if (all.includes("task deleted")) failures.push("(d) a row says \"task deleted\"");
    const m2 = await meta(2);
    if (!m2) failures.push("(d) the detached row's line 2 is empty — (d) proves nothing");

    // (e) archived wins over the state
    const m3 = await meta(3);
    if (!(m3 || "").includes("archived")) failures.push(`(e) an archived recording's line 2 reads ${JSON.stringify(m3)}`);
    if ((m3 || "").includes("incomplete")) failures.push(`(e) an archived recording also says incomplete: ${JSON.stringify(m3)}`);

    // (g) the link opens the page from the Library; the click drops New
    const link = await page.$eval(`${row(1)} .list-row-link`, (a) => ({ href: a.getAttribute("href"), target: a.target, rel: a.rel })).catch(() => ({}));
    if (link.href !== `/r/${rid(1)}?from=library`) failures.push(`(g) the link is ${JSON.stringify(link.href)}, expected "/r/${rid(1)}?from=library"`);
    if (link.target !== "_blank" || link.rel !== "opener") failures.push(`(g) the link target/rel are ${link.target}/${link.rel}`);
    page.on("popup", (p) => { void p.close(); });
    if (link.href) await page.click(`${row(1)} .list-row-link`);
    const dropped = await page.waitForFunction((sel) => {
      const chip = document.querySelector(`${sel} .list-row-new`);
      return !chip || chip.hidden;
    }, row(1), { timeout: 3000 }).then(() => true, () => false);
    if (!dropped) failures.push("(g) opening the recording kept its \"New\" chip");
    // a processing recording is not marked seen by opening it
    await page.click(`${row(4)} .list-row-link`);
    await page.waitForTimeout(300);
    if (!(await hasChip(page, 4))) failures.push("(g) opening a processing recording dropped its \"New\" chip");

    // (f) Only new: the list and its count ask with only_new; clear shows
    const before = s.requests.length;
    await page.check("#library-only-new");
    const asked = await waitUntil(() => s.requests.slice(before).some((p) => !p.get("task_id")), 3000);
    const fresh = s.requests.slice(before).filter((p) => !p.get("task_id"));
    if (!asked) failures.push("(f) checking Only new did not reload the list");
    else if (fresh.some((p) => p.get("only_new") !== "true")) failures.push(`(f) list request(s) without only_new=true: ${fresh.map(String).join(" | ")}`);
    // The server still has both unseen recordings (the stub does not mark
    // the opened one seen), so the server's answer is what shows.
    const want = JSON.stringify([rid(1), rid(4)]);
    const listed = await page.waitForFunction((w) => JSON.stringify(Array.from(document.querySelectorAll("#library-list > .task"), (e) => e.dataset.recordingId)) === w, want, { timeout: 3000 })
      .then(() => true, () => false);
    if (!listed) failures.push(`(f) under Only new the list shows ${JSON.stringify(await page.$$eval("#library-list > .task", (els) => els.map((e) => e.dataset.recordingId)))}, expected ${want}`);
    const count = await page.$eval("#library-count", (el) => el.textContent.trim());
    if (count !== "2") failures.push(`(f) under Only new the count reads ${JSON.stringify(count)}, expected "2"`);
    if (await page.$eval("#library-clear", (el) => el.classList.contains("hidden"))) failures.push("(f) Only new does not show the clear button");
    const label = await page.$eval("label[for=library-only-new], #library-only-new", (el) => (el.closest("label") || el).textContent.trim());
    if (label !== "Only new") failures.push(`(f) the checkbox reads ${JSON.stringify(label)}`);
    await page.click("#library-clear");
    const cleared = await page.waitForFunction(() => !document.getElementById("library-only-new").checked
      && document.querySelectorAll("#library-list > .task").length === 4, null, { timeout: 3000 }).then(() => true, () => false);
    if (!cleared) failures.push("(f) Clear did not uncheck Only new and bring all four back");
    if (errors.length) failures.push(`page errors: ${errors.join(" | ")}`);
    await page.close();

    // (g2) any way of opening the page drops New: a middle click (auxclick,
    // no click event) and a ctrl-click open it in a new tab as well
    for (const [how, options] of [["middle click", { button: "middle" }], ["ctrl-click", { modifiers: ["Control"] }]]) {
      const g = await openLibrary(browser, s.baseUrl);
      await g.page.waitForSelector(row(1), { timeout: 8000 });
      g.page.on("popup", (p) => { void p.close(); });
      await g.page.click(`${row(1)} .list-row-link`, options);
      const gone = await g.page.waitForFunction((sel) => {
        const chip = document.querySelector(`${sel} .list-row-new`);
        return !chip || chip.hidden;
      }, row(1), { timeout: 3000 }).then(() => true, () => false);
      if (!gone) failures.push(`(g2) a ${how} on the row kept its "New" chip`);
      await g.page.close();
    }

    // (h) acting as another user: opening keeps New
    const h = await openLibrary(browser, s.baseUrl);
    await h.page.waitForSelector(row(1), { timeout: 8000 });
    await h.page.evaluate("state.actingAs = 'someone@example.com'");
    h.page.on("popup", (p) => { void p.close(); });
    await h.page.click(`${row(1)} .list-row-link`);
    await h.page.waitForTimeout(300);
    if (!(await hasChip(h.page, 1))) failures.push("(h) acting as a user, opening a recording dropped its \"New\" chip");
    await h.page.close();

    // (i) phone width: no horizontal scroll, the chip stays on line 1
    const phone = await openLibrary(browser, s.baseUrl, { width: 375, height: 800 });
    await phone.page.waitForSelector(row(1), { timeout: 8000 });
    const overflow = await phone.page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
    if (overflow > 0) failures.push(`(i) at 375px the page scrolls ${overflow}px sideways`);
    const tall = await phone.page.$$eval("#library-list > .task", (els) => els.map((e) => Math.round(e.getBoundingClientRect().height)).filter((hgt) => hgt > 72));
    if (tall.length) failures.push(`(i) at 375px rows are ${JSON.stringify(tall)}px tall, expected at most 72`);
    if (!(await hasChip(phone.page, 1))) failures.push("(i) at 375px the New chip is not visible");
    await phone.page.close();

    // (i2) phone width: long speaker names give way, the note stays whole
    const longNames = ["Alexandra Konstantinopoulos-Wellington", "Bartholomew Featherstonehaugh", "Christopher Cholmondeley"];
    const sLong = await startLibraryLiveServer([
      {
        ...recording(rid(11), "t-11", "2026-12-14T10:00:00Z", "Long names"), seen_at: "2026-12-14T10:00:00Z",
        duration_sec: 3725, state: "incomplete", speaker_names: longNames,
      },
      {
        ...recording(rid(12), "t-12", "2026-12-13T10:00:00Z", "Long names archived"), seen_at: "2026-12-13T10:00:00Z",
        duration_sec: 3725, archived_at: "2026-12-13T10:00:00Z", speaker_names: longNames,
      },
    ]);
    servers.push(sLong);
    const narrow = await openLibrary(browser, sLong.baseUrl, { width: 375, height: 800 });
    await narrow.page.waitForSelector(row(11), { timeout: 8000 });
    for (const [n, note] of [[11, "incomplete"], [12, "archived"]]) {
      const got = await narrow.page.evaluate((sel) => {
        const meta = document.querySelector(`${sel} .list-row-meta`);
        const text = meta.textContent.trim();
        // Where the note's last character is, against the box that clips.
        const range = document.createRange();
        const node = (function last(el) { return el.lastChild.nodeType === 3 ? el.lastChild : last(el.lastChild); })(meta);
        range.setStart(node, Math.max(0, node.length - 1));
        range.setEnd(node, node.length);
        const end = range.getBoundingClientRect();
        const box = meta.getBoundingClientRect();
        const sub = meta.closest(".list-row-sub").getBoundingClientRect();
        return { text, endRight: Math.round(end.right), boxRight: Math.round(box.right), subRight: Math.round(sub.right) };
      }, row(n));
      if (!got.text.endsWith(note)) failures.push(`(i2) line 2 of the ${note} row reads ${JSON.stringify(got.text)}, expected it to end with "${note}"`);
      else if (got.endRight > got.boxRight || got.endRight > got.subRight) {
        failures.push(`(i2) at 375px the "${note}" note is cut off (ends at ${got.endRight}px, the line clips at ${Math.min(got.boxRight, got.subRight)}px): ${JSON.stringify(got.text)}`);
      }
    }
    await narrow.page.close();
  } finally {
    await browser.close();
    for (const s of servers) s.server.close();
  }
  return failures;
}
