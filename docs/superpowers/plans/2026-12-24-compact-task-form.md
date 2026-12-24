# Compact New-Task Form Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** The new-task form opens with source, preset and "+"; the single settings are collapsed into a summary line and expand in place.

**Architecture:** The existing controls stay the same elements in `#task-form`. A container around them is hidden with the `hidden` attribute. A new classic script renders the summary from the live form and owns the expanded state.

**Tech Stack:** Classic browser scripts, CSS, i18n tables in `vts/static/i18n`, Playwright scenarios in `tests/ui`.

**Spec:** `docs/superpowers/specs/2026-12-24-compact-task-form-design.md`

## Global Constraints

- "+" (`#submit-btn`) stays as it is and starts the task at once.
- Always collapsed on page load; the state is not stored; the same on all widths.
- In `.reprocess-mode` (the "Process again" dialog) the settings are always expanded, without button, summary and the "for this task only" line.
- Element ids and names of today's controls do not change.
- Texts in en, ru, de. New keys:

| Key | en | ru | de |
|---|---|---|---|
| `new_task.customize` | Customize | Настроить | Anpassen |
| `new_task.collapse` | Collapse | Свернуть | Einklappen |
| `new_task.this_task_only` | For this task only | Только для этой задачи | Nur für diese Aufgabe |
| `new_task.no_transcript` | No transcript | Без транскрипта | Ohne Transkript |
| `new_task.summary_delivery` | Delivery: {names} | Доставка: {names} | Zustellung: {names} |
| `new_task.summary_tags` | Tags: {names} | Теги: {names} | Tags: {names} |

## Review Focus

- Transcript switched off: prompts, speakers and "no stop" are not sent, so the summary must not list them; it says "No transcript".
- File source: audio only is ignored for files, so it is not in the summary while "File" is chosen.
- Very long or many prompt, target and tag names: the summary wraps or shortens, no horizontal scroll at 375 px; names go in as text, never as HTML.
- Settings changed while a slow preset load is still running: the summary shows what the form holds after it, and never "undefined" or an empty separator before it.
- Pressing "+" while collapsed with typed but unconfirmed tag text: the tag is still sent, and the summary shows it after collapsing.

### Task 1: Collapsed form and live summary

**Files:**
- Create: `vts/static/js/task-form-summary.js` (loaded after `delivery.js` and before `start.js`)
- Modify: `vts/static/index.html` (form markup, script tag), `vts/static/styles.css`, `vts/static/i18n/{en,ru,de}.js`, `vts/static/js/task-form.js`, `task-submit.js`, `tags.js`, `delivery.js`, `record/reprocess-dialog.js` where a hook is needed
- Modify: `scripts/live_check_ui.mjs` and the scenarios in `tests/ui` that use a control which is now hidden
- Test: `tests/ui/scenarios/compact-task-form.mjs`

**Interfaces:**
- `#task-settings`: the container with every control of today's `.options-row` except the preset, and the `.tags-row`; `hidden` when collapsed.
- `#task-settings-toggle`: button, `aria-controls="task-settings"`, `aria-expanded`; text from `new_task.customize` / `new_task.collapse`.
- `#task-settings-summary`: shown only when collapsed; a click expands. The toggle is the keyboard control; the summary is plain text for a screen reader, not a second tab stop.
- `#task-settings-changed`: "For this task only" and a button that does what `#preset-save-btn` does, with the same label ("Save as preset" or "Save changes"); shown only when expanded and `presetDirty`.
- `setTaskSettingsOpen(open: boolean): void`
- `renderTaskSettingsSummary(): void`, called wherever `updatePresetSaveBtn()` is, on source-type change, on tag changes, and on a language switch.
- `taskSettingsSummaryParts(): string[]`, joined with " · ", in this order: audio only, transcript (or "No transcript"), speakers, no stop for review, prompts, delivery, language, tags. Switched-off settings and language "auto" are left out. Prompts and delivery name the first entry and add "+N" for the rest.

- [ ] **Step 1: Write the failing scenario** with these checks, at 390 × 844 and 1200 × 800, locale en, one own preset "Meeting" (transcript, speakers, prompts Summary/Tasks/Decisions, delivery Outline, language ru) as the default:
  - on load `#task-settings` is not visible, `aria-expanded` is `"false"`, the summary reads `Transcript · Speakers · Summary +2 · Delivery: Outline · Russian`, and the card is less than 320 px high at 390 px
  - a click on the button, and separately on the summary, shows the controls; focus stays on the button
  - switching speakers off and adding the tag "work": after collapsing the summary reads `Transcript · Summary +2 · Delivery: Outline · Russian · Tags: work`, `#preset-dirty-badge` is visible, nothing is lost on expanding again
  - "For this task only" is visible exactly while expanded and changed
  - "+" while collapsed posts the same body as while expanded
  - after a successful POST: collapsed, summary of the preset, badge gone; after a refused POST (422): changes kept
  - a refusal that names a setting expands the form
  - each line of Review Focus above
  - after a page reload the form is collapsed
- [ ] **Step 2: Run it.** From `tests/ui`: `node -e 'import("./scenarios/compact-task-form.mjs").then(async m=>{console.log(JSON.stringify(await m.run()));process.exit(0)})'`. Expected: failures, `#task-settings` not found.
- [ ] **Step 3: Implement** markup, script, styles and texts. Move no control out of `#task-form`; the delivery resend row that the dialog inserts after `#delivery-select-field` must still work.
- [ ] **Step 4: Run it again.** Expected: no failures.
- [ ] **Step 5: The dialog.** Extend `tests/ui/scenarios/reprocess-dialog-form.mjs`: opened from a collapsed and from an expanded form, all settings are visible without button and summary; after closing, the form is back in the state it was in. Implement, run, pass.
- [ ] **Step 6: Adapt the other scenarios and `scripts/live_check_ui.mjs`:** they open the settings through the button, as a person does. Add one shared helper in `tests/ui/harness.mjs`: `openTaskSettings(page): Promise<void>`. Weaken no assertion. `mobile-new-task-form.mjs` checks its layout after expanding.
- [ ] **Step 7: Run the whole UI suite** (`VTS_UI_JOBS=5 node run.mjs` in `tests/ui`), `make ui-inventory`, `make ui-inventory-check`, and the Python tests that read static files or i18n tables. Expected: all pass.
- [ ] **Step 8: Look at it.** Screenshots at 390 × 844 and 1200 × 800, collapsed and expanded, in ru and de.
- [ ] **Step 9: Commit** `feat(ui): the new-task form opens with source, preset and "+" (vts-esuy)`.
