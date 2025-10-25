from __future__ import annotations

from nonebot.plugin import PluginMetadata

from .services.bridge import BASE_DIR
from .handlers.commands import (
    challenge_commands,
    check_cmd,
    import_team_commands,
    private_router,
    register_format_handlers,
    setup_commands,
    status_cmd,
    team_manager_cmd,
)
from .config.formats import BattleFormatConfig, FormatRegistry, build_default_registry
from .core.manager import BattleManager
from .services.team_store import TeamRepository
from .services.translations import TranslationService, get_translation_service

__plugin_meta__ = PluginMetadata(
    name="Pokemon Showdown 对战",
    description="在QQ群发起 Pokemon Showdown 对战，支持 Gen9 单打、双打OU 与随机对战，并适配 VGC 2025 Reg J。",
    usage="群内发送“g9挑战 @对手”“g9双打 @对手”或“g9随机挑战 @对手”“vgc2025 @对手”发起对战，私聊根据提示完成准备。",
)


TRANSLATION_SERVICE: TranslationService = get_translation_service()
FORMAT_REGISTRY: FormatRegistry = build_default_registry()
battle_manager = BattleManager(TRANSLATION_SERVICE, FORMAT_REGISTRY)

TEAM_STORAGE_PATH = BASE_DIR / "data" / "pokemon_cache" / "showdown_teams.json"
TEAM_REPOSITORY = TeamRepository(TEAM_STORAGE_PATH)

setup_commands(
    battle_manager=battle_manager,
    format_registry=FORMAT_REGISTRY,
    translation_service=TRANSLATION_SERVICE,
    team_repository=TEAM_REPOSITORY,
)


def register_battle_format(config: BattleFormatConfig, *, set_default: bool = False) -> None:
    """Register a new battle format and attach command handlers dynamically."""
    FORMAT_REGISTRY.register(config, set_default=set_default)
    register_format_handlers(config)


__all__ = [
    "BattleFormatConfig",
    "FORMAT_REGISTRY",
    "TRANSLATION_SERVICE",
    "battle_manager",
    "challenge_commands",
    "import_team_commands",
    "private_router",
    "status_cmd",
    "check_cmd",
    "team_manager_cmd",
    "register_battle_format",
]
