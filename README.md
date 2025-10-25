# nonebot_plugin_pokemon

在 QQ 群内发起并进行 Pokemon Showdown 对战的 NoneBot2 插件。支持 Gen9 单打/双打、随机对战与 VGC 2025 Reg J，提供中文化的对战播报、招式查询、队伍导入与个人队伍库管理等能力。

## 特性

- 群内一键发起挑战，私聊指令完成准备与对战操作
- 目前支持规则：
  - Gen9 单打（`gen9ou`）
  - Gen9 双打 OU（`gen9doublesou`）
  - Gen9 随机对战（`gen9randombattle`）
  - Gen9 双打随机（`gen9randomdoublesbattle`）
  - VGC 2025 Reg J（`gen9vgc2025regj`）
- 对战过程中文化：宝可梦、特性、道具、属性、天气、场地等
- 渲染对战回合、队伍预览、状态面板为图片，适配群内阅读
- 私聊招式详情查询与双打多位行动提示
- 个人队伍库：保存/查看/删除/重命名，便于快速启用

## 运行依赖

- Python 3.9+
- NoneBot2（适配 OneBot v11 协议）
- Node.js（用于调用 Pokemon Showdown 的 CLI 功能）
- Pillow、requests（已在代码中使用）

可选环境变量：

- `SHOWDOWN_NODE_BIN`：指定 Node 可执行文件路径；默认从系统 `PATH` 查找
- `SHOWDOWN_SKIP_BUILD`：是否跳过 `pokemon-showdown` 构建（默认 1/true，建议保留）

## 安装与加载

1. 将本仓库置于你的 NoneBot2 项目插件路径
2. 在机器人配置中加载本插件，例如：

   ```python
   nonebot.load_plugin("nonebot_plugin_pokemon")
   ```

3. 在项目根目录放置 `pokemon-showdown` 仓库（可从官方仓库克隆）
4. 启动机器人

## 使用说明

以下为默认内置的规则与对应指令（群内使用）：

- Gen9 单打：`g9ou @对手`（别名：`ps挑战`、`ps对战`、`g9对战`）
- Gen9 双打 OU：`g9双打 @对手`（别名：`g9dou`、`doubles` 等）
- Gen9 随机：`g9随机 @对手`（别名：`随机对战`、`g9随机对战`）
- Gen9 双打随机：`g9双打随机 @对手`（别名：`随机双打` 等）
- VGC 2025 Reg J：`vgc2025 @对手`（别名：`vgcj`、`vgc对战`）

私聊对机器人发送：

- 需要导入队伍的规则：`导入队伍` + Showdown 队伍文本（或使用“队伍管理 保存/使用”中的已保存队伍）
- 随机对战：`对战准备` 即可确认就绪（无需队伍）

常用指令：

- `战况`（别名：`状态`、`对战状态`、`查看战况`）
- `check <招式名>`：按名称查询招式
- 私聊进行中：
  - `check <编号>`：查询当前回合编号对应的招式详情；双打可先给出位置，例如 `2 3` 表示第2位宝可梦的第3个招式
  - 出招可用 `move`/`switch`/`forfeit` 等原生 Showdown 命令；双打可用 `move1 ...; move2 ...` 组合

队伍管理（私聊）：

- `队伍管理 列表 [规则标识]`
- `队伍管理 保存 规则标识 队伍名 <Showdown队伍文本>`
- `队伍管理 查看 规则标识 队伍名`
- `队伍管理 删除 规则标识 队伍名`
- `队伍管理 重命名 规则标识 旧名 新名`

规则标识示例：`gen9ou`、`gen9doublesou`、`gen9randombattle`、`gen9randomdoublesbattle`、`gen9vgc2025regj`

## 目录结构

- `__init__.py`：插件入口与元信息、规则注册
- `handlers/`
  - `commands.py`：NoneBot 指令与路由注册
- `battle/`：对战状态、事件格式化、提示构造等核心对战逻辑
- `core/`
  - `manager.py`：会话管理器（创建/查找/移除会话）
  - `session.py`：会话与回合处理、定时机制、渲染/播报
- `ui/`
  - `visuals.py`：对战图片渲染
- `services/`
  - `bridge.py`：与 `pokemon-showdown` 的桥接服务
  - `translations.py`：中英翻译服务（从 `data/pokemon_cache/translations.js` 加载）
  - `team_store.py`：个人队伍库管理
- `config/`
  - `formats.py`：规则定义与注册
- `data/`
  - `move_data.py`：从 `pokemon-showdown` 数据源加载招式详情
  - `text_assets.py`：中文静态文本映射（天气/场地/状态等）

## 致谢

- Pokemon Showdown 项目及其数据资源
- NoneBot 团队与 OneBot 适配器
