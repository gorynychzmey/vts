// Regression (vts tooltips): when a dialog opens, its close button (✕) receives
// focus, and because every data-i18n-title becomes a :focus-triggered
// data-tooltip bubble, the close button's tooltip fired on open — clipped at the
// dialog's top edge. Two asserts:
//  1. On open, the close button's tooltip must NOT be visible (opacity 0).
//  2. Even if shown, its bubble must not be clipped by the dialog boundary.
import {
  startStubServer, launch, openPage, clickReal, dialogOpen, openFromHeaderMenu,
} from "../harness.mjs";

export const name = "dialog-tooltip-on-open";

// opacity of the ::after tooltip bubble on a selector (as painted).
async function tooltipOpacity(page, sel) {
  return page.evaluate((s) => {
    const el = document.querySelector(s);
    if (!el) return null;
    return parseFloat(getComputedStyle(el, "::after").opacity) || 0;
  }, sel);
}

export async function run() {
  const { server, baseUrl } = await startStubServer({ "/api/tasks": [] });
  const browser = await launch();
  const failures = [];
  try {
    const { page, errors } = await openPage(browser, baseUrl);

    // --- Bug 1: tooltips must have a show-delay, not appear instantly on hover.
    // The CSS transition-delay lives on the :hover rule; assert it is > 0 so a
    // pointer sweeping across buttons doesn't flash tooltips.
    // Without hover we read the base (0s); the real assertion is the rule exists.
    // Use a CSS-rule scan instead: confirm a [data-tooltip]:hover rule sets a
    // non-zero transition-delay.
    const hoverDelay = await page.evaluate(() => {
      for (const sheet of document.styleSheets) {
        let rules;
        try { rules = sheet.cssRules; } catch { continue; }
        for (const r of rules) {
          if (r.selectorText && r.selectorText.includes("[data-tooltip]:hover::after")) {
            const d = r.style.transitionDelay;
            if (d) return d;
          }
        }
      }
      return null;
    });
    if (!hoverDelay || parseFloat(hoverDelay) <= 0) {
      failures.push(
        `tooltip show has no delay (hover rule transition-delay=${JSON.stringify(hoverDelay)}); ` +
        `tooltips appear too fast`
      );
    }

    // A dialog opened from the header menu (the task card's kebab, which
    // opened the voice dialog here, left the list with the cards — vts-6ybt).
    await openFromHeaderMenu(page, "#prompts-btn");
    if (!(await dialogOpen(page, "prompts-dialog"))) {
      failures.push("the prompts dialog did not open from the header menu");
      return failures;
    }

    const closeSel = "#prompts-close-btn";
    // 1. The close button's tooltip must NOT be showing right after open.
    const op = await tooltipOpacity(page, closeSel);
    if (op !== null && op > 0.01) {
      failures.push(
        `close-button tooltip is visible (opacity ${op}) immediately on dialog open — ` +
        `it should not appear until the user actually hovers/keyboard-focuses it`
      );
    }
    // 2. The close button's tooltip must render DOWNWARD (into the dialog body),
    // not upward past the dialog's top edge where a max-height dialog clips it.
    // Read the rendered ::after anchoring: below means bottom:auto + a real top.
    const anchor = await page.evaluate((s) => {
      const el = document.querySelector(s);
      if (!el) return "missing";
      const cs = getComputedStyle(el, "::after");
      return { bottom: cs.bottom, top: cs.top };
    }, closeSel);
    if (anchor === "missing") {
      failures.push("prompts dialog close button not found");
    } else {
      // Below-anchoring sets `top: calc(100% + gap)` — a POSITIVE used top (the
      // bubble starts below the button's bottom). Above-anchoring leaves top:auto
      // (computed as a negative used value, the bubble sitting above). getComputed
      // returns a px for both, so key off the sign of top rather than "auto".
      const topPx = parseFloat(anchor.top);
      if (!(topPx > 0)) {
        failures.push(
          `dialog close button's tooltip is anchored above (top=${anchor.top}) — ` +
          "an upward bubble is clipped at the dialog's top edge; it must render below"
        );
      }
    }

    // 3. The voice dialog's Save / Save-and-continue buttons carry an
    // explanatory tooltip (set at boot, whether or not the dialog is open).
    for (const id of ["#voice-save", "#voice-save-continue"]) {
      const hasTip = await page.evaluate((s) => {
        const el = document.querySelector(s);
        return el ? (el.getAttribute("data-tooltip") || "").trim().length > 0 : "missing";
      }, id);
      if (hasTip === "missing") {
        failures.push(`${id} not found in the voice dialog`);
      } else if (!hasTip) {
        failures.push(`${id} has no explanatory data-tooltip`);
      }
    }

    // 4. Stuck tooltip (screenshot bug): closing a dialog returns focus to the
    // TRIGGER button, and :focus reveals the tooltip — so the trigger's tooltip
    // hung after the dialog closed. Reproduce the exact screenshot path with a
    // stable toolbar button (the prompts button): open its dialog by MOUSE and
    // close it by MOUSE (a keyboard close is :focus-visible and legitimately
    // shows the tooltip — the bug is the pointer path), then assert not stuck.
    await clickReal(page, "#prompts-close-btn");
    await page.waitForTimeout(200);
    // The prompts entry lives in the header burger menu now (vts-nr4), so the
    // pointer path to its dialog goes through that menu. The trigger that keeps
    // focus on close is the burger button itself.
    const promptsSel = "#header-menu-btn";
    if (await page.$(promptsSel)) {
      await openFromHeaderMenu(page, "#prompts-btn");
      await clickReal(page, "#prompts-close-btn");
      await page.waitForTimeout(800); // past the show-delay, so a stuck :focus would show
      const stuck = await tooltipOpacity(page, promptsSel);
      if (stuck !== null && stuck > 0.01) {
        failures.push(
          `toolbar button tooltip is stuck visible (opacity ${stuck}) after its dialog closed — ` +
          `focus returned to the trigger and :focus kept the tooltip up`
        );
      }
    }

    if (errors.length) failures.push("JS errors: " + JSON.stringify(errors));
  } finally {
    await browser.close();
    server.close();
  }
  return failures;
}
