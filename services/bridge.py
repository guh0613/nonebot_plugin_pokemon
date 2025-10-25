import asyncio
import json
import logging
import os
import shutil
from asyncio.subprocess import Process
from pathlib import Path
from typing import Any, Dict, Optional


class ShowdownBridgeError(RuntimeError):
    pass


class ShowdownTeamPackError(ShowdownBridgeError):
    pass


class ShowdownTeamValidationError(ShowdownTeamPackError):
    pass


# Plugin package root
BASE_DIR = Path(__file__).resolve().parents[1]
SHOWDOWN_ROOT = BASE_DIR / "pokemon-showdown"
SHOWDOWN_SCRIPT = SHOWDOWN_ROOT / "pokemon-showdown"


def _skip_build_by_default() -> bool:
    value = (os.getenv("SHOWDOWN_SKIP_BUILD") or "1").strip().lower()
    return value not in {"0", "false", "no"}


def _resolve_node_binary() -> str:
    node_bin = os.getenv("SHOWDOWN_NODE_BIN")
    if node_bin:
        return node_bin
    resolved = shutil.which("node")
    if not resolved:
        raise ShowdownBridgeError("Unable to locate Node.js binary. Set SHOWDOWN_NODE_BIN.")
    return resolved


NODE_BIN = _resolve_node_binary()
# Skip rebuilds unless explicitly requested; avoids esbuild permission failures.
SHOWDOWN_COMMON_FLAGS = ["--skip-build"] if _skip_build_by_default() else []


async def pack_team(team_text: str, *, timeout: float = 15.0) -> str:
    if not team_text.strip():
        raise ShowdownTeamPackError("队伍内容为空，请粘贴 Showdown 队伍文本或导出字符串。")

    if not SHOWDOWN_SCRIPT.exists():
        raise ShowdownTeamPackError("未找到 pokemon-showdown 可执行脚本，请检查项目结构。")

    args = [
        NODE_BIN,
        str(SHOWDOWN_SCRIPT),
        *SHOWDOWN_COMMON_FLAGS,
        "pack-team",
    ]

    process = await asyncio.create_subprocess_exec(
        *args,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        cwd=str(SHOWDOWN_ROOT),
        limit=1 << 16,
    )

    try:
        input_data = (team_text.strip() + "\n").encode("utf-8")
        stdout, stderr = await asyncio.wait_for(
            process.communicate(input_data), timeout=timeout
        )
    except asyncio.TimeoutError as exc:
        process.kill()
        raise ShowdownTeamPackError("队伍打包超时，请稍后重试。") from exc

    stdout_text = (stdout or b"").decode("utf-8", errors="replace")
    stderr_text = (stderr or b"").decode("utf-8", errors="replace")

    if process.returncode != 0:
        raise ShowdownTeamPackError(stderr_text.strip() or "队伍格式无法识别，请确认文本来自 Showdown 导出。")

    return stdout_text.strip()


async def validate_team(format_id: str, team_text: str, *, timeout: float = 15.0) -> None:
    text = team_text.strip()
    if not text:
        raise ShowdownTeamValidationError("队伍内容为空，请粘贴 Showdown 队伍文本或导出字符串。")

    if not format_id:
        raise ShowdownTeamValidationError("未指定对战规则，无法校验队伍。")

    if not SHOWDOWN_SCRIPT.exists():
        raise ShowdownTeamValidationError("未找到 pokemon-showdown 可执行脚本，请检查项目结构。")

    args = [
        NODE_BIN,
        str(SHOWDOWN_SCRIPT),
        *SHOWDOWN_COMMON_FLAGS,
        "validate-team",
        format_id,
    ]

    process = await asyncio.create_subprocess_exec(
        *args,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        cwd=str(SHOWDOWN_ROOT),
        limit=1 << 16,
    )

    try:
        stdout, stderr = await asyncio.wait_for(
            process.communicate((text + "\n").encode("utf-8")),
            timeout=timeout,
        )
    except asyncio.TimeoutError as exc:
        process.kill()
        raise ShowdownTeamValidationError("队伍校验超时，请稍后重试。") from exc

    stderr_text = (stderr or b"").decode("utf-8", errors="replace").strip()
    stdout_text = (stdout or b"").decode("utf-8", errors="replace").strip()

    if process.returncode != 0:
        message = stderr_text or stdout_text or "队伍未通过对应规则的合法性校验。"
        raise ShowdownTeamValidationError(message)


async def validate_and_pack_team(format_id: str, team_text: str, *, timeout: float = 15.0) -> str:
    await validate_team(format_id, team_text, timeout=timeout)
    return await pack_team(team_text, timeout=timeout)


class ShowdownBattleProcess:
    def __init__(
        self,
        *,
        format_id: str,
        p1: Dict[str, Any],
        p2: Dict[str, Any],
        logger: Optional[logging.Logger] = None,
    ) -> None:
        self._format_id = format_id
        self._p1 = p1
        self._p2 = p2
        self._logger = logger or logging.getLogger(__name__)
        self._process: Optional[Process] = None
        self._reader_task: Optional[asyncio.Task[None]] = None
        self._stderr_task: Optional[asyncio.Task[None]] = None
        self._queue: "asyncio.Queue[Dict[str, Any]]" = asyncio.Queue()
        self._running = asyncio.Event()

    @property
    def events(self) -> "asyncio.Queue[Dict[str, Any]]":
        return self._queue

    async def start(self) -> None:
        if self._process and self._process.returncode is None:
            raise ShowdownBridgeError("Battle process already running")

        if not SHOWDOWN_SCRIPT.exists():
            raise ShowdownBridgeError("pokemon-showdown 脚本不存在，无法启动对战引擎。")

        args = [
            NODE_BIN,
            str(SHOWDOWN_SCRIPT),
            *SHOWDOWN_COMMON_FLAGS,
            "simulate-battle",
        ]

        self._process = await asyncio.create_subprocess_exec(
            *args,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=str(SHOWDOWN_ROOT),
            limit=1 << 18,
        )

        self._reader_task = asyncio.create_task(self._read_stdout())
        self._stderr_task = asyncio.create_task(self._read_stderr())

        await self._write(f">start {json.dumps({'formatid': self._format_id})}")
        await self._write(f">player p1 {json.dumps(self._p1, ensure_ascii=False)}")
        await self._write(f">player p2 {json.dumps(self._p2, ensure_ascii=False)}")

        self._running.set()

    async def _write(self, line: str) -> None:
        if not self._process or not self._process.stdin:
            raise ShowdownBridgeError("Battle process stdin unavailable")
        self._process.stdin.write((line + "\n").encode("utf-8"))
        await self._process.stdin.drain()

    async def send_choice(self, side: str, choice: str) -> None:
        await self._running.wait()
        if choice == "forfeit":
            await self._write(f">forcelose {side}")
        else:
            await self._write(f">{side} {choice}")

    async def terminate(self) -> None:
        tasks = [t for t in (self._reader_task, self._stderr_task) if t]
        if self._process and self._process.stdin:
            try:
                self._process.stdin.write_eof()
            except (BrokenPipeError, AttributeError):
                pass

        if self._process and self._process.returncode is None:
            self._process.kill()
            await self._process.wait()

        for task in tasks:
            task.cancel()
        for task in tasks:
            try:
                await task
            except asyncio.CancelledError:
                pass

        await self._queue.put({"type": "terminated"})

    async def _read_stdout(self) -> None:
        assert self._process and self._process.stdout

        channel: Optional[str] = None
        current_side: Optional[str] = None
        split_state = 0  # 0: no split, 1: process secret line, 2: skip shared line

        try:
            while True:
                line_bytes = await self._process.stdout.readline()
                if not line_bytes:
                    break

                text = line_bytes.decode("utf-8", errors="replace").rstrip("\n")

                if not text:
                    channel = None
                    current_side = None
                    split_state = 0
                    await self._queue.put({"type": "separator"})
                    continue

                if text in {"update", "sideupdate", "requesteddata"}:
                    channel = text
                    split_state = 0
                    continue

                if channel == "sideupdate":
                    if current_side is None:
                        current_side = text.strip()
                        continue
                else:
                    current_side = None

                if channel == "update":
                    if text.startswith("|split|"):
                        split_state = 1
                        continue
                    if split_state == 2:
                        split_state = 0
                        continue
                    if split_state == 1:
                        split_state = 2

                if text.startswith("|request|"):
                    payload = json.loads(text[len("|request|"):])
                    await self._queue.put({
                        "type": "request",
                        "side": current_side,
                        "payload": payload,
                    })
                    continue

                if text.startswith("|error|"):
                    await self._queue.put({
                        "type": "error",
                        "side": current_side,
                        "message": text[len("|error|"):],
                    })
                    continue

                if channel != "update":
                    continue

                if text.startswith("|win|"):
                    await self._queue.put({
                        "type": "win",
                        "winner": text[len("|win|"):],
                    })
                elif text == "|tie" or text.startswith("|tie|"):
                    await self._queue.put({"type": "tie"})
                elif text.startswith("|end"):
                    await self._queue.put({"type": "end"})
                elif text.startswith("|"):
                    await self._queue.put({
                        "type": "update",
                        "line": text,
                    })
        except asyncio.CancelledError:
            pass
        except Exception as exc:
            self._logger.exception("读取 Showdown 输出失败: %s", exc)
            await self._queue.put({"type": "bridge_error", "message": str(exc)})
        finally:
            await self._queue.put({"type": "stream_end"})

    async def _read_stderr(self) -> None:
        assert self._process and self._process.stderr
        try:
            while True:
                line_bytes = await self._process.stderr.readline()
                if not line_bytes:
                    break
                self._logger.debug(
                    "[showdown stderr] %s",
                    line_bytes.decode("utf-8", errors="replace").rstrip(),
                )
        except asyncio.CancelledError:
            pass
        except Exception as exc:
            self._logger.exception("读取 Showdown 错误流失败: %s", exc)
