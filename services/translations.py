from __future__ import annotations

import json
import logging
import re
from functools import lru_cache
from pathlib import Path
from typing import Dict, Optional


# Plugin package root
BASE_DIR = Path(__file__).resolve().parents[1]
TRANSLATION_FILE = BASE_DIR / "data/pokemon_cache/translations.js"

_logger = logging.getLogger(__name__)
_TRAILING_COMMA_RE = re.compile(r",\s*([}\]])")
_HIDDEN_POWER_RE = re.compile(r"^Hidden Power \[(?P<type>[^\]]+)\]$")
_ID_ALLOWED_CHARS = set("abcdefghijklmnopqrstuvwxyz0123456789")


def _normalize_identifier(text: str) -> str:
    return "".join(ch for ch in text.lower() if ch in _ID_ALLOWED_CHARS)


def _extract_translation_block(text: str) -> str:
    match = re.search(r"var\s+translations\s*=", text)
    if not match:
        raise RuntimeError("translations.js 缺少 translations 变量定义")
    brace_index = text.find("{", match.end())
    if brace_index == -1:
        raise RuntimeError("translations.js 中未找到翻译对象的开始位置")

    depth = 0
    end_index: Optional[int] = None
    for idx in range(brace_index, len(text)):
        char = text[idx]
        if char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                end_index = idx
                break
    if end_index is None:
        raise RuntimeError("translations.js 中的翻译对象未正确闭合")
    return text[brace_index : end_index + 1]


def _load_translations() -> Dict[str, str]:
    if not TRANSLATION_FILE.exists():
        _logger.warning("未找到翻译数据文件：%s", TRANSLATION_FILE)
        return {}

    try:
        raw_text = TRANSLATION_FILE.read_text(encoding="utf-8")
    except OSError as exc:
        _logger.exception("读取翻译数据失败：%s", exc)
        return {}

    try:
        block = _extract_translation_block(raw_text)
    except RuntimeError as exc:
        _logger.exception("解析翻译数据失败：%s", exc)
        return {}

    sanitized = _TRAILING_COMMA_RE.sub(r"\1", block)
    try:
        parsed = json.loads(sanitized)
    except json.JSONDecodeError as exc:
        _logger.exception("翻译数据格式错误，无法解析：%s", exc)
        return {}

    return {str(key): str(value) for key, value in parsed.items()}


class TranslationService:
    def __init__(self, mapping: Dict[str, str]) -> None:
        self._mapping = mapping
        normalized: Dict[str, str] = {}
        reverse: Dict[str, str] = {}
        # 针对“同一个英文在不同语境对应不同中文”的场景，增加语境化覆盖
        # - move 名称场景：Psychic(精神强念) / Metronome(挥指) / Refresh(焕然一新) / Disable(定身法)
        #   这些在 translations.js 的运行时代码里通过 replace 实现，但 Python 侧仅解析静态对象，需要手动处理。
        self._move_overrides_en_to_zh: Dict[str, str] = {
            "Psychic": "精神强念",
            "Metronome": "挥指",
            "Refresh": "焕然一新",
            "Disable": "定身法",
        }
        # 中文到英文的别名（用于根据中文查找英文原名，如 check 指令等）
        self._move_aliases_zh_to_en: Dict[str, str] = {
            "精神强念": "Psychic",
            "挥指": "Metronome",
            "焕然一新": "Refresh",
            "定身法": "Disable",
        }
        for source, translated in mapping.items():
            if not translated:
                continue
            key = translated.strip()
            if not key:
                continue
            reverse.setdefault(key, source)
            normalized_key = _normalize_identifier(source)
            if normalized_key and normalized_key not in normalized:
                normalized[normalized_key] = translated
        self._reverse_mapping = reverse
        self._normalized_mapping = normalized

    def translate(self, text: Optional[str]) -> str:
        if text is None:
            return ""
        stripped = text.strip()
        if not stripped:
            return text
        return self._mapping.get(stripped, text)

    def reverse_translate(self, text: Optional[str]) -> Optional[str]:
        if text is None:
            return None
        stripped = text.strip()
        if not stripped:
            return None
        return self._reverse_mapping.get(stripped)

    def translate_species(self, name: Optional[str]) -> str:
        return self.translate(name)

    def translate_move(self, move: Optional[str]) -> str:
        if not move:
            return ""
        hidden = _HIDDEN_POWER_RE.match(move)
        if hidden:
            alt_key = f"Hidden Power {hidden.group('type')}"
            translated = self._mapping.get(alt_key)
            if translated:
                return translated
        # 首先按语境化覆盖（解决英文相同但中文不同的歧义，如 Psychic）
        override = self._move_overrides_en_to_zh.get(move)
        if override:
            return override
        return self.translate(move)

    def resolve_move_name(self, move: Optional[str]) -> Optional[str]:
        if move is None:
            return None
        stripped = move.strip()
        if not stripped:
            return None
        original = self.reverse_translate(stripped)
        if original:
            return original
        # 按中文别名反查常见的招式中文译名（例如：精神强念/挥指/焕然一新/定身法）
        alias = self._move_aliases_zh_to_en.get(stripped)
        if alias:
            return alias
        return stripped

    def translate_item(self, item: Optional[str]) -> str:
        translated = self.translate(item)
        if item and translated == item:
            lookup = self._normalized_mapping.get(_normalize_identifier(item))
            if lookup:
                return lookup
        return translated

    def translate_ability(self, ability: Optional[str]) -> str:
        translated = self.translate(ability)
        if ability and translated == ability:
            lookup = self._normalized_mapping.get(_normalize_identifier(ability))
            if lookup:
                return lookup
        return translated

    def translate_type(self, type_name: Optional[str]) -> str:
        translated = self.translate(type_name)
        if type_name and translated == type_name:
            lookup = self._normalized_mapping.get(_normalize_identifier(type_name))
            if lookup:
                return lookup
        return translated

    def translate_details(self, details: Optional[str]) -> str:
        if not details:
            return ""
        parts = [segment.strip() for segment in details.split(",")]
        if not parts:
            return self.translate(details)
        parts[0] = self.translate_species(parts[0])
        return ", ".join(filter(None, parts))


@lru_cache(maxsize=1)
def get_translation_service() -> TranslationService:
    mapping = _load_translations()
    if mapping:
        _logger.debug("载入 %d 条翻译数据", len(mapping))
    else:
        _logger.warning("未加载到任何翻译数据，将回退到原始英文显示")
    return TranslationService(mapping)
