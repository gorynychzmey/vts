// record/actions.js — the recording page's actions: a visible "Share" and a
// "⋮" menu (rename, edit tags, download media, restart summary, apply a
// prompt, archive, delete).
// ES module. It uses the classic scripts' globals: the by-id actions
// (renameRecording, saveRecordingTags, downloadMediaFrom,
// restartSummaryConfirmed, openRestartFinalDialog, archiveTaskConfirmed,
// deleteTaskConfirmed), the share dialog (openShareDialog), the tag field
// (createTagField, showCardTagsError, loadTags), closeAllMenus, statusPred,
// api, apiErrorText, apiErrorDetail and t — all defined by the time a module
// runs.
//
// The markup is fixed in index.html inside #record-actions, a node
// record/side.js moves between the side column and the title row; it is
// wired once here. Which menu entries show follows the recording and its
// task (the same reach as the library and task cards):
//   Rename, Edit tags        always
//   Download media           the recording has media
//   Restart summary          the task's capabilities.can_restart_summary
//   Apply a prompt…          the task's capabilities.can_restart_final_summary
//                            (the cards ask the same flags)
//   Archive                  a task that is finished and not archived
//   Delete                   a task
import { closeTab, recordingName, renderHeader } from "./header.js";
import { mediaAvailable } from "./media.js";
import { resultTabs } from "./tabs.js";

function shareLabel(tab) {
  if (tab.kind === "prompt") return tab.label;
  const key = `share.${tab.name}`;
  const label = t(key);
  return label === key ? tab.name : label;
}

// The share source for the page (see share.js): the result tabs the strip
// shows, the transcript also as subtitles right after it, each read from the
// address its tab reads. The file names are built from the recording id: a
// title would be cut to 12 ASCII characters by the file-name rule, and a
// title in Cyrillic would leave nothing of it. A new object per open, which
// the dialog tells stale loads apart by.
export function recordShareSource(ctx) {
  const rid = encodeURIComponent(ctx.recording.id);
  const options = [];
  for (const tab of resultTabs(ctx)) {
    options.push({ tab: tab.name, label: shareLabel(tab), textPath: tab.textPath });
    if (tab.kind === "transcript") {
      options.push({
        tab: "transcript", view: "subtitles", label: t("share.subtitles"),
        textPath: `/api/recordings/${rid}/subtitles`,
      });
    }
  }
  return {
    key: `record:${ctx.recording.id}`,
    options,
    // Never rejects: an empty text keeps the dialog's Share button disabled
    // instead of sharing an error message as the file.
    async loadText(option) {
      try {
        const body = await api(option.textPath);
        return typeof body === "string" ? body : String(body ?? "");
      } catch (err) {
        console.warn("share text failed to load", err);
        return "";
      }
    },
    fileBase: String(ctx.recording.id),
    pageUrl: `${window.location.origin}/r/${ctx.recording.id}`,
  };
}

// Which entries the menu shows for ctx = {recording, task}.
export function menuEntries(ctx) {
  const status = String((ctx.task && ctx.task.status) || "");
  // The server's own rule (ARCHIVABLE_STATUSES), as the cards read it: not
  // "finished" (a canceled task is finished, yet the server refuses it; one
  // awaiting input is not, yet it archives).
  const archivable = Boolean(ctx.task) && statusPred.canArchive(status);
  return {
    rename: true,
    tags: true,
    // The page's own rule: a canceled or archived task's media is shown as
    // not available, so the menu does not offer to download it either.
    download: mediaAvailable(ctx),
    restart: Boolean(ctx.task) && statusPred.canRestartSummary(ctx.task),
    apply: Boolean(ctx.task) && statusPred.canRestartFinalSummary(ctx.task),
    archive: archivable,
    delete: Boolean(ctx.task),
  };
}

// Mount the actions into `slotEl` (#record-actions), once per page;
// ctx = {recording, task, refresh, ...}. Returns
//   refresh()  show the menu entries ctx allows now
export function mountActions(ctx, slotEl) {
  const shareBtn = slotEl.querySelector(".record-share-btn");
  const menuBtn = slotEl.querySelector(".record-menu-btn");
  const menu = slotEl.querySelector(".record-menu");
  const title = document.getElementById("record-title");
  const nameEdit = document.getElementById("record-name-edit");
  const nameInput = document.getElementById("record-name-input");
  const nameOk = document.getElementById("record-name-ok");
  const nameCancel = document.getElementById("record-name-cancel");
  const nameError = document.getElementById("record-name-error");

  function showNameError(text) {
    nameError.textContent = text || "";
    nameError.hidden = !text;
  }
  const tagsHost = document.getElementById("record-tags-edit");

  function refresh() {
    // A deleted recording has nothing left to share or act on.
    slotEl.hidden = Boolean(ctx.deleted);
    if (ctx.deleted) menu.classList.remove("open");
    const allowed = menuEntries(ctx);
    menu.querySelectorAll("[data-action]").forEach((item) => {
      item.hidden = !allowed[item.dataset.action];
    });
    // A separator only between two groups that both show something.
    const rows = [...menu.children];
    rows.forEach((row, i) => {
      if (!row.classList.contains("menu-sep")) return;
      const shown = (el) => el.dataset.action && !el.hidden;
      const before = rows.slice(0, i).some(shown);
      const nextSep = rows.findIndex((el, j) => j > i && el.classList.contains("menu-sep"));
      const after = rows.slice(i + 1, nextSep < 0 ? rows.length : nextSep).some(shown);
      row.hidden = !(before && after);
    });
  }

  // ---- Rename, in place of the title ----
  let renaming = false;
  function startRename() {
    renaming = true;
    nameInput.value = recordingName(ctx.recording);
    nameInput.disabled = false;
    nameOk.disabled = false;
    showNameError("");
    title.hidden = true;
    nameEdit.hidden = false;
    nameInput.focus();
    nameInput.select();
  }
  function endRename() {
    renaming = false;
    showNameError("");
    nameEdit.hidden = true;
    title.hidden = false;
  }
  async function commitRename() {
    if (!renaming || nameInput.disabled) return;
    nameInput.disabled = true;
    nameOk.disabled = true;
    try {
      const updated = await renameRecording(ctx.recording.id, nameInput.value.trim());
      ctx.recording = { ...ctx.recording, ...updated };
      endRename();
      renderHeader(ctx);
    } catch (err) {
      // Keep the editor open so the user can retry or cancel, and say why.
      console.error("rename failed", err);
      showNameError(apiErrorText(err));
      nameInput.disabled = false;
      nameOk.disabled = false;
      nameInput.focus();
    }
  }
  nameOk.addEventListener("click", () => void commitRename());
  nameCancel.addEventListener("click", endRename);
  nameInput.addEventListener("keydown", (event) => {
    if (event.key === "Enter") {
      event.preventDefault();
      void commitRename();
    } else if (event.key === "Escape") {
      event.preventDefault();
      event.stopPropagation();
      endRename();
    }
  });

  // ---- Edit tags, under the meta line ----
  let editingTags = false;
  function startTags() {
    if (editingTags) return;
    editingTags = true;
    // Esc tears the field down, and that must not then save on the blur it
    // causes.
    let closed = false;
    let saving = false;
    const finish = () => {
      closed = true;
      editingTags = false;
      tagsHost.hidden = true;
      tagsHost.replaceChildren();
    };
    const save = async () => {
      if (closed || saving) return;
      saving = true;
      showCardTagsError(tagsHost, "");
      field.commitPending();
      let tags;
      try {
        tags = await saveRecordingTags(ctx.recording.id, field.getNames());
      } catch (err) {
        saving = false;
        console.error("saving tags failed", err);
        showCardTagsError(tagsHost, apiErrorDetail(err) || t("tags.save_failed"));
        return;
      }
      finish();
      ctx.recording = { ...ctx.recording, tags };
      renderHeader(ctx);
      void loadTags();
    };
    const field = createTagField({
      container: tagsHost,
      initial: (Array.isArray(ctx.recording.tags) ? ctx.recording.tags : []).map((tag) => tag.name),
      onSubmit: () => void save(),
      onLeave: () => void save(),
      onCancel: () => {
        if (!closed && !saving) finish();
      },
    });
    tagsHost.hidden = false;
    field.focus();
  }

  // ---- The actions ----
  const ACTIONS = {
    rename: startRename,
    tags: startTags,
    async download(item) {
      const rid = encodeURIComponent(ctx.recording.id);
      await downloadMediaFrom(`/api/recordings/${rid}/media`, ctx.recording.id, recordingName(ctx.recording), item);
    },
    async restart() {
      if ((await restartSummaryConfirmed(ctx.task.id, "full")) !== null) await ctx.refresh();
    },
    async apply() {
      await openRestartFinalDialog(ctx.task, { onDone: () => ctx.refresh() });
    },
    async archive() {
      if (await archiveTaskConfirmed(ctx.task.id)) await ctx.refresh();
    },
    async delete() {
      // Deletes the recording and every run of it (vts-6ybt): close the tab
      // (or go back to the list when the tab may not be closed).
      if (await deleteTaskConfirmed(ctx.task.id, ctx.recording && ctx.recording.id)) closeTab();
    },
  };

  async function act(name, item) {
    const action = ACTIONS[name];
    if (!action || ctx.deleted || !menuEntries(ctx)[name]) return;
    try {
      await action(item);
    } catch (err) {
      console.error(`${name} failed`, err);
      window.alert(apiErrorText(err));
    }
  }

  shareBtn.addEventListener("click", () => openShareDialog(recordShareSource(ctx)));

  menuBtn.addEventListener("click", (event) => {
    // The document's click handler closes every menu; this one must not be
    // closed by the click that opens it.
    event.stopPropagation();
    const open = menu.classList.contains("open");
    closeAllMenus();
    if (!open) {
      refresh();
      menu.classList.remove("opens-up");
      menu.classList.add("open");
      // At the foot of the side column the panel can run past the bottom
      // of the window; open it upwards when there is room above instead.
      const panel = menu.getBoundingClientRect();
      const button = menuBtn.getBoundingClientRect();
      if (panel.bottom > window.innerHeight && button.top - panel.height > 0) menu.classList.add("opens-up");
    }
  });
  // closeAllMenus() and Escape (menus-focus.js) close the panel without
  // knowing this button; follow the panel's state instead.
  new MutationObserver(() => {
    menuBtn.setAttribute("aria-expanded", String(menu.classList.contains("open")));
  }).observe(menu, { attributes: true, attributeFilter: ["class"] });
  menu.addEventListener("click", (event) => {
    const item = event.target instanceof Element ? event.target.closest("[data-action]") : null;
    menu.classList.remove("open");
    if (item) void act(item.dataset.action, item);
  });

  refresh();
  return { refresh };
}
