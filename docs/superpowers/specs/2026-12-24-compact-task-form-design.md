# Compact new-task form (vts-esuy)

Status: approved by Victor on 2026-12-24.

## Why

Creating a task should be about choosing a preset. The single settings stay
within reach, but no longer fill the first screen: on a phone (390 × 844) the
card takes 494 px today and the list below it starts at the lower edge.

## What the user sees

Collapsed, the state the form always starts in:

```
New Task                     [URL | File]
[ https://…                       ] [ + ]
[ Meeting ▾ ]            [ Customize ▾ ]
Transcript · Speakers · Summary +2 ·
Delivery: Outline · Russian
```

Expanded by "Customize", or by a click on the summary:

```
[ https://…                       ] [ + ]
[ Meeting · changed ▾ ]   [ Collapse ▴ ]
… all controls of today, tags included …
For this task only · Save as preset
```

## Behaviour

Decided by Victor (2026-12-06, 2026-12-24):

- "+" stays as it is and starts the task at once, without a step in between.
- A labelled button opens the settings. It is not called "Process": that reads
  as starting the task.
- A preset fills in the settings; each can be changed afterwards, for this task
  only.
- Tags are collapsed with the other settings.

Approved with this document:

- The summary describes the settings as they are now, not the stored preset:
  audio only, transcript, speakers, "no stop for review", prompts (first name
  and "+N"), delivery targets (likewise), language, tags. What is off is left
  out; a language left on "auto" too.
- Collapsing keeps the changes. The "changed" badge on the preset and the
  summary still show them. "For this task only · Save as preset" is shown only
  while something is changed; for an own preset it offers "Save changes", as
  the preset menu does.
- After a task was sent the form returns to the preset, as today, and collapses.
  A refused task leaves everything as it was.
- The expanded state is not remembered across page loads.
- The hint about deleted prompts in a preset stays visible when collapsed.
- "Process again" uses the same form. There the settings are the point: they
  are always expanded, without the button and the summary.
- The same on all screen widths.

## Not part of this

Ready-made presets (vts-ccf5), the filters above the list, a change to the
preset menu or the preset manager.

## Approaches

1. **Expand in place (chosen).** The controls stay the same elements in the same
   form; only their container is hidden. Everything that reads or fills them
   (presets, "Process again", drafts across a user switch) goes on working.
2. Settings in a dialog. More room on a phone, but it is a step in between, and
   the "Process again" dialog already borrows the form.
3. Drop the single settings and edit presets only. Smallest form, but one
   changed setting would need a preset of its own. Rejected by Victor.

## Notes for the builder

- One container around the options row (without the preset) and the tags row,
  hidden with `hidden`; the button carries `aria-expanded` and `aria-controls`.
- A setting may not be hidden while it is the reason for a refusal: an error
  about a setting expands the form.
- `scripts/live_check_ui.mjs` and about 28 UI scenarios use controls that are
  then hidden: they open the settings first, the way a person does.
- Texts in en, ru and de; `make ui-inventory` afterwards.
- Tests: collapsed at start and its height on a phone; summary follows every
  control and preset; sending while collapsed sends the full settings; changes
  survive collapsing and are gone after sending; "Process again" is expanded
  and gives the form back collapsed; keyboard and screen-reader state.
