// The vendor prompt reads in the interface language, not as its stored English
// name (vts-561w).
//
// Since vts-kujy the vendor prompt is the user's own row (source:"user",
// is_system:true) created with the name "Summary". promptDisplayName() only
// translated source:"system" refs, so a Russian UI said "Summary" in the prompt
// picker and the prompt manager while task tabs, resolved through the
// historical {source:"system", id:"summary"} ref, said "Сводка".
//
// Three things are pinned:
//   1. the untouched vendor row is shown translated, in the picker and the
//      manager list;
//   2. a name the user typed for it is theirs and is shown as typed;
//   3. saving the vendor prompt from the editor without touching the name does
//      NOT store the translation — the row keeps "Summary", otherwise it would
//      stay "Сводка" after switching to English.
import { startStubServer, launch, dialogOpen, clickReal, settled, openFromHeaderMenu, openTaskSettings } from "../harness.mjs";

export const name = "vendor-prompt-name-locale";

const SYSTEM_ID = "11111111-1111-1111-1111-111111111111";
const USER_ID = "22222222-2222-2222-2222-222222222222";

const prompts = (vendorName) => [
  { source: "user", id: SYSTEM_ID, name: vendorName, editable: true, is_system: true },
  { source: "user", id: USER_ID, name: "Мемо", editable: true, is_system: false },
];

async function openRu(browser, baseUrl) {
  const page = await browser.newPage({ viewport: { width: 1200, height: 900 } });
  const errors = [];
  page.on("pageerror", (e) => errors.push("pageerror: " + e.message));
  await page.goto(baseUrl, { waitUntil: "networkidle" });
  await page.evaluate(() => localStorage.setItem("vts_locale", "ru"));
  await page.reload({ waitUntil: "networkidle" });
  await page.waitForFunction(() => document.documentElement.lang === "ru", null, { timeout: 5000 });
  await settled(page);
  await openTaskSettings(page);
  return { page, errors };
}

const pickerName = (page, id) =>
  page.$eval(
    `#prompt-select .prompt-select-popover input[data-id="${id}"]`,
    (el) => (el.closest("label")?.querySelector(".prompt-name")?.textContent || "").trim()
  );

const managerName = (page, id) =>
  page.$eval(
    `#prompts-list .mgr-item[data-prompt-id="${id}"] .mgr-item-name`,
    (el) => (el.textContent || "").trim()
  );

async function checkVendorName(browser, vendorName, expected, failures) {
  const { server, baseUrl } = await startStubServer({
    "/api/prompts": prompts(vendorName),
    [`/api/prompts/${SYSTEM_ID}`]: {
      source: "user",
      id: SYSTEM_ID,
      name: vendorName,
      system_prompt: "Vendor text",
      editable: true,
      is_system: true,
    },
  });
  try {
    const { page, errors } = await openRu(browser, baseUrl);
    const patches = [];
    await page.route("**/api/prompts/*", async (route) => {
      const req = route.request();
      if (req.method() === "PATCH") {
        patches.push(JSON.parse(req.postData() || "{}"));
        await route.fulfill({ status: 200, contentType: "application/json", body: "{}" });
        return;
      }
      await route.continue();
    });

    await clickReal(page, "#prompt-select .prompt-select-toggle");
    await settled(page);
    const inPicker = await pickerName(page, SYSTEM_ID);
    if (inPicker !== expected) {
      failures.push(`vendor named ${JSON.stringify(vendorName)}: picker shows ${JSON.stringify(inPicker)}, expected ${JSON.stringify(expected)}`);
    }
    const userRow = await pickerName(page, USER_ID);
    if (userRow !== "Мемо") failures.push(`user prompt shows ${JSON.stringify(userRow)}, expected "Мемо"`);
    await page.keyboard.press("Escape");
    await settled(page);

    await openFromHeaderMenu(page, "#prompts-btn");
    if (!(await dialogOpen(page, "prompts-dialog"))) {
      failures.push("prompts dialog did not open");
      return;
    }
    const inManager = await managerName(page, SYSTEM_ID);
    if (inManager !== expected) {
      failures.push(`vendor named ${JSON.stringify(vendorName)}: manager list shows ${JSON.stringify(inManager)}, expected ${JSON.stringify(expected)}`);
    }

    await clickReal(page, `#prompts-list .mgr-item[data-prompt-id="${SYSTEM_ID}"]`);
    await page.waitForFunction((want) => document.getElementById("prompt-edit-id")?.value === want, SYSTEM_ID);
    await settled(page);
    const inEditor = await page.inputValue("#prompt-name-input");
    if (inEditor !== expected) {
      failures.push(`vendor named ${JSON.stringify(vendorName)}: editor name field reads ${JSON.stringify(inEditor)}, expected ${JSON.stringify(expected)}`);
    }

    // Save without touching the name: the stored name must not change.
    await clickReal(page, "#prompt-submit-btn");
    await page.waitForFunction(() => true, null, { timeout: 100 }).catch(() => {});
    for (let i = 0; i < 40 && patches.length === 0; i++) await page.waitForTimeout(50);
    if (patches.length !== 1) {
      failures.push(`vendor named ${JSON.stringify(vendorName)}: expected one PATCH on save, got ${patches.length}`);
    } else if (patches[0].name !== vendorName) {
      failures.push(`vendor named ${JSON.stringify(vendorName)}: save PATCHed name ${JSON.stringify(patches[0].name)}, expected the stored ${JSON.stringify(vendorName)}`);
    }

    failures.push(...errors);
    await page.close();
  } finally {
    server.close();
  }
}

export async function run() {
  const browser = await launch();
  const failures = [];
  try {
    await checkVendorName(browser, "Summary", "Сводка", failures);
    await checkVendorName(browser, "Мой итог", "Мой итог", failures);
  } finally {
    await browser.close();
  }
  return failures;
}
