# User journeys

A journey is what a person (or an assistant) comes to this product to do,
from the first action to the last: paste a link and end up with a transcript
they can copy, save and share. Each journey below is walked by one automated
test, using only what that person can see and press (the web journeys) or the
tools by name through an MCP client (the MCP journeys), and ends by checking
the exact content that came out.

Journeys exist because narrow tests check one screen each, and a capability
can disappear between screens without any of them noticing.

**A journey changes or goes away only on the owner's decision.** If the
product changes under a journey, the product is wrong or the owner is asked;
the journey is not edited to fit. A change that removes or rewrites a journey
must say, in its message, that the owner decided so.

`tests/test_user_journeys_doc.py` keeps this file and the tests in step: every
journey here names an existing test file, and every journey test file is
listed here.

## Running them

- Web journeys (real Chromium, stubbed API): in `tests/ui`, `node run.mjs`
  runs every scenario, the journeys among them (files named `journey-*.mjs`).
- MCP journeys (real test database): `python -m pytest tests/mcp -k journey`
  with `VTS_TEST_DATABASE_URL` set as for the rest of the suite.
- The document check: `python -m pytest tests/test_user_journeys_doc.py`.

## 1. From a pasted link to a shared transcript

1. Paste a video link into the new-task form and submit it.
2. The task appears in Processing and, once it completes, in the Library
   marked New.
3. Open the recording; the transcript is readable.
4. Copy puts exactly the transcript on the clipboard, speaker names included.
5. Save downloads a file with that text and a sensible name.
6. Share offers the transcript and sends the same text.
7. The same three actions work on the Summary tab.

Run: `tests/ui/scenarios/journey-link-to-shared-transcript.mjs`

## 2. Several files from a phone become one recording

1. On a phone-sized screen, choose several audio or video files in one go.
2. They are listed, can be reordered, and are submitted as one task.
3. The result is one recording with one transcript, joined in the order set on
   the form, or by recording time when nobody moved a file.

Run: `tests/ui/scenarios/journey-several-files-from-a-phone.mjs`

## 3. Name the voices

1. Open a recording with unnamed voices and choose "Edit voices…".
2. Give one voice a known person and the other a new name; save.
3. The names appear in the transcript, in the list of speakers, and in what Copy
   and Save hand out.

Run: `tests/ui/scenarios/journey-name-the-voices.mjs`

## 4. Find a phrase in the archive and open the recording at that moment

1. Search the archive for a phrase.
2. Choose a hit.
3. The recording opens at the moment the phrase was said, with that sentence
   marked.

Run: `tests/ui/scenarios/journey-find-a-phrase-in-the-archive.mjs`

## 5. Process again, keep the old result until the new one is there

1. Start processing a finished recording again with a changed setting.
2. The run fails; the previous result is still there to read.
3. Retry the run.
4. It finishes and the new result replaces the old one.

Run: `tests/ui/scenarios/journey-process-again-fails-then-retry.mjs`

## 6. Pause, resume and cancel a run

1. Pause a running task in Processing.
2. Resume it and it continues.
3. Open its recording and cancel the processing; it stops for good.

Run: `tests/ui/scenarios/journey-pause-resume-cancel.mjs`

## 7. A link fails, with a readable reason, and is retried

1. Submit a link that cannot be downloaded.
2. The task fails and says why in plain words.
3. Retry it; it runs to the end.

Run: `tests/ui/scenarios/journey-failed-link-then-retry.mjs`

## 8. Rename, tag, filter by the tag, archive, delete

1. Rename a recording.
2. Give it a tag.
3. Filter the Library by that tag and find the recording.
4. Archive it: the media goes, the text stays.
5. Delete it; it is gone from the Library.

Run: `tests/ui/scenarios/journey-organise-the-archive.mjs`

## 9. A preset with one's own prompt gives a result with its own tab

1. Choose a preset that includes a prompt of one's own.
2. Submit a link with it.
3. The finished recording has a tab for that prompt's result, with its text.

Run: `tests/ui/scenarios/journey-preset-with-own-prompt.mjs`

## 10. Send a result to a delivery target and see that it arrived

1. Open a finished recording, choose "Process again…", another destination, and
   start from Delivery.
2. The run completes.
3. Under that run, "About processing" shows the destination and that the result
   is on its way, then, without a reload, that it was delivered, with a link to
   the delivered document.

Run: `tests/ui/scenarios/journey-send-result-to-a-destination.mjs`

## 11. MCP: submit a link, wait, read the transcript and a prompt result

1. `submit_video` with a link; the task is queued.
2. `get_transcript` says the transcript is not ready yet.
3. `wait_for_task` returns once the task is done.
4. `get_transcript` returns the transcript text; `get_prompt_result` returns
   the summary; `get_status` says completed.

Run: `tests/mcp/test_journey_submit_wait_read.py`

## 12. MCP: search, read the found recording, rename and tag it

1. `search_transcripts` finds the passage and the moment it starts.
2. `get_recording_transcript` around that moment returns the passage and its
   neighbour, not the whole recording.
3. `rename_recording` and `tag_recording` change the name and the tags.
4. `list_recordings` filtered by the tag returns the recording by its new name.

Run: `tests/mcp/test_journey_search_read_rename_tag.py`

## 13. MCP: process a recording again, wait, read the new result

1. `reprocess_recording` with another prompt; a new run is queued.
2. Meanwhile the result being made is reported missing, with what exists, and
   the unchanged result is still readable.
3. `wait_for_task` returns when the run is done.
4. `get_recording_prompt_result` returns the new text.

Run: `tests/mcp/test_journey_reprocess_wait_read.py`
