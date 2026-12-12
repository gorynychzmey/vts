// The recording page in both themes (vts-0ze3): the speaker palette is
// defined for light and dark, so a speaker's colour changes with the theme
// instead of staying a light-theme colour on a dark page.
//
//  1. For data-theme="light" and "dark" the body background differs.
//  2. --speaker-1 … --speaker-8 and --speaker-neutral resolve to non-empty
//     values in both themes, and each differs between them.
//  3. A speaker dot follows: its colour is the theme's --speaker-N.
//  4. The OS dark preference without a data-theme gives the dark palette.
//  5. A noise voice's row is dimmed without dropping any of its text (the
//     name, "noise", the share) under 4.5:1 against the column, in both
//     themes. Measured on computed colours with every opacity up the tree
//     blended in.
// Both themes are screenshotted (deviceScaleFactor 1) for the run log.
import { launch, screenshot } from "../harness.mjs";
import { startRecordServer, openRecordPage } from "../record-stub.mjs";
import {
  silentWav, recording, recordApi, answerLookup, fourSpeakers, fourSpeakerBlocks, tokenColour,
} from "../record-media-fixture.mjs";

export const name = "record-themes";

const REC_ID = "0d0d0d0d-6666-4222-8333-000000000001";
const TOKENS = [1, 2, 3, 4, 5, 6, 7, 8].map((n) => `--speaker-${n}`).concat("--speaker-neutral");

export async function run() {
  const failures = [];
  const fail = (msg) => failures.push(msg);
  const stub = await startRecordServer({
    api: recordApi([recording(REC_ID)], { [REC_ID]: fourSpeakerBlocks() }, { [REC_ID]: fourSpeakers() }),
    media: { [`/api/recordings/${REC_ID}/media`]: silentWav(130) },
    onRequest: (req, res, { path }) => answerLookup(res, path),
  });
  const browser = await launch();
  try {
    const seen = {};
    for (const theme of ["light", "dark"]) {
      const { page, errors } = await openRecordPage(browser, `${stub.baseUrl}/r/${REC_ID}`, {
        init: `localStorage.setItem("vts_theme", ${JSON.stringify(theme)})`,
      });
      await page.evaluate((t) => document.documentElement.setAttribute("data-theme", t), theme);
      const ready = await page.waitForFunction(() => document.querySelectorAll(".record-speaker-row").length === 4, null, { timeout: 8000 })
        .then(() => true, () => false);
      if (!ready) fail(`${theme}: the speakers list never came up`);
      // Some scripts set the theme from storage on boot: say it again.
      await page.evaluate((t) => document.documentElement.setAttribute("data-theme", t), theme);
      const values = await page.evaluate((tokens) => {
        const css = getComputedStyle(document.documentElement);
        return Object.fromEntries(tokens.map((tok) => [tok, css.getPropertyValue(tok).trim()]));
      }, TOKENS);
      const bg = await page.evaluate(() => getComputedStyle(document.body).backgroundColor);
      const dot = await page.evaluate(() => {
        const el = document.querySelector("#record-side .record-speaker-row .record-speaker-dot");
        return el ? getComputedStyle(el).backgroundColor : null;
      });
      const want = await tokenColour(page, "--speaker-1");
      if (dot !== want) fail(`${theme}: the first dot should be --speaker-1 (${want}), got ${dot}`);
      for (const [tok, v] of Object.entries(values)) if (!v) fail(`${theme}: ${tok} is empty`);
      const noiseText = await page.evaluate(() => {
        const parse = (c) => { const m = c.match(/rgba?\(([^)]+)\)/); if (!m) return null; const p = m[1].split(",").map(Number); return { r: p[0], g: p[1], b: p[2], a: p.length > 3 ? p[3] : 1 }; };
        const lum = ({ r, g, b }) => { const f = (v) => { v /= 255; return v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4; }; return 0.2126 * f(r) + 0.7152 * f(g) + 0.0722 * f(b); };
        const bgOf = (el) => { for (let e = el; e; e = e.parentElement) { const c = parse(getComputedStyle(e).backgroundColor); if (c && c.a >= 0.99) return c; } return parse(getComputedStyle(document.body).backgroundColor); };
        const opacityOf = (el) => { let o = 1; for (let e = el; e; e = e.parentElement) o *= Number(getComputedStyle(e).opacity); return o; };
        const row = document.querySelector("#record-side .record-speaker-row.is-noise");
        if (!row) return null;
        return Array.from(row.children).filter((el) => el.textContent.trim()).map((el) => {
          const fg = parse(getComputedStyle(el).color);
          const bg = bgOf(el);
          const a = fg.a * opacityOf(el);
          const mixed = { r: fg.r * a + bg.r * (1 - a), g: fg.g * a + bg.g * (1 - a), b: fg.b * a + bg.b * (1 - a) };
          const [hi, lo] = [lum(mixed), lum(bg)].sort((x, y) => y - x);
          return { cls: el.className, ratio: Math.round(((hi + 0.05) / (lo + 0.05)) * 100) / 100 };
        });
      });
      if (!noiseText || noiseText.length !== 3) fail(`${theme}: expected 3 texts in the noise row, got ${JSON.stringify(noiseText)}`);
      for (const item of noiseText || []) {
        if (item.ratio < 4.5) fail(`${theme}: noise row ${item.cls} at ${item.ratio}:1, below 4.5:1`);
      }
      seen[theme] = { values, bg, dot };
      const shotPage = await browser.newPage({ viewport: { width: 1100, height: 700 }, deviceScaleFactor: 1 });
      await shotPage.addInitScript(`localStorage.setItem("vts_theme", ${JSON.stringify(theme)})`);
      await shotPage.goto(`${stub.baseUrl}/r/${REC_ID}`, { waitUntil: "load" });
      await shotPage.evaluate((t) => document.documentElement.setAttribute("data-theme", t), theme);
      await shotPage.waitForFunction(() => document.querySelectorAll(".record-speaker-row").length === 4, null, { timeout: 8000 }).catch(() => {});
      await shotPage.evaluate((t) => document.documentElement.setAttribute("data-theme", t), theme);
      await screenshot(shotPage, `record-themes-${theme}`);
      await shotPage.close();
      if (errors.length) fail(`${theme}: ${errors.join("; ")}`);
      await page.close();
    }
    if (seen.light && seen.dark) {
      if (seen.light.bg === seen.dark.bg) fail(`the body background should differ between themes, both ${seen.light.bg}`);
      for (const tok of TOKENS) {
        if (seen.light.values[tok] && seen.light.values[tok] === seen.dark.values[tok]) {
          fail(`${tok} should differ between themes, both ${seen.light.values[tok]}`);
        }
      }
      if (seen.light.dot && seen.light.dot === seen.dark.dot) fail(`the first dot should change with the theme, both ${seen.light.dot}`);
    }

    // The OS preference alone (no data-theme) gives the dark palette.
    const context = await browser.newContext({ colorScheme: "dark", viewport: { width: 1100, height: 700 } });
    const osPage = await context.newPage();
    await osPage.goto(`${stub.baseUrl}/r/${REC_ID}`, { waitUntil: "load" });
    await osPage.evaluate(() => document.documentElement.removeAttribute("data-theme"));
    const osValue = await osPage.evaluate(() => getComputedStyle(document.documentElement).getPropertyValue("--speaker-1").trim());
    if (seen.dark && osValue !== seen.dark.values["--speaker-1"]) {
      fail(`OS dark: --speaker-1 should be the dark value ${seen.dark.values["--speaker-1"]}, got ${JSON.stringify(osValue)}`);
    }
    await context.close();
  } finally {
    await browser.close();
    stub.close();
  }
  return failures;
}
