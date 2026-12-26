// session.js — current user, admin user switch, refreshAll().
// Classic script: shares the global scope with the files index.html loads before it.

async function loadMe() {
  let me;
  try {
    me = await api("/api/me");
  } catch (error) {
    if (state.actingAs) {
      // Forget the rejected user in storage only if it came from there: a
      // recording page's ?as_user= is this tab's alone, and the admin's
      // stored choice belongs to the other tabs.
      if (localStorage.getItem("vts_as_user") === state.actingAs) {
        localStorage.removeItem("vts_as_user");
      }
      state.actingAs = "";
      me = await api("/api/me");
    } else {
      throw error;
    }
  }
  state.me = me;
  state.authUser = String(me.requested_by || state.authUser);
  localStorage.setItem("vts_auth_user", state.authUser);
  // The admin marker is a badge now, not a suffix glued onto the username:
  // appending it meant the mono value contained prose, and it could not be
  // styled apart from the address it followed.
  authUserLabel.textContent = String(me.requested_by || "");
  document.getElementById("auth-admin-badge")?.classList.toggle("hidden", !me.is_admin);
  if (!state.actingAs && me.acting_as !== me.requested_by) {
    state.actingAs = me.acting_as;
    localStorage.setItem("vts_as_user", state.actingAs);
  }
}

async function loadAdminPanel() {
  if (!adminControls || !adminSelect) {
    return;
  }
  if (!state.me || !state.me.is_admin) {
    adminControls.classList.add("hidden");
    return;
  }
  adminControls.classList.remove("hidden");
  const response = await api("/api/admin/users").catch(() => ({ users: [] }));
  const users = new Set(response.users || []);
  users.add(state.me.requested_by);
  if (state.me.acting_as) {
    users.add(state.me.acting_as);
  }
  const sortedUsers = Array.from(users).sort((a, b) => a.localeCompare(b));
  adminSelect.innerHTML = "";
  sortedUsers.forEach((user) => {
    const option = document.createElement("option");
    option.value = user;
    option.textContent = user;
    adminSelect.appendChild(option);
  });
  adminSelect.value = state.me.acting_as;
}

async function applyAdminUser() {
  if (!adminSelect || !state.me) {
    return;
  }
  const selected = adminSelect.value.trim();
  if (!selected) {
    return;
  }
  if (selected === state.me.requested_by) {
    state.actingAs = "";
    localStorage.removeItem("vts_as_user");
  } else {
    state.actingAs = selected;
    localStorage.setItem("vts_as_user", state.actingAs);
  }
  await reloadForUser();
}

async function resetAdminUser() {
  state.actingAs = "";
  localStorage.removeItem("vts_as_user");
  await reloadForUser();
}

// After a user switch: the task list reloads in place; a recording page goes to
// the list, since the recording it shows may not belong to the new user.
async function reloadForUser() {
  if (recordPageId()) {
    location.assign("/");
    return;
  }
  resetComposerForUserSwitch();
  await refreshAll();
}

// The status flags every status rule reads. Without them each rule answers
// false: the lists still render, their rows offer no action, and the load is
// tried again until it succeeds (vts-0pcz).
const STATUS_CONFIG_RETRY_FIRST_MS = 2000;
const STATUS_CONFIG_RETRY_MAX_MS = 30000;
let statusConfigRetryTimer = null;
let statusConfigRetryMs = STATUS_CONFIG_RETRY_FIRST_MS;

async function loadStatusConfig() {
  clearTimeout(statusConfigRetryTimer);
  try {
    const cfg = await api("/api/status-config");
    if (cfg && cfg.status_flags) window.statusPred.setFlags(cfg.status_flags);
    if (cfg && Number.isFinite(cfg.tasks_page_size)) {
      state.taskPaging.pageSize = cfg.tasks_page_size;
    }
  } catch (err) {
    console.warn("loading the status flags failed", err);
  }
  if (statusPred.isLoaded()) return;
  statusConfigRetryTimer = setTimeout(() => void retryStatusConfig(), statusConfigRetryMs);
  statusConfigRetryMs = Math.min(statusConfigRetryMs * 2, STATUS_CONFIG_RETRY_MAX_MS);
}

// The flags came late: what was drawn without them is brought up to date. The
// rows on screen first (a run that finished meanwhile goes, the others get
// their action), then everything a reconnect re-reads.
async function retryStatusConfig() {
  await loadStatusConfig();
  if (!statusPred.isLoaded()) return;
  for (const row of taskList ? [...taskList.querySelectorAll(".task")] : []) {
    if (!row._runtime) continue;
    if (statusPred.leftProcessing(row._runtime.baseStatus)) await dropTaskRow(row);
    else renderTaskRuntime(row);
  }
  await resyncAfterReconnect();
}

// The per-user context every view needs: who is signed in, the admin panel,
// status predicates, tags and prompts. refreshAll() starts with it; the
// recording page calls it on its own.
async function loadUserContext() {
  await checkServerVersion();
  await loadMe();
  await loadAdminPanel();
  await loadStatusConfig();
  // Tags are per-user (vts-qwcj). Start from nothing, so a failed load for a
  // new user never leaves the previous user's list looking loaded; and load
  // them before the lists, whose tag filters are checked against them.
  tagsCache = [];
  tagsLoadedOk = false;
  peopleCache = [];
  peopleLoadedOk = false;
  await loadTags();
  // Prompts, delivery and presets are PER-USER, and refreshAll() is what runs on
  // an impersonation change — so they have to reload here. They used to be
  // bootstrap-only: switching user (or dropping impersonation) reloaded the task
  // list but left the previous user's prompts, destinations and presets in the
  // caches, which then showed in the composer and in every manager dialog.
  // Before loadTasks(): a task's finalize step labels resolve through
  // promptsCache, so a stale cache renders the wrong names on first paint.
  await loadPrompts();
}

async function refreshAll() {
  // The form's gate is opened by this load, or by none: a user switch brings
  // its own (task-form.js).
  const gate = composerGate;
  let composer;
  try {
    await loadUserContext();
    // The user was switched meanwhile: that switch's own load goes on.
    if (gate !== composerGate) return;
    // The list filters keep only tags this user has (and are saved); list
    // state, so not part of the shared context.
    pruneTagFilters();
    // The registry is read only if a filter names someone (else on focus).
    await loadChosenPeople();
    if (gate !== composerGate) return;
    prunePersonFilters();
    // Variants come with the adapters, and they are PER-USER too: the list
    // includes this user's own prompts. Loading only the entities left
    // deliveryState.variants empty everywhere except the delivery manager
    // (the one place that called loadDeliveryAdapters), so every other menu
    // showed the raw stored value — "user:<uuid>" for a prompt, and even
    // "redacted" untranslated for a fixed variant.
    // Together, not one after the other: the adapters (with the variants) and
    // the destinations come from different endpoints and neither reads the
    // other's result, so serialising them only added a round-trip to every
    // refresh (vts-4kcc). Both swallow their own failures, so neither can reject
    // this Promise.all and take the other down with it.
    const deliveryLoaded = await Promise.all([loadDeliveryAdapters(), loadDeliveryEntities()]);
    if (gate !== composerGate) return;
    renderDeliverySelectors();
    // Beside the task list, not after it: a press on "Create task" waits for it.
    // It reads the delivery data and the tags loaded above.
    composer = finishComposerLoad(gate, deliveryLoaded);
  } catch (err) {
    gate.settle();
    throw err;
  }
  void refreshPushState();
  await loadTasks();
  // The library is per-user like everything above, and refreshAll() is the
  // impersonation path — but it was loaded once, lazily, and never again, so
  // switching user kept showing the previous user's recordings (reported
  // 2026-10-11). Reset it, and reload now only if it is on screen; otherwise
  // the next visit to the tab loads it fresh.
  //
  // Only when the list belongs to someone else, though: refreshAll() also runs
  // at boot, and a Library click that landed while the boot was still inside
  // loadTasks() has already started this user's load — resetting it here threw
  // that load away and fetched the list a second time (vts-h96t).
  if (libraryScope !== state.actingAs) {
    resetLibraryState();
  }
  if (document.getElementById("view-library")?.hidden === false && libraryScope === null) {
    await loadLibrary();
  }
  await composer;
  connectEvents();
  startVersionWatcher();
  startDurationTicker();
}

