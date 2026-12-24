// Victor's review pass on the shipped 1.7.19 build, all of it about making the
// list dense enough to scan. Grouped in one scenario because they are one
// change of intent, and each half is cheap to assert:
//
//  1. The Processing list's rows (vts-6ybt, replacing the card half of this
//     scenario): two lines at most 72px tall, the one action in one column.
//     The card's size chips and clock went with the card; a row's state is on
//     line 2, its results on the recording page.
//  3. A count beside the "Tasks" heading, from the server rather than from
//     counting rendered cards (the list is paginated).
//  4. A "Load more" button. Infinite scroll stays; the button is what makes the
//     next page reachable when the list is too short to scroll at all — which
//     compact cards make ordinary.
//  5. New-task row: no "Preset"/"Prompts" captions, a divider after the preset.
import { startStubServer, launch, openPage } from "../harness.mjs";
import { STATUS_FLAGS } from "../status-flags.mjs";

export const name = "card-and-form-compaction";

// Mirrors vts.services.task_status.status_flags() — only the fields the card
// reads. `running` is pausable and `paused`/`failed` resumable, so the fixture
// below produces cards with DIFFERING button counts, which is what makes the
// chip-alignment assertion meaningful.
// The server's flags (status-flags.mjs): a partial map reads every
// missing flag as false, which takes rows off the Processing list.
const FLAGS = STATUS_FLAGS;

const iso = new Date().toISOString();
const card = (i, extra = {}) => ({
  id: `t${i}`,
  status: "completed",
  source_url: `https://youtube.com/watch?v=v${i}`,
  source_title: `Task ${i}`,
  display_name: `Task ${i}`,
  created_at: new Date(Date.now() - i * 60000).toISOString(),
  updated_at: iso,
  media_path: "/m.mp4",
  options: { transcript: true, prompts: [] },
  steps: [],
  ...extra,
});

// A full page back means "there may be more" — that is what shows Load more.
const TASKS = [
  card(0, {
    status: "running",
    steps: [{ name: "transcribe_segments", status: "running", started_at: new Date(Date.now() - 252000).toISOString() }],
    stats: { transcript_chars: 18240, redacted_chars: 15980, summary_chars: 2310 },
  }),
  card(1, { stats: { transcript_chars: 4120 } }),   // only the raw transcript exists yet
  card(2),                                          // nothing produced yet
  // Still RUNNING and has no media yet — must NOT claim the media was deleted.
  // Keyed on "no media" alone, the note fired here too, on freshly created
  // tasks that simply had not downloaded anything yet.
  card(91, { status: "running", media_path: undefined }),
  // Finished with no media: this is the real "pruned by retention" case.
  card(92, { media_path: undefined }),
  // A resumable card: it renders the play button where cards 0 and 2 render
  // none, so the chip-alignment check sees both states.
  card(90, { status: "paused" }),
  ...Array.from({ length: 7 }, (_, i) => card(i + 3)),
];

export async function run() {
  const { server, baseUrl } = await startStubServer({
    "/api/tasks": TASKS,
    "/api/tasks/count": { total: 42 },
    // Real flags, not {}: pause/resume visibility is driven by these, and with
    // an empty map no card renders that button — which would make the
    // chip-alignment check below pass against anything. Mirrors
    // vts.services.task_status.status_flags().
    "/api/status-config": { status_flags: FLAGS, tasks_page_size: 10 },
    "/api/presets": [{ source: "user", id: "p1", name: "Quick summary", editable: true,
      options: { transcript: true, prompts: [{ source: "system", id: "summary" }] } }],
    "/api/me/default_preset": { source: "user", id: "p1" },
    "/api/prompts": [
      { source: "system", id: "summary", name: "Summary", editable: false, system_prompt: "x" },
      { source: "user", id: "u1", name: "Memo", editable: true, system_prompt: "y" },
    ],
  });
  const browser = await launch();
  const failures = [];
  try {
    const { page, errors } = await openPage(browser, baseUrl, { width: 1150, height: 900 });
    await page.waitForTimeout(500);

    // ---- 1. Two-line rows, the one action in one column ----
    // The Processing list (vts-6ybt) shows rows, not cards: two lines, never
    // expanding, at most 72px tall. The action comes and goes with the status
    // (Pause on a running row, Resume on a paused one, none on a finished one),
    // so its column must not move with the button's label.
    const rows = await page.evaluate(() =>
      [...document.querySelectorAll("#task-list > .task")].map((c) => {
        const btn = c.querySelector(".list-row-action");
        const shown = btn && !btn.hidden;
        return {
          id: c.dataset.taskId,
          row: c.classList.contains("list-row"),
          body: !!c.querySelector(".task-body"),
          height: Math.round(c.getBoundingClientRect().height),
          kind: shown ? btn.dataset.kind : "",
          right: shown ? Math.round(btn.getBoundingClientRect().right) : null,
        };
      }),
    );
    if (rows.length !== TASKS.length) failures.push(`expected ${TASKS.length} rows, got ${rows.length}`);
    for (const r of rows) {
      if (!r.row) failures.push(`${r.id}: not a .list-row`);
      if (r.body) failures.push(`${r.id}: carries an expanding .task-body`);
      if (r.height > 72) failures.push(`${r.id}: ${r.height}px tall, expected at most 72`);
    }
    const kinds = new Set(rows.map((r) => r.kind).filter(Boolean));
    if (kinds.size < 2) {
      failures.push(`this fixture no longer produces rows with DIFFERING actions (${[...kinds]}); the column check is vacuous`);
    }
    const rights = new Set(rows.filter((r) => r.right !== null).map((r) => r.right));
    if (rights.size !== 1) failures.push(`the row action is not in one column: right edges ${[...rights].join(" vs ")}`);

    // ---- 3. Task count from the server, not from the DOM ----
    const count = await page.evaluate(() => {
      const el = document.getElementById("tasks-count");
      return el ? { text: el.textContent.trim(), hidden: el.classList.contains("hidden") } : null;
    });
    if (!count || count.hidden) failures.push("the task count pill is not shown next to the heading");
    // 42 is the stubbed server total; 10 is how many cards are rendered. Reading
    // "10" here would mean the count is being derived from the list.
    else if (count.text !== "42") failures.push(`task count should come from /api/tasks/count (42), got ${JSON.stringify(count.text)}`);

    // ---- 4. Load more, alongside infinite scroll ----
    const more = await page.evaluate(() => {
      const b = document.getElementById("task-load-more");
      if (!b) return null;
      return { hidden: b.hidden, display: getComputedStyle(b).display, text: b.textContent.trim() };
    });
    if (!more) failures.push("no #task-load-more button in the sentinel");
    else if (more.hidden || more.display === "none") {
      failures.push("Load more is hidden even though a full page came back (a next page may exist)");
    }
    // The observer must still be there — the button is a fallback, not a replacement.
    const sentinel = await page.evaluate(() => !!document.getElementById("task-sentinel"));
    if (!sentinel) failures.push("the infinite-scroll sentinel is gone — it must stay alongside the button");

    // ---- 5. New-task row ----
    const form = await page.evaluate(() => ({
      presetCaption: !!document.querySelector(".preset-field .preset-label"),
      presetHintMarker: !!document.querySelector(".preset-field .preset-hint"),
      promptsCaption: !!document.querySelector("#task-form .prompt-select-field .prompt-select-label"),
      // The preset fills in all the settings at once, so it is not one of them.
      presetApart: !document.querySelector("#preset-pill").closest(".options-row, #task-settings")
        && !!document.querySelector("#task-settings .options-row"),
      // The explanation must survive the caption's removal — it is the vts-lbgg
      // fix, and these are its only two carriers now.
      pillTip: document.querySelector("#preset-pill")?.getAttribute("data-tooltip") || "",
      selectTip: document.querySelector("#preset-select")?.getAttribute("data-tooltip") || "",
      promptPill: document.querySelector("#prompt-select .prompt-select-summary")?.textContent.trim() || "",
    }));
    if (form.presetCaption) failures.push('the "Preset" caption is back beside the pill');
    if (form.presetHintMarker) failures.push('the "?" marker is back beside the preset pill');
    if (form.promptsCaption) failures.push('the "Prompts" caption is back beside the prompt pill');
    if (!form.presetApart) failures.push("the preset pill is not set apart from the option pills");
    if (!form.pillTip) failures.push("the preset pill lost the vts-lbgg explanation tooltip");
    if (!form.selectTip) failures.push("#preset-select lost the vts-lbgg explanation (what a screen reader reads)");
    // The pill names the prompt rather than counting it.
    if (form.promptPill !== "Summary") {
      failures.push(`the prompt pill should name the first selected prompt, got ${JSON.stringify(form.promptPill)}`);
    }

    if (errors.length) failures.push("JS errors: " + JSON.stringify(errors));
  } finally {
    await browser.close();
    server.close();
  }
  return failures;
}
