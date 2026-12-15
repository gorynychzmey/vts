// The recording page's media and transcript (vts-0ze3), ported from
// player-behaviour (the server-rendered /player page):
//
//  1. Clicking a sentence seeks there and plays; Enter and Space seek too.
//     Picking a sentence (click, Enter, Space, a touch tap) keeps
//     autoscroll on; ArrowDown in the transcript turns it off.
//  2. Playback highlights exactly one sentence, visibly, and moves with it.
//  3. Autoscroll starts on and follows playback; a manual scroll of the
//     transcript switches it off (playback then leaves the scroll alone);
//     ticking it again brings the playing sentence back.
//     A wheel gesture during the page's own (in-flight) autoscroll still
//     switches it off.
//  4. Media that fails to load: the media goes, the "unavailable" note shows,
//     the transcript stays, and a click does not start the removed media.
//  5. The autoscroll label follows the language chosen in the app.
//  6. A .wav source plays in <audio> as a compact bar fixed at the bottom on
//     a desktop; on a phone it goes to the top once its place scrolls away.
//     The element follows the served file's kind (media_kind), not the
//     source URL: a page URL whose download is audio plays in <audio> as
//     that bar, a video file in <video> (vts-1fta).
//  7. The page opened normally does not start playback on its own.
//  8. After the event stream reconnects the page reads the transcript again;
//     an unchanged one is left as it was (scroll, highlight, autoscroll).
//
// What player-behaviour checked through server events (another task's
// transcript_updated, a live rebuild, deleted / archived / canceled status)
// belongs to the page's live updates and is not checked here.
import { launch } from "../harness.mjs";
import { startRecordServer, openRecordPage, waitUntil } from "../record-stub.mjs";
import { silentWav, recording, recordApi, answerLookup } from "../record-media-fixture.mjs";

export const name = "record-transcript";

const REC_ID = "0d0d0d0d-1111-4222-8333-000000000001";
const VIDEO_ID = "0d0d0d0d-1111-4222-8333-000000000002";
const AUDIO_PAGE_ID = "0d0d0d0d-1111-4222-8333-000000000003";

// 20 blocks x 2 sentences, one sentence every 2 s: cue N starts at 2N seconds.
// Several times taller than the transcript box, so a manual scroll from the
// bottom cannot reach the top.
function blocks() {
  const out = [];
  for (let b = 0; b < 20; b++) {
    const sentences = [];
    for (let s = 0; s < 2; s++) {
      const n = b * 2 + s;
      sentences.push({ start: n * 2, end: n * 2 + 2, text: `sentence ${n}` });
    }
    out.push({ label: `Speaker ${b % 2 + 1}`, sentences });
  }
  return out;
}

export async function run() {
  const failures = [];
  const fail = (msg) => failures.push(msg);
  const wav = silentWav(90);
  const stub = await startRecordServer({
    api: recordApi(
      [
        recording(REC_ID),
        recording(VIDEO_ID, { source_url: "http://x/watch", media_kind: "video" }),
        // An audio-only download of a page URL (a podcast, a YouTube
        // audio): no extension to go by, and the served file is audio.
        recording(AUDIO_PAGE_ID, { source_url: "https://www.youtube.com/watch?v=abc", media_kind: "audio" }),
      ],
      { [REC_ID]: blocks(), [VIDEO_ID]: blocks(), [AUDIO_PAGE_ID]: blocks() },
    ),
    media: {
      [`/api/recordings/${REC_ID}/media`]: wav, [`/api/recordings/${VIDEO_ID}/media`]: wav,
      [`/api/recordings/${AUDIO_PAGE_ID}/media`]: wav,
    },
    onRequest: (req, res, { path }) => answerLookup(res, path),
  });
  const browser = await launch();

  // `allowMissing`: the media-error case points the element at a 404 on purpose.
  async function open(url = `/r/${REC_ID}`, { locale, viewport, allowMissing = false } = {}) {
    const init = locale ? `localStorage.setItem("vts_locale", ${JSON.stringify(locale)})` : undefined;
    const { page, errors } = await openRecordPage(browser, stub.baseUrl + url, {
      viewport, init, allowStatus: (p, s) => allowMissing && s === 404 && p === "/missing.wav",
    });
    const ready = await page.waitForFunction(() => {
      const m = document.querySelector("#record-media-slot audio");
      return m && m.readyState >= 1 && document.querySelectorAll(".cue").length === 40;
    }, null, { timeout: 8000 }).then(() => true, () => false);
    if (!ready) fail(`${url}: the audio and the 40 sentences never came up`);
    return { page, errors };
  }

  const audio = "#record-media-slot audio";
  const currentTime = (page) => page.evaluate((s) => document.querySelector(s).currentTime, audio);
  const isPaused = (page) => page.evaluate((s) => document.querySelector(s).paused, audio);
  const activeCue = (page) => page.evaluate(() => {
    const all = document.querySelectorAll(".cue.active");
    return all.length === 1 ? all[0].getAttribute("data-cue") : `${all.length} active cues`;
  });
  // Pause only once play() has resolved: pausing a pending play() rejects its
  // promise, which the core swallows; waiting keeps the next check honest.
  async function stopPlayback(page) {
    await page.evaluate((s) => new Promise((resolve) => {
      const m = document.querySelector(s);
      const done = () => { m.pause(); resolve(); };
      if (m.paused) { resolve(); return; }
      m.addEventListener("playing", done, { once: true });
      setTimeout(done, 2000);
    }), audio);
  }
  const seekTo = (page, seconds) =>
    page.evaluate(([s, t]) => { document.querySelector(s).currentTime = t; }, [audio, seconds]);
  async function waitActive(page, cue) {
    await page.waitForFunction((c) => {
      const all = document.querySelectorAll(".cue.active");
      return all.length === 1 && all[0].getAttribute("data-cue") === c;
    }, cue, { timeout: 3000 }).catch(() => {});
  }
  // The cue lies fully inside the transcript box's visible area.
  const cueInView = (page, cue) => page.evaluate((c) => {
    const box = document.querySelector(".transcript").getBoundingClientRect();
    const el = document.querySelector(`.cue[data-cue="${c}"]`).getBoundingClientRect();
    return el.top >= box.top - 1 && el.bottom <= box.bottom + 1;
  }, cue);
  async function waitScrollSettled(page) {
    let last = -1;
    for (let i = 0; i < 40; i++) {
      const top = await page.evaluate(() => document.querySelector(".transcript").scrollTop);
      if (top === last) return top;
      last = top;
      await page.waitForTimeout(50);
    }
    return last;
  }
  const toggleChecked = (page) => page.evaluate(() => document.getElementById("record-autoscroll-toggle").checked);
  const pageErrors = (errors) => errors.filter((e) => !e.includes("/missing.wav"));

  try {
    // ---- 1. click and keyboard seek; 7. no playback on arrival ----
    {
      const { page, errors } = await open();
      if (!(await isPaused(page))) fail("the page started playback on its own");
      const autoplay = await page.evaluate((s) => document.querySelector(s).autoplay, audio);
      if (autoplay) fail("the media element has autoplay set");
      await page.click('.cue[data-cue="10"]');
      await page.waitForFunction((s) => !document.querySelector(s).paused, audio, { timeout: 3000 }).catch(() => {});
      const t = await currentTime(page);
      if (Math.abs(t - 20) > 0.5) fail(`click on cue 10 (starts 20 s): currentTime=${t}`);
      if (await isPaused(page)) fail("click on a cue did not start playback");
      await stopPlayback(page);

      await page.focus('.cue[data-cue="5"]');
      await page.keyboard.press("Enter");
      let k = await currentTime(page);
      if (Math.abs(k - 10) > 0.5) fail(`Enter on cue 5 (starts 10 s): currentTime=${k}`);
      await stopPlayback(page);
      await page.focus('.cue[data-cue="7"]');
      await page.keyboard.press(" ");
      k = await currentTime(page);
      if (Math.abs(k - 14) > 0.5) fail(`Space on cue 7 (starts 14 s): currentTime=${k}`);
      await stopPlayback(page);
      if (errors.length) fail(`click/keyboard: ${errors.join("; ")}`);
      await page.close();
    }

    // ---- 1b. picking a sentence keeps autoscroll; scroll keys turn it off ----
    {
      const { page, errors } = await open();
      await page.click('.cue[data-cue="10"]');
      await stopPlayback(page);
      if (!(await toggleChecked(page))) fail("a click on a sentence switched autoscroll off");
      await page.focus('.cue[data-cue="5"]');
      await page.keyboard.press("Enter");
      await stopPlayback(page);
      if (!(await toggleChecked(page))) fail("Enter on a sentence switched autoscroll off");
      await page.focus('.cue[data-cue="7"]');
      await page.keyboard.press(" ");
      await stopPlayback(page);
      if (!(await toggleChecked(page))) fail("Space on a sentence switched autoscroll off");
      await page.keyboard.press("ArrowDown");
      await page.waitForTimeout(100);
      if (await toggleChecked(page)) fail("ArrowDown in the transcript should switch autoscroll off");
      if (errors.length) fail(`pick keeps autoscroll: ${errors.join("; ")}`);
      await page.close();
    }
    {
      // A tap on a touch screen is a pick too, not a scroll.
      const page = await browser.newPage({ viewport: { width: 390, height: 700 }, hasTouch: true, isMobile: true });
      const errors = [];
      page.on("pageerror", (e) => errors.push("pageerror: " + e.message));
      await page.goto(`${stub.baseUrl}/r/${REC_ID}`, { waitUntil: "load" });
      await page.waitForFunction(() => {
        const m = document.querySelector("#record-media-slot audio");
        return m && m.readyState >= 1 && document.querySelectorAll(".cue").length === 40;
      }, null, { timeout: 8000 }).catch(() => fail("touch: the audio and the 40 sentences never came up"));
      await page.locator('.cue[data-cue="6"]').tap({ timeout: 3000 });
      await page.waitForFunction((s) => Math.abs(document.querySelector(s).currentTime - 12) < 0.5, audio, { timeout: 3000 })
        .catch(() => {});
      const t = await currentTime(page);
      await stopPlayback(page);
      if (Math.abs(t - 12) > 0.5) fail(`touch: a tap on cue 6 (starts 12 s) did not seek: currentTime=${t}`);
      if (!(await toggleChecked(page))) fail("touch: a tap on a sentence switched autoscroll off");
      if (errors.length) fail(`touch: ${errors.join("; ")}`);
      await page.close();
    }

    // ---- 2. highlight follows playback; exactly one active cue ----
    {
      const { page, errors } = await open();
      await page.evaluate(() => { document.getElementById("record-autoscroll-toggle").checked = false; });
      await seekTo(page, 31);
      await waitActive(page, "15");
      let a = await activeCue(page);
      if (a !== "15") fail(`at 31 s the active cue should be 15 (starts 30 s), got ${a}`);
      await seekTo(page, 7);
      await waitActive(page, "3");
      a = await activeCue(page);
      if (a !== "3") fail(`seeking back to 7 s should move the highlight to cue 3, got ${a}`);
      const bg = await page.evaluate(() => {
        const el = document.querySelector(".cue.active");
        return el ? getComputedStyle(el).backgroundColor : null;
      });
      if (!bg || bg === "rgba(0, 0, 0, 0)") fail(`the active cue has no visible highlight (${bg})`);
      if (errors.length) fail(`highlight: ${errors.join("; ")}`);
      await page.close();
    }

    // ---- 3. autoscroll: follows, pauses on a manual scroll, resumes ----
    {
      const { page, errors } = await open();
      if (!(await toggleChecked(page))) fail("autoscroll should start enabled");
      await seekTo(page, 78);
      await waitActive(page, "39");
      await waitScrollSettled(page);
      if (!(await cueInView(page, "39"))) fail("with autoscroll on, the playing cue 39 was not scrolled into view");
      // Following playback is the page's own scroll, however long it runs.
      if (!(await toggleChecked(page))) fail("autoscroll switched itself off while following playback to cue 39");

      // A real wheel gesture over the box, after our own smooth scroll settled.
      await page.waitForTimeout(200);
      const box = await page.locator(".transcript").boundingBox();
      await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2);
      await page.mouse.wheel(0, -200);
      await page.waitForFunction(() => !document.getElementById("record-autoscroll-toggle").checked, null, { timeout: 2000 })
        .catch(() => {});
      if (await toggleChecked(page)) fail("a manual scroll of the transcript should switch autoscroll off");

      const before = await waitScrollSettled(page);
      await seekTo(page, 0);
      await waitActive(page, "0");
      const after = await waitScrollSettled(page);
      if (after !== before) fail(`with autoscroll off, playback moved the transcript (${before} -> ${after})`);
      if (await cueInView(page, "0")) fail("with autoscroll off, cue 0 should still be out of view");

      await page.click("#record-autoscroll-toggle");
      await waitScrollSettled(page);
      if (!(await cueInView(page, "0"))) fail("re-enabling autoscroll should bring the playing cue 0 back into view");
      if (errors.length) fail(`autoscroll: ${errors.join("; ")}`);
      await page.close();
    }

    // ---- 8. the stream reconnects: the page re-reads, the reader is left alone ----
    {
      const { page, errors } = await open();
      await seekTo(page, 78);
      await waitActive(page, "39");
      const settled = await waitScrollSettled(page);
      await page.evaluate(() => { window.__firstRender = document.querySelector(".cue"); });
      const entriesAsked = () => stub.requests.filter((u) => u.split("?")[0] === `/api/recordings/${REC_ID}/entries`).length;
      const asked = entriesAsked();
      stub.dropEvents();
      const reread = await waitUntil(() => entriesAsked() > asked, 8000);
      if (!reread) fail("reconnect: the page did not read the transcript again");
      await page.waitForTimeout(400);
      const state = await page.evaluate(() => ({
        same: document.querySelector(".cue") === window.__firstRender,
        top: document.querySelector(".transcript").scrollTop,
        active: document.querySelector(".cue.active")?.getAttribute("data-cue") ?? null,
      }));
      const expected = { same: true, top: settled, active: "39" };
      if (JSON.stringify(state) !== JSON.stringify(expected)) {
        fail(`reconnect: an unchanged transcript should be left as it was, expected ${JSON.stringify(expected)}, got ${JSON.stringify(state)}`);
      }
      // The page's own re-read is not the reader scrolling.
      if (!(await toggleChecked(page))) fail("reconnect: autoscroll was switched off by the page's own re-read");
      if (errors.length) fail(`reconnect: ${errors.join("; ")}`);
      await page.close();
    }

    // ---- 3b. a wheel during the page's own scroll still turns autoscroll off ----
    {
      const { page, errors } = await open();
      const box = await page.locator(".transcript").boundingBox();
      await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2);
      // Start a long autoscroll, then scroll by hand while it is in flight.
      await seekTo(page, 78);
      await page.waitForFunction(() => document.querySelector(".transcript").scrollTop > 0, null, { timeout: 2000 })
        .catch(() => {});
      for (let i = 0; i < 6; i++) {
        await page.mouse.wheel(0, -120);
        await page.waitForTimeout(30);
      }
      await page.waitForTimeout(300);
      if (await toggleChecked(page)) fail("a wheel gesture during an in-flight autoscroll should switch autoscroll off");
      if (errors.length) fail(`wheel during autoscroll: ${errors.join("; ")}`);
      await page.close();
    }

    // ---- 4. media that fails to load ----
    {
      const { page, errors } = await open(`/r/${REC_ID}`, { allowMissing: true });
      await page.evaluate((s) => {
        window.__removedMedia = document.querySelector(s);
        window.__removedMedia.src = "/missing.wav";
      }, audio);
      await page.waitForFunction(() => {
        const note = document.getElementById("record-media-unavailable");
        return note && !note.hidden;
      }, null, { timeout: 3000 }).catch(() => {});
      const state = await page.evaluate(() => {
        const note = document.getElementById("record-media-unavailable");
        return {
          note: note && !note.hidden && note.getClientRects().length > 0 ? note.textContent.trim() : null,
          media: !!document.querySelector("#view-record audio, #view-record video"),
          cues: document.querySelectorAll(".cue").length,
          toggle: !document.getElementById("record-autoscroll").hidden,
        };
      });
      const expected = { note: "This media is no longer available.", media: false, cues: 40, toggle: false };
      if (JSON.stringify(state) !== JSON.stringify(expected)) {
        fail(`media error: expected ${JSON.stringify(expected)}, got ${JSON.stringify(state)}`);
      }
      if (state.cues) {
        await page.locator('.cue[data-cue="3"]').click({ timeout: 2000 });
        // A negative check: give a play() the click might have started a
        // bounded moment to show, and fail only if it does.
        const played = await page.waitForFunction(
          () => window.__removedMedia && !window.__removedMedia.paused, null, { timeout: 1000 },
        ).then(() => true, () => false);
        if (played) fail("media error: clicking a sentence started the removed media");
      }
      if (pageErrors(errors).length) fail(`media error: ${pageErrors(errors).join("; ")}`);
      await page.close();
    }

    // ---- 5. the autoscroll label follows the app's language ----
    {
      const { page, errors } = await open(`/r/${REC_ID}`, { locale: "ru" });
      const label = await page.evaluate(() => document.querySelector("#record-autoscroll span")?.textContent.trim() ?? null);
      if (label !== "Автопрокрутка") fail(`with vts_locale=ru the autoscroll label is ${JSON.stringify(label)}`);
      if (errors.length) fail(`locale: ${errors.join("; ")}`);
      await page.close();
    }

    // ---- 6. audio: a compact bar, bottom on a desktop, top on a phone ----
    const barPlace = (page) => page.evaluate(() => {
      const box = document.querySelector(".record-media");
      const r = box.getBoundingClientRect();
      return {
        mini: box.classList.contains("is-mini"),
        position: getComputedStyle(box).position,
        top: Math.round(r.top),
        bottomGap: Math.round(window.innerHeight - r.bottom),
      };
    });
    {
      const { page, errors } = await open(`/r/${REC_ID}`, { viewport: { width: 1100, height: 700 } });
      const place = await barPlace(page);
      if (place.position !== "fixed" || place.bottomGap < 0 || place.bottomGap > 24) {
        fail(`desktop audio: expected a bar fixed at the bottom from the start, got ${JSON.stringify(place)}`);
      }
      if (errors.length) fail(`desktop bar: ${errors.join("; ")}`);
      await page.close();
    }
    {
      const { page, errors } = await open(`/r/${REC_ID}`, { viewport: { width: 390, height: 600 } });
      const before = await barPlace(page);
      if (before.mini || before.position === "fixed") {
        fail(`phone audio: before scrolling the bar should sit in the page, got ${JSON.stringify(before)}`);
      }
      // The transcript and the tab strip under the media make a phone page
      // tall enough for the media to scroll away on its own.
      const scrolled = await page.evaluate(() => {
        window.scrollTo(0, document.documentElement.scrollHeight);
        return window.scrollY;
      });
      await page.waitForFunction(() => document.querySelector(".record-media").classList.contains("is-mini"), null,
        { timeout: 2000 }).catch(() => {});
      const after = await barPlace(page);
      if (!after.mini || after.position !== "fixed" || after.top !== 0) {
        fail(`phone audio: scrolled by ${scrolled}px, expected the bar fixed at the top, got ${JSON.stringify(after)}`);
      }
      await page.evaluate(() => window.scrollTo(0, 0));
      await page.waitForFunction(() => !document.querySelector(".record-media").classList.contains("is-mini"), null,
        { timeout: 2000 }).catch(() => {});
      const back = await barPlace(page);
      if (back.mini) fail(`phone audio: scrolled back to the top, the bar should return to its place, got ${JSON.stringify(back)}`);
      if (errors.length) fail(`phone bar: ${errors.join("; ")}`);
      await page.close();
    }
    {
      // A video on a desktop: in the page first, a mini-player at the bottom
      // once its place scrolls away.
      const { page, errors } = await openRecordPage(browser, `${stub.baseUrl}/r/${VIDEO_ID}`);
      await page.waitForFunction(() => document.querySelectorAll(".cue").length === 40, null, { timeout: 8000 }).catch(() => {});
      const before = await barPlace(page);
      if (before.mini || before.position === "fixed") fail(`desktop video: before scrolling it should sit in the page, got ${JSON.stringify(before)}`);
      await page.evaluate(() => {
        // The transcript scrolls in its own box, so on a desktop the page is
        // not tall enough for the video to scroll away; stand in for more
        // content under it.
        const filler = document.createElement("div");
        filler.style.height = "1200px";
        document.getElementById("view-record").appendChild(filler);
        window.scrollTo(0, document.documentElement.scrollHeight);
      });
      await page.waitForFunction(() => document.querySelector(".record-media").classList.contains("is-mini"), null,
        { timeout: 2000 }).catch(() => {});
      const after = await barPlace(page);
      if (!after.mini || after.position !== "fixed" || after.bottomGap !== 12) {
        fail(`desktop video: expected a mini-player fixed 12px above the bottom, got ${JSON.stringify(after)}`);
      }
      if (errors.length) fail(`desktop video: ${errors.join("; ")}`);
      await page.close();
    }
    {
      const { page, errors } = await openRecordPage(browser, `${stub.baseUrl}/r/${VIDEO_ID}`);
      const tag = await page.waitForSelector("#record-media-slot video, #record-media-slot audio", { timeout: 8000 })
        .then((el) => el.evaluate((e) => e.tagName), () => null);
      if (tag !== "VIDEO") fail(`a video file should play in <video>, got ${tag}`);
      if (errors.length) fail(`video: ${errors.join("; ")}`);
      await page.close();
    }
    {
      const { page, errors } = await openRecordPage(browser, `${stub.baseUrl}/r/${AUDIO_PAGE_ID}`);
      const got = await page.waitForSelector("#record-media-slot video, #record-media-slot audio", { timeout: 8000 })
        .then((el) => el.evaluate((e) => ({ tag: e.tagName, bar: e.parentElement.classList.contains("is-audio") })), () => null);
      if (JSON.stringify(got) !== JSON.stringify({ tag: "AUDIO", bar: true })) {
        fail(`an audio file from a page URL should play in <audio> as the compact bar, got ${JSON.stringify(got)}`);
      }
      if (errors.length) fail(`audio from a page URL: ${errors.join("; ")}`);
      await page.close();
    }
  } finally {
    await browser.close();
    stub.close();
  }
  return failures;
}
