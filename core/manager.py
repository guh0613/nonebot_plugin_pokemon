from __future__ import annotations

import asyncio
import uuid
from typing import Dict, Optional, Tuple

from ..config.formats import BattleFormatConfig, FormatRegistry
from .session import BattleSession, PlayerSlot
from ..services.translations import TranslationService


class BattleManager:
    def __init__(self, translator: TranslationService, formats: FormatRegistry) -> None:
        self.sessions: Dict[str, BattleSession] = {}
        self.user_to_session: Dict[str, str] = {}
        self._lock = asyncio.Lock()
        self._translator = translator
        self._formats = formats

    async def create_session(
        self,
        *,
        group_id: int,
        challenger: Tuple[str, str],
        opponent: Tuple[str, str],
        format_config: Optional[BattleFormatConfig] = None,
    ) -> BattleSession:
        async with self._lock:
            session_id = uuid.uuid4().hex
            players = {
                "p1": PlayerSlot(side="p1", user_id=challenger[0], display_name=challenger[1]),
                "p2": PlayerSlot(side="p2", user_id=opponent[0], display_name=opponent[1]),
            }
            config = format_config or self._formats.get_default()
            session = BattleSession(
                session_id=session_id,
                group_id=group_id,
                players=players,
                manager=self,
                translator=self._translator,
                format_config=config,
            )
            self.sessions[session_id] = session
            self.user_to_session[challenger[0]] = session_id
            self.user_to_session[opponent[0]] = session_id
            return session

    async def get_session_by_user(self, user_id: str) -> Optional[BattleSession]:
        async with self._lock:
            session_id = self.user_to_session.get(user_id)
            return self.sessions.get(session_id) if session_id else None

    async def get_session_by_group(self, group_id: int) -> Optional[BattleSession]:
        async with self._lock:
            for session in self.sessions.values():
                if session.group_id == group_id and session.state != "finished":
                    return session
            return None

    async def remove(self, session: BattleSession) -> None:
        async with self._lock:
            self.sessions.pop(session.session_id, None)
            for player in session.players.values():
                self.user_to_session.pop(player.user_id, None)
