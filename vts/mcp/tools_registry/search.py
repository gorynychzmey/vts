"""Corpus search as an MCP tool (vts-uurt / VOS-132).

Deliberately the same code path as the HTTP endpoint: both call
`services.corpus_search.search_corpus`, so the threshold and the relevance
rules cannot drift apart. VOS-132 requires that explicitly, and two call sites
that merely agree today would not stay agreed.

The tool returns EVIDENCE — passages, positions, scores — and never a composed
answer. VTS is a retrieval server; the reasoning belongs to the client.
"""
from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from fastmcp import FastMCP
from fastmcp.apps.config import AppConfig
from fastmcp.exceptions import ToolError

from vts.db.session import get_db_session_factory
from vts.mcp.auth import mcp_authenticate
from vts.mcp.annotations import READ_ONLY
from vts.mcp.schemas import SearchHit, SearchResult
from vts.services.corpus_search import search_corpus


def _named_speakers(
    hit: Any, names_by_recording: dict[Any, dict[str, str]]
) -> list[str]:
    """Speaker labels replaced by names, where a name is known.

    The mapping is per-recording (vts-0ze3) and keyed by LABEL ("SPEAKER_03" -> "Диана"), never
    by position: a passage need not start with speaker 00, so pairing by order
    would put the wrong name on a quote. An unresolved label is returned
    unchanged rather than dropped — losing it would make a two-person passage
    look like a monologue.
    """
    labels = list(hit.speakers or [])
    if not labels or not hit.recording_id:
        return labels
    mapping = names_by_recording.get(hit.recording_id) or {}
    if not mapping:
        return labels
    return [mapping.get(str(x), str(x)) for x in labels]


def hit_links(
    *,
    recording_id: Any,
    start_sec: float,
    base_url: str | None,
) -> dict[str, str | None]:
    """The two ways to follow a hit, both addressed by the recording.

    * `transcript_url` reads the passage as JSON — the one for an assistant.
    * `player_url` opens that second on the recording page for a person
      (vts-0ze3). It is addressed by the recording, so the link lasts as long
      as the recording: the page plays the media while there is some and
      marks the cited sentence in the transcript either way.
    """
    root = (base_url or "").rstrip("/")
    at = int(float(start_sec or 0))
    transcript = (
        f"{root}/api/recordings/{recording_id}/transcript"
        f"?around_sec={at}&window_sec=60"
    )
    # The page marks the last sentence starting at or before ?t=, so the
    # link carries the hit's own start (to the millisecond, trailing zeros
    # dropped): floored to the second it named the sentence before (vts-f7cz).
    t = f"{float(start_sec or 0):.3f}".rstrip("0").rstrip(".")
    player = f"{root}/r/{recording_id}?t={t}"
    return {"transcript_url": transcript, "player_url": player}


def register(mcp: FastMCP) -> None:
    """Register this domain's tools on `mcp`."""

    # The result is shown in the ui://vts/search view by MCP Apps hosts
    # (vts-vtma.4); other hosts get exactly the result they always did.
    @mcp.tool(
        name="search_transcripts",
        annotations=READ_ONLY,
        app=AppConfig(resource_uri="ui://vts/search"),
    )
    async def _search_transcripts(
        query: str,
        limit: int = 20,
        offset: int = 0,
        threshold: float | None = None,
        recording_id: uuid.UUID | None = None,
        person: str | None = None,
        created_from: datetime | None = None,
        created_to: datetime | None = None,
    ) -> SearchResult:
        """Search your recordings for passages relevant to a question.

        Returns matching passages with their recording, speakers, timecodes and
        relevance score — evidence to reason over, not an answer.

        When nothing in the corpus is relevant enough, `hits` is EMPTY. That is
        a real answer: it means the recordings do not cover the question. Do not
        treat an empty result as a failure, and do not lower `threshold` to
        manufacture matches — the returned `threshold` tells you where the bar
        was.

        Each hit carries two links, and they do not last equally:

        * `transcript_url` reads the passage from the RECORDING — use this to
          expand a quote, or call `get_recording_transcript` with the hit's
          `recording_id` and `around_sec`. It keeps working after the job that
          produced the recording has been deleted.
        * `player_url` opens that second on the recording page for a person.
          It plays the media while there is some; after that the page shows
          the transcript only, never a dead link. Offer it as given —
          do not construct it yourself.

        Narrow WHERE to look before relevance is judged:

        * `person` — only recordings where that person was identified by voice
          (any part of the name, case-insensitive). Use `list_people` to see
          who is known. The identification belongs to the recording, so a
          recording whose task was deleted still matches.
        * `created_from` / `created_to` — the recording's date. EITHER bound
          may be used alone; an open-ended range is fine ("anything since
          March"). These are the recording's dates, not indexing dates.

        A filter that matches nobody returns an empty result rather than
        quietly searching everything.

        `total` is how many passages clear the threshold in the whole corpus;
        `returned` is how many are in this response. When `truncated` is true
        there is more evidence than you are holding — page through it with
        `offset` (or raise `limit`) before concluding anything, especially
        before saying the recordings do not mention something.
        """
        session_factory = get_db_session_factory()
        async with session_factory() as session:
            user, settings = await mcp_authenticate(session)
            try:
                hits, effective, total = await search_corpus(
                    session, uuid.UUID(user.id), query, settings,
                    threshold=threshold, limit=limit, offset=offset,
                    recording_id=recording_id, person=person,
                    created_from=created_from, created_to=created_to,
                )
            except ValueError as exc:
                # An unreachable offset is a caller mistake with a clear
                # remedy; say it plainly rather than surfacing a traceback.
                raise ToolError(str(exc)) from exc
            base_url = str(getattr(settings, "public_base_url", "") or "")
            # Chunks store SPEAKER_NN tags; the names live with the recording
            # (vts-0ze3), so they outlive the task that resolved the voices.
            # Translate here so a hit says who spoke instead of handing the
            # client a label to decode — one query for the whole page, and a
            # voice never identified simply keeps its label.
            from vts.db.repo import Repo

            names_by_recording = await Repo(session).speaker_labels_for_recordings(
                uuid.UUID(user.id),
                list(dict.fromkeys(h.recording_id for h in hits if h.recording_id)),
            )
            skipped = max(0, int(offset))
            return SearchResult(
                query=query,
                threshold=effective,
                total=total,
                returned=len(hits),
                offset=skipped,
                truncated=(skipped + len(hits)) < total,
                hits=[
                    SearchHit(
                        recording_id=h.recording_id,
                        source_task_id=h.source_task_id,
                        title=h.title,
                        text=h.text,
                        start_sec=h.start_sec,
                        end_sec=h.end_sec,
                        speakers=_named_speakers(h, names_by_recording),
                        score=h.score,
                        **hit_links(
                            recording_id=h.recording_id,
                            start_sec=h.start_sec,
                            base_url=base_url,
                        ),
                    )
                    for h in hits
                ],
            )
