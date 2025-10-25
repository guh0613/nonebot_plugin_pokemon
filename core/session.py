from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple, TYPE_CHECKING

from nonebot import logger
from nonebot.adapters.onebot.v11 import Bot, MessageSegment

from ..battle import (
    BattleEventFormatter,
    BattleState,
    PlayerSlot,
    PromptBuilder,
    simplify_ident,
)
from ..services.bridge import ShowdownBattleProcess, ShowdownBridgeError
from ..services.translations import TranslationService
from ..ui.visuals import PokemonBattleRenderer, TeamPreviewPokemon

if TYPE_CHECKING:
    from ..config.formats import BattleFormatConfig
    from .manager import BattleManager


@dataclass
class BattleSession:
    session_id: str
    group_id: int
    players: Dict[str, PlayerSlot]
    manager: "BattleManager"
    translator: TranslationService
    format_config: BattleFormatConfig
    process: Optional[ShowdownBattleProcess] = None
    state: str = "pending"
    current_requests: Dict[str, dict] = field(default_factory=dict)
    _awaiting_resolution: set[str] = field(default_factory=set)
    _event_task: Optional[asyncio.Task[None]] = None
    _group_buffer: List[str] = field(default_factory=list)
    _team_preview_data: Dict[str, List[TeamPreviewPokemon]] = field(default_factory=dict)
    _team_preview_announced: bool = False
    _team_summary_sent: set[str] = field(default_factory=set)
    _invite_task: Optional[asyncio.Task[None]] = None
    _action_timers: Dict[str, asyncio.Task[None]] = field(default_factory=dict)
    _action_pre_alerts: Dict[str, asyncio.Task[None]] = field(default_factory=dict)
    _request_seq: Dict[str, int] = field(default_factory=dict)
    _timeout_counts: Dict[str, int] = field(default_factory=dict)
    battle_state: BattleState = field(default_factory=BattleState)
    formatter: BattleEventFormatter = field(init=False)
    prompts: PromptBuilder = field(init=False)
    renderer: PokemonBattleRenderer = field(init=False)

    def __post_init__(self) -> None:
        self.formatter = BattleEventFormatter(
            state=self.battle_state, translator=self.translator, players=self.players
        )
        self.prompts = PromptBuilder(self.translator)
        self.renderer = PokemonBattleRenderer()

    @property
    def format_id(self) -> str:
        return self.format_config.format_id

    def get_side_by_user(self, user_id: str) -> Optional[str]:
        for side, player in self.players.items():
            if player.user_id == user_id:
                return side
        return None

    def get_player(self, side: str) -> PlayerSlot:
        return self.players[side]

    def teams_ready(self) -> bool:
        if self.format_config.requires_team:
            return all(p.team_pack for p in self.players.values())
        return all(p.team_pack is not None for p in self.players.values())

    async def set_team(self, user_id: str, pack: str, raw: Optional[str]) -> str:
        side = self.get_side_by_user(user_id)
        if not side:
            raise ShowdownBridgeError("未找到对应的对战会话。")
        player = self.players[side]
        player.team_pack = pack
        player.team_raw = raw
        return side

    def build_specs(self) -> Tuple[dict, dict]:
        p1 = self.players["p1"]
        p2 = self.players["p2"]
        if self.format_config.requires_team:
            if not p1.team_pack or not p2.team_pack:
                raise ShowdownBridgeError("队伍尚未准备完成。")
            p1_team = p1.team_pack
            p2_team = p2.team_pack
        else:
            if p1.team_pack is None or p2.team_pack is None:
                raise ShowdownBridgeError("尚未确认双方已准备。")
            p1_team = p1.team_pack or ""
            p2_team = p2.team_pack or ""
        return (
            {"name": p1.display_name, "team": p1_team},
            {"name": p2.display_name, "team": p2_team},
        )

    async def start(self, bot: Bot) -> None:
        if self.process:
            return

        p1_spec, p2_spec = self.build_specs()
        self.process = ShowdownBattleProcess(
            format_id=self.format_id, p1=p1_spec, p2=p2_spec, logger=logger
        )
        await self.process.start()
        self.state = "active"
        self._event_task = asyncio.create_task(self._consume_events(bot))
        # Cancel any pending invitation timeout once battle actually starts
        if self._invite_task:
            self._invite_task.cancel()
            self._invite_task = None

        notify = "对战已开始，请留意提示并尽快完成指令。"
        for player in self.players.values():
            await bot.send_private_msg(user_id=int(player.user_id), message=notify)
        display = self.format_config.display_name or "Showdown"
        await self._send_group(bot, f"{display} 对战已启动，回合日志将同步发送到群内。")

    async def _consume_events(self, bot: Bot) -> None:
        assert self.process
        queue = self.process.events
        try:
            while True:
                payload = await queue.get()
                etype = payload.get("type")
                if etype == "update":
                    formatted = self.formatter.format(payload["line"])
                    if formatted:
                        self._group_buffer.append(formatted)
                elif etype == "separator":
                    await self._flush_group(bot)
                elif etype == "request":
                    side = payload.get("side")
                    request_payload = payload["payload"]
                    if request_payload.get("teamPreview"):
                        await self._handle_team_preview_request(bot, side, request_payload)
                    if side:
                        self._awaiting_resolution.discard(side)
                        self.battle_state.ingest_request(side, request_payload, self.translator)
                        self.current_requests[side] = request_payload
                        await self._notify_request(bot, side, request_payload)
                        await self._schedule_action_timeout(bot, side, request_payload)
                elif etype == "error":
                    await self._notify_error(bot, payload)
                elif etype == "win":
                    await self._flush_group(bot)
                    await self._send_group(bot, f"对战结束，{payload['winner']} 获胜！")
                    break
                elif etype == "tie":
                    await self._flush_group(bot)
                    await self._send_group(bot, "对战结束，平局！")
                    break
                elif etype == "bridge_error":
                    await self._flush_group(bot)
                    await self._send_group(bot, "对战出现异常，房间已关闭。")
                    break
                elif etype in {"stream_end", "terminated"}:
                    break
        finally:
            await self._flush_group(bot)
            # Ensure timers are stopped
            for t in list(self._action_timers.values()):
                t.cancel()
            self._action_timers.clear()
            for t in list(self._action_pre_alerts.values()):
                t.cancel()
            self._action_pre_alerts.clear()
            if self._invite_task:
                self._invite_task.cancel()
                self._invite_task = None
            self.state = "finished"
            await self.manager.remove(self)

    async def _notify_error(self, bot: Bot, payload: dict) -> None:
        side = payload.get("side")
        message = payload.get("message")
        if not side or not message:
            return
        player = self.players.get(side)
        if not player:
            return
        await bot.send_private_msg(
            user_id=int(player.user_id), message=f"❌ 指令无效：{message}"
        )
        self._awaiting_resolution.discard(side)
        request = self.current_requests.get(side)
        if request:
            await self._notify_request(bot, side, request)

    async def _flush_group(self, bot: Bot) -> None:
        if not self._group_buffer:
            return
        lines = list(self._group_buffer)
        self._group_buffer.clear()
        image_data = self.renderer.render_turn_log(
            format_name=self.format_config.display_name or "Showdown",
            format_id=self.format_id,
            players=self.players,
            state=self.battle_state,
            translator=self.translator,
            lines=lines,
        )
        if image_data:
            await bot.send_group_msg(
                group_id=self.group_id,
                message=MessageSegment.image(image_data),
            )
        else:
            fallback = "\n".join(lines)
            await self._send_group(bot, fallback)

    async def _send_group(self, bot: Bot, text: str) -> None:
        if text.strip():
            await bot.send_group_msg(group_id=self.group_id, message=text)

    async def _handle_team_preview_request(
        self, bot: Bot, side: Optional[str], request: dict
    ) -> None:
        if not side:
            return
        side_info = request.get("side", {})
        pokemon = side_info.get("pokemon", []) or []
        lineup: List[TeamPreviewPokemon] = []
        for mon in pokemon:
            ident = mon.get("ident") or ""
            details = mon.get("details", "") or ""
            base_name = simplify_ident(ident) if ident else ""
            if ident:
                state = self.battle_state.register_pokemon(
                    ident, details, self.translator
                )
                if state and state.name:
                    translated_name = state.name
                else:
                    translated_name = self.translator.translate_species(base_name)
            else:
                translated_name = self.translator.translate_details(details)
            species_name = mon.get("species") or base_name or details.split(",")[0].strip()
            translated_name = translated_name or species_name or "未知宝可梦"

            level: Optional[int] = None
            gender_symbol: Optional[str] = None
            if details:
                for token in [segment.strip() for segment in details.split(",")[1:]]:
                    if not token:
                        continue
                    if token in {"M", "F"}:
                        gender_symbol = "♂" if token == "M" else "♀"
                    elif token.startswith("L"):
                        digits = token[1:]
                        if digits.isdigit():
                            level = int(digits)

            # VGC formats standardize to Lv. 50; default display if absent
            if level is None and "vgc" in (self.format_id or "").lower():
                level = 50

            item_id = mon.get("item") or ""
            ability_id = mon.get("baseAbility") or mon.get("ability") or ""
            tera_id = mon.get("teraType") or ""

            item_display = (
                self.translator.translate_item(item_id) if item_id else ""
            ) or item_id or None
            ability_display = (
                self.translator.translate_ability(ability_id) if ability_id else ""
            ) or ability_id or None
            tera_display = (
                self.translator.translate_type(tera_id) if tera_id else ""
            ) or tera_id or None

            lineup.append(
                TeamPreviewPokemon(
                    ident=ident or species_name or translated_name,
                    species=species_name or base_name or translated_name,
                    display_name=translated_name,
                    level=level,
                    gender=gender_symbol,
                    item=item_display,
                    ability=ability_display,
                    tera_type=tera_display,
                )
            )
        idents = [mon.get("ident") for mon in pokemon if mon.get("ident")]
        if side and idents:
            self.battle_state.side_rosters[side] = idents
        self._team_preview_data[side] = lineup
        if self._team_preview_announced:
            return
        other_side = "p1" if side == "p2" else "p2"
        if other_side not in self._team_preview_data:
            return
        await self._flush_group(bot)
        image_data = self.renderer.render_team_preview(
            format_name=self.format_config.display_name or "Showdown",
            format_id=self.format_id,
            players=self.players,
            preview=self._team_preview_data,
        )
        if image_data:
            await bot.send_group_msg(
                group_id=self.group_id, message=MessageSegment.image(image_data)
            )
        else:
            message_lines = ["【队伍预览】"]
            for slot in ("p1", "p2"):
                player = self.players.get(slot)
                entries = self._team_preview_data.get(slot, [])
                display = player.display_name if player else slot
                if entries:
                    formatted = "、".join(
                        f"{idx + 1}. {entry.display_name}"
                        for idx, entry in enumerate(entries)
                    )
                else:
                    formatted = "暂无队伍信息"
                message_lines.append(f"{display}：{formatted}")
            await self._send_group(bot, "\n".join(message_lines))
        self._team_preview_announced = True

    async def _notify_request(self, bot: Bot, side: str, request: dict) -> None:
        player = self.players.get(side)
        if not player:
            return
        should_send_summary = False
        if not self.format_config.requires_team:
            should_send_summary = True
        elif request.get("teamPreview"):
            should_send_summary = True
        if should_send_summary and side not in self._team_summary_sent:
            if self.format_config.requires_team:
                summary = self.prompts.build_full_team_summary(request)
            else:
                summary = self.prompts.build_random_team_summary(request)
            if summary:
                await bot.send_private_msg(user_id=int(player.user_id), message=summary)
            self._team_summary_sent.add(side)
        # Inject VGC team preview selection size hint if missing
        patched_request = request
        if request.get("teamPreview") and "vgc" in (self.format_id or "").lower():
            if not request.get("maxTeamSize") and not request.get("maxTeam"):
                patched_request = dict(request)
                patched_request["maxTeamSize"] = 4
        message = self.prompts.build_request_prompt(patched_request)
        # Append timeout hint per request type
        if message:
            if request.get("teamPreview"):
                secs = int(self.format_config.preview_timeout)
            elif request.get("forceSwitch"):
                secs = int(self.format_config.switch_timeout)
            elif request.get("active"):
                secs = int(self.format_config.move_timeout)
            else:
                secs = 0
            if secs > 0:
                message += f"\n（请在{secs}秒内完成操作，超时将自动执行默认操作）"
        if message:
            await bot.send_private_msg(user_id=int(player.user_id), message=message)

    async def handle_choice(self, bot: Bot, user_id: str, text: str) -> Optional[str]:
        side = self.get_side_by_user(user_id)
        if not side:
            return "你当前没有正在进行的对战。"
        if not self.process:
            return "对战尚未开始，请先导入队伍。"
        request = self.current_requests.get(side)
        if not request:
            return "当前无需操作，请稍候。"
        if request.get("wait"):
            return "当前无需操作，请稍候。"
        if side in self._awaiting_resolution:
            return "上一条指令处理中，请稍候对战回应。"
        choice = self._parse_choice(request, text)
        if not choice:
            return "未能识别指令，请按照提示格式输入。"
        if choice == "forfeit":
            await self._flush_group(bot)
            player = self.players.get(side)
            if player:
                await self._send_group(
                    bot, f"{player.display_name} 宣布认输。"
                )
            try:
                await self.process.send_choice(side, choice)
            except ShowdownBridgeError as exc:
                return f"认输指令发送失败：{exc}"
            self.current_requests.pop(side, None)
            return "认输指令已提交。"
        # User responded in time; cancel any pending timer for this side
        timer = self._action_timers.pop(side, None)
        if timer:
            timer.cancel()
        warn_timer = self._action_pre_alerts.pop(side, None)
        if warn_timer:
            warn_timer.cancel()
        self._awaiting_resolution.add(side)
        try:
            await self.process.send_choice(side, choice)
        except ShowdownBridgeError as exc:
            self._awaiting_resolution.discard(side)
            return f"指令发送失败：{exc}"
        return "指令已提交。"

    def build_status_report(self) -> str:
        return self.battle_state.build_status_report(self.players, self.translator)

    def render_status_image(self) -> Optional[str]:
        return self.renderer.render_status_panel(
            format_name=self.format_config.display_name or "Showdown",
            format_id=self.format_id,
            players=self.players,
            state=self.battle_state,
            translator=self.translator,
        )

    def _parse_choice(self, request: dict, text: str) -> Optional[str]:
        text = text.strip()
        if not text:
            return None
        lower = text.lower()
        if lower == "forfeit":
            return "forfeit"
        if lower == "undo":
            return "undo"
        # Team preview ordering / selection
        if request.get("teamPreview"):
            if lower.startswith("team"):
                parts = text.split(maxsplit=1)
                order = parts[1] if len(parts) > 1 else "default"
                cleaned = order.replace(" ", "")
                if cleaned.lower() in {"", "default"}:
                    return "team"
                # Enforce max selection size if provided (e.g. VGC 6→4)
                max_team = (
                    request.get("maxTeamSize")
                    or request.get("maxTeam")
                    or (4 if "vgc" in (self.format_id or "").lower() else None)
                )
                if cleaned.isdigit():
                    digits = cleaned
                    if isinstance(max_team, int) and max_team > 0:
                        digits = digits[: max_team]
                    return f"team {digits}"
                if "," in cleaned:
                    segments = cleaned.split(",")
                    if segments and all(segment.isdigit() for segment in segments):
                        if isinstance(max_team, int) and max_team > 0:
                            segments = segments[: max_team]
                        return f"team {','.join(segments)}"
            return None

        # Determine number of active actors (for doubles)
        active_entries = request.get("active") or []
        if not active_entries:
            side_info = request.get("side", {}) or {}
            pokemon = side_info.get("pokemon", []) or []
            active_entries = [mon for mon in pokemon if mon.get("active")]
        num_slots = max(1, len(active_entries))

        # Helper to compute default per actor (used to fill gaps)
        def _default_for_actor(actor: dict) -> str:
            mv_list = actor.get("moves", []) or []
            for idx, mv in enumerate(mv_list, start=1):
                if mv.get("disabled"):
                    continue
                pp = mv.get("pp")
                try:
                    if pp is not None and int(pp) <= 0:
                        continue
                except Exception:
                    pass
                return f"move {idx}"
            return "pass"

        # Parse combined actions for doubles
        separators = [";", "；", "|", ","]
        temp = text
        for sep in separators:
            temp = temp.replace(sep, ";")
        segments = [seg.strip() for seg in temp.split(";") if seg.strip()]
        # Short-circuits for simple single commands
        if len(segments) == 1 and num_slots == 1:
            cmd = segments[0].lower()
            if cmd.startswith("move"):
                parts = cmd.split()
                if len(parts) >= 2 and parts[1].isdigit():
                    suffix = ""
                    if len(parts) >= 3:
                        option = parts[2]
                        if option in {
                            "zmove",
                            "mega",
                            "dynamax",
                            "ultra",
                            "terastallize",
                            "tera",
                        }:
                            suffix = " terastallize" if option == "tera" else f" {option}"
                    return f"move {parts[1]}{suffix}"
            if cmd.startswith("switch"):
                parts = cmd.split()
                if len(parts) >= 2 and parts[1].isdigit():
                    return f"switch {parts[1]}"
            if cmd == "pass":
                return "pass"

        # Multi-slot parsing (move1/move2, switch1/switch2, pass1/pass2)
        actions: List[Optional[str]] = [None] * num_slots
        for seg in segments:
            raw = seg.strip()
            if not raw:
                continue
            tokens = raw.split()
            head = tokens[0].lower()
            actor_idx: Optional[int] = None
            action: Optional[str] = None
            # Resolve actor index in head (e.g. move1/move2)
            if head.startswith("move") and len(head) > 4 and head[4:].isdigit():
                actor_idx = int(head[4:])
                # remaining tokens carry args
                args = tokens[1:]
                if not args:
                    continue
                move_idx = None
                suffix_bits: List[str] = []
                for tok in args:
                    if tok.isdigit() and move_idx is None:
                        move_idx = tok
                        continue
                    low = tok.lower()
                    if low == "tera":
                        suffix_bits.append("terastallize")
                    elif low in {"zmove", "mega", "dynamax", "ultra", "terastallize"}:
                        suffix_bits.append(low)
                    else:
                        suffix_bits.append(tok)
                if move_idx is None:
                    continue
                action = " ".join(["move", move_idx, *suffix_bits]).strip()
            elif head.startswith("switch") and len(head) > 6 and head[6:].isdigit():
                actor_idx = int(head[6:])
                args = tokens[1:]
                if not args or not args[0].isdigit():
                    continue
                action = f"switch {args[0]}"
            elif head.startswith("pass") and len(head) > 4 and head[4:].isdigit():
                actor_idx = int(head[4:])
                action = "pass"
            else:
                # No explicit actor index; assign to the next free slot
                for i in range(num_slots):
                    if actions[i] is None:
                        actor_idx = i + 1
                        break
                if head.startswith("move"):
                    args = tokens[1:]
                    if not args or not args[0].isdigit():
                        continue
                    move_idx = args[0]
                    suffix_bits: List[str] = []
                    for tok in args[1:]:
                        low = tok.lower()
                        if low == "tera":
                            suffix_bits.append("terastallize")
                        elif low in {"zmove", "mega", "dynamax", "ultra", "terastallize"}:
                            suffix_bits.append(low)
                        else:
                            suffix_bits.append(tok)
                    action = " ".join(["move", move_idx, *suffix_bits]).strip()
                elif head.startswith("switch"):
                    args = tokens[1:]
                    if not args or not args[0].isdigit():
                        continue
                    action = f"switch {args[0]}"
                elif head == "pass":
                    action = "pass"
                else:
                    continue

            # Assign parsed action
            if actor_idx is None or actor_idx < 1 or actor_idx > num_slots:
                continue
            actions[actor_idx - 1] = action

        # If we parsed any multi-slot actions, fill gaps and return
        if any(a is not None for a in actions):
            for i in range(num_slots):
                if actions[i] is None:
                    actor = active_entries[i] if i < len(active_entries) else {}
                    actions[i] = _default_for_actor(actor)
            return ", ".join(a or "pass" for a in actions)

        # Simple fallbacks
        if lower.startswith("move"):
            parts = lower.split()
            if len(parts) >= 2 and parts[1].isdigit():
                suffix = ""
                if len(parts) >= 3:
                    option = parts[2]
                    if option in {
                        "zmove",
                        "mega",
                        "dynamax",
                        "ultra",
                        "terastallize",
                        "tera",
                    }:
                        suffix = " terastallize" if option == "tera" else f" {option}"
                return f"move {parts[1]}{suffix}"
        if lower.startswith("switch"):
            parts = lower.split()
            if len(parts) >= 2 and parts[1].isdigit():
                return f"switch {parts[1]}"
        if lower == "pass":
            return "pass"
        return None

    async def schedule_invite_timeout(self, bot: Bot) -> None:
        # Cancel if exists
        if self._invite_task:
            self._invite_task.cancel()
            self._invite_task = None

        seconds = max(30, int(self.format_config.invite_timeout))

        async def _job() -> None:
            try:
                await asyncio.sleep(seconds)
                # If battle hasn't started and both teams not ready, cancel
                if self.state != "pending":
                    return
                if self.teams_ready():
                    return
                p1 = self.players.get("p1")
                p2 = self.players.get("p2")
                names = []
                if p1:
                    names.append(p1.display_name)
                if p2:
                    names.append(p2.display_name)
                await self._send_group(
                    bot,
                    f"对战已超时取消：{self.format_config.display_name}。未在{seconds}秒内完成准备。",
                )
                # Notify players privately
                for p in self.players.values():
                    try:
                        await bot.send_private_msg(
                            user_id=int(p.user_id),
                            message=f"对战已超时取消：未在{seconds}秒内完成准备。",
                        )
                    except Exception:
                        pass
                # Mark finished and remove
                self.state = "finished"
                await self.manager.remove(self)
            except asyncio.CancelledError:
                return

        self._invite_task = asyncio.create_task(_job())

    async def _schedule_action_timeout(self, bot: Bot, side: str, request: dict) -> None:
        # Cancel previous timer for this side
        prev = self._action_timers.pop(side, None)
        if prev:
            prev.cancel()
        prev_warn = self._action_pre_alerts.pop(side, None)
        if prev_warn:
            prev_warn.cancel()

        # Determine timeout seconds by request type
        if request.get("teamPreview"):
            seconds = int(self.format_config.preview_timeout)
        elif request.get("forceSwitch"):
            seconds = int(self.format_config.switch_timeout)
        elif request.get("active"):
            seconds = int(self.format_config.move_timeout)
        else:
            return
        seconds = max(10, seconds)

        # Bump request sequence for this side
        seq = self._request_seq.get(side, 0) + 1
        self._request_seq[side] = seq

        player = self.players.get(side)
        display_name = player.display_name if player else side

        # Pre-alert 10s before timeout (private message only)
        if seconds > 10 and player:
            warn_delay = seconds - 10

            async def _pre_warn(current_seq: int) -> None:
                try:
                    await asyncio.sleep(warn_delay)
                    # Abort if request has changed or resolved
                    if self._request_seq.get(side) != current_seq:
                        return
                    if self.state != "active":
                        return
                    if side in self._awaiting_resolution:
                        return
                    latest = self.current_requests.get(side)
                    if not latest or latest.get("wait"):
                        return
                    await bot.send_private_msg(
                        user_id=int(player.user_id),
                        message="即将超时（剩余10秒），请尽快完成操作。",
                    )
                except asyncio.CancelledError:
                    return

            warn_task = asyncio.create_task(_pre_warn(seq))
            self._action_pre_alerts[side] = warn_task

        async def _on_timeout(current_seq: int) -> None:
            try:
                await asyncio.sleep(seconds)
                # Abort if request has changed or resolved
                if self._request_seq.get(side) != current_seq:
                    return
                if self.state != "active":
                    return
                if side in self._awaiting_resolution:
                    return
                latest = self.current_requests.get(side)
                if not latest or latest.get("wait"):
                    return
                choice = self._default_choice_for_request(latest)
                if not choice:
                    # As a last resort, forfeit on repeated inactivity
                    timeout_count = self._timeout_counts.get(side, 0) + 1
                    self._timeout_counts[side] = timeout_count
                    if timeout_count >= 2:
                        await self._send_group(bot, f"{display_name} 多次超时，已判负。")
                        try:
                            await self.process.send_choice(side, "forfeit")
                        except Exception:
                            pass
                        return
                    return
                # Announce auto action
                await bot.send_private_msg(
                    user_id=int(player.user_id) if player else 0,  # type: ignore[arg-type]
                    message=f"操作超时（{seconds}秒），已自动代为执行：{choice}",
                )
                await self._send_group(
                    bot, f"{display_name} 操作超时，自动执行：{choice}"
                )
                self._awaiting_resolution.add(side)
                try:
                    await self.process.send_choice(side, choice)
                except Exception:
                    self._awaiting_resolution.discard(side)
                    return
            except asyncio.CancelledError:
                return

        task = asyncio.create_task(_on_timeout(seq))
        self._action_timers[side] = task

    def _default_choice_for_request(self, request: dict) -> Optional[str]:
        # Team preview: accept default order
        if request.get("teamPreview"):
            # If a max team size is provided, auto-pick the first N
            max_team = (
                request.get("maxTeamSize")
                or request.get("maxTeam")
                or (4 if "vgc" in (self.format_id or "").lower() else None)
            )
            if isinstance(max_team, int) and max_team > 0:
                digits = "".join(str(i) for i in range(1, max_team + 1))
                return f"team {digits}"
            return "team"
        # Forced switch: choose the first non-active slot
        if request.get("forceSwitch"):
            side_info = request.get("side", {}) or {}
            pokemon = side_info.get("pokemon", []) or []
            for idx, mon in enumerate(pokemon, start=1):
                if mon.get("active"):
                    continue
                condition = (mon.get("condition") or "").lower()
                if "fnt" in condition or condition.startswith("0/"):
                    continue
                return f"switch {idx}"
            # As fallback, try pass (may be invalid but won't crash)
            return "pass"
        # Active decision: choose the first non-disabled move with PP
        if request.get("active"):
            active = request.get("active") or []
            if not active:
                return None
            # Doubles: build combined default actions if multiple actives
            if len(active) > 1:
                parts: List[str] = []
                for actor in active:
                    mv_list = actor.get("moves", []) or []
                    choice = None
                    for idx, mv in enumerate(mv_list, start=1):
                        if mv.get("disabled"):
                            continue
                        pp = mv.get("pp")
                        try:
                            if pp is not None and int(pp) <= 0:
                                continue
                        except Exception:
                            pass
                        choice = f"move {idx}"
                        break
                    parts.append(choice or "pass")
                return ", ".join(parts)
            actor = active[0]
            moves = actor.get("moves", []) or []
            for idx, mv in enumerate(moves, start=1):
                if mv.get("disabled"):
                    continue
                pp = mv.get("pp")
                try:
                    if pp is not None and int(pp) <= 0:
                        continue
                except Exception:
                    pass
                return f"move {idx}"
            # If no legal move, try pass
            return "pass"
        return None
