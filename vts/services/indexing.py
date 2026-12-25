"""Indexing a recording into searchable chunks (vts-twe7 / VOS-131).

Ties three pieces together: split the transcript on speaker turns and time
(`chunking`), embed the pieces (`embeddings`), store them against the RECORDING
(which outlives the task, so the corpus does too).

**Re-indexing replaces, it does not diff.** A transcript changes whenever
speakers are resolved or renamed, and a diff would have to decide which stored
chunk "is" which after the text moved. Getting that wrong leaves passages that
no longer exist in the transcript but still answer searches — a silent, growing
wrongness. Deleting and re-inserting is cheap here (a recording is tens of
chunks) and cannot drift.

**Embed before deleting.** The old index is only removed once the new vectors
are in hand, so a gateway outage costs a re-index rather than the corpus: the
transaction rolls back with the working index still in place.

**Not under a lock a user waits for.** `reindex_task` keeps the caller's
transaction open while it embeds, which suits the pipeline. A save of voices'
names commits first and takes the two halves apart (vts-63dt): what to index
under its locks (`chunks_to_index`), the rest after them (`index_committed`).
"""
from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass
from typing import Any, Protocol

from sqlalchemy import delete, text
from sqlalchemy.ext.asyncio import AsyncSession

from vts.db.models import TranscriptChunk
from vts.services.chunking import chunk_entries

logger = logging.getLogger(__name__)


class Embedder(Protocol):
    async def embed(self, texts: list[str]) -> list[list[float]]: ...


async def index_recording(
    session: AsyncSession,
    recording: Any,
    entries: Any,
    *,
    embedder: Embedder,
    model_name: str,
) -> int:
    """(Re)build a recording's chunk index. Returns the number of chunks.

    The caller commits: indexing runs inside the transaction that produced the
    transcript, so a failure anywhere leaves neither a half-written index nor a
    task marked complete on the strength of one.
    """
    chunks = chunk_entries(entries)
    # Embed FIRST. If the gateway is down this raises before anything is
    # deleted, and the previous index survives the rollback.
    vectors = await _embed_chunks(chunks, embedder)
    await _replace_chunks(session, recording, chunks, vectors, model_name)
    return len(chunks)


async def _embed_chunks(chunks: list[dict[str, Any]], embedder: Embedder) -> list[list[float]]:
    if not chunks:
        return []
    vectors = await embedder.embed([c["text"] for c in chunks])
    if len(vectors) != len(chunks):
        # The client already guards this; checking again here keeps the
        # mismatch from becoming a silent zip() truncation that pairs
        # vectors with the wrong passages.
        raise RuntimeError(
            f"embedder returned {len(vectors)} vectors for {len(chunks)} chunks"
        )
    return vectors


async def _replace_chunks(
    session: AsyncSession, recording: Any, chunks: list[dict[str, Any]],
    vectors: list[list[float]], model_name: str,
) -> None:
    await session.execute(
        delete(TranscriptChunk).where(TranscriptChunk.recording_id == recording.id)
    )
    # Flush the delete before inserting: the unique (recording_id, chunk_index)
    # would otherwise collide with the rows being replaced.
    await session.flush()

    for chunk, vector in zip(chunks, vectors):
        session.add(TranscriptChunk(
            recording_id=recording.id,
            user_id=recording.user_id,
            chunk_index=chunk["index"],
            text=chunk["text"],
            start_sec=chunk["start"],
            end_sec=chunk["end"],
            speakers=list(chunk["speakers"]),
            embedding=vector,
            embedding_model=model_name,
        ))
    await session.flush()


async def guarded_index(
    session: AsyncSession,
    recording: Any,
    entries: Any,
    *,
    embedder: Embedder,
    model_name: str,
) -> int:
    """`index_recording` inside a SAVEPOINT, so a failure costs only the index.

    Catching the exception is not enough, and the difference is not academic
    (vts-al4r). A failure inside `flush()` leaves the session in a rolled-back
    state, so the CALLER's next `commit()` raises PendingRollbackError — and at
    the resolve endpoint that session also holds the speaker decisions and the
    re-rendered transcript. A wrong-dimension embedding would therefore answer
    500 and discard a rename the user had just made: derived data taking user
    input down with it, which is exactly what this module claims not to do.

    `begin_nested()` issues a SAVEPOINT; rolling it back discards the chunk
    writes and leaves the surrounding transaction usable.
    """
    try:
        async with session.begin_nested():
            return await index_recording(
                session, recording, entries, embedder=embedder, model_name=model_name
            )
    except Exception:
        logger.exception(
            "failed to index recording %s; the caller's transaction is unaffected",
            getattr(recording, "id", "?"),
        )
        return 0


async def reindex_task(session: AsyncSession, task: Any, settings: Any) -> int:
    """(Re)index the recording a task produced. Returns the chunk count.

    The pipeline's entry point, at the end of a run and when matching changes
    the text. A user's save of voices' names goes through `chunks_to_index` and
    `index_committed`, which share its parts, so the paths cannot drift into
    indexing differently.

    Never raises. Indexing is derived data: a corpus that is briefly stale is a
    smaller problem than a completed transcript that reports failure, or a
    speaker rename that appears not to save. The failure is logged and the next
    run picks it up.
    """
    recording = await _recording_to_index(session, task, settings)
    return await reindex_recording(session, recording, settings) if recording is not None else 0


async def _recording_to_index(session: AsyncSession, task: Any, settings: Any) -> Any:
    """The recording of `task`, synced from it; None when indexing is off or
    that failed, which is logged."""
    if not _embedding_model(settings):
        return None

    from vts.db.repo import Repo

    try:
        return await Repo(session).upsert_recording_for_task(task)
    except Exception:
        # Nothing has been written to the index yet, so nothing to roll back.
        logger.exception("failed to index task %s", getattr(task, "id", "?"))
        return None


@dataclass(frozen=True)
class ChunksToIndex:
    recording_id: uuid.UUID
    chunks: list[dict[str, Any]]


async def chunks_to_index(
    session: AsyncSession, task: Any, settings: Any,
) -> ChunksToIndex | None:
    """The part of `reindex_task` that belongs in the transaction that changes
    the transcript: the recording is synced, and its text read while the
    caller's lock keeps it the caller's own. None when there is nothing to do.
    Never raises, like `reindex_task`."""
    recording = await _recording_to_index(session, task, settings)
    if recording is None:
        return None

    from vts.api._helpers.artifact_store import _load_transcript_entries

    try:
        return ChunksToIndex(
            recording.id, chunk_entries(_load_transcript_entries(recording.artifact_dir)),
        )
    except Exception:
        logger.exception("failed to index recording %s", recording.id)
        return None


# Whoever holds the recording for longer replaces its text and indexes that.
_STORE_LOCK_TIMEOUT = "10s"


async def index_committed(session: AsyncSession, planned: ChunksToIndex, settings: Any) -> int:
    """The other part, after the commit: embedded with no lock held and no
    transaction open, then stored under the recording's lock, if the text is
    still the one that was embedded. Otherwise whoever replaced it sees to the
    index. Returns the chunk count. Commits. Never raises: the change stands,
    and the index is stale until the next one."""
    from vts.api._helpers.artifact_store import _load_transcript_entries
    from vts.db.repo import Repo
    from vts.services.voice_names_undo import settle_transcript

    recording_id, chunks = planned.recording_id, planned.chunks
    try:
        vectors = await _embed_chunks(chunks, _embedding_client(settings))
        await session.execute(text(f"SET LOCAL lock_timeout = '{_STORE_LOCK_TIMEOUT}'"))
        recording = await Repo(session).lock_recording(recording_id)
        if recording is None or not recording.artifact_dir:
            await session.commit()
            return 0
        # A save that failed may have left its text; nobody would index the
        # one that comes back.
        await settle_transcript(session, recording.artifact_dir)
        if chunk_entries(_load_transcript_entries(recording.artifact_dir)) != chunks:
            await session.commit()
            logger.info("recording %s has another text by now; not indexed", recording_id)
            return 0
        await _replace_chunks(session, recording, chunks, vectors, _embedding_model(settings))
        await session.commit()
    except Exception:
        logger.exception("failed to index recording %s; its search index is stale", recording_id)
        try:
            await session.rollback()
        except Exception:  # noqa: BLE001 - logged above
            pass
        return 0
    logger.info("indexed recording %s into %d chunks", recording_id, len(chunks))
    return len(chunks)


async def reindex_recording(session: AsyncSession, recording: Any, settings: Any) -> int:
    """(Re)index a recording from the transcript in its own directory.

    Keyed by the recording alone, without resyncing it from a task: restoring a
    version (vts-6ybt) puts back the recording's own columns, and a task's
    current options must not overwrite them. Never raises, like `reindex_task`.
    """
    model_name = _embedding_model(settings)
    if not model_name:
        return 0

    from vts.api._helpers.artifact_store import _load_transcript_entries

    try:
        entries = _load_transcript_entries(recording.artifact_dir)
        count = await guarded_index(
            session, recording, entries, embedder=_embedding_client(settings),
            model_name=model_name,
        )
        if count:
            logger.info("indexed recording %s into %d chunks", recording.id, count)
        return count
    except Exception:
        # Anything before the savepoint — loading the transcript, building the
        # client — cannot have written, so there is nothing to roll back.
        logger.exception("failed to index recording %s", getattr(recording, "id", "?"))
        return 0


def _embedding_client(settings: Any) -> Embedder:
    from vts.services.embeddings import EmbeddingClient

    return EmbeddingClient(
        url=str(settings.llm_url),
        api_key=settings.llm_api_key,
        model=_embedding_model(settings),
        timeout_seconds=int(getattr(settings, "embedding_timeout_seconds", 120)),
        batch_size=int(getattr(settings, "embedding_batch_size", 32)),
    )


def _embedding_model(settings: Any) -> str:
    """The configured embedding model, or "" when indexing is off."""
    if not getattr(settings, "embedding_enabled", True):
        return ""
    return str(getattr(settings, "embedding_model", "") or "")
