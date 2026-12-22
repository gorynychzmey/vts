// task-tabs.js — tab-strip scroll hints, prompt-result tab names, clipboard, sharing a result as a file, the version check.
// Classic script: shares the global scope with the files index.html loads before it.

// The name a saved or shared result gets: "<recording title> - <tab>.<ext>"
// (vts-r00m), acceptable to Windows, macOS and Android. Letters of any script
// stay. The limit is in bytes, as Android's file systems count (255), with
// room left for the folder path Windows counts too and for a " (1)".
const FILE_NAME_MAX_BYTES = 180;
const FILE_TAB_MAX_BYTES = 60;
// Windows keeps these for devices, with or without an extension.
const FILE_RESERVED = /^(con|prn|aux|nul|com[0-9¹²³]|lpt[0-9¹²³])(\.|$)/i;

function utf8Length(text) {
  return new TextEncoder().encode(text).length;
}

function trimFileNamePart(text) {
  return text.replace(/^[\s.]+|[\s.]+$/g, "");
}

function safeFileNamePart(text, maxBytes) {
  const clean = String(text || "")
    .normalize("NFC")
    // Direction marks can make "exe.txt" read as another name.
    .replace(/[\u200E\u200F\u202A-\u202E\u2066-\u2069\uFEFF]/g, "")
    .replace(/\s+/g, " ")
    .replace(/[\p{Cc}\p{Cs}]/gu, "")
    .replace(/[/\\|]/g, "-")
    .replace(/[<>:"?*]/g, " ")
    .replace(/ +/g, " ");
  let cut = "";
  // By code points: a character is never left in half.
  for (const char of trimFileNamePart(clean)) {
    if (utf8Length(cut + char) > maxBytes) break;
    cut += char;
  }
  return trimFileNamePart(cut);
}

function resultFileName(title, tabLabel, ext) {
  const tab = safeFileNamePart(tabLabel, FILE_TAB_MAX_BYTES);
  // A recording without a title is named by its address: the site is enough.
  const plain = String(title || "").replace(/^\s*https?:\/\/(www\.)?/i, "");
  const head = safeFileNamePart(plain, FILE_NAME_MAX_BYTES - utf8Length(tab) - 3);
  const stem = [head, tab].filter(Boolean).join(" - ") || "result";
  return `${FILE_RESERVED.test(stem) ? "_" : ""}${stem}.${ext}`;
}

function downloadTextFile(fileName, text) {
  const blob = new Blob([text], { type: "text/plain;charset=utf-8" });
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement("a");
  anchor.href = url;
  anchor.download = fileName;
  document.body.appendChild(anchor);
  anchor.click();
  anchor.remove();
  URL.revokeObjectURL(url);
}

async function copyTextToClipboard(text) {
  if (!text) {
    return false;
  }
  if (navigator.clipboard && window.isSecureContext) {
    await navigator.clipboard.writeText(text);
    return true;
  }
  const textarea = document.createElement("textarea");
  textarea.value = text;
  textarea.style.position = "fixed";
  textarea.style.left = "-9999px";
  document.body.appendChild(textarea);
  textarea.focus();
  textarea.select();
  const ok = typeof document.execCommand === "function" ? document.execCommand("copy") : false;
  textarea.remove();
  return ok;
}

// Flag which sides of the tab strip have content scrolled out of view, so CSS
// can fade that edge. Without it a strip that overflows just looks truncated —
// nothing indicates it can be scrolled (Diana, on mobile; it applies to a
// desktop strip with many prompt tabs too).
function updateTabsScrollHints(tabsBar) {
  if (!tabsBar) {
    return;
  }
  // 1px of slack: scrollWidth/clientWidth are integers but the used widths are
  // fractional, so an unscrollable strip can report a 0.5px difference.
  const max = tabsBar.scrollWidth - tabsBar.clientWidth;
  const left = tabsBar.scrollLeft;
  tabsBar.dataset.scrollStart = left > 1 ? "1" : "0";
  tabsBar.dataset.scrollEnd = max - left > 1 ? "1" : "0";
}

// Bound once per strip. ResizeObserver covers the cases a scroll listener misses:
// the strip being shown, the window resizing, and a prompt tab being added.
function bindTabsScrollHints(tabsBar) {
  if (!tabsBar || tabsBar._scrollHintsBound) {
    return;
  }
  tabsBar._scrollHintsBound = true;
  tabsBar.addEventListener("scroll", () => updateTabsScrollHints(tabsBar), { passive: true });
  if (typeof ResizeObserver === "function") {
    const ro = new ResizeObserver(() => updateTabsScrollHints(tabsBar));
    ro.observe(tabsBar);
  }
  updateTabsScrollHints(tabsBar);
}

// A prompt ref -> the tab name used in `data-tab`, the panel's CSS class and
// the download filename. Tabs are addressed as `.tab-content.<name>` and
// `[data-tab="<name>"]`, so the name has to survive both a CSS class selector
// and an attribute selector: user prompt ids are UUIDs and system ids are
// slugs, but neither is guaranteed class-safe, so anything outside [a-z0-9_-]
// is escaped rather than trusted.
function promptTabName(ref) {
  const source = String(ref && ref.source ? ref.source : "");
  const id = String(ref && ref.id ? ref.id : "");
  const safe = `${source}-${id}`.replace(/[^a-zA-Z0-9_-]/g, "_");
  return `prompt_${safe}`;
}

function isPromptTabName(tabName) {
  return String(tabName || "").startsWith("prompt_");
}

// ---------------------------------------------------------------------------
// Sharing a result (vts-qv6l / VOS-127).
//
// The dialog asks ONE question — which artifact — and then hands that artifact
// to the OS share sheet as a FILE. There is deliberately no "via Telegram /
// WhatsApp / mail" choice: navigator.share({files}) opens the system sheet
// where the user picks the app, and the web link forms those services expose
// (t.me/share/url, wa.me, mailto:) carry text in a URL and cannot take a file at
// all. Transcripts measured 83-159 KB on prod, far past what a URL survives, so
// sharing text was not an option to begin with.

function shareOptionKey(option) {
  return option.view ? `${option.tab}:${option.view}` : option.tab;
}

// Whether this browser can hand a File to the system share sheet. Checked with
// a real File because canShare({files}) is narrower than share() itself — a
// browser can support sharing text and still refuse files.
function canShareFiles() {
  if (typeof navigator === "undefined" || typeof navigator.share !== "function") {
    return false;
  }
  if (typeof navigator.canShare !== "function") {
    return false;
  }
  try {
    const probe = new File(["x"], "probe.txt", { type: "text/plain" });
    return navigator.canShare({ files: [probe] });
  } catch {
    return false;
  }
}

// The summary and prompt results are markdown; the texts are plain.
function shareFileName(fileBase, option) {
  let ext = "txt";
  if (option.view === "subtitles") ext = "vtt";
  else if (option.tab === "summary" || isPromptTabName(option.tab)) ext = "md";
  return resultFileName(fileBase, option.fileLabel || option.label, ext);
}

function shareMimeType(fileName) {
  if (fileName.endsWith(".vtt")) {
    return "text/vtt";
  }
  if (fileName.endsWith(".md")) {
    return "text/markdown";
  }
  return "text/plain";
}

// Share the chosen artifact as a file, falling back to a download where the
// browser cannot. Returns "shared" | "downloaded" | "" (nothing to share).
async function shareTabArtifact(source, option, preparedText = null) {
  // Content is normally prepared while the dialog is open. Keeping all
  // asynchronous loading before the final click means navigator.share() is
  // invoked immediately inside that click's transient user activation.
  const text = preparedText === null
    ? String((await source.loadText(option)) || "")
    : preparedText;
  if (!text) {
    return "";
  }
  const fileName = shareFileName(source.fileBase, option);
  const type = shareMimeType(fileName);
  if (canShareFiles()) {
    try {
      const file = new File([text], fileName, { type });
      // Re-check with the real file: canShareFiles() probes with a tiny stub,
      // and a browser may still refuse this one (size or type).
      if (navigator.canShare({ files: [file] })) {
        await navigator.share({ files: [file], title: fileName });
        return "shared";
      }
    } catch (err) {
      // AbortError means the user dismissed the sheet — that is a completed
      // interaction, not a failure to fall back from.
      if (err && err.name === "AbortError") {
        return "shared";
      }
    }
  }
  downloadTextFile(fileName, text);
  return "downloaded";
}

function forceReloadToVersion(version) {
  const target = new URL("/", window.location.origin);
  target.searchParams.set("v", version);
  target.searchParams.set("ts", String(Date.now()));
  window.location.replace(target.toString());
}

async function checkServerVersion() {
  try {
    const response = await fetch(`/api/version?ts=${Date.now()}`, {
      method: "GET",
      cache: "no-store"
    });
    if (!response.ok) {
      return;
    }
    const payload = await response.json();
    const serverVersion = String(payload.version || "");
    setVersionLabel(serverVersion || BUILD_VERSION);
    if (serverVersion && serverVersion !== BUILD_VERSION) {
      forceReloadToVersion(serverVersion);
    }
  } catch {
    // Ignore transient network errors.
  }
}

