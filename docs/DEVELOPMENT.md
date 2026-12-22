# 框架与新游戏接入

[首页](../README.md) · [部署](WEB.md) · [配置](CONFIGURATION.md)

## 流程与边界

所有游戏都在 Web 小屋执行。原平台只有邀请命令、可选的模型获取链接工具与自动邀约；不注册消息匹配或出招过滤器。普通聊天不因进行中的游戏被暂停、替换或取消。

`main.py` 管理房间、逐局队列、AI、存档和邀请，`web_service.py` 将页面操作送入队列，`framework.py` 投影公开状态。`game_api.py` 定义游戏和分类合约，`games.py` 注册内置玩法。`web/app.js` 同步状态并协调界面，`web/game-picker.js` 负责游戏库，`web/game-room.js` 负责游戏桌、通用出招和专用模块的加载；`web/feedback.js` 提供全局音效/触感，公共壳层还负责「玩法说明」「放弃本局」确认与切换玩法提示。

一个会话范围对应一张游戏桌、一位人类玩家和 AI。每步复制私有状态，在副本上处理规则与 AI，再确认当前局号、版本仍有效才提交。页面使用操作 ID 去重，防止断网重试重复出招；换局和清理会话使迟到的旧回合失效。

原子存档位于 `data/plugin_data/astrbot_plugin_play_together/play.json`。旧存档补齐新字段；升级后的进行中游戏转为暂停，保留答案、比分和故事。损坏存档先备份为 `play.invalid-*.json`。实现面向一个 AstrBot 进程，不需要数据库或分布式服务。

## 接入规则

可以参考 `NumberGame` 的隐藏答案、`ThreeCoinGame` 的确定性结算和 `StoryGame` 的模型合作创作。新增游戏可以沿用公共房间和网络流程。

1. 新建模块，继承 `.game_api.Game`。
2. 在 `games.py` 末尾导入新类，`register_game("my_game", MyGame())`。类模块不要反向导入注册表。
3. 将键与名称加入 `_conf_schema.json` 的 `games.options` / `games.labels`，在配置中勾选启用。
4. 需要专用界面时添加 `web/games/my_game.js`，设置 `web_script="games/my_game.js"`；普通文字与选择玩法可复用通用控件。

0.34.0 的 `nonogram`（数织，益智挑战，`NONOGRAM_KEYS=("nonogram",)`，仅单人/多人同乐）与 `checkers`（西洋跳棋，棋类对弈，`CHECKERS_KEYS=("checkers",)`，`framework.PVP_GAMES` 第 9 款）是现成范例：各自带专用 JS + 按玩法作用域命名的 CSS（`web/games/nonogram.js` + `web/games-nonogram.css`，`web/games/checkers.js` + `web/games-checkers.css`），并在 `games.py` 末尾 `register_game`。若新玩法要进 PvP，需要同时加入 `framework.PVP_GAMES`、`_conf_schema.json` 的默认顺序与迁移阶段（0.34 为 stage 16 `nonogram_games_config_migrated`、stage 17 `checkers_games_config_migrated`）、`/play_multi` 的静态文案/测试与 `snapshot.games[].pvp` 断言；不改 PvP 名单的玩法自动可开多人同乐。

| 方法或属性 | 用途 |
| --- | --- |
| `name` / `aliases` / `description` / `icon` | 名称、聊天邀请中的别名、目录介绍与图标 |
| `short_name` / `quick_messages` | 可选。游戏库的搜索别名与快捷聊天按钮。快捷消息用 `(按钮名, 发送内容)` 表示 |
| `duration` | 可选。显示在游戏库条目中的预计时长 |
| `category` | 游戏库的分组。可使用 `CASUAL_GAMES`、`WORD_GAMES`、`BOARD_GAMES`、`PUZZLE_GAMES`、`STORY_GAMES`、`DIVINATION`，或定义并共享 `GameCategory(key, label, order)`。`key` 保持稳定，同一组的定义应一致 |
| `start(config,rng)` | 返回可 JSON 序列化的私有规则状态 |
| `restart(config,rng,previous_view)` | 可选。同一玩家再次选择同一玩法时，可用上一局公开视图避开刚出的题 |
| `opening(data)` | 返回开场 Turn |
| `advance(data,text,rng)` | 处理网页提交的人类操作，修改副本并返回 Turn |
| `hint(data)` / `concede(data)` | 提示与结束，concede 有默认实现 |
| `public(data,viewer="human")` | 显式挑选可公开字段，不把答案、暗牌等原始状态直接返回 |
| `instructions(data)` | 给 AI 理解局势的公开规则，默认 description |
| `controls(data)` | 公共输入控件描述 |
| `describe_action(data,text)` | 可选；把棋盘 JSON 等操作变成聊天记录中可读的描述，默认原文字 |
| `scene_details(view)` | 可选。从公开视图提取本局已提交的事实，供聊天衔接使用。五子棋通过此方法提供步数、最近着法和胜利连线 |

`Turn(facts,feeling="playful",finished=False,outcome="")` 记录规则确定的公开结果。常用 outcome 为 user_won、bot_won、story_finished、stopped，也可自定义；若希望新玩法的结果计入个人对局足迹，还需把它的 outcome 加入 `state.RECORD_OUTCOMES`（未知 outcome 会正常结束但不计数）。`generated=True` 表示正文已由游戏生成，无须再让模型改写。规则仍由服务端验证，前端与模型不决定合法性。

## AI 参与

- `async prepare_start(data,job,speak)`：可选开场主动行为，例如故事种子。
- `async complete(data,turn,job,speak)`：开局、出招、收尾和自主回合后的 AI 行为；聊天、提示、暂停不会误触发它。
- `ai_delay(data)`：有自主动作时返回等待秒数，否则 None。
- `async ai_turn(data,rng,speak)`：执行自主动作，返回 Turn，同样进入队列。暂停会停止，重启恢复时间安排。

`await speak(system,payload,fallback)` 复用 AstrBot 会话模型、人格、偏好、可用情绪、近期原聊天与小屋交谈；超时返回 fallback。钩子只改副本，不自行发送平台消息。AI 决策可采用算法、模型或混合方式，模型动作仍须符合规则。

## 专用网页

无须 Node 构建和外部 CDN。公共 controls：

```python
{"type":"number","min":1,"max":30,"placeholder":"你猜是几？","submit":"猜一下"}
{"type":"text","placeholder":"接下来发生了什么？","submit":"接上故事"}
{"type":"choices","choices":[{"value":"石头","label":"石头","icon":"✊"}]}
{"type":"custom"}  # 专用棋盘、卡牌等
```

通用控件支持 `concede_label` 指定收尾按钮文案，以及 `again_label` 指定结束后重开按钮文案。0.34.0 起，公共壳层在「更多」里始终提供「放弃本局」（提交 `stop`，先弹 `#abandon-dialog` 二次确认）；停局（`room.outcome === "stopped"`）时结果页会统一把重开按钮显示为「开新一局」，此时不使用 `again_label`。`更多` 还固定提供只读的「玩法说明」（`#help-dialog`）。页面模块导出 `render(root,room,api)`：

```javascript
import {el,button} from "../ui.js";
export function render(root,room,api){
  root.append(el("p","generic-view",room.view.text));
  if(room.phase==="playing")
    root.append(button("走这一步","primary",()=>api.move({position:3})));
}
```

`room.view` 是公开规则状态，其他字段包含 phase、revision、participants 等。`api.move` 接受字符串或对象，对象序列化成 JSON 交给 advance。公共页面负责网络、权限、版本、重试、存档和移动布局，不必重复开发。渲染时不自动出招，主动行为在服务端 AI 钩子实现。

资源放在 `web/` 下，以模块相对路径加载。状态在可见页面每 1.8 秒同步一次。网页用 `/api/state?since=...` 提交上次的状态标识，服务端在鉴权后比较公开视图，状态相同时只返回简短的确认。普通 `/api/state` 仍可获取完整状态。游戏库从已启用玩法的元数据生成卡片和分类选项，自动搜索名称、简称、分类和别名。完成注册和启用后，刷新页面即可在游戏库选择新玩法。

棋类参考 `web/games/gomoku.js` 和 `web/games/board.js`。`boardStage` 布置棋盘和回合信息，游戏模块可通过 `updateStatus` 更新双方状态、步数和上一手。受规则约束的控件使用 `data-game-disabled="true"`，公共页面刷新忙碌状态时会继续尊重这个限制。专用视图占用 `.game-view` 内的可用尺寸，样式可以放在 `web/games.css` 并以玩法容器为作用域；0.34.0 的新玩法使用独立作用域的 `web/games-nonogram.css` / `web/games-checkers.css`。长文本可复用 `web/text-reader.js` 翻页，独立的聊天消息列表由 `web/chat-feed.js` 管理。

渲染模块可返回 `{ update(room), destroy() }` 在同局刷新时复用视图与阅读位置，并在切换游戏时释放观察器。暂停可作用于同一局的最新版本，后台先取消当前任务再落盘。普通出招要求匹配局号和版本。网页草稿以会话和房间 ID 隔离，保存在 sessionStorage。

### 玩法说明、声音与触感（0.34.0 公共层）

- **玩法说明**：`app.js` 的 `HELP_NOTES` 为 `nonogram`、`checkers`、`gomoku`、`idiom_wordle` 提供手写要点，其余玩法回退到卡片 `description` + 本局规则；`openHelp()` 从当前房间/`previous` 读取 `view.rules`（没有时取本局最长的一条规则消息，截断 2400 字）。渲染器只要在 `public()` 里给 `rules` 字符串即可获得完整的本局规则展示（见 `checkers.py`）；不要在该弹窗里发 action 或暴露私有状态。旁观者没有「更多」菜单，因此不渲染该入口；关闭后焦点回到「更多」。
- **声音与触感**：`web/feedback.js` 在 `app.js` 里创建一次，监听 `renderPlay` 的房间/视图签名变化：新局 `open`、视图变化按 `last_move.captured`/`last_event.type === "hint"` 区分 `capture`/`hint`/`move`、轮到人类 `turn`、终局按 outcome 播 `win/lose/draw`、请求错误 `error`；点击按钮轻点 `tap`。所有音色由 WebAudio 现场合成，无资源文件、无网络请求；`navigator.vibrate` 不可用时静默忽略。设置以 `localStorage["play-together-experience"]`（默认 `{sound:true,haptics:true}`）持久在当前浏览器；入口为顶栏 `#experience-toggle` 与游戏库 `#library-experience`，对话框 `#experience-dialog`。游戏模块不需要也不应该自己再接入音效层。
- **停局与确认**：`#abandon-dialog` 的取消/Esc 不提交任何操作；只有 `returnValue === "abandon"` 才 `send("stop")`。`#switch-dialog` 标题会带当前与目标玩法名并说明不保存进度。服务端权限与状态机不变（直接调 API 仍按原契约处理 `stop`）。

棋类使用 `ai_delay` / `ai_turn` 提供独立 AI 回合，用户提交后先展示棋子，再异步应手；暂停、换局和刷新恢复沿用公共流程。长计算可通过 `asyncio.to_thread` 避免阻塞网页与聊天。目录可用 category、duration 描述类型和大致局长，不需修改网络协议。

## 游戏专用 HTTP 接口

普通游戏可继续复用 `api.move`、公共状态和 `web/` 下的静态资源。需要专用接口时，在 `WebService.register_routes` 注册 `/api/games/<game>/<resource>` 下的路由。网页用 `new URL("api/games/<game>/<resource>", document.baseURI)` 生成地址，部署在 `/play/` 时也会带上前缀。

`WebService` 的处理函数通过 `request[self.game_access_key]` 取得已验证的房间访问凭据，并按玩法检查房间 ID、玩家和版本。接口可使用 `GET`、`HEAD`、`POST`、`PUT`、`PATCH` 和 `DELETE`，由处理函数校验内容类型和数据格式。请求体上限为 32 KiB。涉及游戏规则的操作沿用现有的 Worker、权限和存档逻辑。

首次使用该路由前缀需要升级云端中继和插件。此后可以仅在插件添加路由和游戏资源。旧中继继续支持原有的入房、状态、操作和资源接口。

## 对话与验证

网页对话使用原会话当前选定的人格和聊天模型，以最近小屋消息、公开进度和原聊天为上下文，结果写入 Target.chats。聊天请求调用 process_chat，因此可在 AI 思考期间交谈。提交规则副本前合入最新的 room.messages，避免覆盖并行对话。主对话通过 on_llm_request 按玩家获得限时的小屋对话上下文。该上下文只在当轮模型请求中使用。

语音输入通过已认证的 /api/games/chat/voice 分段上传浏览器生成的单声道 WAV，沿用 chat 操作的去重和并发控制。STT 转写后，文字和语音走同一个 process_chat 路径。浏览器收到聊天记录后，用同一操作 ID 获取该条回复的 TTS 音频。录音和合成音频都不会写进小屋存档。

独立对话使用同一个 H5 页面和房间凭证，带有 `?mode=voice` 的入口只显示聊天。群聊里其他人正在下棋时，每位玩家仍可用自己的独立对话链接继续聊天。语音服务用邀请来源的会话 ID 查询 AstrBot 当前的 STT 和 TTS 提供商，小说朗读共用这条 TTS 路径。

Game.companion_speech 可启用棋类落子后的自然发言。发言独立异步生成，只在同局同版本仍有效时写入 speech 消息，不增加规则版本。Game 控制算法或模型决策，宿主处理评论、暂停与换局取消。前端 `style.css` 管理公共布局与菜单，`games.css` 管理玩法样式，快捷消息走普通 chat 请求。

```shell
python -m pip install "astrbot==4.29.4" -r requirements.txt
python -m unittest discover -s tests -v
python -m unittest tests.test_nonogram tests.test_checkers -v
```

测试包含真实 SDK 加载、热重载、网页游戏、对话连续性、重复操作、恢复、主动邀请、象棋归档恢复和游戏目录分类。棋类覆盖合法走法、胜负与本地 AI 应手；0.34.0 新增 `tests/test_nonogram.py`（151 项，数织规则、唯一解题库、计时/最佳/提示与投影）与 `tests/test_checkers.py`（100 项，西洋跳棋规则、连跳、AI、PvP/party 语义）。模型使用可控回复。真实模型质量、微信真机和公网入口需在部署环境验证。
