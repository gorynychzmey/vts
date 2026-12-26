// delivery.js — delivery connections, destinations and selectors.
// Classic script: shares the global scope with the files index.html loads before it.

// ---------------------------------------------------------------------------
// Delivery: connections (credentials) and destinations (targets) — vts-j2kh
//
// The browser cannot import adapters, so /api/delivery-adapters serves each
// adapter's JSON Schema plus the names of the fields that form its CONNECTION.
// Forms are generated from that: connection fields go on the credential,
// everything else on the target. The core never assumes what a connection is
// (vts-929) and neither does this UI.
// ---------------------------------------------------------------------------

const deliveryDialog = document.getElementById("delivery-dialog");
const deliverySelect = document.getElementById("delivery-select");
const deliverySelectField = document.getElementById("delivery-select-field");

// Same as the prompt multiselect: the checkbox `change` bubbles out of the
// popover. Without this the delivery set could be edited without the preset
// ever being marked dirty, and the edit was dropped on save.
// Registered HERE, not beside the other recomputePresetDirty listeners ~4000
// lines up: `deliverySelect` is a const declared on the line above, so touching
// it earlier is a temporal-dead-zone error that kills the whole bootstrap.
deliverySelect?.addEventListener("change", recomputePresetDirty);
const presetDeliverySelect = document.getElementById("preset-edit-delivery");
const presetDeliveryField = document.getElementById("preset-delivery-field");

/** Destinations known right now.
 *
 * Bootstrap calls loadPresets() -> applyPresetOptions() before delivery data
 * has been fetched, so every reader must tolerate "not loaded yet" rather
 * than assume an array is already in place.
 */
function deliveryTargetsList() {
  return Array.isArray(deliveryState.targets) ? deliveryState.targets : [];
}

function deliveryAdapter(name) {
  return deliveryState.adapters.find((a) => a.name === name) || null;
}

/** Schema properties split into connection fields and per-destination ones. */
function splitSchemaFields(adapter, { connection }) {
  if (!adapter) return [];
  const schema = adapter.config_schema || {};
  const props = schema.properties || {};
  const required = new Set(schema.required || []);
  const isConnection = new Set(adapter.connection_fields || []);
  const secrets = new Set(adapter.secret_keys || []);

  const out = [];
  for (const [name, spec] of Object.entries(props)) {
    if (isConnection.has(name) !== connection) continue;
    out.push({
      name,
      spec: spec || {},
      required: required.has(name),
      secret: secrets.has(name),
    });
  }
  // Secret keys are declared separately from config_schema, so an adapter may
  // list a secret that has no schema entry (Outline's api_token does exactly
  // this). Without these the credential form would have no password field.
  if (connection) {
    for (const key of secrets) {
      if (!isConnection.has(key)) continue;
      if (out.some((f) => f.name === key)) continue;
      out.push({ name: key, spec: { type: "string" }, required: false, secret: true });
    }
  }
  return out;
}

/** Human label for a config field, in the user's language where possible.
 *
 * Order matters, and so does why:
 *   1. an i18n key for a well-known field name — the ONLY multilingual
 *      option, because the locale lives in the browser and the server never
 *      sees it, so a plugin's schema string can only ever be one language;
 *   2. the schema's own `title`, which lets a plugin name a field we do not
 *      know about (in whatever language it chose);
 *   3. the raw key, so a field is never unlabelled.
 */
function deliveryFieldLabel(field) {
  const key = `delivery.field.${field.name}`;
  const translated = t(key);
  if (translated !== key) return translated;
  return (field.spec || {}).title || field.name;
}

/** Build one input for a schema property. Returns the element to read from. */
function buildSchemaInput(field, value) {
  const spec = field.spec || {};
  let input;
  if (Array.isArray(field.options)) {
    // Values enumerated by the adapter: {value, label} pairs, so the name is
    // shown while the stable id is stored (vts-6o37). The enum branch below
    // cannot express this — there value and label are the same string.
    input = document.createElement("select");
    for (const option of field.options) {
      const el = document.createElement("option");
      el.value = option.value;
      el.textContent = option.label;
      input.appendChild(el);
    }
    if (value !== undefined && value !== null) input.value = String(value);
  } else if (Array.isArray(spec.enum)) {
    input = document.createElement("select");
    // A non-required enum needs an empty choice, else the first option is
    // silently submitted for a field the user never touched.
    if (!field.required) {
      const blank = document.createElement("option");
      blank.value = "";
      blank.textContent = "—";
      input.appendChild(blank);
    }
    for (const option of spec.enum) {
      const el = document.createElement("option");
      el.value = String(option);
      el.textContent = String(option);
      input.appendChild(el);
    }
    if (value !== undefined && value !== null) input.value = String(value);
  } else if (spec.type === "boolean") {
    input = document.createElement("input");
    input.type = "checkbox";
    input.checked = Boolean(value);
  } else if (spec.type === "integer" || spec.type === "number") {
    input = document.createElement("input");
    input.type = "number";
    if (spec.type === "integer") input.step = "1";
    if (value !== undefined && value !== null) input.value = String(value);
  } else if (spec.type === "object" || spec.type === "array") {
    // No guessing at a widget for a composite type: an editor that cannot
    // represent the value would silently drop part of it. Show the JSON.
    input = document.createElement("textarea");
    input.rows = 3;
    input.dataset.json = "1";
    if (value !== undefined) input.value = JSON.stringify(value, null, 2);
  } else {
    input = document.createElement("input");
    input.type = field.secret ? "password" : "text";
    if (value !== undefined && value !== null) input.value = String(value);
  }
  input.dataset.field = field.name;
  if (field.secret) input.dataset.secret = "1";
  if (field.required) input.required = true;
  if (spec.description) input.title = spec.description;
  return input;
}

/** Ask the adapter to enumerate a field's values, via the core.
 *
 * Returns null when the external system could not be reached. There is
 * deliberately NO free-text fallback (Victor, 2026-08-05) — the caller shows
 * an explicit message instead, because a picker that quietly becomes a text
 * box hides why it did, and an empty list is indistinguishable from "there
 * are none".
 */
async function fetchFieldOptions(credentialId, field) {
  if (!credentialId) return null;
  try {
    const body = await api(
      `/api/delivery-credentials/${credentialId}/options/${encodeURIComponent(field)}`
    );
    return Array.isArray(body?.options) ? body.options : [];
  } catch (err) {
    return { error: deliveryErrorText(err, "delivery.options.unavailable") };
  }
}

function renderSchemaFields(container, adapter, { connection, values, secretsSet, options }) {
  if (!container) return;
  container.innerHTML = "";
  const fields = splitSchemaFields(adapter, { connection });
  for (const field of fields) {
    // Adapter-enumerated values, when the core managed to fetch them.
    if (options && Array.isArray(options[field.name])) field.options = options[field.name];
    const row = document.createElement("label");
    row.className = "delivery-field";

    const label = document.createElement("span");
    label.className = "delivery-field-label";
    label.textContent = deliveryFieldLabel(field) + (field.required ? " *" : "");

    const input = buildSchemaInput(field, (values || {})[field.name]);
    // The check button rides alongside the endpoint field rather than sitting
    // in the form actions: it tests THAT value, and putting it there keeps it
    // out of the primary/secondary button row where its colour states would
    // clash with the submit button (vts-6o37 followup).
    const attachCheck = connection && field.name === (adapter?.connection_fields || [])[0];
    if (field.secret) {
      // Values of stored secrets are never served; only whether one is set.
      const isSet = Boolean((secretsSet || {})[field.name]?.set);
      input.placeholder = isSet
        ? t("delivery.secret.set")
        : t("delivery.secret.unset");
    }
    if (attachCheck) {
      const wrap = document.createElement("span");
      wrap.className = "delivery-field-with-check";
      wrap.append(input, buildDeliveryCheckButton());
      row.append(label, wrap);
    } else {
      row.append(label, input);
    }
    container.appendChild(row);
  }
}

/** Read a generated form back into a config object (+ secrets separately). */
function readSchemaFields(container) {
  const config = {};
  const secrets = {};
  if (!container) return { config, secrets };
  container.querySelectorAll("[data-field]").forEach((input) => {
    const name = input.dataset.field;
    let value;
    if (input.type === "checkbox") {
      value = input.checked;
    } else if (input.dataset.json === "1") {
      const raw = (input.value || "").trim();
      if (!raw) return;
      try {
        value = JSON.parse(raw);
      } catch {
        // Leave it out rather than send something the adapter cannot read;
        // the server validates against the schema and will say what is wrong.
        return;
      }
    } else if (input.type === "number") {
      const raw = (input.value || "").trim();
      if (raw === "") return;
      value = Number(raw);
    } else {
      const raw = input.value || "";
      // An untouched password field means "keep what is stored", not "clear".
      if (raw === "") return;
      value = raw;
    }
    if (input.dataset.secret === "1") {
      secrets[name] = value;
    } else {
      config[name] = value;
    }
  });
  return { config, secrets };
}

// Both loaders drop an answer, and a failure, that was asked for another user
// (vts-kmkv): the new user's own load fills the state.
async function loadDeliveryAdapters() {
  const gate = composerGate;
  try {
    const body = await api("/api/delivery-adapters");
    if (gate !== composerGate) return false;
    deliveryState.adapters = body.adapters || [];
    deliveryState.incompatible = body.incompatible || {};
    // Offered by the core, not by any adapter (vts-6fya) — includes this
    // user's own prompts, so it cannot come from a plugin's static schema.
    deliveryState.variants = Array.isArray(body.variants) ? body.variants : [];
    return true;
  } catch (err) {
    console.error("Failed to load delivery adapters", err);
    if (gate !== composerGate) return false;
    deliveryState.adapters = [];
    deliveryState.incompatible = {};
    // Cleared with the rest, and for a stronger reason: `variants` is PERSONAL
    // (it lists this user's prompts), and refreshAll() is the user-switch path.
    // Keeping it on failure showed the previous account's prompt names, and let
    // one be picked and saved into a destination (vts-n7fm).
    deliveryState.variants = [];
    return false;
  }
}

async function loadDeliveryEntities() {
  const gate = composerGate;
  try {
    const [credentials, targets] = await Promise.all([
      api("/api/delivery-credentials"),
      api("/api/delivery-targets"),
    ]);
    if (gate !== composerGate) return false;
    // Array.isArray, not `|| []`: api() returns a STRING for a non-JSON
    // response, and a string is truthy — it would survive the fallback and
    // then blow up in `for...of` / `.some()` at the call sites.
    deliveryState.credentials = Array.isArray(credentials) ? credentials : [];
    deliveryState.targets = Array.isArray(targets) ? targets : [];
    deliveryState.targetsKnown = Array.isArray(targets);
    return true;
  } catch (err) {
    console.error("Failed to load delivery settings", err);
    if (gate !== composerGate) return false;
    deliveryState.credentials = [];
    deliveryState.targets = [];
    deliveryState.targetsKnown = false;
    return false;
  }
}

// The connection / destination currently open in the editor. Every action
// (save, delete) reads this rather than closing over a row, so it can never act
// on something the user is not looking at. Same shape as the prompts and
// presets managers (redesign v2); the per-row edit/delete icon buttons are gone.
let deliveryEditingCredential = null;
let deliveryEditingTarget = null;

// Shared builder for a selectable list row: name on top, a muted detail line
// under it, and an optional warning. No actions — those belong to the editor.
function deliveryListRow({ name, meta, warning, active, onPick }) {
  const row = document.createElement("button");
  row.type = "button";
  row.className = "mgr-item";
  if (active) row.classList.add("active");

  const body = document.createElement("span");
  body.className = "mgr-item-body";

  const nameEl = document.createElement("span");
  nameEl.className = "mgr-item-name";
  nameEl.textContent = name;
  body.appendChild(nameEl);

  if (meta) {
    const sub = document.createElement("span");
    sub.className = "mgr-item-sub";
    sub.textContent = meta;
    body.appendChild(sub);
  }
  if (warning) {
    const warn = document.createElement("span");
    warn.className = "delivery-unavailable";
    warn.textContent = warning;
    body.appendChild(warn);
  }

  row.appendChild(body);
  row.addEventListener("click", onPick);
  return row;
}

function renderDeliveryCredentials() {
  const list = document.getElementById("delivery-credentials-list");
  if (!list) return;
  list.innerHTML = "";
  for (const cred of deliveryState.credentials) {
    list.appendChild(deliveryListRow({
      name: cred.name,
      meta: `${cred.adapter} · ${t("delivery.used_by", { count: cred.used_by || 0 })}`,
      warning: cred.adapter_available ? "" : t("delivery.adapter_missing"),
      active: !!deliveryEditingCredential && deliveryEditingCredential.id === cred.id,
      onPick: () => editDeliveryCredential(cred),
    }));
  }
}

function renderDeliveryTargets() {
  const list = document.getElementById("delivery-targets-list");
  if (!list) return;
  list.innerHTML = "";
  for (const target of deliveryTargetsList()) {
    const cred = deliveryState.credentials.find((c) => c.id === target.credential_id);
    list.appendChild(deliveryListRow({
      name: target.name,
      meta: `${target.adapter} · ${cred ? cred.name : "—"}`,
      warning: target.adapter_available ? "" : t("delivery.adapter_missing"),
      active: !!deliveryEditingTarget && deliveryEditingTarget.id === target.id,
      onPick: () => editDeliveryTarget(target),
    }));
  }
}

function fillAdapterSelect() {
  const select = document.getElementById("delivery-credential-adapter");
  if (!select) return;
  const previous = select.value;
  select.innerHTML = "";
  for (const adapter of deliveryState.adapters) {
    const option = document.createElement("option");
    option.value = adapter.name;
    option.textContent = adapter.name;
    select.appendChild(option);
  }
  if (previous && deliveryAdapter(previous)) select.value = previous;
}

/** Connections offered for a target, filtered to the target's adapter: an
 *  Outline token cannot authenticate an S3 destination, and the server
 *  rejects the mismatch anyway. */
function fillCredentialSelect(adapterName, selectedId) {
  const select = document.getElementById("delivery-target-credential");
  if (!select) return;
  select.innerHTML = "";
  const usable = deliveryState.credentials.filter(
    (c) => !adapterName || c.adapter === adapterName
  );
  for (const cred of usable) {
    const option = document.createElement("option");
    option.value = cred.id;
    option.textContent = cred.name + " (" + cred.adapter + ")";
    select.appendChild(option);
  }
  if (selectedId) select.value = selectedId;
}

function resetDeliveryCredentialForm() {
  deliveryEditingCredential = null;
  document.getElementById("delivery-credential-delete")?.classList.add("hidden");
  document.getElementById("delivery-credential-edit-id").value = "";
  document.getElementById("delivery-credential-name").value = "";
  document.getElementById("delivery-credential-submit").textContent =
    t("delivery.credentials.create");
  document.getElementById("delivery-credential-cancel").classList.add("hidden");
  resetDeliveryCheck();
  const adapterName = document.getElementById("delivery-credential-adapter")?.value;
  renderSchemaFields(
    document.getElementById("delivery-credential-fields"),
    deliveryAdapter(adapterName),
    { connection: true, values: {}, secretsSet: {} },
  );
}

/** Fill the target form's variant picker from the core-supplied list. */
function fillVariantSelect(selected) {
  const select = document.getElementById("delivery-target-variant");
  if (!select) return;
  select.innerHTML = "";
  for (const variant of deliveryState.variants || []) {
    const option = document.createElement("option");
    option.value = variant.value;
    option.textContent = variant.label.startsWith("delivery.variant.")
      ? t(variant.label)
      : variant.label;
    select.appendChild(option);
  }
  // "summary" is the core's own fallback when a target names no variant
  // (see vts/delivery/queue.py), so the form opens on the same choice the
  // backend would have made.
  select.value = selected || "summary";
}

/** Render the target form, turning enumerable fields into pickers.
 *
 * Async because the values live in the external system. When it cannot be
 * reached the field is still rendered (as text) but an explicit message says
 * so — no silent degradation.
 */
async function renderTargetFields(adapter, credentialId, values) {
  const container = document.getElementById("delivery-target-fields");
  const notice = document.getElementById("delivery-target-notice");
  if (notice) {
    notice.hidden = true;
    notice.textContent = "";
  }
  renderSchemaFields(container, adapter, {
    connection: false, values: values || {}, secretsSet: {},
  });
  if (!adapter || !credentialId) return;

  const enumerable = (adapter.option_fields || []);
  if (!enumerable.length) return;

  const problems = [];
  const resolved = {};
  for (const field of enumerable) {
    const result = await fetchFieldOptions(credentialId, field);
    if (result && result.error) {
      problems.push(`${field}: ${result.error}`);
    } else if (Array.isArray(result)) {
      resolved[field] = result;
    }
  }
  if (Object.keys(resolved).length) {
    renderSchemaFields(container, adapter, {
      connection: false, values: values || {}, secretsSet: {}, options: resolved,
    });
  }
  if (problems.length && notice) {
    notice.textContent = problems.join("; ");
    notice.hidden = false;
  }
}

function resetDeliveryTargetForm() {
  deliveryEditingTarget = null;
  document.getElementById("delivery-target-delete")?.classList.add("hidden");
  document.getElementById("delivery-target-edit-id").value = "";
  document.getElementById("delivery-target-name").value = "";
  document.getElementById("delivery-target-submit").textContent =
    t("delivery.targets.create");
  document.getElementById("delivery-target-cancel").classList.add("hidden");
  const cred = deliveryState.credentials[0];
  fillVariantSelect("summary");
  fillCredentialSelect(cred ? cred.adapter : null, cred ? cred.id : null);
  void renderTargetFields(
    deliveryAdapter(cred ? cred.adapter : null), cred ? cred.id : null, {},
  );
}

function editDeliveryCredential(cred) {
  deliveryEditingCredential = cred;
  document.getElementById("delivery-credential-delete")?.classList.remove("hidden");
  document.getElementById("delivery-credential-edit-id").value = cred.id;
  document.getElementById("delivery-credential-name").value = cred.name;
  const adapterSelect = document.getElementById("delivery-credential-adapter");
  if (adapterSelect) adapterSelect.value = cred.adapter;
  document.getElementById("delivery-credential-submit").textContent =
    t("delivery.form.save");
  document.getElementById("delivery-credential-cancel").classList.remove("hidden");
  resetDeliveryCheck();
  renderSchemaFields(
    document.getElementById("delivery-credential-fields"),
    deliveryAdapter(cred.adapter),
    { connection: true, values: cred.config || {}, secretsSet: cred.secrets || {} },
  );
  // Re-render so the picked row shows as active — the list is the only thing
  // that says which connection the editor is showing.
  renderDeliveryCredentials();
}

function editDeliveryTarget(target) {
  deliveryEditingTarget = target;
  document.getElementById("delivery-target-delete")?.classList.remove("hidden");
  document.getElementById("delivery-target-edit-id").value = target.id;
  document.getElementById("delivery-target-name").value = target.name;
  fillVariantSelect((target.config || {}).default_variant);
  fillCredentialSelect(target.adapter, target.credential_id);
  document.getElementById("delivery-target-submit").textContent =
    t("delivery.form.save");
  document.getElementById("delivery-target-cancel").classList.remove("hidden");
  void renderTargetFields(
    deliveryAdapter(target.adapter), target.credential_id, target.config || {},
  );
  renderDeliveryTargets();
}

/** Pull the server's message out of an api() error.
 *
 * api() throws Error("<status>: <body>") where body is the JSON error
 * envelope, so the useful part (e.g. "Credential is used by 2 delivery
 * target(s)") needs digging out. Falls back to a generic message. */
function deliveryErrorText(err, fallbackKey) {
  const raw = String(err?.message || "");
  const jsonStart = raw.indexOf("{");
  if (jsonStart >= 0) {
    try {
      const parsed = JSON.parse(raw.slice(jsonStart));
      if (parsed && parsed.detail) return String(parsed.detail);
    } catch {
      // fall through to the generic message
    }
  }
  return t(fallbackKey);
}

async function deleteDeliveryCredential(cred) {
  if (!window.confirm(t("delivery.credentials.confirm_delete", { name: cred.name }))) {
    return;
  }
  try {
    await api(`/api/delivery-credentials/${cred.id}`, { method: "DELETE" });
  } catch (err) {
    // A connection still in use comes back as 409 with a count. Surface the
    // server's message rather than a generic failure: the fix is "remove
    // those destinations first", which the count tells the user.
    window.alert(deliveryErrorText(err, "delivery.credentials.delete_failed"));
    return;
  }
  resetDeliveryCredentialForm();
  await refreshDeliveryManager();
}

async function deleteDeliveryTarget(target) {
  if (!window.confirm(t("delivery.targets.confirm_delete", { name: target.name }))) {
    return;
  }
  try {
    await api(`/api/delivery-targets/${target.id}`, { method: "DELETE" });
  } catch (err) {
    window.alert(deliveryErrorText(err, "delivery.targets.delete_failed"));
    return;
  }
  resetDeliveryTargetForm();
  await refreshDeliveryManager();
}

async function refreshDeliveryManager() {
  await loadDeliveryEntities();
  renderDeliveryCredentials();
  renderDeliveryTargets();
  resetDeliveryCredentialForm();
  resetDeliveryTargetForm();
  renderDeliverySelectors();
}

// --- selectors in the new-task card and in a preset -------------------------

/** One selectable destination: a checkbox plus its own variant picker.
 *
 * The variant is PER destination, not one setting for the whole task: two
 * collections on the same Outline can legitimately receive different
 * artifacts, which is the case vts-929 exists to support.
 */
/** One selectable destination.
 *
 * No per-delivery variant picker: which artifact a destination receives is a
 * property OF THE DESTINATION, set once when the target is configured
 * (vts-6fya). Sending two different artifacts to the same place is not a use
 * case — that is what a second target is for. The delivery entry is therefore
 * just {deliver_to}; the API still accepts an explicit `variant`, the UI
 * simply no longer sets one.
 */
function buildDeliveryRow(target, selected) {
  const chosen = selected.some((d) => d.deliver_to === target.id);
  const label = document.createElement("label");
  label.className = "prompt-row delivery-row";

  const checkbox = document.createElement("input");
  checkbox.type = "checkbox";
  checkbox.checked = chosen;
  checkbox.dataset.targetId = target.id;
  // A destination whose plugin is not loaded cannot be submitted (the server
  // rejects it with 422), so it is shown but not selectable.
  checkbox.disabled = !target.adapter_available;

  const name = document.createElement("span");
  name.className = "prompt-name";
  name.textContent = target.name;

  // What this destination will send, so the choice is visible at the point of
  // use without being editable here.
  const variant = document.createElement("span");
  variant.className = "delivery-row-variant";
  variant.textContent = deliveryVariantLabel(
    (target.config || {}).default_variant || "summary"
  );

  label.append(checkbox, name, variant);
  if (!target.adapter_available) {
    const warn = document.createElement("span");
    warn.className = "delivery-unavailable";
    warn.textContent = t("delivery.adapter_missing");
    label.appendChild(warn);
  }
  return label;
}

/** Human name for a variant value, for display only. */
function deliveryVariantLabel(value) {
  const known = (deliveryState.variants || []).find((v) => v.value === value);
  if (known) {
    // Fixed variants carry an i18n key; a prompt carries its own name.
    return known.label.startsWith("delivery.variant.") ? t(known.label) : known.label;
  }
  return value;
}

function renderDeliveryMultiselect(container, selected) {
  if (!container) return;
  const chosen = Array.isArray(selected) ? selected : [];
  container.innerHTML = "";

  // A pill with a count pip, matching the preset control (redesign v2): the
  // destinations are a short list, so a summary line saying "2 selected" told
  // the user less than the pill plus the list itself does.
  const toggle = document.createElement("button");
  toggle.type = "button";
  toggle.className = "option-pill prompt-select-toggle delivery-pill";
  toggle.setAttribute("aria-haspopup", "true");
  toggle.setAttribute("aria-expanded", "false");
  // The sibling label is gone (the pill says it), so the explanation it carried
  // moves here. Only `data-i18n-title` — applyI18n() below turns that into the
  // styled `data-tooltip` bubble. Setting `title` here as well left a raw title
  // on a node built AFTER applyI18n had already run over the page, so nothing
  // converted it and the browser drew its own native tooltip: the third,
  // odd-looking tooltip style in the UI.
  toggle.setAttribute("data-i18n-title", "new_task.delivery_tooltip");
  toggle.innerHTML =
    '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M3 7h11v10H3z"/><path d="M14 10h4l3 3v4h-7"/><circle cx="7" cy="18" r="1.8"/><circle cx="17" cy="18" r="1.8"/></svg>';

  const label = document.createElement("span");
  label.className = "pill-label";
  label.textContent = t("new_task.delivery");
  toggle.appendChild(label);

  // The count is the whole state: which destinations, in a list this short, is
  // a question the popover answers.
  const pip = document.createElement("span");
  pip.className = "count-pip hidden";
  toggle.appendChild(pip);

  // Kept for updateDeliverySummary(), which several paths call; it carries the
  // accessible summary rather than visible text now.
  const summary = document.createElement("span");
  summary.className = "prompt-select-summary sr-only";
  toggle.appendChild(summary);

  const chev = document.createElement("span");
  chev.className = "prompt-select-caret";
  chev.textContent = "▾";
  chev.setAttribute("aria-hidden", "true");
  toggle.appendChild(chev);

  const popover = document.createElement("div");
  popover.className = "prompt-select-popover popover w-sm";
  popover.hidden = true;
  const title = document.createElement("div");
  title.className = "popover-title";
  title.textContent = t("delivery.where_to_send");
  popover.appendChild(title);
  for (const target of deliveryTargetsList()) {
    popover.appendChild(buildDeliveryRow(target, chosen));
  }
  // A way out to the full settings, as in the design: picking destinations and
  // configuring them are different jobs, and the second one lives in a dialog.
  const sep = document.createElement("div");
  sep.className = "popover-sep";
  popover.appendChild(sep);
  const manage = document.createElement("button");
  manage.type = "button";
  manage.className = "menu-item delivery-manage-btn";
  manage.innerHTML =
    '<svg viewBox="0 0 24 24" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="2"><path d="M12 20h9"/><path d="M16.5 3.5a2.1 2.1 0 0 1 3 3L7 19l-4 1 1-4z"/></svg>' +
    `<span>${t("delivery.configure")}</span>`;
  manage.addEventListener("click", () => {
    setPromptPopoverOpen(container, false);
    document.getElementById("delivery-btn")?.click();
  });
  popover.appendChild(manage);

  toggle.addEventListener("click", () => togglePromptPopover(container));
  popover.addEventListener("change", () => updateDeliverySummary(container));

  container.append(toggle, popover);
  // Render this subtree's data-i18n-* attributes: it is built after the page's
  // own applyI18n pass, so without this its tooltip stays an unconverted title.
  applyI18n(container);
  updateDeliverySummary(container);
}

function updateDeliverySummary(container) {
  const summary = container?.querySelector(".prompt-select-summary");
  if (!summary) return;
  const count = container.querySelectorAll(
    '.prompt-select-popover input[type="checkbox"]:checked'
  ).length;
  container.querySelector(".prompt-select-toggle")
    ?.classList.toggle("has-selection", count > 0);
  const pip = container.querySelector(".count-pip");
  if (pip) {
    pip.textContent = String(count);
    pip.classList.toggle("hidden", count === 0);
  }
  summary.textContent = count
    ? t("delivery.selected_count", { count })
    : t("delivery.none_selected");
}

/** Read a delivery selector into the API's `delivery` list.
 *  deliver_to carries the target's ID, never its name (vts-929). */
function selectedDeliveryRefs(container) {
  if (!container) return [];
  const out = [];
  container
    .querySelectorAll('.prompt-select-popover input[type="checkbox"]:checked')
    .forEach((cb) => {
      // Just the destination: the variant belongs to the target itself
      // (vts-6fya), so nothing here overrides it.
      out.push({ deliver_to: cb.dataset.targetId });
    });
  return out;
}

/** Selectors stay hidden until at least one destination exists, so a user
 *  with no plugins never sees an empty control they cannot act on. */
function renderDeliverySelectors() {
  const has = deliveryTargetsList().length > 0;
  if (deliverySelectField) deliverySelectField.hidden = !has;
  if (presetDeliveryField) presetDeliveryField.hidden = !has;
  // An empty list for want of an answer says nothing about what still exists.
  if (!deliveryState.targetsKnown) return;
  const chosen = deliveryState.wanted || selectedDeliveryRefs(deliverySelect);
  deliveryState.wanted = null;
  // With no destination left as well: the ticks of the last one would stay in
  // the hidden field and go out with the next task, which is then refused.
  renderDeliveryMultiselect(deliverySelect, chosen);
  setAppliedPresetOptions(dropDeletedFromApplied(appliedPresetOptions));
  // The dialog previews again only what did change.
  const lost = selectedDeliveryRefs(deliverySelect).length !== chosen.length;
  if (formInReprocessMode() ? lost : appliedPresetOptions) recomputePresetDirty();
  refreshTaskSettingsSummary();
}

function renderPresetDeliverySelect(selected) {
  if (presetDeliveryField) {
    presetDeliveryField.hidden = deliveryTargetsList().length === 0;
  }
  renderDeliveryMultiselect(presetDeliverySelect, selected || []);
}

// Selects these in the form. While the destinations cannot be read there is
// nothing to tick; the choice waits in `wanted` until they can.
function setDeliveryChoice(refs) {
  const list = Array.isArray(refs) ? refs : [];
  deliveryState.wanted = deliveryState.targetsKnown ? null : list;
  renderDeliveryMultiselect(
    deliverySelect,
    list.filter((d) => deliveryTargetsList().some((target) => target.id === d.deliver_to))
  );
}

function resetDeliverySelection() {
  setDeliveryChoice([]);
}

// --- wiring -----------------------------------------------------------------

document.getElementById("delivery-btn")?.addEventListener("click", async () => {
  if (!deliveryDialog) return;
  await loadDeliveryAdapters();
  fillAdapterSelect();
  await refreshDeliveryManager();

  const noAdapters = document.getElementById("delivery-no-adapters");
  const sections = deliveryDialog.querySelector(".delivery-sections");
  const none = deliveryState.adapters.length === 0;
  if (noAdapters) noAdapters.hidden = !none;
  if (sections) sections.hidden = none;

  // Always open on connections: a destination cannot exist without one, so
  // that is where a first-time user has to start.
  showDeliveryTab("credentials");
  if (typeof deliveryDialog.showModal === "function") {
    deliveryDialog.showModal();
  } else {
    deliveryDialog.setAttribute("open", "");
  }
});

document.getElementById("delivery-close-btn")?.addEventListener("click", () => {
  deliveryDialog?.close();
});

/** Show one delivery tab and hide the other.
 *
 * `hidden` alone is not enough: `.delivery-section` sets `display`, which has
 * the same specificity as the browser's [hidden] default and beats it — the
 * exact trap that left the delivery selector visible with zero destinations
 * (vts-j2kh). The CSS carries a matching `[hidden] { display: none }` rule;
 * this only flips the attribute and the button state.
 */
function showDeliveryTab(name) {
  if (!deliveryDialog) return;
  deliveryDialog.querySelectorAll("[data-delivery-tab]").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.deliveryTab === name);
  });
  deliveryDialog.querySelectorAll("[data-delivery-panel]").forEach((panel) => {
    panel.hidden = panel.dataset.deliveryPanel !== name;
  });
}

deliveryDialog?.querySelectorAll("[data-delivery-tab]").forEach((btn) => {
  btn.addEventListener("click", () => showDeliveryTab(btn.dataset.deliveryTab));
});

// --- connection check (vts-6o37) ---

const ICON_CHECK_OK = '<svg viewBox="0 0 24 24" aria-hidden="true" class="check-icon-ok"><path d="m5 13 4 4L19 7" /></svg>';
const ICON_CHECK_BAD = '<svg viewBox="0 0 24 24" aria-hidden="true" class="check-icon-bad"><circle cx="12" cy="12" r="9" /><path d="M12 7v6" /><path d="M12 16h.01" /></svg>';

/** The icon-only "test connection" button that sits beside the endpoint field.
 *
 * No visible label: it lives inline next to an input, where a word of text
 * would crowd the row. The name is carried by tooltip and aria-label instead
 * — and NOT via data-i18n, because applyI18n assigns textContent and would
 * wipe the inline SVG.
 */
function buildDeliveryCheckButton() {
  const btn = document.createElement("button");
  btn.type = "button";
  btn.id = "delivery-check-btn";
  btn.className = "icon-btn ghost check-btn";
  btn.innerHTML = ICON_CHECK_OK;
  btn.setAttribute("data-tooltip", t("delivery.check.button"));
  btn.setAttribute("aria-label", t("delivery.check.button"));
  // Only meaningful for a SAVED connection: the check runs server-side
  // against stored secrets, so an unsaved form has no id to check.
  const editId = document.getElementById("delivery-credential-edit-id")?.value || "";
  const adapterName = document.getElementById("delivery-credential-adapter")?.value;
  if (!editId || !deliveryAdapter(adapterName)?.supports_check) {
    btn.classList.add("hidden");
  }
  btn.addEventListener("click", runDeliveryCheck);
  return btn;
}

/** Put the check button back to neutral.
 *
 * Called on ANY edit to the connection form: once a field changes, the last
 * result describes settings that no longer exist, and a stale green tick is
 * worse than no tick at all.
 */
function resetDeliveryCheck() {
  const btn = document.getElementById("delivery-check-btn");
  const msg = document.getElementById("delivery-check-message");
  if (btn) {
    btn.classList.remove("check-ok", "check-bad");
    btn.innerHTML = ICON_CHECK_OK;
  }
  if (msg) {
    msg.hidden = true;
    msg.textContent = "";
    msg.classList.remove("is-error");
  }
}

function showDeliveryCheckMessage(text, { error = false } = {}) {
  const msg = document.getElementById("delivery-check-message");
  if (!msg) return;
  msg.textContent = text;
  msg.classList.toggle("is-error", error);
  msg.hidden = false;
}

/** Whether the connection form currently describes a SAVED credential.
 *
 * The check runs server-side against stored secrets, so there has to be
 * something stored: an unsaved form has no id to check. Hence the button only
 * appears while editing an existing connection.
 */
async function runDeliveryCheck() {
  const btn = document.getElementById("delivery-check-btn");
  const editId = document.getElementById("delivery-credential-edit-id")?.value;
  if (!btn || !editId) return;

  resetDeliveryCheck();
  btn.disabled = true;
  showDeliveryCheckMessage(t("delivery.check.running"));
  let body;
  try {
    body = await api(`/api/delivery-credentials/${editId}/check`, { method: "POST" });
  } catch (err) {
    btn.disabled = false;
    btn.classList.add("check-bad");
    btn.innerHTML = ICON_CHECK_BAD;
    showDeliveryCheckMessage(deliveryErrorText(err, "delivery.check.failed"), { error: true });
    return;
  }
  btn.disabled = false;

  if (body?.ok) {
    btn.classList.add("check-ok");
    showDeliveryCheckMessage(t("delivery.check.ok"));
    return;
  }
  btn.classList.add("check-bad");
  btn.innerHTML = ICON_CHECK_BAD;
  // The server sends a CODE; the wording is ours, so it can be localised.
  // An unknown code still says something useful rather than nothing.
  const known = ["unreachable", "unauthorized", "not_found",
                 "unexpected_response", "timeout", "not_allowed"];
  const key = known.includes(body?.outcome)
    ? `delivery.check.outcome.${body.outcome}`
    : "delivery.check.failed";
  const detail = body?.detail ? ` (${body.detail})` : "";
  showDeliveryCheckMessage(t(key) + detail, { error: true });
}

// Any edit invalidates the previous result — Victor's rule, applied to both
// the success and the failure state.
document.getElementById("delivery-credential-form")
  ?.addEventListener("input", resetDeliveryCheck);
document.getElementById("delivery-credential-form")
  ?.addEventListener("change", resetDeliveryCheck);

document.getElementById("delivery-credential-cancel")?.addEventListener("click", () => {
  resetDeliveryCredentialForm();
  renderDeliveryCredentials();
});

document.getElementById("delivery-target-cancel")?.addEventListener("click", () => {
  resetDeliveryTargetForm();
  renderDeliveryTargets();
});

// The rows only select, so creating starts from an explicit empty editor.
document.getElementById("delivery-credential-new")?.addEventListener("click", () => {
  resetDeliveryCredentialForm();
  renderDeliveryCredentials();
  document.getElementById("delivery-credential-name")?.focus();
});

document.getElementById("delivery-target-new")?.addEventListener("click", () => {
  resetDeliveryTargetForm();
  renderDeliveryTargets();
  document.getElementById("delivery-target-name")?.focus();
});

// Delete acts on what is OPEN in the editor, never on a row the user is not
// looking at — the reason the per-row icon buttons went away.
document.getElementById("delivery-credential-delete")?.addEventListener("click", () => {
  if (deliveryEditingCredential) void deleteDeliveryCredential(deliveryEditingCredential);
});

document.getElementById("delivery-target-delete")?.addEventListener("click", () => {
  if (deliveryEditingTarget) void deleteDeliveryTarget(deliveryEditingTarget);
});

document.getElementById("delivery-credential-adapter")?.addEventListener("change", (event) => {
  renderSchemaFields(
    document.getElementById("delivery-credential-fields"),
    deliveryAdapter(event.target.value),
    { connection: true, values: {}, secretsSet: {} },
  );
});

document.getElementById("delivery-target-credential")?.addEventListener("change", (event) => {
  const cred = deliveryState.credentials.find((c) => c.id === event.target.value);
  void renderTargetFields(deliveryAdapter(cred?.adapter), cred?.id, {});
});

document.getElementById("delivery-credential-form")?.addEventListener("submit", async (event) => {
  event.preventDefault();
  const editId = document.getElementById("delivery-credential-edit-id").value;
  const name = document.getElementById("delivery-credential-name").value.trim();
  const adapterName = document.getElementById("delivery-credential-adapter").value;
  if (!name || !adapterName) return;

  const { config, secrets } = readSchemaFields(
    document.getElementById("delivery-credential-fields")
  );
  const payload = { name, config };
  // Omitting `secrets` keeps the stored ones; sending {} would be a no-op
  // anyway, but being explicit avoids ever clearing them by accident.
  if (Object.keys(secrets).length) payload.secrets = secrets;

  try {
    if (editId) {
      await api(`/api/delivery-credentials/${editId}`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
    } else {
      await api("/api/delivery-credentials", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ ...payload, adapter: adapterName }),
      });
    }
  } catch (err) {
    window.alert(deliveryErrorText(err, "delivery.credentials.save_failed"));
    return;
  }
  await refreshDeliveryManager();
});

document.getElementById("delivery-target-form")?.addEventListener("submit", async (event) => {
  event.preventDefault();
  const editId = document.getElementById("delivery-target-edit-id").value;
  const name = document.getElementById("delivery-target-name").value.trim();
  const credentialId = document.getElementById("delivery-target-credential").value;
  if (!name || !credentialId) return;
  const cred = deliveryState.credentials.find((c) => c.id === credentialId);

  const { config } = readSchemaFields(
    document.getElementById("delivery-target-fields")
  );
  // A core-owned key living in the same config blob as the adapter's own
  // settings; the server strips it before validating against the plugin
  // schema (vts-6fya).
  const variant = document.getElementById("delivery-target-variant")?.value;
  if (variant) config.default_variant = variant;
  const payload = { name, config, credential_id: credentialId };

  try {
    if (editId) {
      await api(`/api/delivery-targets/${editId}`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
    } else {
      await api("/api/delivery-targets", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ ...payload, adapter: cred?.adapter }),
      });
    }
  } catch (err) {
    window.alert(deliveryErrorText(err, "delivery.targets.save_failed"));
    return;
  }
  await refreshDeliveryManager();
});

// ---------------------------------------------------------------------------
