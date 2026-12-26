"""Migration 0037 through alembic itself, on real rows (vts-1qvg).

The tag tests run on a `create_all` schema, which cannot see the migration
file. As test_migration_0036_chain.py does, this runs the real thing:

    upgrade 0036 -> seed -> upgrade head -> tag -> downgrade 0036 -> upgrade head
"""
from __future__ import annotations

import uuid

import pytest
from alembic import command
from sqlalchemy.exc import IntegrityError

from tests.test_migration_0036_chain import _columns, _sql, chain  # noqa: F401 - a fixture

BEFORE = "0036_drop_task_content_columns"
USER = uuid.UUID("00000000-0000-0000-0000-0000000000b2")
OTHER = uuid.UUID("00000000-0000-0000-0000-0000000000b3")


def _tag(tag_id: uuid.UUID, user_id: uuid.UUID, name: str) -> tuple[str, dict]:
    return (
        "INSERT INTO tags (id, user_id, name, name_key, created_at) "
        "VALUES (:id, :u, :n, :k, now())",
        {"id": tag_id, "u": user_id, "n": name, "k": name.casefold()},
    )


def _rows(table: str) -> int:
    return _sql([(f"SELECT count(*) AS n FROM {table}", {})])[0]["n"]


def test_upgrade_downgrade_upgrade_on_real_rows(chain):  # noqa: F811
    recording = uuid.uuid4()
    command.upgrade(chain, BEFORE)
    assert "tags" in _columns("recordings")
    _sql([
        *(("INSERT INTO users (id, username, created_at) VALUES (:id, :n, now())",
           {"id": user, "n": str(user)}) for user in (USER, OTHER)),
        ("INSERT INTO recordings (id, user_id, artifact_dir, title, created_at, updated_at) "
         "VALUES (:id, :u, '/a', 'Kept', now(), now())", {"id": recording, "u": USER}),
    ])

    # Upgrade: the unused JSON column goes, the two tables come.
    command.upgrade(chain, "head")
    assert "tags" not in _columns("recordings")
    assert _columns("tags") == {"id", "user_id", "name", "name_key", "created_at"}
    assert _columns("recording_tags") == {"recording_id", "tag_id"}

    # A key is one user's: a second spelling is refused, another user has his own.
    work, spare = uuid.uuid4(), uuid.uuid4()
    _sql([_tag(work, USER, "Work"), _tag(spare, USER, "Spare"), _tag(uuid.uuid4(), OTHER, "Work")])
    with pytest.raises(IntegrityError, match="uq_tags_user_key"):
        _sql([_tag(uuid.uuid4(), USER, "WORK")])
    link = "INSERT INTO recording_tags (recording_id, tag_id) VALUES (:r, :t)"
    _sql([(link, {"r": recording, "t": tag}) for tag in (work, spare)])
    # A deleted tag leaves its recordings, not the other way round.
    _sql([("DELETE FROM tags WHERE id = :id", {"id": spare})])
    assert _rows("recording_tags") == 1
    assert _rows("recordings") == 1

    # Downgrade: the column comes back as it always was, the tables go, the
    # tagged recording stays.
    command.downgrade(chain, BEFORE)
    assert _columns("tags") == set() == _columns("recording_tags")
    assert _sql([("SELECT title, tags FROM recordings", {})]) == [{"title": "Kept", "tags": []}]

    # And up again, over the restored column.
    command.upgrade(chain, "head")
    assert "tags" not in _columns("recordings")
    assert (_rows("tags"), _rows("recording_tags"), _rows("recordings")) == (0, 0, 1)
