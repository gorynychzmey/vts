// Shared parts of the user-journey scenarios (scenarios/journey-*.mjs): the
// page spies for clipboard / saved files / share sheet, the error watcher and
// the small JSON helpers every journey's stub needs. Journeys walk the product
// through visible labels and clicks only; nothing here calls a page function.

// Runs in every page of a context, before the app: what reaches the clipboard,
// what is saved as a file, what is handed to the share sheet.
export function spies() {
  window.__clip = [];
  window.__saved = [];
  window.__shared = [];
  Object.defineProperty(navigator, "clipboard", {
    configurable: true,
    value: {
      write: async (items) => {
        for (const item of items) window.__clip.push(await (await item.getType("text/plain")).text());
      },
      writeText: async (text) => { window.__clip.push(text); },
    },
  });
  Object.defineProperty(navigator, "canShare", { configurable: true, value: () => true });
  Object.defineProperty(navigator, "share", {
    configurable: true,
    value: async (data) => {
      for (const file of data.files || []) window.__shared.push({ name: file.name, text: await file.text() });
    },
  });
  const blobs = new Map();
  const create = URL.createObjectURL.bind(URL);
  URL.createObjectURL = (blob) => { const url = create(blob); blobs.set(url, blob); return url; };
  HTMLAnchorElement.prototype.click = function patched() {
    if (this.hasAttribute("download")) {
      const fileName = this.getAttribute("download");
      void blobs.get(this.href).text().then((text) => window.__saved.push({ name: fileName, text }));
    }
  };
}

// Collects page errors of every page it is given into `errors`.
export function errorWatcher() {
  const errors = [];
  const watch = (p) => {
    p.on("pageerror", (e) => errors.push("pageerror: " + e.message));
    p.on("console", (m) => {
      if (m.type() === "error" && !m.text().includes("EventSource") && !m.text().startsWith("Failed to load resource")) {
        errors.push("console.error: " + m.text());
      }
    });
  };
  return { errors, watch };
}

export function json(res, body, status = 200) {
  res.statusCode = status;
  res.setHeader("Content-Type", "application/json");
  res.end(JSON.stringify(body));
  return true;
}

// The body of a request, parsed (empty body -> {}).
export function readJson(req) {
  return new Promise((resolve) => {
    let data = "";
    req.on("data", (c) => { data += c; });
    req.on("end", () => resolve(JSON.parse(data || "{}")));
  });
}

// A task as /api/tasks serves it.
export function taskOf(id, recId, status, extra = {}) {
  return {
    id, source_url: "https://example.com/x", source_title: null, status,
    queue: null, queue_position: null, options: { transcript: true, prompts: [] }, steps: [],
    capabilities: {}, progress: {}, stats: {},
    created_at: "2026-12-22T10:00:00Z", updated_at: "2026-12-22T10:00:00Z", recording_id: recId, ...extra,
  };
}

// What GET /api/tasks answers for the Processing list. A finished run is not in
// it: the page reads the list again once it is empty, and a stub that still
// names the run brings the row back.
export function processing(task) {
  return task && !["completed", "canceled", "archived"].includes(task.status) ? [task] : [];
}
