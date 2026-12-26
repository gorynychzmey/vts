(function() {
  // Entry point of ui://vts/summary: a recording's summary, with a switcher
  // to its other prompt results. Another result is fetched through
  // get_recording_prompt_result, the same tool a model would read it with.
  var MSGS = {
    en: { loading: "Loading…", failed: "The result could not be loaded.", empty: "This result is empty.",
      cancelled: "Cancelled.", untitled: "Untitled recording", summary: "Summary",
      regen: "Regenerate…", run: "Re-run", cancel: "Cancel",
      warningSame: "All prompt results will be computed again. This takes a few minutes.",
      warningChanged: "Added prompts will be computed; removed results are kept in the history; the others stay. This takes a few minutes.",
      running: "Computing the prompts… new results appear here when they are ready.",
      regenFailed: "Computing the prompts failed.",
      // By plural category (Intl.PluralRules); {n} is the count.
      dropped: { one: "{n} deleted delivery target was skipped.",
        other: "{n} deleted delivery targets were skipped." },
      refusals: {
        run_in_progress: "This recording is still being processed. Try again when it has finished.",
        run_failed: "The last processing of this recording failed. Retry or cancel it in the VTS web app first.",
        run_paused: "The processing of this recording is paused. Resume or cancel it in the VTS web app first.",
        run_awaiting_input: "The processing of this recording waits for its voices to be named. Finish or cancel it in the VTS web app first.",
        archived: "The recording is archived and cannot be processed again.",
        no_media: "The recording's media is gone, and what was saved is not enough to process it again.",
        stage_after_change: "Settings changed at an earlier stage, so this run cannot start from the prompts.",
        language_unknown: "The recording's language is not known, so the prompts cannot be computed from the kept transcript.",
        unknown_prompt: "One of the chosen prompts no longer exists.",
        delivery_target: "A delivery target of this recording no longer exists." } },
    ru: { loading: "Загружаю…", failed: "Не удалось загрузить результат.", empty: "Этот результат пуст.",
      cancelled: "Отменено.", untitled: "Запись без названия", summary: "Саммари",
      regen: "Перегенерировать…", run: "Запустить", cancel: "Отмена",
      warningSame: "Все результаты промптов будут вычислены заново. Это займёт несколько минут.",
      warningChanged: "Будут вычислены добавленные промпты; результаты убранных сохранятся в истории; остальные останутся. Это займёт несколько минут.",
      running: "Промпты вычисляются… новые результаты появятся здесь, когда будут готовы.",
      regenFailed: "Не удалось вычислить промпты.",
      dropped: { one: "{n} удалённый адрес доставки пропущен.",
        few: "{n} удалённых адреса доставки пропущены.",
        many: "{n} удалённых адресов доставки пропущены.",
        other: "{n} удалённого адреса доставки пропущены." },
      refusals: {
        run_in_progress: "Эта запись ещё обрабатывается. Повторите, когда обработка завершится.",
        run_failed: "Последняя обработка этой записи не удалась. Сначала повторите или отмените её в веб-приложении VTS.",
        run_paused: "Обработка этой записи на паузе. Сначала продолжите или отмените её в веб-приложении VTS.",
        run_awaiting_input: "Обработка этой записи ждёт разметки голосов. Сначала завершите или отмените её в веб-приложении VTS.",
        archived: "Запись в архиве, её нельзя обработать заново.",
        no_media: "Медиафайл записи удалён, а сохранённых данных не хватает, чтобы обработать её заново.",
        stage_after_change: "Настройки изменены на более раннем этапе, поэтому запуск с промптов невозможен.",
        language_unknown: "Язык записи неизвестен, поэтому промпты нельзя вычислить по сохранённой расшифровке.",
        unknown_prompt: "Одного из выбранных промптов больше нет.",
        delivery_target: "Одного из адресов доставки этой записи больше нет." } },
    de: { loading: "Wird geladen…", failed: "Das Ergebnis konnte nicht geladen werden.", empty: "Dieses Ergebnis ist leer.",
      cancelled: "Abgebrochen.", untitled: "Aufnahme ohne Titel", summary: "Zusammenfassung",
      regen: "Neu erzeugen…", run: "Starten", cancel: "Abbrechen",
      warningSame: "Alle Prompt-Ergebnisse werden neu berechnet. Das dauert einige Minuten.",
      warningChanged: "Hinzugefügte Prompts werden berechnet; entfernte Ergebnisse bleiben im Verlauf erhalten; die übrigen bleiben bestehen. Das dauert einige Minuten.",
      running: "Die Prompts werden berechnet… neue Ergebnisse erscheinen hier, sobald sie fertig sind.",
      regenFailed: "Die Prompts konnten nicht berechnet werden.",
      dropped: { one: "{n} gelöschtes Zustellziel wurde übersprungen.",
        other: "{n} gelöschte Zustellziele wurden übersprungen." },
      refusals: {
        run_in_progress: "Diese Aufnahme wird noch verarbeitet. Versuchen Sie es nach Abschluss erneut.",
        run_failed: "Die letzte Verarbeitung dieser Aufnahme ist fehlgeschlagen. Wiederholen Sie sie zuerst in der VTS-Web-App oder brechen Sie sie ab.",
        run_paused: "Die Verarbeitung dieser Aufnahme ist angehalten. Setzen Sie sie zuerst in der VTS-Web-App fort oder brechen Sie sie ab.",
        run_awaiting_input: "Die Verarbeitung dieser Aufnahme wartet auf die Stimmzuordnung. Schließen Sie sie zuerst in der VTS-Web-App ab oder brechen Sie sie ab.",
        archived: "Die Aufnahme ist archiviert und kann nicht erneut verarbeitet werden.",
        no_media: "Die Mediendatei der Aufnahme fehlt, und die gespeicherten Daten reichen nicht aus, um sie erneut zu verarbeiten.",
        stage_after_change: "Die Einstellungen wurden in einer früheren Stufe geändert; ein Start bei den Prompts ist nicht möglich.",
        language_unknown: "Die Sprache der Aufnahme ist unbekannt; die Prompts lassen sich nicht aus dem vorhandenen Transkript berechnen.",
        unknown_prompt: "Einer der gewählten Prompts existiert nicht mehr.",
        delivery_target: "Ein Zustellziel dieser Aufnahme existiert nicht mehr." } },
  };
  // For the model, not the user: always English.
  var SWITCHED = "In the VTS summary view the user is now reading";
  var RERUN = "In the VTS summary view the user started reprocessing from the prompts stage";
  // The refusal codes `reprocess_recording` puts first in its error text
  // ("code: ..."), and the texts of the other refusals it passes through. A
  // code is read only at the start: the same word inside another refusal's
  // text (a prompt or a target named "archived") is not that refusal.
  // A run that has stopped says so after its code; it is not "still being
  // processed", and waiting for it changes nothing.
  var REFUSALS = [
    [/^\s*run_in_progress:.* is failed\b/, "run_failed"],
    [/^\s*run_in_progress:.* is paused\b/, "run_paused"],
    [/^\s*run_in_progress:.* is awaiting_input\b/, "run_awaiting_input"],
    [/^\s*run_in_progress\b/, "run_in_progress"], [/^\s*archived:/, "archived"],
    [/^\s*no_media:/, "no_media"], [/^\s*stage_after_change:/, "stage_after_change"],
    [/^\s*language_unknown:/, "language_unknown"],
    [/unknown (system )?prompt|invalid prompt id/i, "unknown_prompt"],
    [/delivery target/i, "delivery_target"],
  ];
  function refusalText(message) {
    for (var i = 0; i < REFUSALS.length; i++) {
      if (REFUSALS[i][0].test(message || "")) return msgs.refusals[REFUSALS[i][1]];
    }
    return message || msgs.regenFailed;
  }
  function droppedText(count) {
    var forms = msgs.dropped;
    var category = "other";
    try {
      category = new Intl.PluralRules(msgsLang).select(count);
    } catch (e) {
      category = count === 1 ? "one" : "other";
    }
    return (forms[category] || forms.other).replace("{n}", String(count));
  }
  // Task statuses after which there is nothing more to wait for.
  var FINISHED = { completed: true, failed: true, canceled: true, archived: true, deleted: true };

  var bridge = VtsAppBridge.connect({ name: "vts-summary", version: "1" });
  var msgs = MSGS.en;
  var msgsLang = "en";
  var data = null;
  var showing = null;
  var request = 0; // which switch is current; a slow earlier answer is dropped

  function $(attr) { return document.querySelector("[" + attr + "]"); }
  function setStatus(text) { $("data-status").textContent = text || ""; }

  function applyHostContext() {
    var lang = VtsHostContext.apply(bridge.hostContext);
    msgs = MSGS[lang] || MSGS.en;
    msgsLang = MSGS[lang] ? lang : "en";
    $("data-regen").textContent = msgs.regen;
    $("data-regen-run").textContent = msgs.run;
    $("data-regen-cancel").textContent = msgs.cancel;
    updateWarning();
  }

  function reportSize() {
    bridge.reportSize(document.documentElement.scrollWidth, document.documentElement.scrollHeight);
  }
  if (window.ResizeObserver) new ResizeObserver(reportSize).observe(document.body);

  function label(result) {
    return result.ref === data.summary_ref ? msgs.summary : result.name;
  }

  function renderSwitcher() {
    var box = $("data-switcher");
    box.innerHTML = "";
    var results = data.results || [];
    // One result needs no switcher.
    box.hidden = results.length < 2;
    results.forEach(function(result) {
      var b = document.createElement("button");
      b.type = "button";
      b.setAttribute("data-ref", result.ref);
      b.setAttribute("aria-pressed", String(result.ref === showing));
      b.textContent = label(result);
      b.addEventListener("click", function() { switchTo(result); });
      box.appendChild(b);
    });
  }

  function showMarkdown(text) {
    VtsMarkdown.render($("data-markdown"), text);
    setStatus(text && text.trim() ? "" : msgs.empty);
  }

  async function switchTo(result) {
    if (result.ref === showing) return;
    var mine = ++request;
    showing = result.ref;
    renderSwitcher();
    setStatus(msgs.loading);
    try {
      var res = await bridge.callTool("get_recording_prompt_result", {
        recording_id: data.recording_id, ref: result.ref,
      });
      if (mine !== request) return;
      showMarkdown((res.structuredContent || {}).content || "");
      bridge.updateModelContext(SWITCHED + " \"" + result.name + "\" (" + result.ref
        + ") of recording " + data.recording_id + ".");
    } catch (e) {
      if (mine !== request) return;
      $("data-markdown").innerHTML = "";
      setStatus(msgs.failed);
    }
  }

  function show(next) {
    data = next || {};
    showing = data.ref;
    $("data-title").textContent = data.title || msgs.untitled;
    renderSwitcher();
    showMarkdown(data.markdown || "");
    var regen = data.regenerate || {};
    $("data-regen").hidden = !regen.available;
  }

  // --- Regenerate: a reprocess from the prompts stage ---
  // The same set as the recording has: every prompt result is computed again.
  // A changed set: only the added prompts are computed, a removed prompt's
  // result moves to the history, the others stay. The panel says which
  // applies and runs nothing until the user confirms.
  function selectedRefs() {
    return Array.from(document.querySelectorAll("[data-regen-prompts] input:checked"))
      .map(function(box) { return box.value; });
  }

  function currentRefs() { return (data && data.regenerate && data.regenerate.current) || []; }

  function sameSet(a, b) {
    return a.length === b.length && a.every(function(ref) { return b.indexOf(ref) >= 0; });
  }

  function updateWarning() {
    var el = $("data-regen-warning");
    if (!el) return;
    el.textContent = sameSet(selectedRefs(), currentRefs()) ? msgs.warningSame : msgs.warningChanged;
  }

  function updateRunState() {
    updateWarning();
    $("data-regen-run").disabled = !selectedRefs().length;
  }

  async function openRegen() {
    var panel = $("data-regen-panel");
    var box = $("data-regen-prompts");
    box.innerHTML = "";
    panel.hidden = false;
    $("data-regen").hidden = true;
    var prompts = [];
    try {
      var res = await bridge.callTool("list_prompts", {});
      var sc = res.structuredContent || {};
      prompts = Array.isArray(sc) ? sc : (sc.result || []);
    } catch (e) {
      prompts = [];
    }
    var current = currentRefs();
    prompts.forEach(function(p) {
      var ref = p.source + ":" + p.id;
      var label = document.createElement("label");
      var input = document.createElement("input");
      input.type = "checkbox";
      input.value = ref;
      input.checked = current.indexOf(ref) >= 0;
      input.addEventListener("change", updateRunState);
      var text = document.createElement("span");
      text.textContent = ref === "system:summary" ? msgs.summary : p.name;
      label.appendChild(input);
      label.appendChild(text);
      box.appendChild(label);
    });
    updateRunState();
  }

  function closeRegen() {
    $("data-regen-panel").hidden = true;
    $("data-regen").hidden = !(data && data.regenerate && data.regenerate.available);
  }

  function sleep(ms) { return new Promise(function(r) { setTimeout(r, ms); }); }

  async function restoreAfterFailedRun() {
    try {
      var res = await bridge.callTool("show_summary", { recording_id: data.recording_id });
      show(res.structuredContent || {});
    } catch (e) {
      closeRegen();
    }
  }

  async function runRegen() {
    var refs = selectedRefs();
    if (!refs.length) return;
    $("data-regen-run").disabled = true;
    var started;
    try {
      started = (await bridge.callTool("reprocess_recording", {
        recording_id: data.recording_id, start_stage: "prompts", options: { prompts: refs },
      })).structuredContent || {};
    } catch (e) {
      // Refused before anything was cleared: the summary on screen is still
      // true, so bring the Regenerate… control back next to the error.
      closeRegen();
      setStatus(refusalText(e.message));
      return;
    }
    $("data-regen-panel").hidden = true;
    $("data-switcher").hidden = true;
    $("data-markdown").innerHTML = "";
    // A count, not the ids: they mean nothing to the user. The ids stay in
    // the tool result (dropped_delivery) for the model.
    var dropped = (started.dropped_delivery || []);
    var note = dropped.length ? droppedText(dropped.length) : "";
    setStatus(msgs.running + (note ? " " + note : ""));
    var all = sameSet(refs, currentRefs());
    bridge.updateModelContext(RERUN + " for recording " + data.recording_id + " (task " + started.task_id
      + "): " + (all ? "all prompt results are computed again (" + refs.join(", ") + ")"
        : "the added prompts are computed, removed results are kept in the history, the others stay (now "
          + refs.join(", ") + ")") + ".");
    var pollMs = Math.max(0.01, Number((data.regenerate || {}).poll_sec) || 5) * 1000;
    var status = "";
    // Bounded: a view left open on a task that never finishes stops asking
    // after an hour rather than polling forever.
    var deadline = Date.now() + 60 * 60 * 1000;
    while (Date.now() < deadline) {
      await sleep(pollMs);
      try {
        status = String(((await bridge.callTool("get_status", { task_id: started.task_id })).structuredContent || {}).status || "");
      } catch (e) {
        continue; // a missed poll is not a failure; ask again
      }
      if (FINISHED[status]) break;
    }
    if (status !== "completed") {
      // Show what the recording has now rather than the old text, and keep
      // the Regenerate… control so the user can try again.
      await restoreAfterFailedRun();
      setStatus(msgs.regenFailed);
      return;
    }
    try {
      var res = await bridge.callTool("show_summary", { recording_id: data.recording_id });
      show(res.structuredContent || {});
      setStatus(note);
    } catch (e) {
      setStatus(msgs.failed);
    }
  }

  $("data-regen").addEventListener("click", openRegen);
  $("data-regen-cancel").addEventListener("click", closeRegen);
  $("data-regen-run").addEventListener("click", runRegen);

  bridge.on("tool-result", function(result) {
    if (result.isError) {
      setStatus(((result.content || [])[0] || {}).text || msgs.failed);
      return;
    }
    show(result.structuredContent || {});
  });
  bridge.on("tool-cancelled", function() { setStatus(msgs.cancelled); });
  bridge.on("host-context", applyHostContext);

  bridge.ready.then(function() {
    applyHostContext();
    setStatus(msgs.loading);
  }).catch(function() { setStatus(msgs.failed); });
})();
