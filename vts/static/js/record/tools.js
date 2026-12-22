// record/tools.js — "Copy" and "Save" for the open result tab: the transcript,
// the clean text, the summary and every prompt result; not Speakers or About
// processing.
// ES module. It uses the classic scripts' globals (t, showToast,
// copyTextToClipboard, downloadTextFile, shareFileName), all defined by the
// time a module runs.
//
// The text is what Share sends for that tab: it is read through the same share
// source (record/actions.js recordShareSource), the same address and the same
// file name, so there is one way to get a tab's text. Safari and Firefox take
// the click's permission back after an awaited request, so Copy hands the
// clipboard a ClipboardItem holding a PROMISE of the text, written inside the
// click; without ClipboardItem it waits for the text and uses the plain
// fallback. Both buttons are disabled while the tab has no result (the panel
// says when it will appear). During a rerun the tab's state is the page's.
import { recordShareSource } from "./actions.js";

const RESULT_KINDS = new Set(["transcript", "redacted", "summary", "prompt"]);

class TextNotLoaded extends Error {}

// Mount into `rowEl` (#record-tab-tools); ctx = {recording, tabs, ...}.
// Returns refresh(): show the buttons the open tab allows now.
export function mountTabTools(ctx, rowEl) {
  const copyBtn = rowEl.querySelector('[data-tool="copy"]');
  const saveBtn = rowEl.querySelector('[data-tool="save"]');
  let busy = false;

  function openOption() {
    const open = ctx.tabs && ctx.tabs.current();
    if (!open || !RESULT_KINDS.has(open.kind) || !open.ready || ctx.deleted) return null;
    const source = recordShareSource(ctx);
    const option = source.options.find((one) => one.tab === open.name && !one.view);
    return option ? { source, option } : null;
  }

  function refresh() {
    const open = ctx.tabs && ctx.tabs.current();
    const shown = Boolean(open) && RESULT_KINDS.has(open.kind);
    rowEl.hidden = !shown;
    if (shown) rowEl.dataset.kind = open.kind;
    else delete rowEl.dataset.kind;
    const off = !openOption();
    copyBtn.disabled = off;
    saveBtn.disabled = off;
  }

  // The text of the tab, or a rejection when it could not be read (the share
  // source answers an empty text for a failed read).
  function readText(picked) {
    return picked.source.loadText(picked.option).then((text) => {
      if (!text) throw new TextNotLoaded();
      return text;
    });
  }

  async function copy() {
    const picked = openOption();
    if (!picked || busy) return;
    busy = true;
    try {
      const loading = readText(picked);
      let written = false;
      if (window.ClipboardItem && navigator.clipboard && navigator.clipboard.write && window.isSecureContext) {
        try {
          const blob = loading.then((text) => new Blob([text], { type: "text/plain" }));
          await navigator.clipboard.write([new ClipboardItem({ "text/plain": blob })]);
          written = true;
        } catch (err) {
          if (err instanceof TextNotLoaded) throw err;
          console.warn("writing the clipboard with a pending item failed", err);
        }
      }
      if (!written) written = Boolean(await copyTextToClipboard(await loading));
      if (!written) throw new Error("the clipboard refused the text");
      showToast(t("record.tool.copied"));
    } catch (err) {
      console.warn("copying the tab failed", err);
      showToast(t(err instanceof TextNotLoaded ? "record.tool.load_failed" : "record.tool.copy_failed"));
    } finally {
      busy = false;
    }
  }

  async function save() {
    const picked = openOption();
    if (!picked || busy) return;
    busy = true;
    try {
      const text = await readText(picked);
      downloadTextFile(shareFileName(picked.source.fileBase, picked.option), text);
    } catch (err) {
      console.warn("saving the tab failed", err);
      showToast(t("record.tool.load_failed"));
    } finally {
      busy = false;
    }
  }

  copyBtn.addEventListener("click", () => void copy());
  saveBtn.addEventListener("click", () => void save());
  refresh();
  return { refresh };
}
