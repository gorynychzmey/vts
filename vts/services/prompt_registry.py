from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any

VALID_SOURCES = {"system", "user"}


@dataclass(frozen=True)
class SystemPromptDef:
    key: str
    file: str
    i18n_name_key: str
    display_name: str


SYSTEM_PROMPTS: list[SystemPromptDef] = [
    SystemPromptDef("summary", "global_prompt.md", "prompt.system.summary", "Summary"),
]


def list_system_prompts() -> list[SystemPromptDef]:
    return list(SYSTEM_PROMPTS)


def system_prompt_keys() -> set[str]:
    return {p.key for p in SYSTEM_PROMPTS}


def parse_ref(value: dict | str) -> tuple[str, str]:
    if isinstance(value, str):
        source, _, ref_id = value.partition(":")
    elif isinstance(value, dict):
        source = str(value.get("source", ""))
        ref_id = str(value.get("id", ""))
    else:
        raise ValueError(f"invalid prompt ref: {value!r}")
    if source not in VALID_SOURCES:
        raise ValueError(f"invalid prompt source: {source!r}")
    if not ref_id:
        raise ValueError("prompt ref id must not be empty")
    return source, ref_id


def ref_to_dict(source: str, id: str) -> dict:
    return {"source": source, "id": id}


def ref_key(source: str, id: str) -> str:
    return f"{source}:{id}"


async def unknown_prompt_error(repo: Any, user_id: uuid.UUID, refs: list[dict]) -> str | None:
    """Why one of `refs` names no prompt the user can run, or None.

    A system ref must be a built-in key; a user ref a UUID of one of the
    user's own prompts. `repo` is a `Repo`.
    """
    for ref in refs:
        source, ident = str(ref.get("source")), str(ref.get("id"))
        if source == "system" and ident not in system_prompt_keys():
            return f"unknown system prompt: {ident}"
        if source == "user":
            try:
                prompt_id = uuid.UUID(ident)
            except ValueError:
                return f"invalid prompt id: {ident}"
            if await repo.get_prompt(user_id, prompt_id) is None:
                return f"unknown prompt: user:{ident}"
    return None
