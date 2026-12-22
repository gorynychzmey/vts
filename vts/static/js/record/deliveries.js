// record/deliveries.js — where a run's result was sent and what became of it
// (vts-zhg6): the list in each run of "About processing", and what the notice
// and the "Retry" buttons need. The runs read (GET /api/recordings/{id}/runs)
// carries the deliveries; the `delivery` event makes record/live.js read again.
// ES module. It uses the classic scripts' globals: api, apiErrorText,
// showToast, isHttpUrl and t.

// The reasons Manage delivery's connection test already words.
const CHECK_REASONS = ["unreachable", "unauthorized", "not_found", "timeout"];

export function deliveryReason(delivery) {
  const code = delivery.error_code || "unknown";
  return t(CHECK_REASONS.includes(code) ? `delivery.check.outcome.${code}` : `delivery.reason.${code}`);
}

const targetName = (delivery) => delivery.target_name || t("delivery.deleted_target");

function hintOf(delivery) {
  if (delivery.state === "failed") return deliveryReason(delivery);
  if (delivery.state === "retrying") return t("delivery.hint.retrying", { reason: deliveryReason(delivery) });
  if (delivery.state === "waiting") return t("delivery.hint.waiting");
  return "";
}

function makeRow() {
  const row = document.createElement("li");
  row.className = "about-delivery";
  // Takes the focus when its "Retry" goes away.
  row.tabIndex = -1;
  const head = document.createElement("div");
  head.className = "about-delivery-head";
  const dot = document.createElement("span");
  dot.className = "about-delivery-dot";
  dot.setAttribute("aria-hidden", "true");
  const name = document.createElement("span");
  name.className = "about-delivery-name";
  const state = document.createElement("span");
  state.className = "about-delivery-state";
  head.append(dot, name, state);
  const hint = document.createElement("p");
  hint.className = "about-delivery-hint";
  const link = document.createElement("a");
  link.className = "about-delivery-link";
  link.target = "_blank";
  link.rel = "noopener noreferrer";
  const retry = document.createElement("button");
  retry.type = "button";
  retry.className = "btn-text about-delivery-retry";
  row.append(head, hint, link, retry);
  return row;
}

function fillRow(row, delivery) {
  const put = (sel, text) => {
    const el = row.querySelector(sel);
    if (el.textContent !== text) el.textContent = text;
    el.hidden = !text;
    return el;
  };
  row.dataset.state = delivery.state;
  row.dataset.targetId = delivery.target_id || "";
  const name = targetName(delivery);
  put(".about-delivery-name", name);
  put(".about-delivery-state", t(`delivery.state.${delivery.state}`));
  put(".about-delivery-hint", hintOf(delivery));
  // The adapter supplies the address: only a web one becomes a link.
  const url = delivery.external_url && isHttpUrl(delivery.external_url) ? delivery.external_url : "";
  const link = put(".about-delivery-link", url ? t("delivery.open_document") : "");
  if (url) link.href = url;
  else link.removeAttribute("href");
  const retry = put(".about-delivery-retry", delivery.retryable ? t("action.retry") : "");
  retry.setAttribute("aria-label", t("delivery.retry_to", { name }));
}

// Fill a run's About block with its deliveries; a run without any shows no
// section. Rows are kept by delivery, so a re-read keeps the focus and the
// reader's selection.
export function renderDeliveries(about, deliveries) {
  const section = about.querySelector(".about-deliveries-section");
  const list = about.querySelector(".about-deliveries");
  const wanted = Array.isArray(deliveries) ? deliveries : [];
  section.classList.toggle("hidden", wanted.length === 0);
  const rows = new Map([...list.children].map((row) => [row.dataset.id, row]));
  wanted.forEach((delivery, index) => {
    let row = rows.get(delivery.id);
    if (!row) {
      row = makeRow();
      row.dataset.id = delivery.id;
    }
    rows.delete(delivery.id);
    fillRow(row, delivery);
    if (list.children[index] !== row) list.insertBefore(row, list.children[index] || null);
  });
  for (const row of rows.values()) row.remove();
}

// The failures that still stand: the newest delivery of one result to one
// destination, over all runs (`runs` is newest first), failed and can be tried
// again. Each: {runId, targetId, name, reason}.
export function standingFailures(runs) {
  const seen = new Set();
  const failed = [];
  for (const run of Array.isArray(runs) ? runs : []) {
    const newestHere = new Map();
    for (const delivery of run.deliveries || []) {
      newestHere.set(`${delivery.target_id}\n${delivery.variant}`, delivery);
    }
    for (const [key, delivery] of newestHere) {
      const targetId = delivery.target_id;
      if (!targetId || seen.has(key)) continue;
      seen.add(key);
      if (delivery.state === "failed" && delivery.retryable) {
        failed.push({ runId: String(run.id), targetId, name: targetName(delivery), reason: deliveryReason(delivery) });
      }
    }
  }
  return failed;
}

// Try the failed deliveries again ({runId, targetId}), then re-read the page.
export async function retryDeliveries(ctx, deliveries) {
  try {
    // A retry revives every failed delivery of a run to a destination.
    const calls = new Map(deliveries.map((d) => [`${d.runId}\n${d.targetId}`, d]));
    for (const { runId, targetId } of calls.values()) {
      await api(`/api/tasks/${encodeURIComponent(runId)}/deliveries/retry`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ target_id: targetId }),
      });
    }
  } catch (err) {
    showToast(apiErrorText(err));
  }
  try {
    await ctx.refresh();
  } catch (err) {
    // The live re-reads try again by themselves.
    console.warn("re-reading the recording after retrying a delivery failed", err);
    ctx.live?.resync();
  }
}
