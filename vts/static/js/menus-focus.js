// menus-focus.js — closing menus, Escape, focus return, tooltip focus handling.
// Classic script: shares the global scope with the files index.html loads before it.

// Entries that change state in place instead of opening a dialog: clicking one
// must NOT close the menu, or cycling the theme through its three states means
// reopening the menu twice. Everything else closes it, including a click on the
// page background.
// Closing a task menu has to lower its card too. The card is raised with
// .menu-open (z-index) so its panel paints over the cards below; closing only
// the panel left the card raised, and a card raised for nothing covers the
// menu a neighbour opens later — its entries ended up hidden under it.
function closeAllMenus() {
  document.querySelectorAll(".btn-menu.open").forEach((m) => m.classList.remove("open"));
  document.querySelectorAll(".task.menu-open").forEach((card) => {
    card.classList.remove("menu-open");
    card.querySelector(".task-menu-btn")?.setAttribute("aria-expanded", "false");
  });
}

const MENU_KEEPS_OPEN = new Set(["theme-toggle-btn", "locale-toggle-btn", "push-toggle-btn"]);

document.addEventListener("click", (event) => {
  const keepOpen =
    event.target instanceof Element &&
    MENU_KEEPS_OPEN.has(event.target.closest("button")?.id || "");
  if (!keepOpen) {
    closeAllMenus();
    const hdrBtn = document.getElementById("header-menu-btn");
    if (hdrBtn) hdrBtn.setAttribute("aria-expanded", "false");
  }
  // Close any open prompt-select popover whose container does not contain the click.
  document.querySelectorAll(".prompt-select.open").forEach((container) => {
    if (!container.contains(event.target)) {
      setPromptPopoverOpen(container, false);
    }
  });
});

// The button that opens the menu a given element sits in (task kebab, header
// burger): both wrappers hold it as their direct aria-haspopup child.
function menuToggleFor(el) {
  return el?.closest(".btn-menu-wrapper")?.querySelector(":scope > button[aria-haspopup]") || null;
}

// Escape closes whatever popover or menu is open and puts focus back on the
// button that opened it. The task and header menus had no Escape at all, and
// the popovers that did dropped focus on <body>, so a keyboard user had to tab
// in from the top of the page again. Handled here, the key does not also close
// a dialog the popover sits in: the first Escape closes the innermost thing.
document.addEventListener("keydown", (event) => {
  if (event.key !== "Escape") return;
  let handled = false;
  document.querySelectorAll(".prompt-select.open").forEach((container) => {
    setPromptPopoverOpen(container, false);
    container.querySelector(".prompt-select-toggle")?.focus({ preventScroll: true });
    handled = true;
  });
  const openMenu = document.querySelector(".btn-menu.open");
  if (openMenu) {
    const toggle = menuToggleFor(openMenu);
    closeAllMenus();
    document.getElementById("header-menu-btn")?.setAttribute("aria-expanded", "false");
    toggle?.focus({ preventScroll: true });
    handled = true;
  }
  if (handled) event.preventDefault();
});

// Closing a dialog returns focus to what opened it. The browser restores focus
// to the element focused before showModal() — but most dialogs open from a menu
// entry, and by the time the dialog closes that entry's menu is hidden, so focus
// fell to <body>. Remember the activator when a dialog opens; on close, if focus
// is lost, give it to the activator, or to its menu's button when the entry
// itself is gone.
let lastActivator = null;
document.addEventListener("click", (event) => {
  const el = event.target instanceof Element ? event.target.closest("button, a, [tabindex]") : null;
  if (el) lastActivator = el;
}, true);

function returnFocusOnClose(dialog) {
  new MutationObserver(() => {
    if (dialog.open) dialog._opener = lastActivator;
  }).observe(dialog, { attributes: true, attributeFilter: ["open"] });
  dialog.addEventListener("close", () => {
    const opener = dialog._opener;
    dialog._opener = null;
    const lost = !document.activeElement || document.activeElement === document.body;
    if (!lost || !opener) return;
    const target = opener.isConnected && opener.offsetParent !== null ? opener : menuToggleFor(opener);
    if (target && target.isConnected && target.offsetParent !== null) target.focus({ preventScroll: true });
  });
}
document.querySelectorAll("dialog").forEach(returnFocusOnClose);

// A tooltip must not outlive the pointer (reported: hover a button, click it,
// move away — the bubble stayed until you clicked somewhere empty).
//
// The cause is that a mouse click FOCUSES the button, and the reveal rule lists
// `:focus` so that touch taps — which have no hover at all — can show a tooltip
// on a phone. Dropping `:focus` would take that away, so instead the mouse case
// is marked: when the pointer leaves a focused tooltip button, it is flagged and
// the CSS hides the bubble while the flag is on. The flag clears when focus
// moves on or the pointer returns, so nothing is permanently suppressed.
document.addEventListener("pointerleave", (event) => {
  const el = event.target;
  if (!(el instanceof HTMLElement) || !el.hasAttribute?.("data-tooltip")) return;
  // Only a real pointer. A touch "tap" also emits pointerleave, and marking
  // there would hide the very tooltip the tap was meant to reveal.
  if (event.pointerType && event.pointerType !== "mouse") return;
  if (document.activeElement === el) el.setAttribute("data-tooltip-dismissed", "");
}, true);

document.addEventListener("pointerenter", (event) => {
  const el = event.target;
  if (el instanceof HTMLElement) el.removeAttribute?.("data-tooltip-dismissed");
}, true);

document.addEventListener("focusout", (event) => {
  const el = event.target;
  if (el instanceof HTMLElement) el.removeAttribute?.("data-tooltip-dismissed");
}, true);

// Tooltips reveal on :focus (deliberately, so touch taps — which have no hover —
// can still show them). But a modal <dialog> moves focus PROGRAMMATICALLY twice,
// and both fire an unwanted tooltip that the user never asked for:
//   - on OPEN, showModal() autofocuses the dialog's first control (the ✕ close
//     button), whose tooltip then flashes clipped at the dialog's top edge;
//   - on CLOSE, focus returns to the trigger that opened the dialog, whose
//     tooltip then hangs until the next click (the "stuck tooltip" screenshot).
// Blur a data-tooltip button that receives such a programmatic focus, but only
// when it is NOT :focus-visible — a real keyboard user (roving focus ring) keeps
// their tooltip, and a later touch tap (outside the just-changed window) keeps
// working too.
function blurIfProgrammaticTooltipFocus(el) {
  if (!(el instanceof HTMLElement)) return;
  if (!el.hasAttribute("data-tooltip")) return;
  let focusVisible = false;
  try {
    focusVisible = el.matches(":focus-visible");
  } catch {
    // :focus-visible unsupported — treat as keyboard focus and leave it be.
    return;
  }
  if (!focusVisible) el.blur();
}

let dialogFocusGuardUntil = 0;
function markDialogFocusGuard() {
  // performance.now avoids Date.now; cleared next frame, so only the synchronous
  // programmatic focus change (open autofocus / close refocus) falls inside it.
  dialogFocusGuardUntil = performance.now() + 100;
  requestAnimationFrame(() => { dialogFocusGuardUntil = 0; });
}

if (typeof HTMLDialogElement !== "undefined") {
  // Wrap both open and close: showModal() autofocuses on open, close() returns
  // focus to the trigger — both synchronous, so marking the guard BEFORE calling
  // native puts that focus change inside the window. (The `close` EVENT fires
  // AFTER focus has already returned, too late to guard from there.)
  for (const name of ["showModal", "close", "requestClose"]) {
    const native = HTMLDialogElement.prototype[name];
    if (typeof native !== "function") continue;
    HTMLDialogElement.prototype[name] = function patchedDialogMethod(...args) {
      markDialogFocusGuard();
      return native.apply(this, args);
    };
  }
}

document.addEventListener("focusin", (event) => {
  if (performance.now() > dialogFocusGuardUntil) return;
  blurIfProgrammaticTooltipFocus(event.target);
});

refreshBtn.addEventListener("click", loadTasks);
form.addEventListener("submit", createTask);
// ---------------------------------------------------------------------------
