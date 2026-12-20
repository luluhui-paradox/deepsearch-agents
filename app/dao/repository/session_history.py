"""Repository for shared public session history and per-Agent cursors."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal
from uuid import UUID

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.dao.model.base import Base
from app.dao.model.session_history import SessionAgentCursor, SessionMessage
from app.infrastructure.postgres.manager import PostgresManager, session_scope

SessionRole = Literal["user", "assistant"]


@dataclass(frozen=True, slots=True)
class SessionHistoryMessage:
    """Detached read model for one public session message."""

    sequence: int
    message_id: UUID
    session_id: str
    agent_id: str
    run_id: UUID
    role: SessionRole
    content: str
    created_at: datetime


class SessionHistoryRepository:
    """Persist public messages and advance each Agent's read cursor atomically."""

    def __init__(self, postgres: PostgresManager) -> None:
        self._postgres = postgres

    async def ensure_schema(self) -> None:
        """Create missing business-history tables for the configured schema."""
        async with self._postgres.engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)

    async def list_messages(
        self,
        session_id: str,
    ) -> list[SessionHistoryMessage]:
        """Return all public messages for a session in sequence order."""
        async with session_scope(self._postgres) as session:
            rows = await session.scalars(
                select(SessionMessage)
                .where(SessionMessage.session_id == session_id)
                .order_by(SessionMessage.sequence)
            )
            return [_to_history_message(row) for row in rows.all()]

    async def list_pending_messages(
        self,
        session_id: str,
        agent_id: str,
    ) -> list[SessionHistoryMessage]:
        """Return other Agents' public messages this Agent has not consumed."""
        async with session_scope(self._postgres) as session:
            last_consumed = await session.scalar(
                select(SessionAgentCursor.last_consumed_sequence).where(
                    SessionAgentCursor.session_id == session_id,
                    SessionAgentCursor.agent_id == agent_id,
                )
            )
            cursor = int(last_consumed or 0)
            rows = await session.scalars(
                select(SessionMessage)
                .where(
                    SessionMessage.session_id == session_id,
                    SessionMessage.agent_id != agent_id,
                    SessionMessage.sequence > cursor,
                )
                .order_by(SessionMessage.sequence)
            )
            return [_to_history_message(row) for row in rows.all()]

    async def record_turn(
        self,
        *,
        session_id: str,
        agent_id: str,
        run_id: UUID,
        user_message_id: UUID,
        user_content: str,
        assistant_message_id: UUID,
        assistant_content: str,
        consumed_through_sequence: int = 0,
    ) -> tuple[SessionHistoryMessage, SessionHistoryMessage]:
        """
        Persist one turn and advance the cursor only to consumed other-Agent rows.

        The current Agent's own public messages are excluded from pending-history
        queries because its private checkpoint already contains them. Therefore a
        concurrent other-Agent write can never be skipped by advancing to the
        sequence assigned to this Agent's newly inserted assistant message.
        """
        async with session_scope(self._postgres) as session:
            await _lock_session(session, session_id)
            now = datetime.now(UTC)

            user_message = SessionMessage(
                message_id=user_message_id,
                session_id=session_id,
                agent_id=agent_id,
                run_id=run_id,
                role="user",
                content=user_content,
                created_at=now,
            )
            session.add(user_message)
            await session.flush()

            assistant_message = SessionMessage(
                message_id=assistant_message_id,
                session_id=session_id,
                agent_id=agent_id,
                run_id=run_id,
                role="assistant",
                content=assistant_content,
                created_at=now,
            )
            session.add(assistant_message)
            await session.flush()

            if consumed_through_sequence > 0:
                cursor = await session.get(
                    SessionAgentCursor,
                    (session_id, agent_id),
                )
                if cursor is None:
                    session.add(
                        SessionAgentCursor(
                            session_id=session_id,
                            agent_id=agent_id,
                            last_consumed_sequence=consumed_through_sequence,
                            updated_at=now,
                        )
                    )
                elif consumed_through_sequence > cursor.last_consumed_sequence:
                    cursor.last_consumed_sequence = consumed_through_sequence
                    cursor.updated_at = now

            await session.commit()
            return (
                _to_history_message(user_message),
                _to_history_message(assistant_message),
            )


async def _lock_session(session: AsyncSession, session_id: str) -> None:
    """Serialize history appends for one session across worker processes."""
    await session.execute(
        text("SELECT pg_advisory_xact_lock(hashtext(:session_id)::bigint)"),
        {"session_id": session_id},
    )


def _to_history_message(row: SessionMessage) -> SessionHistoryMessage:
    if row.role not in {"user", "assistant"}:
        raise ValueError(f"不支持的公共会话消息角色: {row.role!r}")
    role: SessionRole = row.role
    return SessionHistoryMessage(
        sequence=row.sequence,
        message_id=row.message_id,
        session_id=row.session_id,
        agent_id=row.agent_id,
        run_id=row.run_id,
        role=role,
        content=row.content,
        created_at=row.created_at,
    )
