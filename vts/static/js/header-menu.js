// header-menu.js — header burger menu.
// Classic script: shares the global scope with the files index.html loads before it.

// ---------- Header burger menu ----------

const headerMenuBtn = document.getElementById("header-menu-btn");
const headerMenu = document.getElementById("header-menu");
if (headerMenuBtn && headerMenu) {
  headerMenuBtn.addEventListener("click", (e) => {
    e.stopPropagation();
    const isOpen = headerMenu.classList.contains("open");
    document.querySelectorAll(".btn-menu.open").forEach((m) => m.classList.remove("open"));
    if (!isOpen) {
      // Positioned by CSS against .btn-menu-wrapper, like the task menus.
      headerMenu.classList.add("open");
    }
    headerMenuBtn.setAttribute("aria-expanded", String(!isOpen));
  });
  // Closing on entry click is handled by the document-level listener, which
  // knows which entries are in-place toggles (MENU_KEEPS_OPEN).
}

