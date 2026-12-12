// record/media.js — the recording page's media element and its transcript.
// ES module. It uses the classic scripts' globals (api, buildPath) and the
// shared VtsPlayerCore, which all exist by the time a module runs.
import { readDeepLink } from "./deeplink.js";
import { speakerClass, speakersKey } from "./side.js";

// What the server's media_kind() calls audio; anything else (or no extension
// at all, as a page URL has) plays in a <video>.
const AUDIO_EXTENSIONS = new Set(["m4a", "mp3", "wav", "ogg", "opus", "flac", "aac"]);

export function mediaKind(sourceUrl) {
  const path = String(sourceUrl || "").split(/[?#]/)[0];
  const m = /\.([a-z0-9]+)$/i.exec(path);
  return m && AUDIO_EXTENSIONS.has(m[1].toLowerCase()) ? "audio" : "video";
}

// Mount the media into `slotEl` and the transcript into the transcript panel,
// once per page; ctx = {recording, speakers, ...}. A block's label takes its
// speaker's colour (record/side.js). Returns
//   player              the VtsPlayerCore instance
//   setMediaAvailable   false: the media went away (archived, deleted); the
//                       transcript stays readable but no longer seeks
//   loadTranscript      (re)reads the transcript and renders it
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
  if (ctx.recording.has_media) {
    const kind = mediaKind(ctx.recording.source_url);
    media = document.createElement(kind);
    media.controls = true;
    // Enough to seek to a cited moment; never autoplay: arriving at someone's
    // recording should not start sound the reader did not ask for.
    media.preload = "metadata";
    media.src = buildPath(`/api/recordings/${recordingId()}/media`);
    box.classList.toggle("is-audio", kind === "audio");
    box.replaceChildren(media);
  }

  const player = VtsPlayerCore.create({
    container: panel,
    media,
    autoscrollToggle: media ? toggle : null,
    labelClass: (label, block) => speakerClass(ctx.speakers, block),
  });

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
    note.hidden = false;
  }

  if (media) {
    media.addEventListener("error", showUnavailable);
    slotEl.hidden = false;
    toggleRow.hidden = false;
    note.hidden = true;
    watchScroll();
  } else {
    showUnavailable();
  }

  // The player core cannot take a media element back once detached, so only
  // the "gone" direction does anything.
  function setMediaAvailable(available) {
    if (!available) showUnavailable();
  }

  // The deep link is applied once, after the first load: showCited() seeks
  // and scrolls, and the core remembers the target, so sentences that arrive
  // later are marked (and scrolled to once); a later render only restores
  // the mark.
  let citedShown = false;
  let generation = 0;
  let shownJson = null;
  async function loadTranscript() {
    const mine = ++generation;
    let data;
    try {
      data = await api(`/api/recordings/${recordingId()}/entries`);
    } catch (err) {
      console.warn("transcript failed to load", err);
      return;
    }
    // A newer load started meanwhile: its answer is the one to show.
    if (mine !== generation) return;
    const blocks = data && Array.isArray(data.blocks) ? data.blocks : [];
    // An unchanged transcript is left as it is. A render empties the list, so
    // the box's scroll position clamps, and the core takes that scroll for
    // the reader's and switches autoscroll off; the highlight goes too. The
    // speakers' colours count as part of it: a voice marked as noise repaints.
    const json = JSON.stringify(blocks) + "\u0000" + speakersKey(ctx.speakers);
    if (json !== shownJson) {
      shownJson = json;
      player.render(blocks);
    }
    if (!citedShown) {
      citedShown = true;
      const target = readDeepLink(window.location);
      if (target.seconds !== null || target.cue !== null) player.showCited(target);
    }
  }

  return { player, setMediaAvailable, loadTranscript };
}
