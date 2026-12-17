// record/media.js — the recording page's media element and its transcript.
// ES module. It uses the classic scripts' globals (api, apiStatus,
// apiErrorText, buildPath) and the shared VtsPlayerCore, which
// all exist by the time a module runs.
import { readDeepLink } from "./deeplink.js";
import { speakerClass, speakersKey } from "./side.js";
import { taskUnfinished } from "./task-state.js";

// A task archived or canceled takes the media off the page whatever files
// are left (a canceled task's media file is still on disk): the page shows
// the recording without media, as it does when the event arrives.
const MEDIA_GONE_STATUSES = new Set(["archived", "canceled"]);

export function mediaAvailable(ctx) {
  if (!ctx.recording.has_media) return false;
  // An archived recording's media is removed (vts-6ybt), whatever a stale
  // has_media says.
  if (ctx.recording.archived_at) return false;
  return !(ctx.task && MEDIA_GONE_STATUSES.has(String(ctx.task.status || "")));
}

// The element for the file /media serves: the server names its kind
// (media_kind), since the source URL often has no extension to go by (a
// YouTube or podcast page) and is not the file served anyway (vts-1fta).
export function mediaKind(recording) {
  return recording && recording.media_kind === "audio" ? "audio" : "video";
}

// Mount the media into `slotEl` and the transcript into the transcript panel,
// once per page; ctx = {recording, task, speakers, ...}. A block's label takes
// its speaker's colour (record/side.js). Returns
//   player              the VtsPlayerCore instance now in use (a getter: it
//                       is replaced when media appears)
//   setMediaAvailable   false: the media went away (archived, deleted); the
//                       transcript stays readable but no longer seeks.
//                       true: media appeared (a running task downloaded it);
//                       the element and a new player are mounted
//   loadTranscript      (re)reads the transcript and renders it
//   appendStreaming     adds a part of the transcript as it is recognised,
//                       shown as plain text until the transcript has blocks
export function mountMedia(ctx, slotEl) {
  const view = document.getElementById("view-record");
  const box = slotEl.querySelector(".record-media");
  const panel = document.getElementById("record-panel-transcript");
  const toggleRow = document.getElementById("record-autoscroll");
  const toggle = document.getElementById("record-autoscroll-toggle");
  const note = document.getElementById("record-media-unavailable");
  const recordingId = () => encodeURIComponent(ctx.recording.id);

  let media = null;
  let observer = null;
  let player = null;
  // What the transcript shows now, so a new player can show it again.
  let shownBlocks = [];

  function makeMediaElement() {
    const kind = mediaKind(ctx.recording);
    const el = document.createElement(kind);
    el.controls = true;
    // Enough to seek to a cited moment; never autoplay: arriving at someone's
    // recording should not start sound the reader did not ask for.
    el.preload = "metadata";
    el.src = buildPath(`/api/recordings/${recordingId()}/media`);
    box.classList.toggle("is-audio", kind === "audio");
    box.replaceChildren(el);
    return el;
  }

  function makePlayer() {
    return VtsPlayerCore.create({
      container: panel,
      media,
      autoscrollToggle: media ? toggle : null,
      labelClass: (label, block) => speakerClass(ctx.speakers, block),
    });
  }

  // Once the media's place scrolls out of view it follows as a mini-player
  // (CSS puts it at the bottom on a desktop, at the top on a phone). The slot
  // keeps its height meanwhile: if it collapsed, the page would jump and the
  // slot would come straight back into view.
  function setMini(on) {
    if (on === box.classList.contains("is-mini")) return;
    slotEl.style.minHeight = on ? `${slotEl.offsetHeight}px` : "";
    box.classList.toggle("is-mini", on);
    view?.classList.toggle("record-has-mini", on || box.classList.contains("is-audio"));
  }

  function watchScroll() {
    if (box.classList.contains("is-audio")) view?.classList.add("record-has-mini");
    if (typeof IntersectionObserver !== "function") return;
    observer = new IntersectionObserver((entries) => {
      const entry = entries[entries.length - 1];
      // Only "scrolled past": a slot below the fold is not yet left behind.
      setMini(!entry.isIntersecting && entry.boundingClientRect.top < 0);
    });
    observer.observe(slotEl);
  }

  // A task not finished yet may not have produced its media: no "no longer
  // available" for media that is still to come.
  const mediaStillComing = () => taskUnfinished(ctx);

  function showUnavailable() {
    if (media) {
      media.removeEventListener("error", showUnavailable);
      player.detachMedia();
      media.pause();
      media.remove();
      media = null;
    }
    observer?.disconnect();
    observer = null;
    setMini(false);
    box.classList.remove("is-audio");
    view?.classList.remove("record-has-mini");
    slotEl.hidden = true;
    toggleRow.hidden = true;
    // An archived recording's note (record/header.js) already says why.
    note.hidden = mediaStillComing() || Boolean(ctx.recording.archived_at);
  }

  function showMedia() {
    media.addEventListener("error", showUnavailable);
    slotEl.hidden = false;
    toggleRow.hidden = false;
    note.hidden = true;
    watchScroll();
  }

  if (mediaAvailable(ctx)) media = makeMediaElement();
  player = makePlayer();
  if (media) showMedia();
  else showUnavailable();

  // The player core cannot take a media element once made without one, so
  // media that appears gets a new player: the old list goes, the new one
  // shows the same transcript, scrolled where the reader had it, with the
  // cited sentence marked again.
  function remount() {
    const oldList = panel.querySelector(".transcript");
    const top = oldList ? oldList.scrollTop : 0;
    oldList?.remove();
    media = makeMediaElement();
    player = makePlayer();
    showMedia();
    if (shownBlocks.length) player.render(shownBlocks);
    const target = readDeepLink(window.location);
    if (target.seconds !== null || target.cue !== null) player.showCited(target);
    const list = panel.querySelector(".transcript");
    if (list) list.scrollTop = top;
  }

  // Only a change remounts: media that failed to load is not retried on
  // every re-read that still says the recording has media.
  let available = mediaAvailable(ctx);
  function setMediaAvailable(next) {
    const now = Boolean(next);
    if (!now) showUnavailable();
    else if (!available && !media) remount();
    available = now;
  }

  // The transcript as it is recognised, before it has blocks: plain text in
  // the panel, gone once the transcript renders.
  function streamingPre(create) {
    let pre = panel.querySelector(".record-streaming");
    if (!pre && create) {
      pre = document.createElement("pre");
      pre.className = "record-pre record-streaming";
      panel.appendChild(pre);
    }
    return pre;
  }

  function appendStreaming(text) {
    const part = String(text || "");
    if (shownBlocks.length || !part) return;
    const pre = streamingPre(true);
    pre.textContent += (pre.textContent ? " " : "") + part;
    panel.querySelector(".record-appears-after")?.setAttribute("hidden", "");
  }

  // The deep link is applied once, after the first load: showCited() seeks
  // and scrolls, and the core remembers the target, so sentences that arrive
  // later are marked (and scrolled to once); a later render only restores
  // the mark.
  let citedShown = false;
  let generation = 0;
  let shownJson = null;
  const loadError = panel.querySelector(".record-transcript-error");
  function showLoadError(text) {
    loadError.textContent = text;
    loadError.hidden = !text;
  }

  async function loadTranscript() {
    const mine = ++generation;
    let data;
    try {
      data = await api(`/api/recordings/${recordingId()}/entries`);
    } catch (err) {
      console.warn("transcript failed to load", err);
      // A 404 is a transcript not assembled yet (a running task), not a
      // failure; anything else is said in the panel, over what it showed.
      if (mine !== generation) return;
      const missing = apiStatus(err) === 404;
      showLoadError(missing ? "" : apiErrorText(err));
      // A rerun that recognises the speech again starts without a transcript
      // (spec decision 19): the previous version's goes from the page, and
      // the same text, restored when the run fails, is drawn again.
      if (missing && !ctx.recording.has_transcript && shownJson !== null) {
        shownJson = null;
        shownBlocks = [];
        // The player keeps a transcript on an empty render: the list is
        // emptied here, and the next render fills it again.
        panel.querySelector(".transcript")?.replaceChildren();
      }
      return;
    }
    // A newer load started meanwhile: its answer is the one to show.
    if (mine !== generation) return;
    showLoadError("");
    const blocks = data && Array.isArray(data.blocks) ? data.blocks : [];
    // An unchanged transcript is left as it is: a render repaints the list
    // under the reader. The speakers' colours count as part of it: a voice
    // marked as noise repaints.
    const json = JSON.stringify(blocks) + "\u0000" + speakersKey(ctx.speakers);
    if (json !== shownJson) {
      shownJson = json;
      if (blocks.length) shownBlocks = blocks;
      player.render(blocks);
    }
    if (shownBlocks.length) streamingPre(false)?.remove();
    if (!citedShown) {
      citedShown = true;
      const target = readDeepLink(window.location);
      if (target.seconds !== null || target.cue !== null) player.showCited(target);
    }
  }

  return {
    get player() {
      return player;
    },
    setMediaAvailable,
    loadTranscript,
    appendStreaming,
    hasMedia: () => Boolean(media),
  };
}
