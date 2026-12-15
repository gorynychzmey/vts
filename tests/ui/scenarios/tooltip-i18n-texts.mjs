// Verifies VOS-73 informative tooltips end-to-end per locale (ru/en/de):
// the browser locale drives detectLocale(), the locale script loads, and the
// new title texts land on the Processing row's action button (set by JS next
// to its label), the preset save button and the admin controls. Samples one representative string per surface;
// byte-level completeness is covered by tests/test_i18n_tooltip_keys.py.
import { startStubServer, launch, screenshot } from "../harness.mjs";

export const name = "tooltip-i18n-texts";

// A running task: its Processing row offers Pause, whose tooltip says what
// Pause does (the label itself is one word).
const RUNNING_TASK = {
  id: "22222222-2222-2222-2222-222222222222",
  source_url: "http://x/v", source_title: "Tooltip probe",
  status: "running", options: { prompts: [{ source: "system", id: "summary" }] },
  steps: [{ name: "download", status: "running", started_at: "2026-07-10T10:01:00Z", finished_at: null }],
  created_at: "2026-07-10T10:00:00Z", updated_at: "2026-07-10T10:02:00Z",
  progress: { transcribe: { current: 0, total: 0 }, summary: { current: 0, total: 0 } }, stats: {},
};

// selector -> expected title per locale. Values must match vts/static/i18n/*.js.
const EXPECTED = {
  // The row's one action (vts-6ybt). The card's other buttons (delete,
  // archive, download, restart) moved to the recording page's menu.
  ".list-row-action": {
    ru: "Приостановить обработку после текущего шага",
    en: "Pause processing after the current step",
    de: "Verarbeitung nach dem aktuellen Schritt anhalten",
  },
  "#preset-save-btn": {
    ru: "Сохранить текущие настройки задачи как новый шаблон",
    en: "Save the current task settings as a new preset",
    de: "Aktuelle Aufgabeneinstellungen als neues Preset speichern",
  },
  "#admin-user-select": {
    ru: "Выбрать пользователя, от имени которого работать",
    en: "Choose a user to act as",
    de: "Benutzer auswählen, als der gearbeitet wird",
  },
  "#admin-apply-btn": {
    ru: "Работать от имени выбранного пользователя",
    en: "Act as the selected user",
    de: "Als ausgewählter Benutzer arbeiten",
  },
  "#admin-reset-btn": {
    ru: "Вернуться к работе от своего имени",
    en: "Switch back to your own account",
    de: "Zum eigenen Benutzer zurückkehren",
  },
};

const BROWSER_LOCALE = { ru: "ru-RU", en: "en-US", de: "de-DE" };

export async function run() {
  const { server, baseUrl } = await startStubServer({
    "/api/tasks": [RUNNING_TASK],
  });
  const browser = await launch();
  const failures = [];
  try {
    for (const locale of ["ru", "en", "de"]) {
      const page = await browser.newPage({
        viewport: { width: 1100, height: 700 },
        locale: BROWSER_LOCALE[locale],
      });
      const errors = [];
      page.on("pageerror", (e) => errors.push("pageerror: " + e.message));
      await page.goto(baseUrl, { waitUntil: "networkidle" });
      await page.waitForTimeout(300);

      const applied = await page.evaluate(() => document.documentElement.lang);
      if (applied !== locale) {
        failures.push(`[${locale}] document lang expected "${locale}", got "${applied}" — locale detection broken`);
      }
      for (const [selector, byLocale] of Object.entries(EXPECTED)) {
        // data-i18n-title now renders through the styled bubble (data-tooltip)
        // rather than the native title, which never shows on touch.
        const title = await page.evaluate(
          (sel) => document.querySelector(sel)?.getAttribute("data-tooltip") ?? null,
          selector,
        );
        if (title !== byLocale[locale]) {
          failures.push(`[${locale}] ${selector} tooltip expected "${byLocale[locale]}", got "${title}"`);
        }
      }
      failures.push(...errors.map((e) => `[${locale}] ${e}`));
      if (locale === "ru") await screenshot(page, "tooltip-i18n-ru");
      await page.close();
    }
  } finally {
    await browser.close();
    server.close();
  }
  return failures;
}
