// The first row of a dropdown sat flush against the panel's top border: the
// panel (.btn-menu) had no padding at all, while its rows carry a border-radius
// and a hover background. So the top row's label touched the edge, and its
// hover box collided with the panel's own rounded corner. Reported by Victor
// from the shipped build against the task kebab; the header burger and the
// restart sub-panel share the same container and had it too.
//
// The task kebab left the list with the cards (vts-6ybt): its entries are the
// recording page's ⋮ menu now, measured there. Its restart entry acts
// directly, so there is no sub-panel left to measure.
//
// Measured, not asserted on the CSS property: what was wrong is the visible
// distance between the panel's top edge and the first row's box.
import { launch, clickReal } from "../harness.mjs";
import { startFinishedRecording, openFinished, openRecordMenu } from "../record-page-stub.mjs";

export const name = "menu-panel-gutter";

// A gutter has to be visible, but must not read as a stray blank band.
const MIN = 3;
const MAX = 12;

// Distance from the panel's padding-box top to the topmost visible row, plus
// the symmetric measure at the bottom — a panel padded only at the top would
// look just as wrong the other way.
function measure(page, panelSel) {
  return page.evaluate((sel) => {
    const panel = document.querySelector(sel);
    if (!panel) return null;
    const pr = panel.getBoundingClientRect();
    const rows = [...panel.children].filter(
      (el) => el.getBoundingClientRect().height > 0
    );
    if (!rows.length) return { empty: true };
    const first = rows[0].getBoundingClientRect();
    const last = rows[rows.length - 1].getBoundingClientRect();
    return {
      top: Math.round(first.top - pr.top),
      bottom: Math.round(pr.bottom - last.bottom),
      // The row must also not touch the side borders.
      left: Math.round(first.left - pr.left),
    };
  }, panelSel);
}

export async function run() {
  const { stub, url } = await startFinishedRecording();
  const browser = await launch();
  const failures = [];

  const check = (label, m) => {
    if (!m) return failures.push(`${label}: panel not found`);
    if (m.empty) return failures.push(`${label}: panel has no visible rows`);
    for (const side of ["top", "bottom", "left"]) {
      const v = m[side];
      if (v < MIN) {
        failures.push(
          `${label}: first/last row is flush against the ${side} border ` +
          `(${v}px, want >=${MIN}px) — the panel needs its own gutter`
        );
      } else if (v > MAX) {
        failures.push(`${label}: ${side} gutter is ${v}px, want <=${MAX}px`);
      }
    }
  };

  // Every menu tooltip must fit inside its panel. The shared [data-tooltip] rule
  // right-anchors a max-content bubble to its trigger, so a long tooltip on a
  // menu row started ~31px left of the panel — and .btn-menu sets
  // `overflow: hidden` to keep rows inside its rounded corners, so the overhang
  // was cut off mid-word (reported from the shipped build).
  // Measured on the PAINTED box: an overhang to the LEFT adds no scrollWidth, so
  // the sideways-scroll probes elsewhere in this suite cannot see this.
  const checkTips = async (page, panelSel, label) => {
    const bad = await page.evaluate((sel) => {
      const panel = document.querySelector(sel);
      if (!panel) return null;
      const pr = panel.getBoundingClientRect();
      const out = [];
      for (const row of panel.querySelectorAll("[data-tooltip]")) {
        if (row.getBoundingClientRect().height === 0) continue;
        const cs = getComputedStyle(row, "::after");
        const w = parseFloat(cs.width);
        if (!w) continue;
        const r = row.getBoundingClientRect();
        const left = cs.left !== "auto" ? r.left + parseFloat(cs.left) : r.right - w;
        if (left < pr.left - 1 || left + w > pr.right + 1) {
          out.push({
            tip: (row.getAttribute("data-tooltip") || "").slice(0, 30),
            spans: `${Math.round(left)}..${Math.round(left + w)}`,
            panel: `${Math.round(pr.left)}..${Math.round(pr.right)}`,
          });
        }
      }
      return out;
    }, panelSel);
    if (bad === null) return [`${label}: panel not found`];
    return bad.map(
      (c) => `${label}: tooltip "${c.tip}" spans ${c.spans}, panel is ${c.panel} — clipped by overflow:hidden`
    );
  };

  try {
    const { page, errors, ready } = await openFinished(browser, url);
    if (!ready) {
      failures.push("the recording page never came up; nothing below is measured");
      return failures;
    }

    // The recording page's ⋮ — where the task kebab's entries went.
    if (!(await openRecordMenu(page))) failures.push("record menu: ⋮ did not open");
    check("record menu", await measure(page, "#record-actions .btn-menu.open"));
    failures.push(...await checkTips(page, "#record-actions .btn-menu.open", "record menu"));

    // A DISABLED row's tooltip must stay readable. `opacity` applies to an
    // element's whole subtree, including its ::after, so dimming the row itself
    // dimmed its bubble too — on exactly the rows whose tooltip explains why
    // they are unavailable. The dimming moved onto the icon and label instead.
    // The ⋮ hides an entry that does not apply rather than disabling it, so
    // one row is disabled for the measurement; the rule under test is the
    // live CSS for .menu-item:disabled.
    const dimmed = await page.evaluate(() => {
      const row = [...document.querySelectorAll("#record-actions .btn-menu.open .menu-item")]
        .find((r) => r.getBoundingClientRect().height > 0);
      if (!row) return null;
      row.disabled = true;
      const opacity = parseFloat(getComputedStyle(row).opacity);
      row.disabled = false;
      return { label: row.textContent.trim().slice(0, 24), opacity };
    });
    if (!dimmed) failures.push("no visible row in the record menu — the tooltip-opacity check is vacuous");
    else if (dimmed.opacity < 1) {
      failures.push(
        `disabled row "${dimmed.label}" dims the whole row (opacity ${dimmed.opacity}) — ` +
        `its tooltip inherits that and becomes unreadable`
      );
    }
    await page.keyboard.press("Escape");

    // Header burger: same container, but its rows are bare <button>s that never
    // got .menu-item, so they are laid out by a different rule.
    await page.evaluate(() => window.scrollTo(0, 0));
    await clickReal(page, "#header-menu-btn");
    await page.waitForTimeout(250);
    check("header menu", await measure(page, "#header-menu.open"));
    failures.push(...await checkTips(page, "#header-menu.open", "header menu"));

    if (errors.length) failures.push(`page errors: ${errors.join(" | ")}`);
    await page.close();
  } finally {
    await browser.close();
    stub.close();
  }
  return failures;
}
