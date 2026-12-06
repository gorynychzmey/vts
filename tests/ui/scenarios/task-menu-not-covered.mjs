// A task's "⋮" menu must paint above every other card, whatever menus were
// opened and closed before it (vts-561w).
//
// Opening a menu raises its card with .menu-open so the panel covers the cards
// below. Closing only removed the panel's .open: a click elsewhere on the page,
// or opening another card's menu, left the old card raised. A card raised for
// nothing then covered the menu a card ABOVE it opened later — the global UI
// review caught "Rename / Edit tags / Archive" hidden under the next card.
//
// Measured as the user sees it: the element actually on top at the centre of
// each menu entry must belong to that menu.
import { startStubServer, launch, openPage, clickReal, settled } from "../harness.mjs";

export const name = "task-menu-not-covered";

const iso = new Date().toISOString();
const task = (id, title) => ({
  id, status: "completed",
  source_url: `https://y/${id}`, source_title: title, display_name: title,
  created_at: iso, updated_at: iso, media_path: "/m.mp4",
  summary_path: "/x/summary/final.md",
  options: {
    transcript: true,
    prompts: [{ source: "system", id: "summary" }],
    prompt_results: [{ source: "system", id: "summary", name: "Summary", path: "/x", status: "completed" }],
  },
  steps: [{ name: "summarize_final", status: "completed", started_at: iso, finished_at: iso }],
  capabilities: { can_restart_summary: true, can_restart_final_summary: true },
});
const TASKS = [task("t0", "First"), task("t1", "Second"), task("t2", "Third")];

const card = (id) => `.task[data-task-id="${id}"]`;

// Entries of the open menu of `id` whose centre is covered by something else.
function coveredEntries(page, id) {
  return page.evaluate((sel) => {
    const menu = document.querySelector(`${sel} .btn-menu.open`);
    if (!menu) return ["<menu not open>"];
    const out = [];
    for (const item of menu.querySelectorAll("button")) {
      const r = item.getBoundingClientRect();
      if (!r.height) continue;
      const top = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
      if (!top || !menu.contains(top)) {
        out.push(`${(item.textContent || "").trim()} (covered by ${top ? top.closest(".task")?.dataset.taskId || top.tagName : "nothing"})`);
      }
    }
    return out;
  }, card(id));
}

async function openMenu(page, id) {
  await clickReal(page, `${card(id)} .task-menu-btn`);
  await page.waitForSelector(`${card(id)} .btn-menu.open`, { state: "visible" });
  await settled(page);
}

export async function run() {
  const { server, baseUrl } = await startStubServer({ "/api/tasks": TASKS });
  const browser = await launch();
  const failures = [];
  try {
    const { page, errors } = await openPage(browser, baseUrl, { width: 1200, height: 1200 });
    await page.waitForSelector(card("t2"), { state: "visible" });

    // Path 1: open the lowest card's menu, dismiss it by clicking the page.
    await openMenu(page, "t2");
    await page.mouse.click(5, 5);
    await page.waitForSelector(`${card("t2")} .btn-menu.open`, { state: "detached" }).catch(() => {});
    await settled(page);
    const raised = await page.$$eval(".task.menu-open", (els) => els.map((e) => e.dataset.taskId));
    if (raised.length) failures.push(`after closing by an outside click, cards still raised: ${raised.join(", ")}`);
    await openMenu(page, "t0");
    const covered1 = await coveredEntries(page, "t0");
    if (covered1.length) failures.push(`outside-click close: t0 menu entries covered: ${covered1.join("; ")}`);

    // Path 2: switch straight from the lowest card's menu to the top card's.
    // (Clicking a button the open panel hangs over is not something a user can
    // do, so the switch goes upwards: t2's panel never covers t0's button.)
    await page.mouse.click(5, 5);
    await settled(page);
    await openMenu(page, "t2");
    await openMenu(page, "t0");
    const covered2 = await coveredEntries(page, "t0");
    if (covered2.length) failures.push(`menu-to-menu switch: t0 menu entries covered: ${covered2.join("; ")}`);

    failures.push(...errors);
  } finally {
    await browser.close();
    server.close();
  }
  return failures;
}
