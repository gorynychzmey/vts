// bootstrap.js — bootstrap(): the start-up sequence (called from start.js).
// ES module: record.js imports it too. It uses the classic scripts' globals
// (ensureI18nLoaded, applyI18nToPage, setVersionLabel, BUILD_VERSION,
// renderFilterTypeSegments, restoreFilters, syncSummaryToggle, syncSourceType,
// refreshAll, loadNextPage, loadLibraryPage, loadPushConfig,
// loadProgressWeights), which all exist by the time a module runs.
import { applyPendingSharedFileIfAny, applySharedUrlIfAny } from "./share-target.js";
import { syncLocaleControl } from "./tokens.js";

// The start-up steps every view of the page shares: the task list here, and
// the recording page's module, which calls it too.
export async function bootstrapCommon() {
  await ensureI18nLoaded();
  applyI18nToPage();
  syncLocaleControl();
  setVersionLabel(BUILD_VERSION);
}

export async function bootstrap() {
  await bootstrapCommon();
  renderFilterTypeSegments();
  syncSummaryToggle();
  syncSourceType();
  applySharedUrlIfAny();
  await applyPendingSharedFileIfAny();
  // Restore BEFORE the first task fetch, so the initial request already
  // carries the filters a reload is expected to preserve. Restoring after
  // refreshAll() would load an unfiltered list and then contradict it.
  restoreFilters();
  // Loads prompts, delivery and presets too — they are per-user, so they live
  // in refreshAll() rather than here (it also runs on every user switch).
  await refreshAll();
  // Infinite scroll: observe the sentinel once at bootstrap (refreshAll()
  // re-runs on user switches, so wiring here avoids duplicate observers).
  // Both lists page the same way, and each sentinel must only speak for its own
  // view: a hidden view's sentinel has a zero-size box, and letting it fire
  // would load pages nobody is looking at — or, worse, interleave with the
  // visible list's own paging.
  function sentinelIsVisible(el) {
    // offsetParent is null for anything inside a `hidden` container.
    return Boolean(el && el.offsetParent !== null);
  }

  const taskSentinelObserver = new IntersectionObserver((entries) => {
    if (entries.some((e) => e.isIntersecting && sentinelIsVisible(e.target))) {
      void loadNextPage();
    }
  }, { rootMargin: "200px" });
  const _sentinelEl = document.getElementById("task-sentinel");
  if (_sentinelEl) taskSentinelObserver.observe(_sentinelEl);

  const librarySentinelObserver = new IntersectionObserver((entries) => {
    if (entries.some((e) => e.isIntersecting && sentinelIsVisible(e.target))) {
      void loadLibraryPage();
    }
  }, { rootMargin: "200px" });
  const _librarySentinel = document.getElementById("library-sentinel");
  if (_librarySentinel) librarySentinelObserver.observe(_librarySentinel);
  document.getElementById("library-load-more")
    ?.addEventListener("click", () => void loadLibraryPage());
  // Same call the observer makes; loadNextPage() already guards against
  // re-entry and against there being no next page.
  document.getElementById("task-load-more")
    ?.addEventListener("click", () => void loadNextPage());
  await loadPushConfig();
  await loadProgressWeights();
}
