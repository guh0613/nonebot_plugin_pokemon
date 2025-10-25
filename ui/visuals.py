from __future__ import annotations

import base64
import io
import threading
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

from nonebot import logger
import requests
from PIL import Image, ImageDraw, ImageFilter, ImageFont

from ..battle.state import BattleState, PlayerSlot, PokemonState
from ..battle.utils import (
    position_index_from_ident,
    simplify_ident,
    slot_token_from_ident,
)
from ..data.text_assets import FIELD_TEXT, SIDE_CONDITION_TEXT, WEATHER_TEXT
from ..services.translations import TranslationService


@dataclass
class PlayerCard:
    title: str
    lines: List[str]


@dataclass
class TeamPreviewPokemon:
    ident: str
    species: str
    display_name: str
    level: Optional[int] = None
    gender: Optional[str] = None
    item: Optional[str] = None
    ability: Optional[str] = None
    tera_type: Optional[str] = None

    @property
    def slug(self) -> str:
        return SpriteResolver.to_slug(self.species or self.ident)


@dataclass
class PokemonBattleStatus:
    ident: str
    side: str
    species: str
    name: str
    hp_text: str
    hp_ratio: float
    status: Optional[str]
    boosts: Optional[str] = None
    volatiles: Optional[str] = None
    tera_type: Optional[str] = None
    fainted: bool = False
    active: bool = False
    position_index: Optional[int] = None

    @property
    def slug(self) -> str:
        return SpriteResolver.to_slug(self.species or self.ident)

    @property
    def position_label(self) -> Optional[str]:
        if not self.position_index:
            return None
        if self.position_index < 1:
            return None
        return f"位置{self.position_index}"


class SpriteResolver:
    """Load and cache Pokémon sprites for visual rendering."""

    SPRITE_BASE_URLS = [
        "https://play.pokemonshowdown.com/sprites/gen5/{slug}.png",
        "https://play.pokemonshowdown.com/sprites/gen5ani/{slug}.gif",
    ]

    def __init__(self) -> None:
        # Plugin package root
        base_dir = Path(__file__).resolve().parents[1]
        self.cache_dir = base_dir / "data" / "pokemon_cache" / "sprites"
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self._memory_cache: Dict[str, Image.Image] = {}
        self._lock = threading.RLock()

    def get_sprite(self, species_slug: str) -> Optional[Image.Image]:
        slug = self.to_slug(species_slug)
        if not slug:
            return None
        with self._lock:
            cached = self._memory_cache.get(slug)
            if cached:
                return cached.copy()
        file_path = self.cache_dir / f"{slug}.png"
        if file_path.exists():
            try:
                image = Image.open(file_path).convert("RGBA")
            except Exception:
                logger.warning("SpriteResolver failed to load cached sprite: %s", file_path)
                try:
                    file_path.unlink()
                except OSError:
                    logger.debug("Failed to remove corrupt sprite cache: %s", file_path)
            else:
                with self._lock:
                    self._memory_cache[slug] = image
                return image.copy()

        content = self._download_sprite(slug)
        if not content:
            return None
        try:
            image = Image.open(io.BytesIO(content)).convert("RGBA")
        except Exception:
            logger.warning("SpriteResolver failed to decode sprite for %s", slug)
            return None
        try:
            file_path.write_bytes(content)
        except OSError:
            logger.debug("Failed to persist sprite cache: %s", file_path)
        with self._lock:
            self._memory_cache[slug] = image
        return image.copy()

    def _download_sprite(self, slug: str) -> Optional[bytes]:
        for template in self.SPRITE_BASE_URLS:
            url = template.format(slug=slug)
            try:
                response = requests.get(url, timeout=4)
            except Exception:
                logger.debug("SpriteResolver failed to fetch %s", url)
                continue
            if response.status_code != 200 or not response.content:
                continue
            if url.endswith(".gif"):
                try:
                    with Image.open(io.BytesIO(response.content)) as gif:
                        png_buffer = io.BytesIO()
                        gif.convert("RGBA").save(png_buffer, format="PNG")
                        return png_buffer.getvalue()
                except Exception:
                    logger.debug("SpriteResolver failed to process gif sprite: %s", url)
                    continue
            return response.content
        return None

    @staticmethod
    def to_slug(text: str) -> str:
        normalized = unicodedata.normalize("NFKD", text or "")
        return "".join(ch for ch in normalized.lower() if ch.isalnum())


class PokemonBattleRenderer:
    """Render battle information in a Pokémon inspired visual style."""

    def __init__(self) -> None:
        self.width = 1080
        self.base_height = 680
        self.margin = 64
        self.header_height = 190
        self.card_radius = 36
        self.panel_radius = 28

        self.font_title = self._load_font(46)
        self.font_subtitle = self._load_font(30)
        self.font_body = self._load_font(28)
        self.font_small = self._load_font(24)
        self.font_mono = self._load_font(22)
        self.sprite_resolver = SpriteResolver()
        self.side_colors = {
            "p1": {
                "accent": (120, 196, 255),
                "panel": (38, 70, 132, 228),
                "badge": (80, 170, 255),
            },
            "p2": {
                "accent": (255, 142, 168),
                "panel": (132, 52, 86, 228),
                "badge": (255, 120, 148),
            },
        }

    def render_turn_log(
        self,
        *,
        format_name: str,
        format_id: str,
        players: Dict[str, PlayerSlot],
        state: BattleState,
        translator: TranslationService,
        lines: Sequence[str],
    ) -> Optional[str]:
        try:
            return self._render_turn_log(
                format_name=format_name,
                format_id=format_id,
                players=players,
                state=state,
                translator=translator,
                lines=lines,
            )
        except Exception as exc:
            logger.exception("PokemonBattleRenderer failed to render battle log: %s", exc)
            return None

    def render_team_preview(
        self,
        *,
        format_name: str,
        format_id: str,
        players: Dict[str, PlayerSlot],
        preview: Dict[str, List[TeamPreviewPokemon]],
    ) -> Optional[str]:
        try:
            return self._render_team_preview(
                format_name=format_name,
                format_id=format_id,
                players=players,
                preview=preview,
            )
        except Exception as exc:
            logger.exception("PokemonBattleRenderer failed to render team preview: %s", exc)
            return None

    def render_status_panel(
        self,
        *,
        format_name: str,
        format_id: str,
        players: Dict[str, PlayerSlot],
        state: BattleState,
        translator: TranslationService,
    ) -> Optional[str]:
        try:
            return self._render_status_panel(
                format_name=format_name,
                format_id=format_id,
                players=players,
                state=state,
                translator=translator,
            )
        except Exception as exc:
            logger.exception("PokemonBattleRenderer failed to render status panel: %s", exc)
            return None

    # ------------------------------------------------------------------ #
    # Internal helpers                                                    #
    # ------------------------------------------------------------------ #

    def _calculate_hp_ratio(self, hp_text: str) -> float:
        text = (hp_text or "").strip()
        if not text:
            return 1.0
        if "/" in text:
            current, _, total = text.partition("/")
            try:
                current_value = float(current)
                total_value = float(total)
                if total_value <= 0:
                    return 0.0 if current_value <= 0 else 1.0
                return max(0.0, min(current_value / total_value, 1.0))
            except ValueError:
                return 0.0
        if text.endswith("%"):
            try:
                return max(0.0, min(float(text[:-1]) / 100.0, 1.0))
            except ValueError:
                return 0.0
        try:
            value = float(text)
        except ValueError:
            return 0.0
        return max(0.0, min(value / 100.0, 1.0))

    def _build_status_from_state(
        self,
        battle_state: BattleState,
        pokemon: PokemonState,
        translator: TranslationService,
    ) -> PokemonBattleStatus:
        side = pokemon.side or battle_state.side_from_ident(pokemon.ident or "") or ""
        species_token = simplify_ident(pokemon.ident or "") or pokemon.details.split(",", 1)[0].strip()
        name = pokemon.name or translator.translate_species(species_token) or species_token or "未知宝可梦"
        raw_hp_text = (pokemon.hp or "").strip()
        normalized_status = (pokemon.status or "").strip()
        status_text: Optional[str] = normalized_status or None
        base_ratio = self._calculate_hp_ratio(raw_hp_text) if raw_hp_text else 1.0
        is_fainted = bool(pokemon.fainted) or normalized_status == "倒下" or base_ratio <= 0
        if is_fainted:
            if "/" in raw_hp_text:
                _, _, total = raw_hp_text.partition("/")
                total = total.strip()
                hp_text = f"0/{total}" if total else "0/0"
            elif raw_hp_text:
                hp_text = "0"
            else:
                hp_text = "0/0"
            ratio = 0.0
            status_text = "倒下"
        else:
            hp_text = raw_hp_text
            ratio = base_ratio
        boosts = battle_state.format_boosts(pokemon)
        if boosts:
            boosts = boosts.strip()
        volatiles = battle_state.format_volatiles(pokemon, translator)
        if volatiles:
            volatiles = volatiles.strip()
        tera_type = pokemon.tera_type
        if tera_type:
            tera_type = tera_type.strip()
        pos_index = pokemon.position_index or position_index_from_ident(pokemon.ident or "")
        if pos_index is not None and pos_index < 1:
            pos_index = None
        return PokemonBattleStatus(
            ident=pokemon.ident,
            side=side or "",
            species=species_token or pokemon.name or pokemon.ident,
            name=name,
            hp_text=hp_text or "未知",
            hp_ratio=ratio,
            status=status_text,
            boosts=boosts or None,
            volatiles=volatiles or None,
            tera_type=tera_type or None,
            fainted=is_fainted,
            active=bool(pokemon.active),
            position_index=pos_index,
        )

    def _collect_active_statuses(
        self, battle_state: BattleState, translator: TranslationService
    ) -> Dict[str, List[PokemonBattleStatus]]:
        active: Dict[str, List[PokemonBattleStatus]] = {"p1": [], "p2": []}
        for pokemon in battle_state.pokemon.values():
            side = pokemon.side or battle_state.side_from_ident(pokemon.ident or "")
            if side not in active:
                continue
            if not pokemon.active:
                continue
            status = self._build_status_from_state(battle_state, pokemon, translator)
            active[side].append(status)
        for side in active:
            normalized: Dict[str, PokemonBattleStatus] = {}
            # If lettered slots (p1a/p1b/…) exist for this side, ignore
            # letterless entries (plain p1/p2) to prevent duplicates.
            entries = active[side]
            has_lettered = any(
                len(slot_token_from_ident(st.ident)) >= 3 for st in entries
            )
            if has_lettered:
                entries = [st for st in entries if len(slot_token_from_ident(st.ident)) >= 3]

            for status in entries:
                ident_token = (status.ident or "").strip()
                slot = ident_token.split(":", 1)[0].strip() if ident_token else ""
                if len(slot) == 2 and slot.startswith("p") and slot[1].isdigit():
                    slot = f"{slot}a"
                simplified_ident = simplify_ident(ident_token) if ident_token else ""
                simplified_ident = simplified_ident or status.name or status.slug
                key_parts = [
                    (status.side or "").lower(),
                    slot.lower(),
                    (simplified_ident or "").lower(),
                ]
                key = "|".join(part for part in key_parts if part)
                normalized[key] = status
            active_list = list(normalized.values())
            active_list.sort(
                key=lambda status: (
                    status.position_index if status.position_index is not None else 99,
                    status.ident or status.name,
                )
            )
            active[side] = active_list
        return active

    def _normalize_preview_entries(
        self, entries: Sequence[object]
    ) -> List[TeamPreviewPokemon]:
        normalized: List[TeamPreviewPokemon] = []
        for entry in entries:
            if isinstance(entry, TeamPreviewPokemon):
                normalized.append(entry)
            else:
                text = str(entry)
                normalized.append(
                    TeamPreviewPokemon(
                        ident=text,
                        species=text,
                        display_name=text or "未知宝可梦",
                    )
                )
        if not normalized:
            normalized.append(
                TeamPreviewPokemon(
                    ident="placeholder",
                    species="unknown",
                    display_name="暂无队伍信息",
                )
            )
        return normalized

    def _get_side_color(
        self, side: str, key: str, fallback: Tuple[int, ...]
    ) -> Tuple[int, ...]:
        color = self.side_colors.get(side, {}).get(key)
        return color if color else fallback

    @staticmethod
    def _tint_color(color: Tuple[int, ...], delta: int) -> Tuple[int, ...]:
        values = list(color)
        limit = min(3, len(values))
        for idx in range(limit):
            values[idx] = max(0, min(values[idx] + delta, 255))
        return tuple(values)

    @staticmethod
    def _ensure_rgba(color: Tuple[int, ...], alpha: int = 255) -> Tuple[int, int, int, int]:
        if len(color) == 4:
            return color  # type: ignore[return-value]
        if len(color) >= 3:
            return (color[0], color[1], color[2], alpha)
        return (255, 255, 255, alpha)

    def _render_turn_log(
        self,
        *,
        format_name: str,
        format_id: str,
        players: Dict[str, PlayerSlot],
        state: BattleState,
        translator: TranslationService,
        lines: Sequence[str],
    ) -> Optional[str]:
        sanitized_lines: List[str] = []
        for raw_line in lines:
            stripped = raw_line.strip()
            if not stripped:
                continue
            normalized = stripped.strip("-— ").replace(" ", "")
            if normalized.startswith("第") and "回合" in normalized and normalized.endswith("回合"):
                continue
            sanitized_lines.append(stripped)
        usable_lines = sanitized_lines or ["暂无新的战况日志。"]

        banner_text = ""
        if usable_lines and usable_lines[0].startswith(("——", "--", "—", "-")):
            candidate = usable_lines[0].strip("-— ").strip()
            usable_lines = usable_lines[1:]
            if candidate:
                banner_text = candidate
            if not usable_lines:
                usable_lines = ["战斗即将开始，请稍候。"]

        sidebar_sections = self._build_field_sidebar(state, translator)

        sidebar_width = 280 if sidebar_sections else 0
        sidebar_gap = 32 if sidebar_sections else 0
        log_panel_width = self.width - self.margin * 2
        if sidebar_width:
            log_panel_width -= sidebar_width + sidebar_gap
        log_panel_width = max(log_panel_width, 360)
        text_padding = 40
        log_wrap_width = max(160, log_panel_width - text_padding * 2)

        wrapped_blocks = [
            self._wrap_line(line, self.font_body, log_wrap_width)
            for line in usable_lines
        ]
        block_heights = [self._measure_block_height(block, self.font_body) for block in wrapped_blocks]

        banner_height = 0
        banner_spacing = 0
        if banner_text:
            banner_height = self._line_height(self.font_subtitle) + 32
            banner_spacing = 16

        active_map = self._collect_active_statuses(state, translator)

        panel_gap = 48
        panel_width = (self.width - self.margin * 2 - panel_gap) // 2
        panel_width = max(panel_width, 260)
        panel_inner_width = panel_width - 56

        status_specs: Dict[str, Dict[str, object]] = {}
        panel_heights: List[int] = []
        for side in ("p1", "p2"):
            active_list = active_map.get(side) or []
            info_blocks: List[List[str]] = []
            conditions_text = self._format_side_conditions(state, translator, side)
            if conditions_text:
                info_blocks.append(
                    self._wrap_line(f"场地：{conditions_text}", self.font_small, panel_inner_width)
                )
            panel_height = self._measure_active_panel_height(
                panel_width=panel_width,
                active_members=active_list,
                info_blocks=info_blocks,
            )
            panel_heights.append(panel_height)
            status_specs[side] = {
                "active": active_list,
                "info_blocks": info_blocks,
            }

        status_section_height = max(panel_heights) if panel_heights else 0

        content_gap = 24
        log_content_height = sum(block_heights) + content_gap * max(len(wrapped_blocks) - 1, 0)

        sidebar_padding_top = 24
        sidebar_padding_bottom = 28
        section_spacing = 18
        prepared_sidebar: List[Tuple[str, List[str]]] = []
        sidebar_height = 0
        if sidebar_sections:
            sidebar_inner_width = sidebar_width - 64
            sidebar_height = sidebar_padding_top + sidebar_padding_bottom
            for title, values in sidebar_sections:
                lines: List[str] = []
                for value in values:
                    lines.extend(self._wrap_line(value, self.font_small, sidebar_inner_width))
                if not lines:
                    lines = [""]
                prepared_sidebar.append((title, lines))
                sidebar_height += self._line_height(self.font_subtitle)
                sidebar_height += len(lines) * self._line_height(self.font_small)
                sidebar_height += section_spacing
            if prepared_sidebar:
                sidebar_height -= section_spacing

        content_height = max(log_content_height, sidebar_height)

        total_height = self.header_height + content_height + self.margin
        if status_section_height:
            total_height += status_section_height + 36
        if banner_height:
            total_height += banner_height + banner_spacing
        height = max(self.base_height, int(total_height))

        image = self._create_canvas(height)
        draw = ImageDraw.Draw(image)

        self._draw_header(
            image,
            draw,
            format_name=format_name,
            format_id=format_id,
            players=players,
            turn_number=state.turn_number,
            subtitle="战况日志",
        )

        y = self.margin + 120
        if status_section_height:
            y += 24
            self._draw_active_panels(
                image=image,
                top=y,
                section_height=status_section_height,
                panel_width=panel_width,
                panel_gap=panel_gap,
                players=players,
                specs=status_specs,
            )
            y += status_section_height + 20

        log_left = self.margin
        log_right = log_left + log_panel_width

        if banner_height:
            self._draw_banner(image, draw, y, banner_text, left=log_left, right=log_right)
            y += banner_height + banner_spacing

        content_top = y
        log_cursor = content_top
        text_x = log_left + text_padding
        for idx, (block_lines, block_height) in enumerate(zip(wrapped_blocks, block_heights)):
            box = (log_left, log_cursor, log_right, log_cursor + block_height)
            self._draw_panel(image, box, radius=self.panel_radius, fill=(27, 40, 86, 220))
            line_y = log_cursor + 24
            for wrapped_line in block_lines:
                draw.text((text_x, line_y), wrapped_line, font=self.font_body, fill=(236, 243, 255))
                line_y += self._line_height(self.font_body)
            log_cursor += block_height
            if idx < len(wrapped_blocks) - 1:
                log_cursor += content_gap
        log_height_used = log_cursor - content_top

        if prepared_sidebar:
            sidebar_left = log_right + sidebar_gap
            sidebar_right = sidebar_left + sidebar_width
            sidebar_box = (sidebar_left, content_top, sidebar_right, content_top + sidebar_height)
            self._draw_panel(image, sidebar_box, radius=self.panel_radius, fill=(38, 68, 136, 220))
            section_y = sidebar_box[1] + sidebar_padding_top
            for idx, (title, lines) in enumerate(prepared_sidebar):
                draw.text((sidebar_left + 28, section_y), title, font=self.font_subtitle, fill=(255, 248, 240))
                section_y += self._line_height(self.font_subtitle)
                for line in lines:
                    draw.text(
                        (sidebar_left + 28, section_y),
                        line,
                        font=self.font_small,
                        fill=(215, 233, 255),
                    )
                    section_y += self._line_height(self.font_small)
                if idx < len(prepared_sidebar) - 1:
                    section_y += section_spacing

        content_bottom = content_top + max(log_height_used, sidebar_height)
        y = content_bottom

        return self._export_image(image)

    def _render_team_preview(
        self,
        *,
        format_name: str,
        format_id: str,
        players: Dict[str, PlayerSlot],
        preview: Dict[str, List[TeamPreviewPokemon]],
    ) -> Optional[str]:
        left_entries = self._normalize_preview_entries(preview.get("p1") or [])
        right_entries = self._normalize_preview_entries(preview.get("p2") or [])

        max_entries = max(len(left_entries), len(right_entries))
        row_height = 112
        card_padding = 156
        card_height = max_entries * row_height + card_padding
        cards_height = card_height + 40
        total_height = self.header_height + cards_height + self.margin
        height = max(self.base_height, total_height)

        image = self._create_canvas(height)
        draw = ImageDraw.Draw(image)
        self._draw_header(
            image,
            draw,
            format_name=format_name,
            format_id=format_id,
            players=players,
            turn_number=None,
            subtitle="队伍预览",
        )

        card_gap = 56
        card_width = (self.width - self.margin * 2 - card_gap) // 2
        card_top = self.margin + 150

        left_box = (
            self.margin,
            card_top,
            self.margin + card_width,
            card_top + card_height,
        )
        right_box = (
            self.margin + card_width + card_gap,
            card_top,
            self.margin + card_width * 2 + card_gap,
            card_top + card_height,
        )
        left_player = players.get("p1")
        right_player = players.get("p2")
        self._draw_team_preview_card(
            image=image,
            box=left_box,
            side="p1",
            title=left_player.display_name if left_player else "Player 1",
            entries=left_entries,
        )
        self._draw_team_preview_card(
            image=image,
            box=right_box,
            side="p2",
            title=right_player.display_name if right_player else "Player 2",
            entries=right_entries,
        )

        return self._export_image(image)

    def _render_status_panel(
        self,
        *,
        format_name: str,
        format_id: str,
        players: Dict[str, PlayerSlot],
        state: BattleState,
        translator: TranslationService,
    ) -> Optional[str]:
        field_summary = state.format_field_summary(translator)
        cards: List[PlayerCard] = []
        for side in ("p1", "p2"):
            summary_lines = state.format_side_summary(side, players, translator)
            if summary_lines:
                header = summary_lines[0].rstrip("：")
                lines = summary_lines[1:] or ["暂无宝可梦信息"]
            else:
                player = players.get(side)
                header = player.display_name if player else side
                lines = ["暂无宝可梦信息"]
            cards.append(PlayerCard(title=header, lines=lines))

        card_gap = 32
        card_width = (self.width - self.margin * 2 - card_gap) // 2
        text_width = card_width - 56
        prepared_cards: List[Tuple[PlayerCard, List[str]]] = []
        card_heights: List[int] = []

        for card in cards:
            flattened: List[str] = []
            for raw_line in card.lines:
                wrapped = self._wrap_line(raw_line, self.font_body, text_width)
                flattened.extend(wrapped or [""])
            prepared_cards.append((card, flattened))
            card_heights.append(self._measure_block_height(flattened, self.font_body) + 100)

        column_height = max(card_heights) if card_heights else 0
        info_height = column_height + self.margin
        total_height = self.header_height + info_height
        if field_summary:
            total_height += self._line_height(self.font_small) + 20
        height = max(self.base_height, int(total_height))

        image = self._create_canvas(height)
        draw = ImageDraw.Draw(image)

        self._draw_header(
            image,
            draw,
            format_name=format_name,
            format_id=format_id,
            players=players,
            turn_number=state.turn_number or None,
            subtitle="对战状态",
        )

        y = self.margin + 130
        if field_summary:
            self._draw_field_summary(draw, y + 8, field_summary)
            y += self._line_height(self.font_small) + 28

        for idx, (card, flattened_lines) in enumerate(prepared_cards):
            x0 = self.margin + idx * (card_width + card_gap)
            x1 = x0 + card_width
            box = (x0, y, x1, y + column_height)
            self._draw_panel(image, box, radius=self.panel_radius, fill=(27, 40, 86, 220))
            title_y = y + 20
            draw.text((x0 + 28, title_y), card.title, font=self.font_subtitle, fill=(255, 239, 182))
            line_y = title_y + self._line_height(self.font_subtitle) + 12
            for text in flattened_lines:
                draw.text((x0 + 28, line_y), text, font=self.font_body, fill=(236, 243, 255))
                line_y += self._line_height(self.font_body)

        return self._export_image(image)

    # Visual helpers ----------------------------------------------------- #

    def _create_canvas(self, height: int) -> Image.Image:
        base = Image.new("RGBA", (self.width, height), (16, 24, 52, 255))
        gradient = Image.new("RGBA", (self.width, height), (0, 0, 0, 0))
        grad_draw = ImageDraw.Draw(gradient)
        for y in range(height):
            ratio = y / max(height - 1, 1)
            r = int(20 + 50 * ratio)
            g = int(40 + 70 * ratio)
            b = int(92 + 70 * ratio)
            grad_draw.line([(0, y), (self.width, y)], fill=(r, g, b, 255))
        base = Image.alpha_composite(base, gradient)

        overlay = Image.new("RGBA", (self.width, height), (0, 0, 0, 0))
        overlay_draw = ImageDraw.Draw(overlay)
        overlay_draw.ellipse(
            (self.width * 0.55, -height * 0.2, self.width * 1.2, height * 0.6),
            fill=(85, 110, 240, 90),
        )
        overlay_draw.ellipse(
            (-self.width * 0.2, height * 0.35, self.width * 0.4, height * 1.05),
            fill=(255, 220, 120, 70),
        )
        overlay = overlay.filter(ImageFilter.GaussianBlur(radius=90))
        base = Image.alpha_composite(base, overlay)
        return base

    def _draw_header(
        self,
        image: Image.Image,
        draw: ImageDraw.ImageDraw,
        *,
        format_name: str,
        format_id: str,
        players: Dict[str, PlayerSlot],
        turn_number: Optional[int],
        subtitle: str,
    ) -> None:
        box = (self.margin, self.margin, self.width - self.margin, self.margin + 120)
        self._draw_panel(image, box, radius=self.card_radius, fill=(36, 57, 122, 235))

        left_player = players.get("p1")
        right_player = players.get("p2")
        left_name = left_player.display_name if left_player else "Player 1"
        right_name = right_player.display_name if right_player else "Player 2"

        # Player names
        name_y = self.margin + 24
        draw.text((self.margin + 40, name_y), left_name, font=self.font_title, fill=(255, 248, 240))
        right_text_width = self._text_width(self.font_title, right_name)
        draw.text(
            (self.width - self.margin - 40 - right_text_width, name_y),
            right_name,
            font=self.font_title,
            fill=(255, 248, 240),
        )

        # VS badge
        vs_text = "VS"
        vs_width = self._text_width(self.font_title, vs_text)
        vs_x = self.width / 2 - vs_width / 2
        draw.text((vs_x, name_y), vs_text, font=self.font_title, fill=(255, 225, 112))

        subtitle_text = f"{format_name} · {subtitle}"
        if format_id and format_id not in format_name:
            subtitle_text += f"（{format_id}）"
        sub_y = name_y + self._line_height(self.font_title)
        draw.text((self.margin + 40, sub_y), subtitle_text, font=self.font_small, fill=(212, 223, 255))

        if turn_number:
            turn_label = f"回合 {turn_number}"
            turn_width = self._text_width(self.font_small, turn_label)
            bubble_height = self._line_height(self.font_small) + 12
            bubble_box = (
                self.width - self.margin - 40 - turn_width - 32,
                sub_y - 6,
                self.width - self.margin - 40,
                sub_y - 6 + bubble_height,
            )
            self._draw_panel(image, bubble_box, radius=20, fill=(255, 225, 112, 200))
            draw.text(
                (bubble_box[0] + 16, bubble_box[1] + 6),
                turn_label,
                font=self.font_small,
                fill=(48, 34, 0),
            )

    def _draw_panel(
        self,
        image: Image.Image,
        box: Tuple[int, int, int, int],
        *,
        radius: int,
        fill: Tuple[int, int, int, int],
    ) -> None:
        panel_draw = ImageDraw.Draw(image)
        panel_draw.rounded_rectangle(box, radius=radius, fill=fill, outline=(255, 255, 255, 25), width=2)

    def _draw_banner(
        self,
        image: Image.Image,
        draw: ImageDraw.ImageDraw,
        y: float,
        text: str,
        *,
        left: Optional[float] = None,
        right: Optional[float] = None,
    ) -> None:
        banner_left = self.margin + 40 if left is None else left
        banner_right = self.width - self.margin - 40 if right is None else right
        height = self._line_height(self.font_subtitle) + 32
        box = (banner_left, y, banner_right, y + height)
        self._draw_panel(image, box, radius=26, fill=(65, 95, 180, 220))
        text_x = banner_left + 24
        text_y = y + 18
        draw.text((text_x, text_y), text, font=self.font_subtitle, fill=(255, 248, 240))

    def _draw_field_summary(self, draw: ImageDraw.ImageDraw, y: float, text: str) -> None:
        draw.text(
            (self.margin + 44, y),
            text,
            font=self.font_small,
            fill=(215, 233, 255),
        )

    def _draw_team_preview_card(
        self,
        *,
        image: Image.Image,
        box: Tuple[int, int, int, int],
        side: str,
        title: str,
        entries: Sequence[TeamPreviewPokemon],
    ) -> None:
        panel_color = self._ensure_rgba(self._get_side_color(side, "panel", (27, 40, 86, 220)))
        accent_color = self._ensure_rgba(self._get_side_color(side, "accent", (120, 196, 255)), 235)
        draw = ImageDraw.Draw(image)
        self._draw_panel(image, box, radius=self.card_radius, fill=panel_color)

        title_y = box[1] + 26
        draw.text((box[0] + 40, title_y), title, font=self.font_subtitle, fill=(255, 248, 240))
        underline_top = title_y + self._line_height(self.font_subtitle) + 12
        draw.rounded_rectangle(
            (box[0] + 38, underline_top, box[2] - 38, underline_top + 6),
            radius=3,
            fill=accent_color,
        )

        row_start = underline_top + 28
        row_height = 112
        inner_gap = 18
        row_fill = self._ensure_rgba(self._tint_color(panel_color, 36), 220)
        for idx, entry in enumerate(entries, start=1):
            top = row_start + (idx - 1) * row_height
            slot_box = (
                box[0] + 28,
                int(top),
                box[2] - 28,
                int(top + row_height - inner_gap),
            )
            self._draw_panel(image, slot_box, radius=26, fill=row_fill)
            self._draw_team_preview_row(image, slot_box, side, idx, entry, accent_color)

    def _draw_team_preview_row(
        self,
        image: Image.Image,
        box: Tuple[int, int, int, int],
        side: str,
        index: int,
        entry: TeamPreviewPokemon,
        accent_color: Tuple[int, int, int, int],
    ) -> None:
        draw = ImageDraw.Draw(image)
        badge_fill = accent_color
        badge_text = (28, 30, 48)
        badge_x = box[0] + 14
        badge_y = box[1] + 14
        self._draw_badge(
            image,
            x=badge_x,
            y=badge_y,
            text=str(index),
            font=self.font_small,
            fill=badge_fill,
            text_color=badge_text,
        )

        box_height = box[3] - box[1]
        icon_size = min(84, box_height - 28)
        icon_top = box[1] + (box_height - icon_size) // 2
        icon_left = box[0] + 26
        icon_box = (
            icon_left,
            int(icon_top),
            int(icon_left + icon_size),
            int(icon_top + icon_size),
        )
        sprite = self.sprite_resolver.get_sprite(entry.slug)
        fallback = self._get_side_color(side, "accent", (150, 150, 150))
        self._paste_sprite(image, sprite, icon_box, fallback)

        text_x = icon_box[2] + 20
        name_height = self._line_height(self.font_body)
        name_y = box[1] + (box_height - name_height) / 2
        draw.text((text_x, name_y), entry.display_name, font=self.font_body, fill=(247, 250, 255))

        badge_cursor = text_x + self._text_width(self.font_body, entry.display_name) + 16
        if entry.gender:
            badge_cursor += self._draw_badge(
                image,
                x=badge_cursor,
                y=name_y - 4,
                text=entry.gender,
                font=self.font_small,
                fill=self._ensure_rgba(self._tint_color(accent_color, -10), 235),
                text_color=(24, 28, 38),
            )
        # Team Preview should not reveal hidden information (items/abilities/tera).
        # Only show the visible roster lineup.

    def _measure_active_panel_height(
        self,
        *,
        panel_width: int,
        active_members: Sequence[PokemonBattleStatus],
        info_blocks: Sequence[Sequence[str]],
    ) -> int:
        row_inner_width = max(panel_width - 52, 1)
        row_spacing = 22
        if active_members:
            row_heights = [
                self._calculate_status_row_height(status, row_inner_width)
                for status in active_members
            ]
            active_height = sum(row_heights)
            if len(row_heights) > 1:
                active_height += row_spacing * (len(row_heights) - 1)
        else:
            active_height = self._status_row_base_height()
        info_height = 0
        for block in info_blocks:
            if block:
                info_height += len(block) * self._line_height(self.font_small)
        if info_blocks:
            info_height += 32
        return active_height + info_height + 80

    def _status_row_base_height(self) -> int:
        name_height = self._line_height(self.font_body)
        info_height = self._line_height(self.font_small)
        # Top padding + name + gap + info label + gap + HP bar + bottom padding
        return 18 + name_height + 8 + info_height + 4 + 18 + 14

    def _calculate_status_row_height(
        self,
        status: PokemonBattleStatus,
        row_inner_width: int,
    ) -> int:
        height, _ = self._calculate_status_row_layout(status, row_inner_width)
        return height

    def _calculate_status_row_layout(
        self,
        status: PokemonBattleStatus,
        row_inner_width: int,
    ) -> Tuple[int, List[str]]:
        base_height = self._status_row_base_height()
        info_lines = self._build_status_info_lines(status, row_inner_width)
        if info_lines:
            base_height += 8 + len(info_lines) * self._line_height(self.font_small)
        return base_height, info_lines

    def _build_status_info_lines(
        self,
        status: PokemonBattleStatus,
        row_inner_width: int,
    ) -> List[str]:
        info_sections: List[str] = []
        if status.fainted:
            info_sections.append("等待下一只上场")
        if status.boosts:
            info_sections.append(f"能力变化：{status.boosts}")
        if status.volatiles:
            info_sections.append(f"场上效果：{status.volatiles}")
        if not info_sections:
            return []
        max_width = max(row_inner_width - 158, 1)
        wrapped: List[str] = []
        for section in info_sections:
            wrapped.extend(self._wrap_line(section, self.font_small, max_width))
        return wrapped

    def _draw_active_panels(
        self,
        *,
        image: Image.Image,
        top: float,
        section_height: int,
        panel_width: int,
        panel_gap: int,
        players: Dict[str, PlayerSlot],
        specs: Dict[str, Dict[str, object]],
    ) -> None:
        for idx, side in enumerate(("p1", "p2")):
            spec = specs.get(side)
            if not spec:
                continue
            active_list = spec.get("active") or []
            if not isinstance(active_list, list):
                active_list = list(active_list)
            info_blocks = spec.get("info_blocks") or []
            if not isinstance(info_blocks, list):
                info_blocks = list(info_blocks)

            x0 = self.margin + idx * (panel_width + panel_gap)
            x1 = x0 + panel_width
            box = (int(x0), int(top), int(x1), int(top + section_height))
            panel_color = self._ensure_rgba(self._get_side_color(side, "panel", (27, 40, 86, 220)))
            self._draw_panel(image, box, radius=self.panel_radius, fill=panel_color)
            self._draw_active_panel_content(
                image=image,
                box=box,
                side=side,
                player=players.get(side),
                active=active_list,
                info_blocks=info_blocks,
            )

    def _draw_active_panel_content(
        self,
        *,
        image: Image.Image,
        box: Tuple[int, int, int, int],
        side: str,
        player: Optional[PlayerSlot],
        active: Sequence[PokemonBattleStatus],
        info_blocks: Sequence[Sequence[str]],
    ) -> None:
        draw = ImageDraw.Draw(image)
        title = player.display_name if player else side.upper()
        accent_color = self._ensure_rgba(self._get_side_color(side, "accent", (120, 196, 255)), 235)

        title_y = box[1] + 24
        draw.text((box[0] + 32, title_y), title, font=self.font_subtitle, fill=(255, 248, 240))
        underline_top = title_y + self._line_height(self.font_subtitle) + 10
        draw.rounded_rectangle(
            (box[0] + 30, underline_top, box[2] - 30, underline_top + 6),
            radius=3,
            fill=accent_color,
        )

        content_top = underline_top + 24
        row_spacing = 22
        row_inner_width = max(box[2] - box[0] - 52, 1)
        if active:
            row_top = float(content_top)
            for status in active:
                row_height, info_lines = self._calculate_status_row_layout(status, row_inner_width)
                row_box = (
                    box[0] + 26,
                    int(row_top),
                    box[2] - 26,
                    int(row_top + row_height),
                )
                self._draw_active_status_row(image, row_box, side, status, info_lines)
                row_top += row_height + row_spacing
            info_start = row_top - row_spacing
        else:
            message_y = content_top + 10
            draw.text(
                (box[0] + 36, message_y),
                "暂无在场宝可梦",
                font=self.font_body,
                fill=(220, 232, 255),
            )
            info_start = message_y + self._line_height(self.font_body)

        info_y = int(info_start + 10)
        for block in info_blocks:
            for line in block:
                draw.text(
                    (box[0] + 32, info_y),
                    line,
                    font=self.font_small,
                    fill=(210, 222, 255),
                )
                info_y += self._line_height(self.font_small)
            info_y += 12

    def _draw_active_status_row(
        self,
        image: Image.Image,
        box: Tuple[int, int, int, int],
        side: str,
        status: PokemonBattleStatus,
        info_lines: Sequence[str],
    ) -> None:
        panel_color = self._ensure_rgba(self._get_side_color(side, "panel", (27, 40, 86, 220)))
        row_fill = self._ensure_rgba(self._tint_color(panel_color, 36), 225)
        if status.fainted:
            row_fill = (68, 58, 82, 220)
        self._draw_panel(image, box, radius=26, fill=row_fill)

        sprite_box = (
            box[0] + 18,
            box[1] + 12,
            box[0] + 18 + 96,
            box[1] + 12 + 96,
        )
        sprite = self.sprite_resolver.get_sprite(status.slug)
        fallback = self._get_side_color(side, "accent", (150, 150, 150))
        self._paste_sprite(image, sprite, sprite_box, fallback)

        draw = ImageDraw.Draw(image)
        text_x = sprite_box[2] + 20
        title_y = box[1] + 18
        name_color = (247, 250, 255) if not status.fainted else (208, 214, 226)
        accent_color = self._ensure_rgba(self._get_side_color(side, "accent", (120, 196, 255)), 235)
        position_label = status.position_label
        badge_offset = 0.0
        if position_label:
            badge_offset = self._draw_badge(
                image,
                x=text_x,
                y=title_y - 6,
                text=position_label,
                font=self.font_small,
                fill=self._ensure_rgba(self._tint_color(accent_color, -30), 235),
                text_color=(24, 28, 38),
            )
        name_x = text_x + badge_offset
        draw.text((name_x, title_y), status.name, font=self.font_body, fill=name_color)

        badge_cursor = name_x + self._text_width(self.font_body, status.name) + 12
        if status.fainted:
            badge_cursor += self._draw_badge(
                image,
                x=badge_cursor,
                y=title_y - 2,
                text="倒下",
                font=self.font_small,
                fill=(180, 80, 90, 235),
                text_color=(28, 16, 20),
            )
        elif status.status and status.status not in {"倒下"}:
            badge_cursor += self._draw_badge(
                image,
                x=badge_cursor,
                y=title_y - 2,
                text=status.status,
                font=self.font_small,
                fill=self._ensure_rgba(self._tint_color(accent_color, -20), 235),
                text_color=(24, 28, 38),
            )
        if status.tera_type:
            badge_cursor += self._draw_badge(
                image,
                x=badge_cursor,
                y=title_y - 2,
                text=f"太晶 {status.tera_type}",
                font=self.font_small,
                fill=self._ensure_rgba(self._tint_color(accent_color, 20), 235),
                text_color=(24, 28, 38),
            )

        content_x = name_x
        hp_label = status.hp_text or "未知"
        hp_text_y = title_y + self._line_height(self.font_body) + 8
        draw.text(
            (content_x, hp_text_y),
            f"HP {hp_label}",
            font=self.font_small,
            fill=(215, 233, 255),
        )

        bar_top = hp_text_y + self._line_height(self.font_small) + 4
        bar_height = 18
        bar_box = (
            content_x,
            int(bar_top),
            box[2] - 28,
            int(bar_top + bar_height),
        )
        self._draw_hp_bar(image, bar_box, status.hp_ratio, fainted=status.fainted)

        info_sequence = list(info_lines)
        if info_sequence:
            info_y = bar_box[3] + 8
            for line in info_sequence:
                draw.text(
                    (content_x, info_y),
                    line,
                    font=self.font_small,
                    fill=(210, 222, 255),
                )
                info_y += self._line_height(self.font_small)

    def _draw_hp_bar(
        self,
        image: Image.Image,
        box: Tuple[int, int, int, int],
        ratio: float,
        *,
        fainted: bool,
    ) -> None:
        draw = ImageDraw.Draw(image)
        radius = max(6, (box[3] - box[1]) // 2)
        draw.rounded_rectangle(box, radius=radius, fill=(30, 40, 78, 230))
        if fainted:
            return
        clamped = max(0.0, min(ratio, 1.0))
        if clamped <= 0:
            return
        width = box[2] - box[0]
        fill_width = max(1, int(width * clamped))
        fill_box = (box[0], box[1], box[0] + fill_width, box[3])
        draw.rounded_rectangle(fill_box, radius=radius, fill=self._hp_color(clamped))

    def _hp_color(self, ratio: float) -> Tuple[int, int, int, int]:
        if ratio >= 0.5:
            return (106, 208, 164, 255)
        if ratio >= 0.2:
            return (242, 196, 98, 255)
        return (230, 96, 120, 255)

    def _build_field_sidebar(
        self,
        state: BattleState,
        translator: TranslationService,
    ) -> List[Tuple[str, List[str]]]:
        sections: List[Tuple[str, List[str]]] = []
        weather = state.field_state.weather
        if weather and weather != "none":
            name = WEATHER_TEXT.get(weather, translator.translate(weather))
            if name:
                sections.append(("天气", [name]))
        terrain = state.field_state.terrain
        if terrain:
            name = FIELD_TEXT.get(terrain, translator.translate(terrain))
            if name:
                sections.append(("场地", [name]))
        if state.field_state.field_effects:
            effect_lines: List[str] = []
            for effect_key, layers in sorted(state.field_state.field_effects.items()):
                label = FIELD_TEXT.get(effect_key, translator.translate(effect_key))
                if not label:
                    continue
                if layers and layers > 1:
                    label = f"{label}×{layers}"
                effect_lines.append(label)
            if effect_lines:
                sections.append(("领域", effect_lines))
        return sections

    def _format_side_conditions(
        self,
        state: BattleState,
        translator: TranslationService,
        side: str,
    ) -> Optional[str]:
        conditions = state.field_state.side_conditions.get(side, {})
        if not conditions:
            return None
        names: List[str] = []
        for effect_key, layers in conditions.items():
            label = SIDE_CONDITION_TEXT.get(effect_key, translator.translate(effect_key))
            if not label:
                continue
            if layers > 1:
                label = f"{label}×{layers}"
            names.append(label)
        if not names:
            return None
        return "、".join(names)

    def _draw_roster_card(
        self,
        image: Image.Image,
        draw: ImageDraw.ImageDraw,
        *,
        box: Tuple[int, int, int, int],
        title: str,
        names: List[str],
    ) -> None:
        self._draw_panel(image, box, radius=self.panel_radius, fill=(27, 40, 86, 220))
        title_y = box[1] + 24
        draw.text((box[0] + 28, title_y), title, font=self.font_subtitle, fill=(255, 239, 182))
        y = title_y + self._line_height(self.font_subtitle) + 18
        for idx, name in enumerate(names, start=1):
            display = f"{idx}. {name}"
            draw.text((box[0] + 32, y), display, font=self.font_body, fill=(236, 243, 255))
            y += self._line_height(self.font_body)

    def _draw_badge(
        self,
        image: Image.Image,
        *,
        x: float,
        y: float,
        text: str,
        font: ImageFont.ImageFont,
        fill: Tuple[int, int, int, int],
        text_color: Tuple[int, int, int],
    ) -> float:
        padding_x = 22
        line_height = self._line_height(font)
        height = max(int(line_height - 12), 24)
        width = self._text_width(font, text) + padding_x
        box = (int(x), int(y), int(x + width), int(y + height))
        draw = ImageDraw.Draw(image)
        draw.rounded_rectangle(box, radius=height // 2, fill=fill)
        text_x = x + padding_x / 2
        text_y = y + (height - line_height) / 2 + 2
        draw.text((text_x, text_y), text, font=font, fill=text_color)
        return width + 10

    def _paste_sprite(
        self,
        image: Image.Image,
        sprite: Optional[Image.Image],
        box: Tuple[int, int, int, int],
        fallback_color: Tuple[int, ...],
    ) -> None:
        x0, y0, x1, y1 = map(int, box)
        width = max(1, x1 - x0)
        height = max(1, y1 - y0)
        if sprite:
            asset = sprite.copy()
            asset.thumbnail((width, height), Image.LANCZOS)
            offset_x = x0 + (width - asset.width) // 2
            offset_y = y0 + (height - asset.height) // 2
            image.paste(asset, (offset_x, offset_y), asset)
        else:
            draw = ImageDraw.Draw(image)
            fallback = self._ensure_rgba(fallback_color, 200)
            draw.rounded_rectangle((x0, y0, x1, y1), radius=min(width, height) // 2, fill=fallback)
            inset = (
                int(x0 + width * 0.28),
                int(y0 + height * 0.28),
                int(x1 - width * 0.28),
                int(y1 - height * 0.28),
            )
            draw.rounded_rectangle(inset, radius=max(4, min(width, height) // 3), outline=(255, 255, 255, 90), width=2)

    # Text layout helpers ------------------------------------------------ #

    def _wrap_line(self, text: str, font: ImageFont.ImageFont, max_width: int) -> List[str]:
        if not text:
            return [""]
        current = ""
        result: List[str] = []
        indent = ""
        for ch in text:
            if ch in (" ", "　"):
                indent += ch
            else:
                break
        for ch in text:
            if ch == "\n":
                result.append(current)
                current = ""
                continue
            candidate = current + ch
            width = self._text_width(font, candidate)
            if width <= max_width or not current:
                current = candidate
            else:
                result.append(current)
                prefix = indent if indent else ""
                if ch == " ":
                    current = prefix
                else:
                    current = f"{prefix}{ch}" if prefix else ch
        if current:
            result.append(current)
        return result or [""]

    def _measure_block_height(self, block: Sequence[str], font: ImageFont.ImageFont) -> int:
        line_height = self._line_height(font)
        lines = max(len(block), 1)
        return lines * line_height + 40

    def _line_height(self, font: ImageFont.ImageFont) -> int:
        try:
            ascent, descent = font.getmetrics()
        except AttributeError:
            return getattr(font, "size", 18) + 6
        return int(ascent + descent + 6)

    def _export_image(self, image: Image.Image) -> Optional[str]:
        buffer = io.BytesIO()
        try:
            image.save(buffer, format="PNG")
        except Exception:
            logger.exception("PokemonBattleRenderer failed to save image buffer.")
            return None
        data = base64.b64encode(buffer.getvalue()).decode()
        return f"base64://{data}"

    def _load_font(self, size: int) -> ImageFont.ImageFont:
        for path in self._font_candidates():
            try:
                return ImageFont.truetype(path, size=size)
            except Exception:
                continue
        logger.warning(
            "PokemonBattleRenderer fallback to default font (size=%s). Some glyphs may not render correctly.",
            size,
        )
        return ImageFont.load_default()

    def _text_width(self, font: ImageFont.ImageFont, text: str) -> float:
        try:
            return font.getlength(text)
        except AttributeError:
            try:
                bbox = font.getbbox(text)
            except AttributeError:
                return len(text) * getattr(font, "size", 12)
            if not bbox:
                return len(text) * getattr(font, "size", 12)
            return float(bbox[2] - bbox[0])

    def _font_candidates(self) -> List[str]:
        if hasattr(self, "_cached_font_candidates"):
            return self._cached_font_candidates  # type: ignore[attr-defined]
        base_dir = Path(__file__).resolve().parent
        assets = base_dir / "assets"
        candidates: List[str] = []
        relative_fonts = [
            "assets/Zpix.ttf",
            "assets/zpix.ttf",
            "assets/NotoSansSC-Regular.otf",
            "assets/NotoSansSC-Regular.ttf",
        ]
        for rel in relative_fonts:
            path = base_dir / rel
            if path.exists():
                candidates.append(str(path))
        system_candidates = [
            "PingFang.ttc",
            "/System/Library/Fonts/PingFang.ttc",
            "/System/Library/Fonts/Hiragino Sans GB W3.ttc",
            "/System/Library/Fonts/Hiragino Sans GB W6.ttc",
            "/System/Library/Fonts/STHeiti Light.ttc",
            "/Library/Fonts/Arial Unicode.ttf",
            "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
            "/usr/share/fonts/truetype/noto/NotoSansCJKsc-Regular.otf",
            "/usr/share/fonts/truetype/arphic/ukai.ttc",
            "/usr/share/fonts/truetype/arphic/uming.ttc",
            "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
            "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",
            "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
            "/usr/share/fonts/opentype/noto/NotoSansCJKsc-Regular.otf",
            "msyh.ttc",
            "msyh.ttf",
            "Microsoft YaHei.ttf",
            "simfang.ttf",
            "SimHei.ttf",
            "simhei.ttf",
            "simsun.ttc",
            "Simsun.ttc",
            "Deng.ttf",
            "FangSong.ttf",
            "STSong.ttf",
            "SourceHanSansSC-Regular.otf",
        ]
        candidates.extend(system_candidates)
        self._cached_font_candidates = candidates  # type: ignore[attr-defined]
        return candidates
