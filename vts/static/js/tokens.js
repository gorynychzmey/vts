// tokens.js — API tokens dialog, the language and theme switches.
// ES module: bootstrap.js imports it. It uses the classic scripts' globals (t,
// state, buildPath, loadLocaleScript, applyI18nToPage, the pickers' and the
// lists' render functions), which all exist by the time a module runs.

// ---------- API tokens ----------

const tokensDialog = document.getElementById("tokens-dialog");
const tokensListEl = document.getElementById("tokens-list");
const tokensCreateForm = document.getElementById("tokens-create-form");
const tokensCreateNameInput = document.getElementById("tokens-create-name");
const tokensCreatedBanner = document.getElementById("tokens-created-banner");
const tokensRawValueEl = document.getElementById("tokens-raw-value");

function renderTokensList(tokens) {
  if (!tokensListEl) return;
  tokensListEl.innerHTML = "";
  if (!tokens.length) {
    const empty = document.createElement("p");
    empty.className = "tokens-empty";
    empty.textContent = t("tokens.empty");
    tokensListEl.appendChild(empty);
    return;
  }
  for (const tok of tokens) {
    const row = document.createElement("div");
    row.className = "tokens-row";

    // Two lines, name first (redesign v2): the name is what the user gave the
    // token and the only thing they recognise it by, so it is the headline.
    // Everything identifying-but-secondary goes on one muted line under it.
    const meta = document.createElement("div");
    meta.className = "tokens-meta";
    const name = document.createElement("span");
    name.className = "tokens-name";
    name.textContent = tok.name;
    meta.appendChild(name);

    const sub = document.createElement("div");
    sub.className = "tokens-sub mono";
    const prefix = document.createElement("span");
    prefix.className = "tokens-prefix";
    prefix.textContent = `${tok.prefix}…`;
    sub.appendChild(prefix);
    // Last use is the actionable fact — it is what tells you whether revoking
    // this token will break something. Creation date was dropped from the row:
    // it never answered a question the user actually had.
    const used = document.createElement("span");
    used.className = "tokens-last-used";
    used.textContent = tok.last_used_at
      ? t("tokens.last_used_at", { when: formatRelativeTime(tok.last_used_at) })
      : t("tokens.never_used");
    sub.appendChild(document.createTextNode(" · "));
    sub.appendChild(used);
    meta.appendChild(sub);
    row.appendChild(meta);

    const revokeBtn = document.createElement("button");
    revokeBtn.type = "button";
    revokeBtn.className = "btn-text danger tokens-revoke-btn";
    revokeBtn.textContent = t("tokens.revoke");
    revokeBtn.addEventListener("click", async () => {
      if (!window.confirm(t("tokens.revoke_confirm"))) return;
      const resp = await fetch(buildPath(`/api/me/tokens/${encodeURIComponent(tok.id)}`), { method: "DELETE" });
      if (resp.ok) await refreshTokensList();
    });
    row.appendChild(revokeBtn);

    tokensListEl.appendChild(row);
  }
}

async function refreshTokensList() {
  const resp = await fetch(buildPath("/api/me/tokens"));
  if (!resp.ok) return;
  const tokens = await resp.json();
  renderTokensList(tokens);
}

function resetTokensDialog() {
  if (tokensCreatedBanner) tokensCreatedBanner.classList.add("hidden");
  if (tokensRawValueEl) tokensRawValueEl.textContent = "";
  if (tokensCreateNameInput) tokensCreateNameInput.value = "";
}

// ---------------------------------------------------------------------------
// UI language: en -> ru -> de -> en.
//
// Until now the interface language came only from navigator.languages, with no
// way to override it — a German-locale browser could not read the app in
// English. The stored choice wins over detection; clearing it (not offered in
// the UI) falls back to the browser.
//
// The label deliberately carries NO data-i18n: it shows the endonym, which is
// the same string in every locale, and applyI18n() would overwrite it.
const LOCALE_CYCLE = ["en", "ru", "de"];
const LOCALE_ENDONYM = { en: "English", ru: "Русский", de: "Deutsch" };

export function syncLocaleControl() {
  const label = document.getElementById("locale-toggle-label");
  if (label) label.textContent = LOCALE_ENDONYM[state.locale] || LOCALE_ENDONYM.en;
}

document.getElementById("locale-toggle-btn")?.addEventListener("click", async () => {
  const next = LOCALE_CYCLE[(LOCALE_CYCLE.indexOf(state.locale) + 1) % LOCALE_CYCLE.length];
  const loaded = await loadLocaleScript(next);
  if (!loaded) return;
  state.locale = next;
  try {
    localStorage.setItem("vts_locale", next);
  } catch (err) {
    /* not persisting is survivable; the current page is already switched */
  }
  applyI18nToPage();
  // applyI18nToPage() only touches [data-i18n] nodes. Labels built in JS —
  // the prompt and delivery pills, which read t() at render time — keep the
  // old language until their widget is rebuilt, so rebuild them here.
  // Both take the current selection as an argument, so re-rendering must not
  // (and does not) reset what the user picked.
  repaintJsBuiltLabels();
  // applyI18nToPage() rewrites every [data-i18n] node, which includes the theme
  // label — re-sync it (and the endonym, which it must NOT translate).
  syncThemeControl(readStoredTheme());
  syncLocaleControl();
});

// Widgets whose visible text is produced by t() in JS rather than by a
// data-i18n attribute. applyI18nToPage() cannot reach them, so every locale
// change has to rebuild them explicitly — passing the CURRENT selection so the
// repaint is purely cosmetic.
function repaintJsBuiltLabels() {
  if (promptSelect) {
    renderPromptMultiselect(promptSelect, promptsCache, getSelectedPrompts());
  }
  if (deliverySelect && deliveryTargetsList().length > 0) {
    renderDeliveryMultiselect(deliverySelect, selectedDeliveryRefs(deliverySelect));
  }
  // The preset pill: its label comes from presetLabel(), which translates a
  // SYSTEM preset through `preset.system.<id>`. The key is translated in every
  // locale, but nothing re-ran it on a switch, so a German UI kept showing the
  // Russian "По умолчанию". updatePresetSaveBtn() repaints the label (and the
  // dirty badge) from the CURRENT selection, so this is purely cosmetic.
  updatePresetSaveBtn();
  // The segmented filter's labels are copied from the select's options, which
  // applyI18nToPage() has just retranslated — copy them across again.
  renderFilterTypeSegments();
  // Processing rows render their state line through t() too.
  document.querySelectorAll(".task").forEach((card) => {
    if (card._runtime && card._elements) renderTaskRuntime(card);
  });
  // The presets MANAGER names a system preset the same way the pill does,
  // through presetLabel() and `preset.system.<id>` — the server sends a fixed
  // English name because the preset has no database row. The pill is already
  // repainted above; an open dialog was not, so it kept showing "Default" in
  // every language. (There was a second updatePresetSaveBtn() call here whose
  // comment claimed the pill ran "below" — it ran above, and the call was a
  // no-op repeat: vts-6rrh.)
  if (presetsDialog?.open) renderPresetsListFromCache();
  // Last: every row's words are in the new language now, and the tags get the
  // width those leave.
  for (const list of [taskList, libraryList]) if (list) refitRowTags(list);
}

// ---------------------------------------------------------------------------
// Theme: system -> light -> dark -> system.
//
// "System" is the absence of the data-theme attribute, not a third value:
// styles.css themes the dark case through
//   @media (prefers-color-scheme: dark) :root:not([data-theme="light"])
// so no attribute means "follow the OS", and an explicit choice always wins.
// The stored value is therefore only ever "light", "dark", or absent — the
// same contract the inline anti-flash script in index.html reads.
const THEME_CYCLE = ["system", "light", "dark"];
const THEME_LABEL_KEY = { system: "theme.system", light: "theme.light", dark: "theme.dark" };

function readStoredTheme() {
  try {
    const v = localStorage.getItem("vts_theme");
    return v === "light" || v === "dark" ? v : "system";
  } catch (err) {
    // Private mode or storage disabled: behave as if nothing was ever chosen.
    return "system";
  }
}

function applyTheme(mode) {
  const root = document.documentElement;
  if (mode === "light" || mode === "dark") {
    root.setAttribute("data-theme", mode);
  } else {
    root.removeAttribute("data-theme");
  }
  try {
    if (mode === "system") localStorage.removeItem("vts_theme");
    else localStorage.setItem("vts_theme", mode);
  } catch (err) {
    /* not persisting is survivable; the current page still themes correctly */
  }
  syncThemeControl(mode);
}

// The <meta name="theme-color"> pair in index.html is keyed on the OS
// preference, which cannot express "user chose light while the OS is dark".
// Once a manual choice exists we drop the media-scoped tags and pin a single
// value; going back to system restores the pair.
function syncThemeColorMeta(mode) {
  const head = document.head;
  if (!head) return;
  head.querySelectorAll('meta[name="theme-color"]').forEach((el) => el.remove());
  const add = (content, media) => {
    const m = document.createElement("meta");
    m.setAttribute("name", "theme-color");
    m.setAttribute("content", content);
    if (media) m.setAttribute("media", media);
    head.appendChild(m);
  };
  if (mode === "light") add("#c5532a");
  else if (mode === "dark") add("#191512");
  else {
    add("#c5532a", "(prefers-color-scheme: light)");
    add("#191512", "(prefers-color-scheme: dark)");
  }
}

function syncThemeControl(mode) {
  const label = document.getElementById("theme-toggle-label");
  if (label) {
    label.setAttribute("data-i18n", THEME_LABEL_KEY[mode] || THEME_LABEL_KEY.system);
    label.textContent = t(THEME_LABEL_KEY[mode] || THEME_LABEL_KEY.system);
  }
  for (const name of THEME_CYCLE) {
    document.getElementById(`theme-icon-${name}`)?.classList.toggle("hidden", name !== mode);
  }
  syncThemeColorMeta(mode);
}

document.getElementById("theme-toggle-btn")?.addEventListener("click", () => {
  const next = THEME_CYCLE[(THEME_CYCLE.indexOf(readStoredTheme()) + 1) % THEME_CYCLE.length];
  applyTheme(next);
});

// While the choice is "system", a live OS switch must repaint immediately.
// Only the label and meta need touching — the CSS media block already does
// the colours on its own.
window.matchMedia?.("(prefers-color-scheme: dark)")?.addEventListener?.("change", () => {
  if (readStoredTheme() === "system") syncThemeControl("system");
});

syncThemeControl(readStoredTheme());

document.getElementById("tokens-btn")?.addEventListener("click", async () => {
  if (!tokensDialog) return;
  resetTokensDialog();
  await refreshTokensList();
  if (typeof tokensDialog.showModal === "function") {
    tokensDialog.showModal();
  } else {
    tokensDialog.setAttribute("open", "");
  }
});

document.getElementById("tokens-close-btn")?.addEventListener("click", () => {
  tokensDialog?.close();
});

tokensCreateForm?.addEventListener("submit", async (event) => {
  event.preventDefault();
  const name = (tokensCreateNameInput?.value || "").trim();
  if (!name) return;
  const resp = await fetch(buildPath("/api/me/tokens"), {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ name }),
  });
  if (!resp.ok) return;
  const created = await resp.json();
  if (tokensRawValueEl) tokensRawValueEl.textContent = created.token;
  tokensCreatedBanner?.classList.remove("hidden");
  if (tokensCreateNameInput) tokensCreateNameInput.value = "";
  await refreshTokensList();
});

document.getElementById("tokens-copy-btn")?.addEventListener("click", async () => {
  const value = tokensRawValueEl?.textContent || "";
  if (!value) return;
  try {
    await navigator.clipboard.writeText(value);
  } catch {
    // Fallback for browsers without async clipboard
    const range = document.createRange();
    range.selectNode(tokensRawValueEl);
    const sel = window.getSelection();
    sel.removeAllRanges();
    sel.addRange(range);
  }
});
