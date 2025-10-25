from __future__ import annotations

import json
import logging
import subprocess
from dataclasses import dataclass
from functools import lru_cache
from typing import Any, Dict, Optional, Tuple

from ..services.bridge import NODE_BIN, SHOWDOWN_ROOT

LOGGER = logging.getLogger(__name__)

_ID_ALLOWED = set("abcdefghijklmnopqrstuvwxyz0123456789")


def _to_id(text: str) -> str:
    return "".join(ch for ch in text.lower() if ch in _ID_ALLOWED)


@dataclass(frozen=True)
class MoveEntry:
    move_id: str
    data: Dict[str, Any]
    text: Dict[str, Any]


def _load_move_payload() -> Dict[str, Dict[str, Any]]:
    script = (
        "const path = require('path');"
        f"const root = {json.dumps(str(SHOWDOWN_ROOT))};"
        "const moves = require(path.join(root, 'dist', 'data', 'moves.js')).Moves;"
        "const movesText = require(path.join(root, 'dist', 'data', 'text', 'moves.js')).MovesText;"
        "console.log(JSON.stringify({moves, movesText}));"
    )
    try:
        completed = subprocess.run(
            [NODE_BIN, "-e", script],
            check=True,
            capture_output=True,
            text=True,
            cwd=str(SHOWDOWN_ROOT),
        )
    except (OSError, subprocess.CalledProcessError) as exc:
        LOGGER.exception("加载 Showdown 招式数据失败：%s", exc)
        return {"moves": {}, "movesText": {}}
    try:
        payload = json.loads(completed.stdout)
    except json.JSONDecodeError as exc:
        LOGGER.exception("解析 Showdown 招式数据失败：%s", exc)
        return {"moves": {}, "movesText": {}}
    return {
        "moves": payload.get("moves") or {},
        "movesText": payload.get("movesText") or {},
    }


@lru_cache(maxsize=1)
def _build_move_index() -> Tuple[Dict[str, MoveEntry], Dict[str, str]]:
    payload = _load_move_payload()
    moves: Dict[str, Dict[str, Any]] = payload.get("moves", {})
    moves_text: Dict[str, Dict[str, Any]] = payload.get("movesText", {})
    by_id: Dict[str, MoveEntry] = {}
    name_map: Dict[str, str] = {}
    for move_id, move_data in moves.items():
        entry = MoveEntry(move_id=move_id, data=move_data, text=moves_text.get(move_id, {}))
        by_id[move_id] = entry
        id_key = _to_id(move_id)
        if id_key and id_key not in name_map:
            name_map[id_key] = move_id
        name = move_data.get("name")
        if name:
            name_key = _to_id(name)
            if name_key and name_key not in name_map:
                name_map[name_key] = move_id
    return by_id, name_map


def get_move_entry(move_id: str) -> Optional[MoveEntry]:
    by_id, name_map = _build_move_index()
    if move_id in by_id:
        return by_id[move_id]
    key = _to_id(move_id)
    if not key:
        return None
    mapped = name_map.get(key)
    if mapped:
        return by_id.get(mapped)
    return None


def search_move(query: str) -> Optional[MoveEntry]:
    if not query:
        return None
    normalized = query.strip()
    if not normalized:
        return None
    by_id, name_map = _build_move_index()
    if normalized in by_id:
        return by_id[normalized]
    key = _to_id(normalized)
    if not key:
        return None
    move_id = name_map.get(key)
    if move_id:
        return by_id.get(move_id)
    return None
