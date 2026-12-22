from __future__ import annotations

from typing import Any

from vts.services.prompt_registry import ref_key


def _copied(entries: Any) -> list[dict[str, Any]]:
    """A fresh list of fresh dicts, so the caller can reassign a JSON column."""
    return [dict(e) for e in entries if isinstance(e, dict)] if isinstance(entries, list) else []


def upsert_result_entry(
    entries: Any, source: str, id: str, name: str, path: str, status: str
) -> list[dict[str, Any]]:
    """Insert or update one entry of a recording's prompt-result index.

    Returns a FRESH list (with copied entry dicts) for
    ``Repo.set_task_prompt_results``; ``entries`` is left unmutated. It is the
    very list SQLAlchemy loaded for the JSON column, and an in-place change is
    not change-tracked, so a later commit would silently drop the write (e.g.
    the second of two finalize steps).
    """
    result = _copied(entries)
    target = ref_key(source, id)
    for entry in result:
        if ref_key(str(entry.get("source")), str(entry.get("id"))) == target:
            entry.update(name=name, path=path, status=status)
            return result
    result.append(
        {"source": source, "id": id, "name": name, "path": path, "status": status}
    )
    return result
