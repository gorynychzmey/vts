// Player core shared by the SPA recording page and the MCP
// Apps player view (vts-vtma.1). It renders the two-level transcript and wires it to a media
// element: click and keyboard seek, the playing-line highlight, autoscroll and
// its pause on a manual scroll, and positioning on a cited moment.
//
// It knows nothing about where its data comes from — no fetch, no SSE, no URL,
// no i18n. Each page brings those through a thin adapter and hands the core
// blocks in the shape `load_recording_player_blocks()` returns:
//   [{label?: string, sentences: [{start: number, end?: number, text: string}, ...]}, ...]
//
// It is the ONLY renderer of the transcript. There used to be two (Python on
// first paint, JS on a live rebuild), and they disagreed on which sentences to
// skip, so a rebuild could renumber `data-cue` under a deep link.
var VtsPlayerCore = (function() {
  function timecode(start) {
    var s = Math.max(0, Math.floor(Number(start) || 0));
    var hh = Math.floor(s / 3600), mm = Math.floor((s % 3600) / 60), ss = s % 60;
    return hh
      ? hh + ":" + String(mm).padStart(2, "0") + ":" + String(ss).padStart(2, "0")
      : mm + ":" + String(ss).padStart(2, "0");
  }

  // A sentence is shown only with a usable start and some text: a cue that
  // cannot seek, or has nothing to click on, must not take a number either.
  function usableSentences(block) {
    var out = [];
    var list = (block && block.sentences) || [];
    for (var i = 0; i < list.length; i++) {
      var start = parseFloat(list[i] && list[i].start);
      var text = String((list[i] && list[i].text) || "").trim();
      // The end, when there is one, tells a citation in a pause from one
      // inside the sentence (citedCueAt).
      var end = parseFloat(list[i] && list[i].end);
      if (!isNaN(start) && text) out.push({ start: start, end: isNaN(end) ? null : end, text: text });
    }
    return out;
  }

  // opts:
  //   container        element the transcript list is appended to
  //   media            the video or audio element, or null for a transcript
  //                    without media
  //   autoscrollToggle checkbox driving autoscroll, or null (always follows)
  //   onSelect         optional; called with {start, text, cue} when the user
  //                    picks a sentence (click or keyboard)
  //   labelClass       optional; (label, block) -> extra class names for a
  //                    block's label (the recording page colours speakers);
  //                    without it the label is exactly .block-label
  function create(opts) {
    var container = opts.container;
    var media = opts.media || null;
    var autoToggle = opts.autoscrollToggle || null;
    var onSelect = typeof opts.onSelect === "function" ? opts.onSelect : null;
    var labelClass = typeof opts.labelClass === "function" ? opts.labelClass : null;
    var list = null;
    var active = null;
    var programmaticScroll = false;
    var programmaticScrollTimer = null;
    var programmaticScrollEnds = 0; // hard cap, ms timestamp
    // The cited moment survives a re-render: a transcript that arrives or
    // grows after the link was followed (a live rebuild on the recording page, the next
    // page in the MCP view) must still show the passage the link named.
    var cited = null;        // {cue, seconds} as last asked for
    var citedPlaced = false; // its sentence has been found and scrolled to

    function cues() {
      return list ? list.querySelectorAll(".cue") : [];
    }

    // How long our own scroll may last at most, however long its events go
    // on: past it, scroll events are the reader's again.
    var PROGRAMMATIC_SCROLL_CAP_MS = 1000;

    function endProgrammaticScroll() {
      if (programmaticScrollTimer) clearTimeout(programmaticScrollTimer);
      programmaticScrollTimer = null;
      programmaticScroll = false;
    }

    // Our scroll is over once its events have stopped for a moment. A smooth
    // scroll across a long transcript runs for several hundred milliseconds,
    // so a fixed delay from its start would end too early and take the rest
    // of the animation for the reader's gesture. Capped, so a gesture that
    // keeps the events coming cannot stretch it.
    function settleProgrammaticScroll() {
      if (programmaticScrollTimer) clearTimeout(programmaticScrollTimer);
      var left = programmaticScrollEnds - Date.now();
      if (left <= 0) { endProgrammaticScroll(); return; }
      programmaticScrollTimer = setTimeout(endProgrammaticScroll, Math.min(150, left));
    }

    // `reveal`: a citation being followed, which must land on its sentence
    // wherever the list sits on the page, so the page scrolls too. Playback
    // and the autoscroll toggle scroll the list alone.
    function scrollCueToCenter(cue, reveal) {
      if (!cue || !list) return;
      // Mark this scroll as ours so the scroll listener doesn't treat the
      // smooth-scroll's own events as a user gesture.
      programmaticScroll = true;
      programmaticScrollEnds = Date.now() + PROGRAMMATIC_SCROLL_CAP_MS;
      settleProgrammaticScroll();
      if (reveal) {
        cue.scrollIntoView({ block: "center", behavior: "smooth" });
        return;
      }
      // Only the list scrolls: scrollIntoView would scroll every scrollable
      // ancestor too, dragging the whole page (or the host around an
      // embedded view) to each new sentence while the reader looks at the
      // video above, and a page scroll does not switch autoscroll off
      // (vts-s7ah). The sentence's place in the list's content, centred.
      var listBox = list.getBoundingClientRect();
      var cueBox = cue.getBoundingClientRect();
      var top = list.scrollTop + (cueBox.top - listBox.top) - (list.clientHeight - cueBox.height) / 2;
      list.scrollTo({ top: Math.max(0, top), behavior: "smooth" });
    }

    // The reader took over: autoscroll off, whatever our own scroll is doing.
    function readerScrolls() {
      endProgrammaticScroll();
      if (autoToggle && autoToggle.checked) autoToggle.checked = false;
    }

    // Keys that scroll the list. Enter and Space on a sentence pick it
    // instead, so Space counts only on the list itself.
    var SCROLL_KEYS = { ArrowUp: 1, ArrowDown: 1, PageUp: 1, PageDown: 1, Home: 1, End: 1 };

    function autoscrollOn() {
      return !autoToggle || autoToggle.checked;
    }

    function seek(start, play) {
      if (!media || isNaN(start)) return;
      media.currentTime = start;
      if (play) {
        var p = media.play();
        // A refused play() (autoplay policy, a pause that overtook it) is not
        // an error worth surfacing: the seek happened, the user can press play.
        if (p && p.catch) p.catch(function() {});
      }
    }

    function buildCue(sentence, index) {
      var span = document.createElement("span");
      span.className = "cue";
      span.setAttribute("data-start", String(sentence.start));
      if (typeof sentence.end === "number" && !isNaN(sentence.end)) {
        span.setAttribute("data-end", String(sentence.end));
      }
      span.setAttribute("data-cue", String(index));
      span.setAttribute("role", "button");
      span.setAttribute("tabindex", "0");
      span.title = timecode(sentence.start);
      span.textContent = sentence.text;
      var pick = function() {
        seek(sentence.start, true);
        if (onSelect) onSelect({ start: sentence.start, text: sentence.text, cue: index });
      };
      span.addEventListener("click", pick);
      span.addEventListener("keydown", function(e) {
        if (e.key === "Enter" || e.key === " ") { e.preventDefault(); pick(); }
      });
      return span;
    }

    function ensureList() {
      if (list) return list;
      list = document.createElement("ol");
      list.className = "transcript";
      list.addEventListener("scroll", function() {
        // Our own smooth-scroll fires scroll events too; ignore those, and
        // keep ignoring until they stop (or the cap is reached).
        if (programmaticScroll) { settleProgrammaticScroll(); return; }
        // A genuine user scroll turns autoscroll off.
        readerScrolls();
      });
      // What only a reader does turns autoscroll off at once, even while our
      // own scroll is in flight: its scroll events alone cannot be told apart.
      list.addEventListener("wheel", readerScrolls, { passive: true });
      // A drag, not a touch: a tap on a sentence is a pick.
      list.addEventListener("touchmove", readerScrolls, { passive: true });
      // A press on the list itself is its scrollbar; one on a sentence is a pick.
      list.addEventListener("pointerdown", function(e) {
        if (e.target === list) readerScrolls();
      });
      list.addEventListener("keydown", function(e) {
        if (SCROLL_KEYS[e.key] || (e.key === " " && e.target === list)) readerScrolls();
      });
      container.appendChild(list);
      return list;
    }

    var nextIndex = 0;

    function appendBlocks(ol, blocks) {
      blocks.forEach(function(block) {
        var sentences = usableSentences(block);
        if (!sentences.length) return;
        var li = document.createElement("li");
        li.className = "block";
        var label = String((block && block.label) || "").trim();
        if (label) {
          var lab = document.createElement("div");
          lab.className = "block-label";
          var extra = labelClass ? String(labelClass(label, block) || "").trim() : "";
          if (extra) lab.className += " " + extra;
          lab.textContent = label;
          li.appendChild(lab);
        }
        var body = document.createElement("p");
        body.className = "block-body";
        sentences.forEach(function(sentence, i) {
          if (i) body.appendChild(document.createTextNode(" "));
          body.appendChild(buildCue(sentence, nextIndex++));
        });
        li.appendChild(body);
        ol.appendChild(li);
      });
      // No highlight here: the next timeupdate sets it. Highlighting on render
      // would also autoscroll, jumping the page on first load.
      if (cited) placeCited(!citedPlaced);
    }

    // Replace the transcript. Cues are numbered across the WHOLE transcript,
    // from 0 on every render: `data-cue` is what a deep link addresses, so it
    // names a sentence in the recording, not in its block or in a render.
    // An empty `blocks` leaves the current transcript in place.
    // A re-render is not the reader's scroll: emptying the list clamps its
    // scroll position, and the scroll event that follows would switch
    // autoscroll off. So the render counts as our own scroll, and the list
    // goes back to where the reader had it.
    function render(blocks) {
      if (!Array.isArray(blocks) || !blocks.length) return;
      var ol = ensureList();
      var top = ol.scrollTop;
      programmaticScroll = true;
      programmaticScrollEnds = Date.now() + PROGRAMMATIC_SCROLL_CAP_MS;
      settleProgrammaticScroll();
      var citedWaiting = Boolean(cited) && !citedPlaced;
      ol.innerHTML = "";
      active = null;
      nextIndex = 0;
      appendBlocks(ol, blocks);
      // Unless this render is the one that found the cited sentence and is
      // scrolling to it.
      if (!(citedWaiting && citedPlaced)) ol.scrollTop = top;
    }

    // Add the next part of a transcript that arrives in pages, numbering on
    // from where the last part stopped. What is already shown is left alone,
    // so the reader's scroll position and marks survive.
    function append(blocks) {
      if (!Array.isArray(blocks) || !blocks.length) return;
      appendBlocks(ensureList(), blocks);
    }

    // The last cue starting at or before `seconds`: the sentence a moment in
    // the recording belongs to.
    function cueAt(seconds) {
      var all = cues(), found = null;
      for (var i = 0; i < all.length; i++) {
        var start = parseFloat(all[i].getAttribute("data-start"));
        if (!isNaN(start) && start <= seconds + 0.001) found = all[i];
        else break;
      }
      return found;
    }

    // The sentence a cited moment names. A search hit starts where its turn
    // starts, often in the pause before the turn's first sentence: the last
    // sentence starting before it has already ended there, so the citation
    // is the next one, the hit's own (vts-f7cz). A moment before the first
    // sentence names the first. Playback keeps cueAt: what plays in a pause
    // is still the sentence before it.
    function citedCueAt(seconds) {
      var all = cues();
      var found = cueAt(seconds);
      if (!found) return all.length ? all[0] : null;
      var end = parseFloat(found.getAttribute("data-end"));
      if (isNaN(end) || end > seconds) return found;
      var at = Array.prototype.indexOf.call(all, found);
      return at >= 0 && at + 1 < all.length ? all[at + 1] : found;
    }

    function highlight() {
      if (!media) return;
      var current = cueAt(media.currentTime);
      if (current === active) return;
      if (active) active.classList.remove("active");
      if (current) current.classList.add("active");
      active = current;
      if (current && autoscrollOn()) scrollCueToCenter(current);
    }

    if (media) media.addEventListener("timeupdate", highlight);

    if (autoToggle) {
      autoToggle.addEventListener("change", function() {
        // Re-enabling brings the current sentence back into view.
        if (autoToggle.checked && active) scrollCueToCenter(active);
      });
    }

    // "cited" is deliberately NOT "active": they mean different things and can
    // sit on different sentences at once — one is what a link pointed at, the
    // other is what is playing now.
    function markCited(cue) {
      var previous = list && list.querySelector(".cue.cited");
      if (previous) previous.classList.remove("cited");
      if (cue) cue.classList.add("cited");
    }

    // The sentence a cited target names, and the moment to seek to.
    function resolveCited(target) {
      var seconds = typeof target.seconds === "number" && !isNaN(target.seconds)
        ? Math.max(0, target.seconds) : null;
      var cue = null;
      if (target.cue !== null && target.cue !== undefined && target.cue !== "" && list) {
        cue = list.querySelector('.cue[data-cue="' + String(target.cue).replace(/["\\]/g, "") + '"]');
        if (cue && seconds === null) {
          var cueStart = parseFloat(cue.getAttribute("data-start"));
          if (!isNaN(cueStart)) seconds = cueStart;
        }
      }
      if (cue === null && seconds !== null) cue = citedCueAt(seconds);
      return { cue: cue, seconds: seconds };
    }

    // Mark the cited sentence; on first placement also scroll to it. Later
    // re-renders only restore the mark, so a growing transcript does not keep
    // yanking the reader back.
    function placeCited(scroll) {
      var found = resolveCited(cited);
      markCited(found.cue);
      if (found.cue) {
        if (scroll) scrollCueToCenter(found.cue, true);
        citedPlaced = true;
      }
    }

    // Arrive at a cited moment: mark the sentence, scroll it into view, and
    // seek the media there WITHOUT playing — arriving at someone's recording
    // should not start sound the reader did not ask for.
    //   target.cue      sentence index (wins: a time can drift on re-render)
    //   target.seconds  a moment in the recording
    // Remembered, so a transcript rendered later still lands on it.
    function showCited(target) {
      if (!target) return;
      var found = resolveCited(target);
      if (found.cue === null && found.seconds === null
          && (target.cue === null || target.cue === undefined || target.cue === "")) return;
      cited = { cue: target.cue, seconds: target.seconds };
      citedPlaced = false;
      placeCited(true);
      var seconds = found.seconds;
      if (seconds === null && typeof target.seconds === "number" && !isNaN(target.seconds)) {
        seconds = Math.max(0, target.seconds);
      }
      if (media && seconds !== null) {
        var go = function() { try { media.currentTime = seconds; } catch (e) {} };
        if (media.readyState > 0) go();
        else media.addEventListener("loadedmetadata", go, { once: true });
      }
    }

    // The media went away (archived, canceled, failed to load) while the
    // transcript stays: sentences remain readable and citable, but no longer
    // seek or play — and no longer follow a media element that is gone.
    function detachMedia() {
      if (!media) return;
      media.removeEventListener("timeupdate", highlight);
      media = null;
      if (active) active.classList.remove("active");
      active = null;
    }

    return {
      render: render, append: append, showCited: showCited, cueAt: cueAt,
      detachMedia: detachMedia,
    };
  }

  return { create: create, timecode: timecode };
})();
