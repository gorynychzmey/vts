// A tag name holds 64 characters as the server counts them, by code point
// (vts-1qvg). The inputs counted UTF-16 units, in which an emoji is two: a
// tag of more than 32 emoji, made through MCP, could not be added in the
// new-task form, and one could not be typed anywhere.
//
//  - the form's field: such a tag is added from the suggestions and by typing;
//    a longer text is cut at 64, and typing into a full name leaves its end;
//  - the "Manage tags" dialog: such a name can be created and renamed to.
import { startStubServer, launch, openPage, openTaskSettings, openFromHeaderMenu } from "../harness.mjs";

export const name = "tags-length-in-characters";

const FORTY = "🎧".repeat(40);
const OTHER = "🎬".repeat(40);

export async function run() {
  const failures = [];
  const { server, baseUrl } = await startStubServer({ "/api/tags": [{ id: "t1", name: FORTY, count: 1 }] });
  const browser = await launch();
  const say = (text) => `${[...text].length} characters (${[...new Set(text)].join("")})`;
  try {
    const { page, errors } = await openPage(browser, baseUrl, { width: 1100, height: 900 });
    page.setDefaultTimeout(5000);
    const sent = [];
    page.on("request", (r) => {
      if (r.method() !== "GET" && new URL(r.url()).pathname.startsWith("/api/tags")) sent.push(`${r.method()} ${r.postDataJSON()?.name}`);
    });
    await openTaskSettings(page);

    const input = "#task-tags-field .tag-field-input";
    const chipsAre = async (label, want) => {
      const read = () => [...document.querySelectorAll("#task-tags-field .tag-chip-label")].map((el) => el.textContent);
      const ok = await page.waitForFunction(
        (w) => JSON.stringify([...document.querySelectorAll("#task-tags-field .tag-chip-label")].map((el) => el.textContent)) === w,
        JSON.stringify(want), { timeout: 3000 },
      ).then(() => true, () => false);
      if (!ok) failures.push(`${label}: the chips are ${JSON.stringify((await page.evaluate(read)).map(say))}, expected ${JSON.stringify(want.map(say))}`);
    };
    // As a paste or an emoji picker puts it in; fill() would pass maxlength by.
    const enter = async (text) => {
      await page.focus(input);
      await page.keyboard.insertText(text);
    };

    await page.click(input);
    await page.click("#task-tags-field .tag-suggestion");
    await chipsAre("a suggested tag of 40 emoji", [FORTY]);
    await enter(OTHER);
    await page.keyboard.press("Enter");
    await chipsAre("a typed tag of 40 emoji", [FORTY, OTHER]);
    await enter("🎵".repeat(70));
    await page.keyboard.press("Enter");
    await chipsAre("70 emoji", [FORTY, OTHER, "🎵".repeat(64)]);

    const full = "a".repeat(63) + "z";
    await page.fill(input, full);
    await page.evaluate((s) => document.querySelector(s).setSelectionRange(1, 1), input);
    await page.keyboard.type("b");
    const typed = await page.inputValue(input);
    if (typed !== full) failures.push(`typing into a full name made it ${JSON.stringify(typed)}`);
    await page.fill(input, "");
    await page.keyboard.press("Escape");

    await openFromHeaderMenu(page, "#tags-btn");
    const field = async (label, selector, want) => {
      await page.focus(selector);
      await page.evaluate((s) => document.querySelector(s).select(), selector);
      await page.keyboard.insertText(OTHER);
      const request = page.waitForRequest((r) => r.method() !== "GET" && r.url().includes("/api/tags"), { timeout: 3000 }).catch(() => null);
      await page.keyboard.press("Enter");
      await request;
      const got = sent.pop() || "";
      if (got !== want) failures.push(`${label}: sent ${JSON.stringify(got.split(" ")[0])} with ${say(got.split(" ")[1] || "")}, expected ${say(OTHER)}`);
    };
    await field("creating a tag of 40 emoji", "#tag-create-input", `POST ${OTHER}`);
    await page.click("#tags-dialog .tag-row-rename");
    await field("renaming to 40 emoji", "#tags-dialog .tag-row-input", `PATCH ${OTHER}`);
    if (errors.length) failures.push("JS errors: " + JSON.stringify(errors));
  } catch (err) {
    failures.push(`threw: ${err.message.split("\n")[0]}`);
  } finally {
    await browser.close();
    server.close();
  }
  return failures;
}
