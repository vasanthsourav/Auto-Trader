"""Strategy-comments data access — BRD 4.2.2 strategy detail page.

CRUD over ``strategy_comments``. Soft-delete on ``deleted_at`` so removed
comments stay queryable for audit while disappearing from the UI thread.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from app.database import client as db


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def _row(r: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": r["id"],
        "strategy_id": r["strategy_id"],
        "user_id": r["user_id"],
        "body": r["body"],
        "tag": r.get("tag") or "note",
        "created_at": r["created_at"],
        "updated_at": r["updated_at"],
        "deleted_at": r.get("deleted_at"),
    }


async def list_for_strategy(strategy_id: int,
                             include_deleted: bool = False,
                             limit: int = 200) -> list[dict[str, Any]]:
    sql = ("SELECT * FROM strategy_comments WHERE strategy_id = :sid"
           + ("" if include_deleted else " AND deleted_at IS NULL")
           + " ORDER BY created_at DESC LIMIT :lim")
    rows = await db.query(sql, {"sid": strategy_id, "lim": int(limit)})
    return [_row(r) for r in rows]


async def get(comment_id: int) -> dict[str, Any] | None:
    rows = await db.query(
        "SELECT * FROM strategy_comments WHERE id = :id", {"id": comment_id})
    return _row(rows[0]) if rows else None


async def create(*, strategy_id: int, user_id: int, body: str,
                 tag: str = "note") -> int:
    now = _now()
    return await db.insert(
        """INSERT INTO strategy_comments
             (strategy_id, user_id, body, tag, created_at, updated_at)
           VALUES (:sid, :uid, :b, :t, :now, :now)""",
        {"sid": strategy_id, "uid": user_id,
         "b": body[:65535], "t": tag[:32], "now": now},
    )


async def update_body(comment_id: int, *,
                      body: str | None = None,
                      tag: str | None = None) -> None:
    sets: list[str] = []
    params: dict[str, Any] = {"id": comment_id, "now": _now()}
    if body is not None:
        sets.append("body = :b")
        params["b"] = body[:65535]
    if tag is not None:
        sets.append("tag = :t")
        params["t"] = tag[:32]
    if not sets:
        return
    sets.append("updated_at = :now")
    await db.execute(
        f"UPDATE strategy_comments SET {', '.join(sets)} WHERE id = :id",
        params)


async def soft_delete(comment_id: int) -> None:
    await db.execute(
        "UPDATE strategy_comments SET deleted_at = :now, updated_at = :now "
        "WHERE id = :id",
        {"id": comment_id, "now": _now()})
