// A stub server for the recording page (/r/{id}) and for scenarios that push
// live events. Unlike startStubServer() in harness.mjs it:
//   - holds /api/events open, so a scenario can push events into it (a stub
//     answering /api/events with JSON makes the page reconnect every 2 s and
//     reload on its own, which hides a missing live update);
//   - answers an unknown API GET with 404 JSON instead of {}, so a scenario
//     sees the page's fallback path rather than an empty success;
//   - logs every request (path and query), so a scenario can assert what the
//     page asked for — and what it did not.
import http from "node:http";
import fs from "node:fs";
import path from "node:path";
import { STATIC_DIR, DEFAULT_API } from "./harness.mjs";

const CT = {
  ".html": "text/html", ".js": "application/javascript", ".css": "text/css",
  ".json": "application/json", ".svg": "image/svg+xml",
  ".webmanifest": "application/manifest+json",
  ".woff2": "font/woff2", ".woff": "font/woff", ".png": "image/png",
  ".mp3": "audio/mpeg", ".m4a": "audio/mp4", ".ogg": "audio/ogg", ".opus": "audio/ogg",
  ".wav": "audio/wav", ".mp4": "video/mp4", ".webm": "video/webm",
};
const BINARY = new Set([".woff2", ".woff", ".png"]);

// Serve a media buffer, honouring a single Range request: a media element
// seeks with ranges, and a server that ignores them makes it unseekable.
function serveMedia(req, res, filePath, buf) {
  res.setHeader("Content-Type", CT[path.extname(filePath)] || "application/octet-stream");
  res.setHeader("Accept-Ranges", "bytes");
  const m = /^bytes=(\d*)-(\d*)$/.exec(req.headers.range || "");
  if (!m) {
    res.setHeader("Content-Length", buf.length);
    res.end(buf);
    return;
  }
  const start = m[1] ? Number(m[1]) : Math.max(0, buf.length - Number(m[2]));
  const end = m[1] && m[2] ? Math.min(Number(m[2]), buf.length - 1) : buf.length - 1;
  if (start > end || start >= buf.length) {
    res.statusCode = 416;
    res.setHeader("Content-Range", `bytes */${buf.length}`);
    res.end();
    return;
  }
  res.statusCode = 206;
  res.setHeader("Content-Range", `bytes ${start}-${end}/${buf.length}`);
  res.setHeader("Content-Length", end - start + 1);
  res.end(buf.subarray(start, end + 1));
}

// api: { "/api/path": json } for GETs, merged over DEFAULT_API (who the user
//   is, the version, prompts), which every view loads.
// media: { "/path": Buffer } served with Range support.
// onRequest(req, res, { path, query }): called first for every request;
//   return true (or a Promise of true) when it answered the request itself —
//   a write call, a delayed response, an error status.
// Any other write call (non-GET) gets 200 {"status":"ok"}.
export async function startRecordServer({ api = {}, media = {}, onRequest } = {}) {
  const routes = { ...DEFAULT_API, ...api };
  const requests = [];
  const streams = new Set();
  let eventConnections = 0;

  const server = http.createServer(async (req, res) => {
    requests.push(req.url);
    const [urlPath, query = ""] = req.url.split("?");
    if (onRequest && (await onRequest(req, res, { path: urlPath, query }))) return;

    if (urlPath === "/api/events") {
      res.writeHead(200, { "Content-Type": "text/event-stream", "Cache-Control": "no-cache", Connection: "keep-alive" });
      res.write(": connected\n\n");
      streams.add(res);
      eventConnections += 1;
      req.on("close", () => streams.delete(res));
      return;
    }
    if (urlPath in media) {
      serveMedia(req, res, urlPath, media[urlPath]);
      return;
    }
    if (urlPath.startsWith("/api/")) {
      res.setHeader("Content-Type", "application/json");
      if (req.method !== "GET") {
        res.end(JSON.stringify({ status: "ok" }));
        return;
      }
      if (urlPath in routes) {
        res.end(JSON.stringify(routes[urlPath]));
        return;
      }
      res.statusCode = 404;
      res.end(JSON.stringify({ detail: "Not Found" }));
      return;
    }
    // The recording page is the same shell, as the server serves it.
    const f = urlPath === "/" || urlPath.startsWith("/r/") ? "/index.html" : urlPath.replace("/static/", "/");
    const fp = path.join(STATIC_DIR, f);
    if (!fp.startsWith(STATIC_DIR) || !fs.existsSync(fp)) {
      res.statusCode = 404;
      res.end("nf");
      return;
    }
    const ext = path.extname(fp);
    res.setHeader("Content-Type", CT[ext] || "text/plain");
    if (BINARY.has(ext)) {
      res.end(fs.readFileSync(fp));
      return;
    }
    let body = fs.readFileSync(fp).toString();
    if (f === "/index.html") body = body.replaceAll("__VTS_VERSION__", "verify");
    res.end(body);
  });
  await new Promise((r) => server.listen(0, r));

  return {
    server,
    baseUrl: `http://localhost:${server.address().port}`,
    requests,
    // Send one server event: `data` is the whole JSON payload of the frame
    // (for task events: { task_id, data: {...} }). False when no stream is open.
    push(type, data) {
      if (!streams.size) return false;
      for (const res of streams) res.write(`event: ${type}\ndata: ${JSON.stringify(data)}\n\n`);
      return true;
    },
    // End every open event stream from the server side, as a dropped
    // connection does; the page reconnects on its own.
    dropEvents() {
      for (const res of streams) res.end();
      streams.clear();
    },
    // How many times the page has opened /api/events so far.
    eventConnections: () => eventConnections,
    close() {
      for (const res of streams) res.end();
      streams.clear();
      server.closeAllConnections?.();
      server.close();
    },
  };
}

// Poll a stub-side condition (a request seen, a stream opened).
export async function waitUntil(cond, ms) {
  const end = Date.now() + ms;
  while (Date.now() < end) {
    if (cond()) return true;
    await new Promise((r) => setTimeout(r, 50));
  }
  return cond();
}

// Open `url` in a new page and collect what went wrong on it. Not openPage():
// that waits for networkidle, which a page holding the event stream open never
// reaches. A failed request is reported with its path (by the response
// listener) rather than as Chromium's bare "Failed to load resource" line;
// `allowStatus(path, status)` returns true for one the scenario expects. A 404
// from /api/recordings/by-task/<id> is always expected: the page asks it first
// for every id, and a recording id is not a task id.
// `clock: true` installs Playwright's page clock before the page loads (it
// flows until the scenario pauses it). `context`: open the page in it rather
// than in a context of its own (closing such a page closes its context).
export async function openRecordPage(browser, url, { viewport = { width: 1100, height: 700 }, allowStatus = () => false, init, clock = false, context } = {}) {
  const page = context ? await context.newPage() : await browser.newPage({ viewport });
  if (clock) await page.clock.install();
  const errors = [];
  page.on("pageerror", (e) => errors.push("pageerror: " + e.message));
  page.on("console", (m) => {
    if (m.type() !== "error" || m.text().includes("EventSource")) return;
    if (m.text().startsWith("Failed to load resource")) return;
    errors.push("console.error: " + m.text());
  });
  page.on("response", (r) => {
    const p = new URL(r.url()).pathname;
    if (r.status() === 404 && p.startsWith("/api/recordings/by-task/")) return;
    if (r.status() >= 400 && !allowStatus(p, r.status())) errors.push(`HTTP ${r.status()}: ${p}`);
  });
  if (init) await page.addInitScript(init);
  await page.goto(url, { waitUntil: "load" });
  return { page, errors };
}
