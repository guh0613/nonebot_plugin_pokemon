from __future__ import annotations

import asyncio
import json
import time
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Dict, List, Optional


@dataclass(frozen=True)
class TeamRecord:
    user_id: str
    format_id: str
    name: str
    packed: str
    raw: str
    updated_at: float


class TeamRepository:
    def __init__(self, storage_path: Path) -> None:
        self._storage_path = storage_path
        self._lock = asyncio.Lock()
        self._data: Optional[Dict[str, Dict[str, Dict[str, TeamRecord]]]] = None

    async def _ensure_loaded(self) -> None:
        if self._data is not None:
            return
        async with self._lock:
            if self._data is not None:
                return
            self._data = await self._read_from_disk()

    async def _read_from_disk(self) -> Dict[str, Dict[str, Dict[str, TeamRecord]]]:
        if not self._storage_path.exists():
            return {}
        try:
            content = await asyncio.to_thread(self._storage_path.read_text, encoding="utf-8")
            payload = json.loads(content or "{}")
        except (OSError, json.JSONDecodeError):
            return {}

        result: Dict[str, Dict[str, Dict[str, TeamRecord]]] = {}
        for user_id, formats in payload.items():
            if not isinstance(formats, dict):
                continue
            user_bucket: Dict[str, Dict[str, TeamRecord]] = {}
            for format_id, teams in formats.items():
                if not isinstance(teams, dict):
                    continue
                format_bucket: Dict[str, TeamRecord] = {}
                for name, record in teams.items():
                    if not isinstance(record, dict):
                        continue
                    packed = record.get("packed")
                    raw = record.get("raw")
                    updated_at = float(record.get("updated_at", time.time()))
                    if not isinstance(packed, str) or not isinstance(raw, str):
                        continue
                    format_bucket[name] = TeamRecord(
                        user_id=user_id,
                        format_id=format_id,
                        name=name,
                        packed=packed,
                        raw=raw,
                        updated_at=updated_at,
                    )
                if format_bucket:
                    user_bucket[format_id] = format_bucket
            if user_bucket:
                result[user_id] = user_bucket
        return result

    async def _persist_locked(self) -> None:
        assert self._data is not None
        serializable: Dict[str, Dict[str, Dict[str, dict]]] = {}
        for user_id, formats in self._data.items():
            format_bucket: Dict[str, Dict[str, dict]] = {}
            for format_id, teams in formats.items():
                team_bucket: Dict[str, dict] = {}
                for name, record in teams.items():
                    team_bucket[name] = {
                        "packed": record.packed,
                        "raw": record.raw,
                        "updated_at": record.updated_at,
                    }
                if team_bucket:
                    format_bucket[format_id] = team_bucket
            if format_bucket:
                serializable[user_id] = format_bucket
        self._storage_path.parent.mkdir(parents=True, exist_ok=True)
        data = json.dumps(serializable, ensure_ascii=False, indent=2, sort_keys=True)
        await asyncio.to_thread(self._storage_path.write_text, data, encoding="utf-8")

    async def list_teams(self, user_id: str, format_id: Optional[str] = None) -> List[TeamRecord]:
        await self._ensure_loaded()
        assert self._data is not None
        async with self._lock:
            formats = self._data.get(user_id, {})
            records: List[TeamRecord] = []
            if format_id:
                records.extend(formats.get(format_id, {}).values())
            else:
                for bucket in formats.values():
                    records.extend(bucket.values())
            records.sort(key=lambda rec: rec.updated_at, reverse=True)
            return [replace(rec) for rec in records]

    async def get_team(self, user_id: str, format_id: str, team_name: str) -> Optional[TeamRecord]:
        await self._ensure_loaded()
        assert self._data is not None
        async with self._lock:
            record = self._data.get(user_id, {}).get(format_id, {}).get(team_name)
            return replace(record) if record else None

    async def set_team(self, user_id: str, format_id: str, team_name: str, *, packed: str, raw: str) -> TeamRecord:
        await self._ensure_loaded()
        assert self._data is not None
        timestamp = time.time()
        async with self._lock:
            user_bucket = self._data.setdefault(user_id, {})
            format_bucket = user_bucket.setdefault(format_id, {})
            record = TeamRecord(
                user_id=user_id,
                format_id=format_id,
                name=team_name,
                packed=packed,
                raw=raw,
                updated_at=timestamp,
            )
            format_bucket[team_name] = record
            await self._persist_locked()
            return replace(record)

    async def delete_team(self, user_id: str, format_id: str, team_name: str) -> bool:
        await self._ensure_loaded()
        assert self._data is not None
        async with self._lock:
            formats = self._data.get(user_id)
            if not formats:
                return False
            teams = formats.get(format_id)
            if not teams or team_name not in teams:
                return False
            del teams[team_name]
            if not teams:
                formats.pop(format_id, None)
            if not formats:
                self._data.pop(user_id, None)
            await self._persist_locked()
            return True

    async def rename_team(self, user_id: str, format_id: str, old_name: str, new_name: str) -> bool:
        if old_name == new_name:
            return True
        await self._ensure_loaded()
        assert self._data is not None
        async with self._lock:
            formats = self._data.get(user_id)
            if not formats:
                return False
            teams = formats.get(format_id)
            if not teams:
                return False
            if old_name not in teams or new_name in teams:
                return False
            record = teams.pop(old_name)
            teams[new_name] = TeamRecord(
                user_id=record.user_id,
                format_id=record.format_id,
                name=new_name,
                packed=record.packed,
                raw=record.raw,
                updated_at=time.time(),
            )
            await self._persist_locked()
            return True
