from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple


@dataclass(frozen=True)
class BattleFormatConfig:
    format_id: str
    display_name: str
    challenge_command: str
    challenge_aliases: Tuple[str, ...]
    import_command: str
    import_aliases: Tuple[str, ...]
    description: str
    usage_hint: str
    requires_team: bool = True
    # Timeouts (seconds)
    # How long a challenge can remain pending before auto-cancel
    invite_timeout: int = 300
    # How long a player has to respond to team preview (ordering)
    preview_timeout: int = 90
    # How long a player has to make a normal move decision
    move_timeout: int = 120
    # How long a player has to perform a forced switch
    switch_timeout: int = 90


class FormatRegistry:
    def __init__(self, formats: Optional[List[BattleFormatConfig]] = None) -> None:
        self._by_id: Dict[str, BattleFormatConfig] = {}
        self._challenge_triggers: Dict[str, BattleFormatConfig] = {}
        self._import_triggers: Dict[str, BattleFormatConfig] = {}
        self._default_id: Optional[str] = None
        if formats:
            for config in formats:
                self.register(config)

    def register(self, config: BattleFormatConfig, *, set_default: bool = False) -> None:
        self._by_id[config.format_id] = config
        for trigger in (config.challenge_command, *config.challenge_aliases):
            self._challenge_triggers[trigger] = config
        for trigger in (config.import_command, *config.import_aliases):
            self._import_triggers[trigger] = config
        if set_default or not self._default_id:
            self._default_id = config.format_id

    def get_default(self) -> BattleFormatConfig:
        if self._default_id and self._default_id in self._by_id:
            return self._by_id[self._default_id]
        raise RuntimeError("未注册默认对战规则。")

    def get(self, format_id: str) -> Optional[BattleFormatConfig]:
        return self._by_id.get(format_id)

    def resolve_challenge_trigger(self, trigger: str) -> Optional[BattleFormatConfig]:
        return self._challenge_triggers.get(trigger)

    def resolve_import_trigger(self, trigger: str) -> Optional[BattleFormatConfig]:
        return self._import_triggers.get(trigger)

    def all(self) -> List[BattleFormatConfig]:
        return list(self._by_id.values())

    def import_triggers(self) -> List[str]:
        return list(self._import_triggers.keys())

    def challenge_triggers(self) -> List[str]:
        return list(self._challenge_triggers.keys())

    def resolve_format_token(self, token: str) -> Optional[BattleFormatConfig]:
        normalized = token.strip().lower()
        if not normalized:
            return None
        direct = self._by_id.get(normalized)
        if direct:
            return direct
        for config in self._by_id.values():
            candidates = {
                config.format_id.lower(),
                config.challenge_command.lower(),
                config.import_command.lower(),
                config.display_name.lower(),
            }
            candidates.update(alias.lower() for alias in config.challenge_aliases)
            candidates.update(alias.lower() for alias in config.import_aliases)
            if normalized in candidates:
                return config
        return None


DEFAULT_FORMAT = BattleFormatConfig(
    format_id="gen9ou",
    display_name="Gen9 单打",
    challenge_command="g9ou",
    challenge_aliases=("ps挑战", "ps对战", "g9对战"),
    import_command="导入队伍",
    import_aliases=("导入ps队伍", "导入ps"),
    description="在QQ群发起 Gen9 单打对战，私聊机器人完成指令",
    usage_hint="群内发送“g9挑战 @对手”，私聊发送“导入队伍”并跟随提示操作",
    # Timers tuned for standard singles play
    invite_timeout=600,
    preview_timeout=120,
    move_timeout=120,
    switch_timeout=90,
)

GEN9_RANDOM_FORMAT = BattleFormatConfig(
    format_id="gen9randombattle",
    display_name="Gen9 随机对战",
    challenge_command="g9随机",
    challenge_aliases=("随机对战", "g9随机对战"),
    import_command="对战准备",
    import_aliases=("随机ready", "随机就绪"),
    description="在QQ群发起 Gen9 Random Battle 对战，无需导入队伍。",
    usage_hint="群内发送“g9随机 @对手”，双方私聊发送“对战准备”确认即可自动开始。",
    requires_team=False,
    # Faster cadence for random battles
    invite_timeout=300,
    preview_timeout=90,
    move_timeout=99,
    switch_timeout=60,
)

# Gen 9 Random Doubles Battle（双打随机）
GEN9_RANDOM_DOUBLES_FORMAT = BattleFormatConfig(
    format_id="gen9randomdoublesbattle",
    display_name="Gen9 双打随机",
    challenge_command="g9双打随机",
    challenge_aliases=("双打随机", "随机双打", "g9随机双打"),
    import_command="对战准备",
    import_aliases=("双打随机就绪", "双打随机ready", "双随机就绪", "双随机ready"),
    description="在QQ群发起 Gen9 Random Doubles Battle 双打随机对战，无需导入队伍。",
    usage_hint=(
        "群内发送“g9双打随机 @对手”，双方私聊发送“对战准备”确认即可自动开始；双打出招使用 move1/move2，例如：move1 1, move2 2。"
    ),
    requires_team=False,
    invite_timeout=300,
    preview_timeout=90,
    move_timeout=99,
    switch_timeout=60,
)

GEN9_DOUBLES_OU_FORMAT = BattleFormatConfig(
            format_id="gen9doublesou",
            display_name="Gen9 双打OU",
            challenge_command="g9双打",
            challenge_aliases=("双打对战", "g9dou", "doubles"),
            import_command="导入队伍",
            import_aliases=("导入ps队伍", "导入ps"),
            description="在QQ群发起 Gen9 Doubles OU 双打对战，私聊机器人完成指令",
            usage_hint=(
                "群内发送“g9双打 @对手”，私聊发送“导入队伍”；双打出招用 move1/move2，如 move1 1; move2 2。"
            ),
            invite_timeout=600,
            preview_timeout=120,
            move_timeout=120,
            switch_timeout=90,
)

GEN9_VGC2025REGJ_FORMAT = BattleFormatConfig(
            format_id="gen9vgc2025regj",
            display_name="VGC 2025 Reg J",
            challenge_command="vgc2025",
            challenge_aliases=("vgcj", "vgc对战"),
            import_command="导入队伍",
            import_aliases=("导入ps队伍", "导入ps"),
            description="在QQ群发起 VGC 2025 Reg J 双打对战，队预选择4只出战。",
            usage_hint=(
                "群内发送“vgc2025 @对手”，私聊发送“导入队伍”；队预使用 team 1234 选择4只；双打出招用 move1/move2。"
            ),
            invite_timeout=600,
            preview_timeout=120,
            move_timeout=120,
            switch_timeout=90,
)


def build_default_registry() -> FormatRegistry:
    registry = FormatRegistry()
    registry.register(DEFAULT_FORMAT, set_default=True)
    registry.register(GEN9_RANDOM_FORMAT)
    # Gen9 Random Doubles Battle
    registry.register(GEN9_RANDOM_DOUBLES_FORMAT)
    # Gen9 Doubles OU
    registry.register(GEN9_DOUBLES_OU_FORMAT)
    # VGC 2025 Reg J
    registry.register(GEN9_VGC2025REGJ_FORMAT)
    return registry
