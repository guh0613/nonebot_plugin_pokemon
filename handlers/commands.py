from __future__ import annotations

from datetime import datetime
from typing import Dict, List, Optional

from nonebot import on_command, on_message
from nonebot.adapters.onebot.v11 import (
    Bot,
    GroupMessageEvent,
    Message,
    MessageEvent,
    MessageSegment,
    PrivateMessageEvent,
)
from nonebot.params import CommandArg

from ..services.bridge import (
    ShowdownTeamPackError,
    validate_and_pack_team,
    validate_team,
)
from ..config.formats import BattleFormatConfig, FormatRegistry
from ..core.manager import BattleManager
from ..data.move_data import MoveEntry, get_move_entry, search_move
from ..services.team_store import TeamRecord, TeamRepository
from ..data.text_assets import (
    MOVE_CATEGORY_TEXT,
    MOVE_TARGET_TEXT,
    PRIVATE_CHECK_HINT,
    PRIVATE_STATUS_HINT,
)
from ..services.translations import TranslationService

challenge_commands: List = []
import_team_commands: List = []
private_router = None
status_cmd = None
check_cmd = None
team_manager_cmd = None

_battle_manager: Optional[BattleManager] = None
_format_registry: Optional[FormatRegistry] = None
_translation_service: Optional[TranslationService] = None
_team_repository: Optional[TeamRepository] = None


def _extract_display_name(member: dict) -> str:
    card = (member.get("card") or "").strip()
    nickname = (member.get("nickname") or "").strip()
    return card or nickname or str(member.get("user_id"))


def _format_format_display(config: Optional[BattleFormatConfig]) -> str:
    if not config:
        return "未知规则"
    return f"{config.display_name}（{config.format_id}）"


def _format_timestamp(ts: float) -> str:
    return datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M")


def _build_team_help() -> str:
    return (
        "【队伍管理用法】\n"
        "1. 队伍管理 列表 [规则标识] — 查看你保存的队伍\n"
        "2. 队伍管理 保存 规则标识 队伍名 <Showdown队伍文本>\n"
        "3. 队伍管理 查看 规则标识 队伍名 — 查看原始队伍文本\n"
        "4. 队伍管理 删除 规则标识 队伍名 — 移除队伍\n"
        "5. 队伍管理 重命名 规则标识 旧名 新名 — 修改队伍名称\n"
        "提示：可在私聊导入时发送“导入队伍 使用 队伍名”快速启用已保存的队伍。"
    )


def _build_format_list() -> str:
    assert _format_registry is not None
    lines = ["可用规则："]
    for config in _format_registry.all():
        lines.append(f"- {config.format_id}：{config.display_name}")
    return "\n".join(lines)


def _resolve_move_entry_by_name(query: str, translator: TranslationService) -> Optional[MoveEntry]:
    candidate = translator.resolve_move_name(query)
    if candidate:
        entry = search_move(candidate)
        if entry:
            return entry
    return search_move(query)


def _format_move_details(
    entry: MoveEntry,
    translator: TranslationService,
    *,
    current_pp: Optional[int] = None,
    max_pp: Optional[int] = None,
) -> str:
    data = entry.data
    text = entry.text
    english_name = data.get("name") or entry.move_id
    translated_name = translator.translate_move(english_name)
    if translated_name and translated_name != english_name:
        header = f"【招式信息】{translated_name}（{english_name}）"
    else:
        header = f"【招式信息】{english_name}"

    move_type = data.get("type") or ""
    type_display = translator.translate_type(move_type) or move_type or "-"
    category = data.get("category") or ""
    category_display = MOVE_CATEGORY_TEXT.get(category, translator.translate(category)) or category or "-"

    base_power = data.get("basePower")
    if isinstance(base_power, (int, float)):
        power_display = str(int(base_power))
    elif base_power is None:
        power_display = "--"
    else:
        power_display = str(base_power)

    accuracy = data.get("accuracy")
    if accuracy is True:
        accuracy_display = "必中"
    elif isinstance(accuracy, (int, float)):
        accuracy_display = f"{int(accuracy)}%"
    elif accuracy is None:
        accuracy_display = "--"
    else:
        accuracy_display = str(accuracy)

    priority = data.get("priority")
    priority_display = str(priority if priority is not None else 0)

    base_pp = data.get("pp")
    if current_pp is not None and max_pp is not None:
        if base_pp is not None:
            pp_display = f"{current_pp}/{max_pp}（基础 {base_pp}）"
        else:
            pp_display = f"{current_pp}/{max_pp}"
    else:
        pp_display = str(base_pp) if base_pp is not None else "--"

    target_key = data.get("target") or ""
    target_display = MOVE_TARGET_TEXT.get(target_key) or translator.translate(target_key) or target_key

    lines = [
        header,
        f"类型：{type_display} / {category_display}",
        f"威力：{power_display}  命中：{accuracy_display}  优先级：{priority_display}",
        f"PP：{pp_display}",
    ]

    if target_display:
        lines.append(f"目标：{target_display}")

    description = text.get("shortDesc") or text.get("desc")
    if not description:
        for key in ("gen9", "gen8", "gen7", "gen6", "gen5", "gen4", "gen3", "gen2", "gen1"):
            info = text.get(key)
            if isinstance(info, dict):
                description = info.get("shortDesc") or info.get("desc")
                if description:
                    break
    if description:
        lines.append(f"效果：{description}")

    extras: List[str] = []
    if data.get("isZ"):
        extras.append(f"对应Z晶：{translator.translate_item(str(data['isZ']))}")
    if data.get("zMovePower"):
        extras.append(f"Z威力：{data['zMovePower']}")
    if data.get("maxMovePower"):
        extras.append(f"极巨威力：{data['maxMovePower']}")
    if data.get("gmaxPower"):
        extras.append(f"超极巨威力：{data['gmaxPower']}")
    if data.get("isMax"):
        extras.append("极巨专属招式")
    if data.get("secondary") and not description:
        extras.append("可能附带追加效果")
    if extras:
        lines.append("其他：" + "；".join(extras))

    return "\n".join(lines)


def setup_commands(
    *,
    battle_manager: BattleManager,
    format_registry: FormatRegistry,
    translation_service: TranslationService,
    team_repository: TeamRepository,
) -> None:
    global _battle_manager, _format_registry, _translation_service, _team_repository
    global private_router, status_cmd, check_cmd, team_manager_cmd

    _battle_manager = battle_manager
    _format_registry = format_registry
    _translation_service = translation_service
    _team_repository = team_repository

    private_router = on_message(priority=998, block=True)
    status_cmd = on_command("战况", aliases={"状态", "对战状态", "查看战况"}, block=True, priority=5)
    check_cmd = on_command("check", block=True, priority=5)
    team_manager_cmd = on_command(
        "队伍管理",
        aliases={"ps队伍", "ps队伍管理", "队伍"},
        block=True,
        priority=6,
    )

    _register_status_handler()
    _register_check_handler()
    _register_team_command_handler()
    _register_private_router()

    for format_config in format_registry.all():
        register_format_handlers(format_config)


def register_format_handlers(format_config: BattleFormatConfig) -> None:
    if not all([_battle_manager, _format_registry, _translation_service, _team_repository]):
        raise RuntimeError("setup_commands must be called before registering format handlers.")

    challenge_cmd = on_command(
        format_config.challenge_command,
        aliases=set(format_config.challenge_aliases),
        block=True,
        priority=6,
    )
    challenge_commands.append(challenge_cmd)

    @challenge_cmd.handle()
    async def handle_challenge(
        bot: Bot,
        event: GroupMessageEvent,
        args: Message = CommandArg(),
        format_config: BattleFormatConfig = format_config,
    ):
        challenger_id = event.get_user_id()
        message = event.get_message()
        target_id: Optional[str] = None
        for segment in message:
            if segment.type == "at":
                qq = segment.data.get("qq")
                if qq and qq != "all":
                    target_id = str(qq)
                    break
        if not target_id:
            await challenge_cmd.finish(f"请使用 {format_config.challenge_command} @对手 的格式发起对战。")

        if target_id == challenger_id:
            await challenge_cmd.finish("不能向自己发起挑战。")

        existing = await _battle_manager.get_session_by_group(event.group_id)  # type: ignore[arg-type]
        if existing and existing.state != "finished":
            await challenge_cmd.finish("本群已有正在进行的对战，请稍后再试。")

        challenger_info = {
            "user_id": int(challenger_id),
            "card": event.sender.card,
            "nickname": event.sender.nickname,
        }

        try:
            opponent_info = await bot.get_group_member_info(group_id=event.group_id, user_id=int(target_id))
        except Exception:
            opponent_info = {"user_id": int(target_id), "card": "", "nickname": target_id}

        session = await _battle_manager.create_session(
            group_id=event.group_id,
            challenger=(challenger_id, _extract_display_name(challenger_info)),
            opponent=(target_id, _extract_display_name(opponent_info)),
            format_config=format_config,
        )
        # Schedule invitation timeout to auto-cancel if players don't get ready
        await session.schedule_invite_timeout(bot)

        def _fmt_secs(sec: int) -> str:
            if sec % 60 == 0:
                return f"{sec // 60}分钟"
            return f"{sec}秒"

        if format_config.requires_team:
            group_notice = (
                f" 发起了 {format_config.display_name} 对战！\n"
                f"双方请私聊机器人发送“{format_config.import_command}”并粘贴 Showdown 队伍导出文本。"
            )
            tips = (
                "已创建对战房间：\n"
                f"1. 发送“{format_config.import_command}”+队伍文本完成导入，或发送“{format_config.import_command} 使用 队伍名”启用保存的队伍\n"
                "2. 根据机器人提示使用 move/switch/forfeit 等指令\n"
                "提示：使用“队伍管理 保存”指令可提前维护自己的队伍库。"
            )
        else:
            group_notice = (
                f" 发起了 {format_config.display_name} 对战！\n"
                f"双方请私聊机器人发送“{format_config.import_command}”确认就绪（无需导入队伍）。"
            )
            tips = (
                "已创建对战房间：\n"
                f"1. 发送“{format_config.import_command}”确认已准备，无需粘贴队伍文本\n"
                "2. 根据机器人提示使用 move/switch/forfeit 等指令\n"
                "提示：本规则使用随机队伍，无需使用“队伍管理”指令。"
            )

        # Append invite timeout hint
        invite_hint = f"如超过{_fmt_secs(format_config.invite_timeout)}未准备，将自动取消此次对战。"
        group_notice += "\n" + invite_hint
        tips += "\n" + invite_hint

        group_message = (
            MessageSegment.at(int(challenger_id))
            + MessageSegment.text(" 向 ")
            + MessageSegment.at(int(target_id))
            + MessageSegment.text(group_notice)
        )
        await bot.send_group_msg(group_id=event.group_id, message=group_message)
        await bot.send_private_msg(user_id=int(challenger_id), message=tips)
        await bot.send_private_msg(user_id=int(target_id), message=tips)

    import_cmd = on_command(
        format_config.import_command,
        aliases=set(format_config.import_aliases),
        block=True,
        priority=5,
    )
    import_team_commands.append(import_cmd)

    @import_cmd.handle()
    async def handle_import_team(
        bot: Bot,
        event: MessageEvent,
        args: Message = CommandArg(),
        format_config: BattleFormatConfig = format_config,
    ):
        if not isinstance(event, PrivateMessageEvent):
            await import_cmd.finish(f"请通过私聊发送“{format_config.import_command}”指令。")

        user_id = event.get_user_id()
        session = await _battle_manager.get_session_by_user(user_id)  # type: ignore[arg-type]
        if not session:
            await import_cmd.finish("你当前没有待进行的对战。")

        # If multiple formats share the same import trigger, only
        # the handler matching the session's format should proceed.
        # Otherwise, users would receive duplicate messages.
        if session.format_id != format_config.format_id:
            return

        raw_input = args.extract_plain_text().strip()

        if not format_config.requires_team:
            note = "✅ 已确认就绪，随机对战无需导入队伍。"
            if not raw_input:
                note = "✅ 已确认就绪，等待对手。"
            await session.set_team(user_id, "", None)
            await import_cmd.send(note)
            if session.teams_ready():
                await import_cmd.send("双方已确认就绪，正在启动对战……")
                await session.start(bot)
            return

        if not raw_input:
            await import_cmd.finish("请在命令后粘贴 Showdown 导出的队伍文本。")

        using_saved = False
        team_name: Optional[str] = None
        team_text: str

        tokens = raw_input.split(maxsplit=2)
        if tokens and tokens[0].lower() in {"使用", "use"}:
            if len(tokens) < 2:
                await import_cmd.finish("请输入想要启用的队伍名称，例如：导入队伍 使用 队伍A")
            team_name = tokens[1]
            record = await _team_repository.get_team(user_id, session.format_id, team_name)  # type: ignore[arg-type]
            if not record:
                await import_cmd.finish("未找到已保存的同名队伍，请确认名称或使用“队伍管理 列表”查看。")
            using_saved = True
            try:
                await validate_team(session.format_id, record.raw)
            except ShowdownTeamPackError as exc:
                await import_cmd.finish(
                    f"保存的队伍未通过当前规则校验：{exc}\n"
                    "请使用“队伍管理 保存”更新该队伍。"
                )
            packed = record.packed
            team_text = record.raw
        else:
            team_text = raw_input
            try:
                packed = await validate_and_pack_team(session.format_id, team_text)
            except ShowdownTeamPackError as exc:
                await import_cmd.finish(f"队伍导入失败：{exc}")

        side = await session.set_team(user_id, packed, team_text)
        if using_saved and team_name:
            await import_cmd.send(f"✅ 已使用保存的队伍「{team_name}」，等待对手准备。")
        else:
            await import_cmd.send("✅ 队伍导入成功，等待对手准备。")

        if session.teams_ready():
            await import_cmd.send("双方队伍已准备，正在启动对战……")
            await session.start(bot)


def _register_team_command_handler() -> None:
    assert team_manager_cmd is not None
    assert _format_registry is not None
    assert _team_repository is not None

    @team_manager_cmd.handle()
    async def handle_team_manager(bot: Bot, event: MessageEvent, args: Message = CommandArg()):
        user_id = event.get_user_id()
        text = args.extract_plain_text().strip()
        if not text:
            await team_manager_cmd.finish(_build_team_help())

        keyword, *rest = text.split(maxsplit=1)
        subcommand = keyword.lower()
        rest_text = rest[0].strip() if rest else ""

        command_aliases = {
            "help": {"帮助", "help", "?"},
            "list": {"列表", "list", "ls"},
            "save": {"保存", "导入", "save"},
            "view": {"查看", "view", "show"},
            "delete": {"删除", "remove", "del", "rm"},
            "rename": {"重命名", "rename"},
        }

        async def handle_help() -> None:
            await team_manager_cmd.finish(_build_team_help())

        async def handle_list() -> None:
            format_config: Optional[BattleFormatConfig] = None
            if rest_text:
                format_config = _format_registry.resolve_format_token(rest_text)
                if not format_config:
                    await team_manager_cmd.finish(
                        f"未找到规则：{rest_text}\n{_build_format_list()}"
                    )
            records = await _team_repository.list_teams(
                user_id, format_config.format_id if format_config else None
            )
            if not records:
                if format_config:
                    await team_manager_cmd.finish(
                        f"你尚未保存任何 {_format_format_display(format_config)} 队伍。"
                    )
                await team_manager_cmd.finish("你尚未保存任何队伍。")

            if format_config:
                message_lines = [
                    f"【{format_config.display_name} 队伍列表】",
                ]
                for idx, record in enumerate(records, start=1):
                    message_lines.append(
                        f"{idx}. {record.name}（更新于 {_format_timestamp(record.updated_at)}）"
                    )
                await team_manager_cmd.finish("\n".join(message_lines))

            grouped: Dict[str, List[TeamRecord]] = {}
            for record in records:
                grouped.setdefault(record.format_id, []).append(record)
            message_lines = ["【队伍列表】"]
            for format_id, subset in grouped.items():
                config = _format_registry.get(format_id)
                message_lines.append(f"{_format_format_display(config)}：")
                for idx, record in enumerate(subset, start=1):
                    message_lines.append(
                        f"  {idx}. {record.name}（更新于 {_format_timestamp(record.updated_at)}）"
                    )
            await team_manager_cmd.finish("\n".join(message_lines))

        async def handle_save() -> None:
            if not rest_text:
                await team_manager_cmd.finish(
                    "请使用：队伍管理 保存 规则标识 队伍名 <队伍文本>\n" + _build_format_list()
                )
            parts = rest_text.split(maxsplit=2)
            if len(parts) < 3:
                await team_manager_cmd.finish(
                    "缺少参数：请提供规则、队伍名称以及 Showdown 队伍文本。"
                )
            format_token, team_name, team_text = parts[0], parts[1], parts[2].strip()
            if not team_text:
                await team_manager_cmd.finish("队伍文本不能为空。")
            format_config = _format_registry.resolve_format_token(format_token)
            if not format_config:
                await team_manager_cmd.finish(
                    f"未找到规则：{format_token}\n{_build_format_list()}"
                )
            if not format_config.requires_team:
                await team_manager_cmd.finish(
                    f"{format_config.display_name} 为随机对战，无需保存队伍。"
                )
            existing = await _team_repository.get_team(
                user_id, format_config.format_id, team_name
            )
            try:
                packed = await validate_and_pack_team(
                    format_config.format_id, team_text
                )
            except ShowdownTeamPackError as exc:
                await team_manager_cmd.finish(f"队伍保存失败：{exc}")
            await _team_repository.set_team(
                user_id,
                format_config.format_id,
                team_name,
                packed=packed,
                raw=team_text,
            )
            verb = "更新" if existing else "保存"
            await team_manager_cmd.finish(
                f"{verb}成功：{_format_format_display(format_config)} 队伍「{team_name}」。"
                " 在私聊中使用“导入队伍 使用 队伍名”即可启用。"
            )

        async def handle_view() -> None:
            parts = rest_text.split(maxsplit=2)
            if len(parts) < 2:
                await team_manager_cmd.finish(
                    "请提供规则和队伍名称，例如：队伍管理 查看 gen9ou 队伍A"
                )
            format_token, team_name = parts[0], parts[1]
            format_config = _format_registry.resolve_format_token(format_token)
            if not format_config:
                await team_manager_cmd.finish(
                    f"未找到规则：{format_token}\n{_build_format_list()}"
                )
            if not format_config.requires_team:
                await team_manager_cmd.finish(
                    f"{format_config.display_name} 为随机对战，无队伍文本可查看。"
                )
            record = await _team_repository.get_team(
                user_id, format_config.format_id, team_name
            )
            if not record:
                await team_manager_cmd.finish("未找到对应的队伍。")
            header = f"【{format_config.display_name} - {team_name}】"
            await team_manager_cmd.finish(f"{header}\n{record.raw}")

        async def handle_delete() -> None:
            parts = rest_text.split(maxsplit=2)
            if len(parts) < 2:
                await team_manager_cmd.finish(
                    "请提供规则和队伍名称，例如：队伍管理 删除 gen9ou 队伍A"
                )
            format_token, team_name = parts[0], parts[1]
            format_config = _format_registry.resolve_format_token(format_token)
            if not format_config:
                await team_manager_cmd.finish(
                    f"未找到规则：{format_token}\n{_build_format_list()}"
                )
            if not format_config.requires_team:
                await team_manager_cmd.finish(
                    f"{format_config.display_name} 为随机对战，无需删除队伍。"
                )
            removed = await _team_repository.delete_team(
                user_id, format_config.format_id, team_name
            )
            if not removed:
                await team_manager_cmd.finish("未找到对应的队伍，无法删除。")
            await team_manager_cmd.finish(
                f"已删除 {_format_format_display(format_config)} 队伍「{team_name}」。"
            )

        async def handle_rename() -> None:
            parts = rest_text.split(maxsplit=3)
            if len(parts) < 3:
                await team_manager_cmd.finish(
                    "请提供规则、旧名称和新名称，例如：队伍管理 重命名 gen9ou 旧名 新名"
                )
            format_token, old_name, new_name = parts[0], parts[1], parts[2]
            format_config = _format_registry.resolve_format_token(format_token)
            if not format_config:
                await team_manager_cmd.finish(
                    f"未找到规则：{format_token}\n{_build_format_list()}"
                )
            if not new_name.strip():
                await team_manager_cmd.finish("新名称不能为空。")
            if not format_config.requires_team:
                await team_manager_cmd.finish(
                    f"{format_config.display_name} 为随机对战，无需管理队伍名称。"
                )
            renamed = await _team_repository.rename_team(
                user_id, format_config.format_id, old_name, new_name
            )
            if not renamed:
                await team_manager_cmd.finish("重命名失败，请确认旧名称存在且新名称未被使用。")
            await team_manager_cmd.finish(
                f"已将 {_format_format_display(format_config)} 队伍「{old_name}」重命名为「{new_name}」。"
            )

        handlers = {
            "help": handle_help,
            "list": handle_list,
            "save": handle_save,
            "view": handle_view,
            "delete": handle_delete,
            "rename": handle_rename,
        }

        command_key = next(
            (key for key, aliases in command_aliases.items() if subcommand in aliases),
            None,
        )
        if command_key and command_key in handlers:
            await handlers[command_key]()
            return

        await team_manager_cmd.finish("未识别的子命令。\n" + _build_team_help())


def _register_status_handler() -> None:
    assert status_cmd is not None

    @status_cmd.handle()
    async def handle_status_command(bot: Bot, event: MessageEvent):
        if isinstance(event, GroupMessageEvent):
            session = await _battle_manager.get_session_by_group(event.group_id)  # type: ignore[arg-type]
            if not session or session.state == "finished":
                await status_cmd.finish("本群暂无正在进行的对战。")
            image_data = session.render_status_image()
            if image_data:
                await status_cmd.finish(MessageSegment.image(image_data))
            status_text = session.build_status_report()
            await status_cmd.finish(status_text)
        elif isinstance(event, PrivateMessageEvent):
            user_id = event.get_user_id()
            session = await _battle_manager.get_session_by_user(user_id)  # type: ignore[arg-type]
            if not session or session.state == "finished":
                await status_cmd.finish("你当前没有正在进行的对战。\n" + PRIVATE_STATUS_HINT)
            image_data = session.render_status_image()
            if image_data:
                await status_cmd.send(MessageSegment.image(image_data))
                await status_cmd.finish(PRIVATE_STATUS_HINT)
            status_text = session.build_status_report()
            await status_cmd.finish(status_text + "\n" + PRIVATE_STATUS_HINT)
        else:
            await status_cmd.finish("请在群聊或私聊中使用该指令。")


def _register_check_handler() -> None:
    assert check_cmd is not None

    @check_cmd.handle()
    async def handle_check_command(bot: Bot, event: MessageEvent, args: Message = CommandArg()):
        translator = _translation_service
        if not translator:
            await check_cmd.finish("翻译服务未就绪，请稍后再试。")
        query = args.extract_plain_text().strip()
        if isinstance(event, GroupMessageEvent):
            if not query:
                await check_cmd.finish("请提供想要查询的招式名称，例如：check 十万伏特")
            entry = _resolve_move_entry_by_name(query, translator)
            if not entry:
                await check_cmd.finish("未找到该招式，请确认名称是否正确。")
            message = _format_move_details(entry, translator)
            await check_cmd.finish(message)
        elif isinstance(event, PrivateMessageEvent):
            user_id = event.get_user_id()
            if not query:
                await check_cmd.finish("请提供招式编号或名称。\n" + PRIVATE_CHECK_HINT)
            first_token, *_ = query.split(maxsplit=1)
            # Support doubles: two indices like "2 3" -> actor 2, move 3
            actor_idx = 1
            move_idx_token = first_token
            rest = query.split(maxsplit=1)[1] if len(query.split(maxsplit=1)) > 1 else ""
            if first_token.isdigit() and rest:
                second = rest.strip().split()[0]
                if second.isdigit():
                    actor_idx = max(1, min(2, int(first_token)))
                    move_idx_token = second
            if move_idx_token.isdigit():
                idx = int(move_idx_token)
                session = await _battle_manager.get_session_by_user(user_id)  # type: ignore[arg-type]
                if not session or session.state == "finished":
                    await check_cmd.finish("你当前没有正在进行的对战。\n" + PRIVATE_CHECK_HINT)
                side = session.get_side_by_user(user_id)
                if not side:
                    await check_cmd.finish("你当前没有正在进行的对战。\n" + PRIVATE_CHECK_HINT)
                request = session.current_requests.get(side, {})
                active = request.get("active") or []
                if not active:
                    await check_cmd.finish("当前无需出招，暂无法查询编号招式。\n" + PRIVATE_CHECK_HINT)
                actor_pos = min(len(active), max(1, actor_idx)) if active else 1
                moves = active[actor_pos - 1].get("moves", [])
                if not moves:
                    await check_cmd.finish("未找到可用招式信息。\n" + PRIVATE_CHECK_HINT)
                if idx < 1 or idx > len(moves):
                    await check_cmd.finish("招式编号超出范围，请确认机器人提示的序号。\n" + PRIVATE_CHECK_HINT)
                move_info = moves[idx - 1]
                move_identifier = move_info.get("id") or move_info.get("move")
                entry = get_move_entry(str(move_identifier)) if move_identifier else None
                if not entry and move_info.get("move"):
                    entry = _resolve_move_entry_by_name(move_info["move"], translator)
                if not entry:
                    await check_cmd.finish("暂未找到该招式的详细信息。\n" + PRIVATE_CHECK_HINT)
                current_pp = move_info.get("pp")
                max_pp = move_info.get("maxpp")
                message = _format_move_details(
                    entry,
                    translator,
                    current_pp=current_pp if isinstance(current_pp, int) else None,
                    max_pp=max_pp if isinstance(max_pp, int) else None,
                )
                await check_cmd.finish(message + "\n" + PRIVATE_CHECK_HINT)
            else:
                entry = _resolve_move_entry_by_name(query, translator)
                if not entry:
                    await check_cmd.finish("未找到该招式，请确认名称是否正确。\n" + PRIVATE_CHECK_HINT)
                message = _format_move_details(entry, translator)
                await check_cmd.finish(message + "\n" + PRIVATE_CHECK_HINT)
        else:
            await check_cmd.finish("请在群聊或私聊中使用该指令。")


def _register_private_router() -> None:
    assert private_router is not None

    @private_router.handle()
    async def handle_private_input(bot: Bot, event: MessageEvent):
        if not isinstance(event, PrivateMessageEvent):
            return
        text = event.get_message().extract_plain_text().strip()
        for trigger in _format_registry.import_triggers():  # type: ignore[union-attr]
            if text.startswith(trigger):
                return
        user_id = event.get_user_id()
        session = await _battle_manager.get_session_by_user(user_id)  # type: ignore[arg-type]
        if not session or session.state != "active":
            return
        reply = await session.handle_choice(bot, user_id, text)
        if reply:
            await bot.send_private_msg(user_id=int(user_id), message=reply)
