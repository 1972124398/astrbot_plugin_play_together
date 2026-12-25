# 多人同乐 / 好友协作（party mode，0.31.0；0.34.0 起 29 款、0.35.0 起 31 款、0.36.0 起 32 款、0.37.0 起 33 款内置全部可开）

**多人同乐**让 2–4 位朋友共用一张桌子、一起操作原本单人/人机对局里的**同一方人类侧**：一起猜数字、一起解谜、一起走同一副棋、一起写故事……AI 仍然是伙伴/对手，但真人朋友是同一队的队友。它和多人大桌（PvP，2 位真人各执一方对抗）互斥，同一会话不能同时开两桌；既有 PvP 的 2 席对抗与单人 AI 模式都保持不变。

- PvP 多人大桌见 [MULTIPLAYER.md](MULTIPLAYER.md)。
- 玩法清单/规则见 [GAMES.md](GAMES.md)。

## 入口

- 命令：`/play_party [game]`（别名 `/play_coop`，`priority=1000`）。`game` 可中文名/别名/key。
  - 缺省或非法：列出**当前已启用的玩法**与用法，不建房间。
- 任意已启用游戏都可以开多人同乐（0.37.0 共 **33 款**内置，含 11 款 PvP 游戏；数字炸弹、记忆对决为 0.31 新增，点格棋为 0.32 新增，成语密语为 0.33 新增，数织与西洋跳棋为 0.34 新增，海战棋与猜珠为 0.35 新增，终极井字棋为 0.36 新增，九子棋为 0.37 新增；以及工坊已启用游戏）。数织、海战棋、猜珠不支持双人对战，但同样可开多人同乐；终极井字棋也可开多人同乐（全队执 X）；九子棋同乐时全队执青；不需要游戏侧改造。
- 模型工具：`play_together_turn(action="party", value=game)`；用户说“大家一起玩/一起解谜/几个人一起/好友协作”时可调用。原有 `web/start/switch/invite/read/multi` 行为不变。
- 同一会话已有 PvP（`/play_multi`）或单人房间时，`/play_party` 给出友好提示，请先收尾；反之已有 party 房间时 `/play`、`/play_multi` 也会被拦截。

### 已有 party 桌时再次 `/play_party`

| 当前状态 | 行为 |
| --- | --- |
| 同游戏（或省略 game） | 只续发一张共享票并续期大厅；不新开房间 |
| 不同游戏，且当前是 `invite` 大厅 | 用新 `ticket`/新 uid 替换这个大厅（旧票、旧席、旧旁观都失效，不能进入新桌） |
| 不同游戏，且当前 `playing`/`paused` | **友好拒绝**，不覆盖活跃房；等这局结束或放弃本局后再开新桌 |
| 已结束（`rooms` 中已无房间） | 正常新开一桌（新 ticket） |

party 大厅**只有 `start`**：不支持大厅换游戏 / `switch`（服务端 409，前端大厅隐藏游戏库）；想换玩法等当前局结束或在大厅里重新 `/play_party 别的玩法`。

## 大厅 / 入座

- 与 PvP 共用共享票与浏览器 `client` 幂等机制（`localStorage` 的 `play-together-client`，`/api/session` 请求体 `client`，服务端用 `sha256("seat\0"+ticket+"\0"+client)` 派生稳定玩家 id）。
- 前 4 位不同浏览器入座：`玩家 1`…`玩家 4`（seat 0..3）；第 5 位起自动成为只读 `旁观者`。同一浏览器刷新/重开共享链接（cookie 或 client id）仍回原座位；并发同 client 只占 1 席；两个不同浏览器并发得到不同席。
- 入座不只发生在大厅：对局 `playing`/`paused` 且 4 席未满时，新打开共享链接的浏览器仍会补进下一个空席一起玩；**满 4 席后**再打开才进入旁观席。重发链接的提示会按当前席数说明（“4 席未满，仍可入座” / “4 席已满，进入旁观席”）。
- 大厅 `phase="invite"`、`mode="party"`、`seats`（0–4）、`ticket`、固定 `game`、`player_id/player_name` 为席 0 玩家。
- **至少 2 席**才可开始；任意一席点“开始游戏”即创建 `phase="playing"` 的新 party 房间（新 uid，沿用 ticket/两席以上席位/游戏）。1 席时服务端 409“还差一位朋友…”。
- `room.expires` 随入座/重发共享票续到 `now + invitation_minutes`；大厅到期只移除房间，不把用户主动开的桌记成“忽略机器人邀约”（`target.ignored` 只对 solo 邀请设置）。
- 大厅聊天（桌边聊天）带入新局转写；新局 `handler.start` 全新开始（不走 `restart`/previous_view，不继承旧棋盘）。
- 共享票只在 `/api/session` 兑换成 per-browser access（`web:<hex>`、`multi=False`、成员 `invitation=""`）；共享票本身当 cookie 调 `/api/state`、`/api/action` 一律 403，且不会被视为任何席位。
- `ticket` 血统跨 start/again 保留；旧票、旧旁观、旧席都不能进入/看见后来新开的另一桌（按 seats/ticket 过滤，旧桌结果也只在仍是该对话最新 previous 且属于自己 ticket/席位时可见）。

## 对局中权限（与 PvP 的关键差异）

- **所有已入座成员都是同一队的队友**，对同一个 `human` 方操作：任一席都可以 `move` / `hint` / `pause` / `resume` / `concede` / `stop`（界面「放弃本局」，前端先二次确认后提交）/ `chat`。**没有座位回合限制**（PvP 的 `my_turn`/`turn_seat` 不用于 party，快照也不输出这些字段）。
- 但只能在“当前允许人类操作”的时候提交 `move`/`hint`/`concede`：
  - `phase` 必须是 `playing`（`paused`/终局拒绝，“这局先放着呢…”/“这局已经结束…”）；
  - 伙伴 AI 正在思考时（`ai_tasks` 未完成或 soloview `view.next == "ai"`）拒绝：“等伙伴应手后再继续吧。”——不会让队友替 AI 走子，也不会在暂停时靠 `move` 自动恢复；
  - 正在处理上一步（队列/worker busy）时由通用 busy 检查 409 拒绝；引擎仍会校验非法输入。
  - `perform` 与 `main.process` 两层都做这个判断。
- `pause` / `resume` / `stop` 任一成员随时可用（`pause/stop` 优先于回合检查）。
- `concede`：任一成员可以认输**全队**，走游戏自身的 solo `concede`（例如五子棋/猜数字/西洋跳棋的 `bot_won`，或某些游戏自己的结果）；UI/记录按同队结果。西洋跳棋若正在连跳，任一队友仍可接力把连跳走完；认输由任一人点击即全队生效。
- **AI / 语音 / 故事管线照常运行**（party 是合作，不是 PvP）：`prepare_start`、`complete`、`ai_turn`、`ai_delay`、`schedule_ai`、`ai_due`、`schedule_speech`、`voice`、`share_turn`、`runtime.view`/`generate` 都按 solo 分支执行。五子棋等应手游戏里人类落子后 AI 真的会在 0.35s 后应手，`ai_tasks`/`ai_due` 正常调度（PvP 则恒 0、不调度）。
- 对局中 `stop`（界面「放弃本局」）/ 空闲/保留期 `expire`：与 PvP 一样**跳过 `_settle_stopped_room`**，顶层 `outcome="stopped"`，不调用 pvp 式 `concede` 造假赢家、不计任何记录；保存的 `view` 保留停表时状态（不会出现 `user_won`/`bot_won`/`draw`）。
- 旁观者、共享票、同会话未入座的其他 access：所有写操作（含 `chat`/`clear_records`/`pause`/`stop`/`again`）403“这桌正在对战，先观战吧。”；读状态时看不到 party 房间/消息/结果（`room=None`、`previous=None`、`occupied=true`）。

## 快照字段（per-access，不写回存储）

party 房间/previous 在公共投影上追加：

- `party: true`、`mode: "party"`、**`pvp: false`**（保证各游戏 JS 走 solo 分支，不使用 `my_turn`/`turn_seat`）；`seats: [{"seat": 0..3, "name": "玩家 N"}]`（只给名字，不给 `player_id`；`ticket` 仅对成员/旁观者出现）。
- `my_seat`: 0..3 / `null`（旁观）；`spectator`: bool。
- 不输出 `my_turn` / `turn_seat` / `winner_seat`。
- `can_start`: 成员 & 大厅 & `len(seats) >= 2` → true；成员在 `playing`/`paused` 及已结束 `previous` 上保持 true（沿用 solo/PvP 兼容前端 `syncAvailability` 的旧语义，但游戏库/切游戏另由 `canChooseGame` 与隐藏按钮拦住）；大厅 0/1 席或旁观者 false。
- `can_chat`: 成员（含大厅）true；旁观/共享票/其他 access false。`messages`: 成员拿桌子共享记录（两席/多席的桌边聊天 + 棋步 + AI 叙述）；旁观恒 `[]`；已结束桌把保存 transcript 与该席赛后和伙伴的聊天合并。
- `can_voice` / `can_dialogue`: party 成员按 `voice.enabled` 为 true（`_PartyVoice` 放行所有入座成员的局内麦/独立语音；旁观、共享票、非成员、旧旁观、已结束桌的非成员都拒绝）；旁观 false。PvP 的 `can_voice/can_dialogue` 仍恒 false。
- `occupied`: 成员/旁观 false；同会话未入座的其他 access 在 party 进行中为 true（看不到房间/消息/previous）。
- `previous`: 已结束 party 桌对**所有席成员和旁观者**可见（按 seats/ticket 过滤），`previous.party=true`、`pvp=false`、`seats` 全量名字、`my_seat`/`spectator`；**不镜像 outcome**（同队同结果），不含 `winner_seat`。旧桌旁观/旧席看不到新桌结果（旧席若仍是最新 previous 的席位才看得到自己那桌旧结果）。
- 聊天/棋步归属：`process_chat` 与 `process` 写入的 `human` 消息带 `seat`/`name`；`app.js` 用 `message.seat === 当前桌.my_seat` 判断“你”和 `own`，对方显示其席名（玩家 1…玩家 4）。party 棋步事实沿用 solo 的 `role="ai"`（伙伴叙述；PvP 才是 `role="system"` 中性叙述）。
- 桌边聊天上下文：成员聊天时 `recent_chat` 用整桌 `room.messages` 的 chat 记录（人类消息格式化“玩家 N: …”，覆盖 seat 0..3），不再各看半段；赛后合并 previous transcript 与各席 dialogue 历史。`game`/`play_scene` 带 `party=true` 与席位名，`player_roles.human` 为“好友队（…）”、`ai` 为伙伴；模型不知道内部 `player_id`/`ticket`（`model_game` 会剥离）。

## 记录（`state.py`）

- 结束时**每个 seat** 按 solo 的 `RECORD_OUTCOMES[outcome]` 获得同样计数：`user_won`/`puzzle_win`/`chain_complete` → `wins+1`；`bot_won`/`puzzle_over`/`adventure_loss` → `losses+1`；`draw` → `draws+1`；`story_finished`/`adventure_end`/`web_finished`/`divination_finished`/`tarot_finished` → `completed+1`；每个 seat 的 `played` 相应累加。
- `stopped` / 未知 outcome / 无有效席位：不计任何人。
- 幂等：`Room.recorded` 保证同一局只计一次（重复 `finish`/`record_result` 不双计）。
- **不写最佳**：`record_bests` 对 party 直接跳过（团队用时/分数不归个人最佳）；`game_records` 仍在普通个人记录里，`clear_records` 只清当前玩家计数。
- 旁观/共享票不计。PvP 的镜像胜负逻辑不变（`_record_pvp_result` 只服务 pvp）。
- “再来一局”：任一成员 `again`（或 `start`）配 `body.room_id == last_room_id` 均可；新局保留同 game、同 2–4 席、同 ticket（新 uid），调用 `handler.start` 全新开始，不写新记录；`recorded` 只在真正结束时计数。并发/顺序两席同时 `again`：先到者建新局，后到请求因同 ticket/同阵容识别为同一重赛并返回当前新局快照（幂等成功，不建第二局）；新局已在 `playing` 后对当前房间再发 `again` 409。
- 旧票/旧阵容的 stale `again` 被拒绝；旧旁观/旧席不能看新桌结果。

## 前端（`web/app.js`、`web/game-room.js`、`web/index.html`、`web/games.css`）

- 大厅（`data-mode="lobby"`）：标题“多人同乐 · {game}”，eyebrow“多人同乐 · 好友协作”，2–4 个 `.multi-seat` 槽（`#multi-lobby-seats`，角色“队友 1..4”，空位“等朋友入座…”，自己标“你”，旁观不标）；“还差至少一位朋友（当前 N 人）…”/“已有 N 位朋友入座…”状态；**0.32.0 起“复制邀请链接”（`#multi-share`）对大厅成员常显**（刷新后页面不再记得原共享票时自动调用 `invite_link` 让服务端签发新共享票，不再消失；非成员/旁观不显示）；自己的座位内有 `#multi-rename`（✎）改名按钮（仅大厅内可改自己的昵称）；“开始游戏”（`#welcome-start`：≥2 席且成员才可点；1 席 disabled 且文案“等朋友入座…”）。旁观大厅不显示开始/分享/改名。
- 宽屏（≥700px）4 席一行；窄屏 2×2。矮横屏（≤640px 高度，如 844×390）沿用 PvP 的紧凑规则（隐藏大图标/提示行、压缩间距），保证 4 席时“复制邀请链接”“开始游戏”都在首屏内且无需滚动；320×568、390×844、1366×768 均无横向/纵向溢出。
- 对局/结束：标题下 `#multi-bar`（`data-mode="party"`）“多人同乐 / 好友协作”徽标 + 4 席名 + 旁观徽标；状态“一起玩 · 已入座 N 位朋友。”/“观战中 · 看朋友们一起玩。”/“本局已暂停 …”/“本局结束 · 好友队获胜。/ AI 伙伴获胜。/ 和棋。”等。
- 成员：**不**给 `#game-view` 加 inert；游戏按 solo 逻辑渲染（`room.pvp` false；`view.next=="human"` 等），所有成员都可点；AI 思考时游戏侧自行禁用棋盘，壳层把“提示/认输”标 `data-game-disabled`（暂停时同）；`暂停`、`放弃本局`（前端先二次确认，确认后提交 `stop`）任何成员可用；`更多` 菜单还提供只读的「玩法说明」，对局中标题旁还有「? 说明」一键直达；`#game-input`/`#room-actions` 照 solo。
- 旁观只读（通用覆盖全部游戏，20+ 个不读 `room.spectator` 的 solo 渲染器也安全）：
  - `#game-view` 设 `inert`（+ `.is-readonly`、CSS `pointer-events:none; user-select:none`）：真实鼠标/键盘 Tab/Enter/屏幕阅读器都无法操作棋盘；成员绝不 inert。
  - 隐藏 `#room-actions`（无“更多”菜单：无玩法说明/提示/暂停/认输/放弃本局）、`#game-input`（无输入/无“再来一局”）、`#game-moment`/`#chat-preview` footer；隐藏 `#chat-toggle` 并关闭已开的聊天面板；`#chat-text` disabled（`can_chat=false`）；`#voice-toggle` 隐藏（`can_voice=false`）；活跃 party 桌隐藏 `#open-library`。
  - `app.js` 的 `send()` 对 `current.room/previous.spectator` 二次拒绝（防不读 spectator 的游戏 JS 通过程序化调用提交）；服务端 `perform` 顶层 403 是最终防线（`/api/action` 直发也无效）。
- 结果条：`pvp` 走 PvP 视角文案；party 成员走 solo 结果文案与 tone（“你赢了这局。”/“伙伴赢了这局。”/“挑战完成，真漂亮。”/“这局打成平手。”/“这局已放弃，未计入胜负。”等，同队同结果、不镜像）；旁观者用中性文案（“这局好友队赢了。”/“这局 AI 伙伴赢了。”/“这局打成平手。”/“这局已放弃，未计入胜负。”/“故事写完了。”等），`data-tone="done"`，无“再来一局”。停局（`stopped`）时成员的重开按钮统一显示「开新一局」。
- 游戏库：活跃的 party 桌（大厅/对局/暂停）隐藏并 `canChooseGame()` 拒绝；party 结束后（`previous.party`）顶栏游戏库恢复可见，成员可浏览战绩/成就/对局手账并选新游戏离开大桌开新 solo 局（旁观者 `can_start=false` 卡片禁用）；`notePlayedRoom` 不把 party/旁观记入“最近玩过”。
- 0.35.0 帮助入口：大厅内已入座成员可点 `#welcome-help`「玩法说明」（只显示简介与手写要点，不显示本局规则、不误用上一局；旁观者不显示）；对局中 `#room-help-top`「? 说明」一键打开，`更多 → 玩法说明` 保留；页脚提示「游戏开始前、对局中都能打开这页说明」。
- 聊天标题/占位：party/pvp 显示“桌边聊天”；消息标签按 seat 显示“你”/对方席名（`previous` 保留归属）。

## 命令 / 工具文案

- `/play_party` 缺省/非法：`多人同乐可以选当前启用的任意玩法：…。\n用法：/play_party 五子棋（换成你想玩的游戏）`。
- 成功：`多人同乐开好了：{name} · 好友协作。` + 共享链接 + 前 4 位入座/至少 2 位开始/有效期说明。
- `play_together_turn(action="party", value=...)`：同上；`play_together_turn` docstring 已更新（含多人同乐/好友协作、任意已启用玩法、`/play_coop` 别名说明）。

## 持久化 / 兼容

- `Room.mode` 新增 `"party"`；`clean_seats(value, limit)` 默认 `limit=2`（PvP 严格 0..1），party 调用处显式 `limit=4`（0..3）；`Room.__post_init__` 按 mode 清洗（pvp 2 席、party 最多 4 席、5+ 席损坏存档裁掉）；`seat_of/is_member` 支持 pvp+party。
- `finish` 对 party 写 `party=True, pvp=False, mode="party", seats(全量含内部 id), ticket`；`model_game` 在给模型前剥离 `seats/ticket`；旧存档缺新字段默认 `mode="solo"`、`seats=[]`、`ticket=""`、access `multi/spectator=False`；legacy 测试覆盖。
- 旧单人/PvP 全部路径保持：`test_web.py` 81→82 项（新增迁移测试）、`test_multi.py` 28 项均绿。
- 0.31.0 新增两款 PvP 玩法：`number_bomb`（数字炸弹，`casual`，别名“数字炸弹”等）与 `memory_duel`（记忆对决，`puzzle`，别名“记忆对决”等）；0.32.0 新增 `dots_boxes`（点格棋，`board`，别名“点格棋”等）；0.34.0 新增 `checkers`（西洋跳棋，`board`，9 款 PvP 的第 9 款）与 `nonogram`（数织，`puzzle`，仅单人/多人同乐）。四者均已注册进 `GAMES`；三个 PvP 在 `PVP_GAMES` 与配置迁移中（`number_bomb_games_config_migrated` 阶段 12 / `memory_duel_games_config_migrated` 阶段 13 / `dots_boxes_games_config_migrated` 阶段 14 / `checkers_games_config_migrated` 阶段 17；`nonogram` 为阶段 16）。旧默认在 `hanoi` 后按 `number_bomb, memory_duel, dots_boxes` 顺序追加、0.34 再按 schema 顺序追加 `nonogram, checkers`，自定义选择不扩。`pvp_games()` 现为 **9 款**（7 棋类 = 五子棋、中国象棋、四子棋、黑白棋、斗兽棋、点格棋、西洋跳棋，加上数字炸弹、记忆对决），`/play_multi` 列出/校验 9 款；party 也可开这九款与新游戏数织（走它们的 solo 模式；点格棋/数织 solo 开局为 ready，需先选难度/画线/落笔，table phase 仍为 playing）。PvP 游戏库「双人对战」默认只展示这 9 款可开桌玩法，是前端展示筛选，不影响 `/play_multi`/`create_table` 能力。

## 测试

`tests/test_party.py`（纯 state + SDK aiohttp/worker）：

- 纯：4 席/2 席清洗与 legacy；party 每席同 outcome 计分、幂等、无 bests、stopped/未知/损坏席位不计；finish 写 party 不写 pvp（对比 PvP）；expire 不造假赢家、大厅不设 ignored；`committed_scene`/`model_game` 双真人团队语义与剥离内部 id。
- HTTP/worker：共享票 4 席 + 第 5/6 旁观 + 重开不占座 + 共享票 cookie 403；同 client 并发 6 请求只占 1 席、两不同 browser 并发得不同席；1 席不能 start、2 席任一席 start、4 席 start、大厅 switch/换游戏被拒；五子棋 4 席：任一席 move、AI 真应手（`ai_tasks/ai_due` 调度、`runtime.view` 缓存）、AI 思考/暂停/终局拒绝 move/hint/concede、暂停恢复、任一席 hint、任一席 concede → 每席同记 losses、不写 bests、旁观不计、previous 全席+旁观不镜像、无 winner_seat；纯引擎猜数字：任一席猜中赢、每席同记 wins、旁观光看、任一席 again 保留 seats/game/ticket、另一席旧 again 幂等、第二局认输每席 losses；stop/expire：顶层 stopped、无假赢家/不计数、下次新 ticket、旧票 401；聊天：4 席发言 seat/name 归属、旁观 403/[]、棋步归属 seat 3、AI 叙述 role=ai、`recent_chat` 含全部席名（含 seat 2/3）、赛后合并与再次共享；旧票/旧旁观/旧席隔离；`/play_party` 命令+别名入口、`play_together_turn party`、缺省/非法列表、同游戏续票/续期、不同游戏 invite 替换（新 ticket、旧票 401）vs playing 拒绝不覆盖、solo/PvP 互斥；持久化往返/重载后继续、旧档默认 solo、5+ 席裁 4；语音 flags 与 `_PartyVoice` 权限（成员含 seat3 放行、旁观/共享票/非成员拒绝）；新 PvP 游戏 party 可开（数字炸弹、记忆对决、点格棋、西洋跳棋）、`pvp_games()` 9 款。0.32.0 新增 `tests/test_multi_records.py`（18 项）覆盖 invite_link/rename_seat/新战绩字段与结束后从库离开，详见 MULTIPLAYER.md 的 0.32.0 章节。0.34.0 的 `tests/test_checkers.py`（100 项）含单人/多人同乐/双人 PvP 的规则、连跳、提示、认输与记录用例（含 party 全队执红、队友接力连跳、AI 仍应手）；`tests/test_nonogram.py`（151 项）含公共投影、提示、计时与多人同乐完成/记录（每位队友同记，不写最佳）；`test_party.py` 的 `pvp_games()` 与 `/play_multi` 名单断言更新为 9 款（含 `checkers`），并验证 `checkers` 可开 party；`test_party.py` 仍为 17 项、`test_multi.py` 28 项、`test_web.py` 83 项保持全绿（最终全量以 QA 报告为准）；0.35.0 新增的 `tests/test_history.py`、`tests/test_battleship.py`、`tests/test_mastermind.py` 与 31 款回归待 QA 最终验收。

运行（在仓库根目录；两套 SDK venv 均可）：

```powershell
python -m unittest discover -s tests -p "test_party.py" -q
python -m unittest discover -s tests -p "test_multi.py" -q
python -m unittest discover -s tests -p "test_web.py" -q
```

真实浏览器（Edge headless + 真实 web_service/worker + 真实 web 资产）检查覆盖：4 席大厅（1/2/3/4 席）、1366×768、844×390、390×844、320×568 无溢出与首屏 CTA；旁观 lobby/playing/finished/rematch 只读（`#game-view` inert、真实鼠标点击与 Tab×14/Enter 不改状态、无菜单/输入/again/聊天/语音/库）；成员真实点击 H8 落子 → AI 真应手 → 提示/认输解锁；4 席聊天归属 own/“你”/“玩家 N”；成员结果 solo 文案 + 旁观 done 中性；任一席再来一局后 4 席与旁观进入新局；无 console error。

## 0.32.0：刷新后重新获取邀请链接、大厅改名、多人战绩字段

### 刷新后仍可复制邀请链接（`invite_link`）

- 0.31.0 遗留：`sharedLink` 只在首次带 `#token` 打开的页面内存里；刷新/重开后大厅“复制邀请链接”消失。0.32.0 服务端新动作 `invite_link`（成员限定 pvp/party； spectator/共享票/非成员/solo/无房 403；`room_id`/`revision` 陈旧 409）用**当前 room.ticket + game + room.scope/origin** 签发一张新的共享票（`WebAccess(multi=True, invitation=<当前 ticket>, player_id="")`），返回 snapshot + **顶层 `invite_url`**；大厅签发续 `expires/updated`，`playing`/`paused` 不延长 idle/retention、不改棋局/不 bump revision/不记记录；同 action id 重放/并发返回同一 URL、不重复发票（`access.invite_urls` 持久化，仅当前 room uid+ticket 仍匹配时回 URL；旧 receipt 不串新桌）；不同 id 可各自签发新票，旧票仍有效。
- 新票入座规则：party 大厅/对局中 4 席未满 → 新浏览器补进下一个空席，满 4 席 → 旁观；PvP 两席已满 → 旁观；旧票/旧旁观/旧席隔离不变。
- 前端：大厅成员常显 `#multi-share`；无内存 `sharedLink` 时调用 `inviteLink()`（app.js 发 `invite_link`，409 时刷新后重试一次并写入 `sharedLink`）；自动复制失败时打开 `#invite-link-dialog`（只读 `#invite-link-url` 选中 + `#invite-link-copy` + `#invite-link-close`），不静默失败；`#multi-share-error` 显示获取失败提示；旁观/非成员不显示。

### 大厅改名（`rename_seat`）

- 仅当前 pvp/party 成员且 `phase=="invite"`；只改**自己**席位（按 access.player_id；body 的 seat/player_id 忽略）；spectator/共享票/非成员/solo/无房 403；`playing`/`paused` 与已结束桌的原席位成员 409“开局后就不能改昵称了…”（已结束桌无 live room 也按 previous 席位判 409）；lone surrogate 昵称/文本/ID 在 UTF-8 校验层 400，不会 500 或脏盘。
- 校验：`str`；**strip 前**拒绝 `\x00-\x1f`/`\x7f` 控制字符与换行；trim + 连续空白折叠单空格；Python len 1–16；中文/emoji/标点/HTML 字面量保留（textContent 渲染）；空/纯空白/超长/非法 → 400 且不改状态不 bump；同席同名幂等 no-op。成功：更新 `room.seats[my_seat].name`、seat0 同步 `room.player_name`、同步该玩家同 scope 的非旁观 access `player_name`、`revision += 1` + persist，返回 snapshot。
- 生效：party 的 lobby 席名、`seats`、multi bar、聊天 `seat/name`（新消息新名、旧消息不变）、`previous`、`again` 重赛、reload；PvP 另加 `data["seat_names"]`、`view.seat_names`、开局 `opening`（详见 MULTIPLAYER.md）。
- 前端：自己座位内 `#multi-rename`（✎，仅大厅成员；旁观不渲染）；`<dialog id="rename-dialog">` + `#rename-form`/`#rename-input`（`maxlength=16`）/`#rename-error`（`role="alert"`）/`#rename-save`/`#rename-cancel`；自动填当前名并全选；Enter 提交、Esc/取消关闭、`close` 后焦点回 `#multi-rename`；保存中禁用按钮；客户端先校验空/控制字符/`[...trimmed].length>16`，服务端错误文案直接显示；成功后用返回 snapshot 刷新（其他成员轮询看到新名字）。长名 `overflow-wrap:anywhere`+`title`，4 席 2×2 / 320 / 844×390 无溢出。

### 多人战绩新字段

- 每个已玩玩法的 `snapshot.game_records[game]` **恒有** 14 键：旧 `played,wins,losses,draws,completed` + `pvp_played,pvp_wins,pvp_losses,pvp_draws` + `party_played,party_wins,party_losses,party_draws,party_completed`（0 起；旧档/损坏归一，bool/str/负/float→0，上限 1e9）。
- Party 每席旧总字段按 `RECORD_OUTCOMES` 同记，同时 `party_played+1` 且按总字段映射 `party_wins`（`user_won/puzzle_win/chain_complete`）/`party_losses`（`bot_won/puzzle_over/adventure_loss`）/`party_draws`（`draw`）/`party_completed`（`story_finished/adventure_end/web_finished/divination_finished/tarot_finished`）。PvP 每席旧总字段镜像 + `pvp_played` + 对应 `pvp_wins/losses/draws`（无 `pvp_completed`）。solo 不涨新字段（raw 保持旧形状，snapshot 仍补 0）；stop/expire/旁观/重复不计；bests 不变；`clear_records` 清当前玩家含新字段的全部记录。成就只读这些字段（详见 MULTIPLAYER.md 的 B 节）。
- **席位身份跨桌稳定**：`_client_seat_id = "web:" + sha256("seat\0"+client)[:24]`（不再混 ticket）→ 同一浏览器在同一个会话连续开不同游戏的新桌，`game_records` 合并累计（`multi-versatile`/`social-ten` 可达）；同桌幂等/并发/旧票隔离仍按 `room.seats`；旁观 id 仍带 ticket 且不计记录。


### 结束后游戏库入口与“离开大桌”（0.32.0 修复）

- 0.31.0 遗留：party/PvP 结束后（结果由 `previous` 展示）`#open-library` 也隐藏、`#welcome-stage` 隐藏，只剩“再来一局”，看不到游戏库 / 18 枚成就 / 新多人战绩，也无法离开大桌。0.32.0：`#open-library` 只在**活跃** `value.room` 为 pvp/party 时隐藏；`canChooseGame()` 只看活跃桌；结束后成员 `can_start=true` 可开库；旁观 `can_start=false` 卡片禁用并提示“旁观不能开始新游戏；回聊天自己开一桌吧。”；刷新结果页后入口仍在（previous 来自 state）。
- 服务端 finished-table 分支：`again` / `start`（无 value）→ 原班重赛；`start` 带明确的游戏名/别名/key → 离开大桌，为调用者创建**新 solo 局**（任意席成员；同一游戏也按 solo；“再来一局”是 `again`）；旁观 403、非成员/未知游戏拒绝（未知游戏 400 且结果页不变）；另一席已 `again` 开重赛时，携带**不同**游戏的 stale `start` 返回 409 同步当前重赛（同游戏/空 value 的并发 start 仍幂等，保留两席同时点“开始游戏”只建一局）；旧大桌计数不因离开而增加，新 solo 只计旧总字段。
- 测试：`test_multi_records.py::test_finished_party_library_start_leaves_for_solo_and_again_keeps_party`（party `again` 仍原班 4 席、c0 认输后再由 c1 从库选 number → solo、旁观 403、旧 party 计数不变）；真实 Edge `v2_ui_check.mjs` 走“结束后刷新 → 开库 → 18 成就/清空战绩 → 点游戏离开开 solo”的 PvP 流程（同一套前端代码覆盖 party）。

## 0.33.0：从游戏库开 party 桌 + 活跃桌邀请朋友（`create_table`、`#multi-invite`）

- 从游戏库直接开多人同乐：`web/game-picker.js` 的模式切换选“多人同乐”后点任意已启用游戏 → 调用 `app.js` 的 `createTable("party", key)` → 服务端 `create_table`（`value={mode:"party",game:key}`，JSON 字符串/dict 均可）。任意已启用玩法的 party 大厅（2–4 席）立即建好，creator 即 seat 0 名“玩家 1”，返回 snapshot + 顶层 `invite_url`（app.js 存入 `sharedLink` 供大厅“复制邀请链接”直接复制）；新浏览器打开该链接/大厅共享票可补席，第 5 位旁观。成功后自动关闭游戏库、应用到大厅并 `revealGame()`（聊天面板打开时也会切回游戏），失败顶部 notice 且库保持打开；409 且 state 已有新桌（响应丢失/并发）按成功处理。派对 `start` 后与 `/play_party` 开的房间完全一致：2–4 席、共享票、AI（solo 管线）、任意成员操作、party_* 记录、again 保席、rename、旁观 inert、stop/expire 不计。已有任何活跃房（solo/pvp/party）→ 409；共享票/旁观/无 player_id → 403；非启用玩法/未知 mode → 400。成功后清旧 `previous`（records/bests 保留），新大厅过期后旧结果不会复活。
- 活跃桌邀请朋友：`#multi-invite`（“邀请朋友”）在 `#multi-bar` 头部（`.multi-bar-head` 内，`margin-left:auto`），仅**已入座成员**在 `playing`/`paused` 可见；大厅用 `#multi-share`，旁观者/共享票/已结束 `previous` 不可见。点击优先复制内存 `sharedLink`（create_table 的 `invite_url` 或本页之前 invite_link 的 URL），刷新/无内存时调 `invite_link` 重新签发；剪贴板失败打开既有 `#invite-link-dialog`（只读 URL 选中可复制），请求失败在 `#multi-invite-error` 提示且不改棋局；成功后按钮短暂“已复制”，关闭 dialog 焦点回 `#multi-invite`。**party playing/paused 且 4 席未满时，新浏览器打开邀请链接会补进空席**（实现在 0.32 入座规则），满 4 席后成为旁观；PvP 同样可邀请旁观。`invite_link` 不延长 idle、不 bump revision、不写记录。按钮紧凑，不破坏 `#multi-bar` 原布局；/ 844×390、320×568、390×844、1366×768 实测不溢出且游戏区可见。
- 测试：`tests/test_library_tables.py`（6 项，见 MULTIPLAYER.md 0.33 章）覆盖 `create_table` party 全流程（dict value、3 席补满、第 5 旁观、非 seat0 start、任意成员操作、4 席 party_* 同记、again 4 席、再认输计数、stop 不计）；真实 Edge `v3_ui_check.mjs` 覆盖“结束 PvP 后开库→多人同乐→猜数字→2 席 start→刷新→邀请朋友→新浏览器补席 2/3→第 5 旁观→暂停仍可邀请→收起结束→库再次可开”。`test_party` 17、`test_multi` 28、`test_web` 82（0.33.0 时）、`test_multi_records` 18 保持全绿（两套 venv）；`test_library_tables` 6/6。
- 0.33.0 新游戏 `idiom_wordle`（成语密语，文字益智，GAMES 26→27，PVP 仍 8）：state/main 迁移 stage 15 `idiom_wordle_games_config_migrated`（旧默认按 schema 顺序在 `dots_boxes` 后追加）；party 自动可开成语密语（走 solo 分支/无 PvP）；`test_web` catalog=27、别名/分类/迁移断言已更新。

## 0.34.0：29 款内置全部可开、数织 / 西洋跳棋加入多人同乐

- **游戏范围与配置**：内置游戏 27 → **29**；`GAMES` 新增 `nonogram`（数织，益智挑战，3–8 分钟）与 `checkers`（西洋跳棋，棋类对弈，5–10 分钟，PvP 第 9 款）。`PVP_GAMES` 与 `pvp_games()` 均为 **9 款**；多人同乐仍支持全部已启用玩法（**29 款内置 + 已启用工坊作品**），数织 `pvp` 为 false 但可开 party。`_conf_schema.json` 的 `games.default/options/labels` 末尾追加 `nonogram, checkers`（29 项默认启用）；`main.py` / `state.py` 新增 stage 16 `nonogram_games_config_migrated` 与 stage 17 `checkers_games_config_migrated`，旧默认在 `idiom_wordle` 后按序追加，自定义选择不动。
- **数织 party**：全队共同操作 `human` 侧（无 AI 回合，AI 伙伴只陪聊/讲思路）。任一已入座成员都可 `fill/cross/clear`（落笔）、`undo`、`reset`、`hint`、首步前 `level`；计时从第一次有效落笔（含提示）开始、暂停冻结；完成按 `puzzle_win` 给每位成员记 `wins+1`、`party_played+1`、`party_wins+1`，不写最佳；`concede`/`stop` 按 `stopped` 不计、不写最佳；`reset` 清盘面/计时回到 ready，保留各档最佳（团队成绩不归个人）。party 下 `ai_tasks` 不调度，`next` 恒为可操作的人类侧；上限仍是 4 席 + 旁观只读。详见 [游戏手册](GAMES.md#数织nonogram)。
- **西洋跳棋 party**：全队执**红方**（`human`，下方先手），AI 仍执黑方（`ai`，上方后手）；任一已入座成员都可走子、提示或认输。每次提交一跳；连跳期间 `next` 保持 `human`、`chain` 锁定同一枚棋子，任一队友可接力把路走完（不能换子）；升王即停并换手。AI 照 solo 管线在 `ai` 回合应手（`ai_due` 正常调度、连跳用 `CHAIN_AI_DELAY`），AI 思考时壳层禁用提示/认输，服务端同样拒绝。`user_won`（红胜，即全队胜）/`bot_won`（全队负）/`draw` 同队同结果计入每位成员并累加 `party_*`；`concede` 全队记负（`bot_won`），`stop` 不计；不写最佳、无计时。`tests/test_checkers.py` 有 party 全队执红、队友接力与 AI 仍应手的用例。详见 [游戏手册](GAMES.md#西洋跳棋checkers)。
- **游戏库 PvP 默认筛选不影响 party**：`web/game-picker.js` 的 `onlyEligible` 只在 `mode === "pvp"` 生效；「多人同乐」模式下 29 款内置卡片全部可点、仍可开桌。PvP 默认只展示 9 张可开桌卡片、可切「显示全部 29 款」，只是展示与统计；`/play_multi`、`create_table` 的 PvP 能力仍是 9 款。详见 [MULTIPLAYER.md](MULTIPLAYER.md#b-游戏库双人对战默认只展示可开桌只影响-ui)。
- **房间壳层与全局体验**：`更多 → 玩法说明`（只读，含数织/西洋跳棋要点）；`声音与触感`（默认开、当前浏览器 `localStorage`）；「收起这局」→「放弃本局」+ 二次确认，`stopped` 文案「这局已放弃，未计入胜负。」与「开新一局」；切换游戏确认写明当前/目标玩法与不保存进度；移动端/可访问性按真实浏览器实测的条目打磨（详见 [MULTIPLAYER.md](MULTIPLAYER.md) 0.34 C 与 [WEB.md](WEB.md)）。
- **测试**：`test_checkers.py` 100 项、`test_nonogram.py` 151 项新增；`test_party.py` 17、`test_multi.py` 28、`test_web.py` 83、`test_multi_records.py` 18、`test_library_tables.py` 6、`test_games.py` 28 保持/更新断言通过（`test_party` 的 `pvp_games()` 与 party 可开名单更新为 9 款；`test_web` catalog=29；`test_library_tables` 的 `snapshot.games[].pvp` 为 9）。最终全量以 QA 报告为准。

## 0.35.0：31 款内置全部可开、海战棋 / 猜珠加入多人同乐、手账与帮助

- **游戏范围与配置**：内置游戏 29 → **31**；`GAMES` 新增 `battleship`（海战棋，轻松互动，`casual`，5–10 分钟）与 `mastermind`（猜珠，益智挑战，`puzzle`，2–5 分钟）。`PVP_GAMES` 仍 **9 款**——海战棋与猜珠 `pvp` 均为 false，但都能开 party。分类：轻松互动 4、文字益智 3、棋类对弈 7、益智挑战 12、故事创作 3、传统占卜 2。`_conf_schema.json` 的 `games.default/options/labels` 在 `checkers` 后按序追加 `battleship, mastermind`（31 项默认启用）；`main.py` / `state.py` 新增 stage 18 `battleship_games_config_migrated` 与 stage 19 `mastermind_games_config_migrated`（旧默认按序追加，自定义选择不动）。
- **海战棋 party**：全队共用 `human` 侧。任一已入座成员都可以在布阵阶段「重新布阵」或「开始作战」，轮到我方时在敌方海域开炮，以及提示、暂停、认输、放弃本局或聊天；命中继续由队伍开炮，未命中则 `next="ai"`，壳层按 solo 管线调度 `ai_turn`（hunt/target 不偷看布局）——AI 回合中提示/认输由壳层禁用，服务端同样拒绝。任一成员「认输」→ 全队 `bot_won` 计负；「放弃本局」/过期 → 游戏 `abandon` 钩子置 `stopped`，不计胜负、不写手账、不写最佳。单人对局的最少炮击 `best_shots` 不在多人同乐落盘（view 仍带上开局时已有的最佳显示，但团队成绩不归个人）。4 席 + 旁观只读；`tests/test_battleship.py` 覆盖规则、AI、布阵/开炮、认输/放弃与 party 共用。详见 [游戏手册](GAMES.md#海战棋battleship)。
- **猜珠 party**：全队共用同一组答案、同一行草稿、同一个 `attempts`/`hints_used` 计数。任一已入座成员都可填色、提交、清空或用 `更多 → 提示`；每次有效提交消耗全队 1 次机会，位置提示每局全队共享 2 次（从第 1 位起揭示并锁定；已用提示则本局即使猜中也不计最佳）。`puzzle_win` / `puzzle_over` 同队同结果，计入每位成员并累加 `party_wins` / `party_losses`；「结束本局」（`concede`）为 `stopped`、不计战绩/最佳但公开答案；无 AI 回合、无秒表、不写最佳；旁观只读。`tests/test_mastermind.py` 覆盖规则/重复色/提示/最佳以及 party 协作语义。详见 [游戏手册](GAMES.md#猜珠mastermind)。
- **对局手账**：每位入座成员按同一结局各记一条 `game_history`（`mode="party"`、`players` = 实际入座席数、`result` 为 win/loss/draw/completed）；旁观者、`stopped`/放弃/过期不写；同一局只写一次。手账条数上限 30、仅当前会话本人可见；清空战绩会一并清空本人手账。详见 [MULTIPLAYER.md](MULTIPLAYER.md) 0.35 B 与 [WEB.md](WEB.md#对局手账)。
- **帮助入口**：party 大厅内已入座成员可点「玩法说明」（`#welcome-help`；只显示简介与手写要点，不显示本局规则、不误用上一局；旁观者不显示）；对局中标题旁有「? 说明」（`#room-help-top`），`更多 → 玩法说明` 保留；对局中的「本局规则」取 `view.rules` 或本局最长规则消息。`HELP_NOTES` 新增海战棋、猜珠，共 6 款有手写要点，其余 25 款用通用规则文本。
- **认输 vs 放弃本局视图**：共用 `stop`/过期经 `_settle_stopped_room` 优先调用游戏的 `abandon` 钩子。西洋跳棋新增 `abandon`：party 里由任一成员放弃即 `stopped`，不再让棋盘显示「伙伴获胜 / 认输」；海战棋的 `abandon` 同样只显示中性「本局已放下，不算胜负。」。两者「认输」仍按各游戏 solo 语义：西洋跳棋/海战棋全队记负（`bot_won`）；猜珠「结束本局」为 `stopped` 并公开答案。`stopped` 不写记录、不入手账。
- **其它体验**：`boardStage` 棋盘信息栏长昵称（含 party 16 字昵称）单行省略并提供 `title`；顶栏图标化游戏库按钮补 `aria-label`/`title`；320 宽帮助弹窗标题单行；帮助页脚更新为「游戏开始前、对局中都能打开这页说明」。
- **测试**：新增 `tests/test_battleship.py`、`tests/test_mastermind.py`、`tests/test_history.py`；`tests/test_web.py` 更新 31 款、stage 18/19 迁移与新游别名/分类断言。「`test_party.py` 17 项 / `test_multi.py` 28 项 / `test_multi_records.py` 18 项」等既有套件继续回归；**完整通过数与浏览器验收见 QA 报告**（待最终验收，文档不写未确认数字）。

## 0.36.0：32 款内置全部可开、终极井字棋加入多人同乐

- **游戏范围与配置**：内置游戏 31 → **32**；`GAMES` 新增 `ultimate_ttt`（终极井字棋，棋类对弈 `board`，5–10 分钟）；`_conf_schema.json` 在 `mastermind` 后追加 `ultimate_ttt`（32/32/32）；`main.py` / `state.py` 新增 stage 20 `ultimate_ttt_games_config_migrated`。`PVP_GAMES` 追加 `ultimate_ttt`，PvP 9 → **10 款**；分类：轻松互动 4、文字益智 3、棋类对弈 **8**、益智挑战 12、故事创作 3、传统占卜 2。多人同乐仍支持全部 **32 款**内置及已启用工坊作品。
- **终极井字棋 party**：全队共同执 **X**（`human`，先手），AI 执 O 后手。9 个 3×3 小盘组成大盘；第一手可下任意开放小盘；之后落子的格子 index 决定对手被送去的小盘，目标小盘已关闭/下满或刚落子的小盘刚关闭（胜/平）时对手可自由选择任意开放小盘；小盘三连归该方并关闭，大棋盘先连成 3 个小盘者胜，9 盘全关无三连为平局。任一已入座成员都可以在我方回合选合法空格落子（当前被送去的小盘或自由选盘时由规则约束），有效落子立刻同步全桌；AI 回合 `next="ai"` 时壳层禁用提示/认输并调度 AI 应手（AI 用本地迭代加深 alpha-beta（negamax）搜索、不代人类落子），AI 走完回到全队回合。任一成员可提示（只读建议）或认输：认输按 `bot_won` 全队计负；「放弃本局」/到期走停局不计胜负、不写记录/手账；无最佳字段、无秒表；`restart` 清空棋盘重开。每位入座成员按同队结果记 `party_*` 与手账一条；旁观只读。详见 [游戏手册](GAMES.md#终极井字棋ultimate_ttt)。
- **帮助与手写要点**：`HELP_NOTES` 新增 `ultimate_ttt`（现 7 款：终极井字棋、海战棋、猜珠、数织、西洋跳棋、五子棋、成语密语）；其余 25 款在局中用通用规则文本。大厅成员可点「玩法说明」（只显示简介+要点，不带本局规则），对局中标题旁「? 说明」与 `更多 → 玩法说明` 均可打开。
- **手账/PvP 口径**：终极井字棋 PvP 按席位视角记录手账（席 0 X 胜记胜、席 1 记负，反之亦然；和棋各记和；放弃/停局不写），多人同乐每位入座成员同记一条。32 款中的 PvP 10 款列表、游戏库「仅看可开桌 10 款 / 显示全部 32 款」与 22 张灰卡均按 0.36 更新；历史 0.34/0.35 段的 29/31 与 9 款计数保留为历史。
- **UI 细节**：随 0.36 的 `ui-polish-036` 更新触感能力检测、320 顶栏对齐、无 JS `<noscript>` 兜底、游戏库 chips 横滑渐隐与帮助弹窗滚动提示（以最终实现为准；详见 [MULTIPLAYER.md](MULTIPLAYER.md) 0.36 B）。
- **测试**：新增 `tests/test_ultimate_ttt.py`；`tests/test_web.py` 更新 32 款、stage 20 与新游别名/分类断言。完整回归与浏览器验收**见 QA 报告**（待最终验收）。

## 0.37.0：33 款内置全部可开、九子棋加入多人同乐、成就 24 枚

- **游戏范围与配置**：内置游戏 32 → **33**；`GAMES` 新增 `nine_morris`（九子棋，棋类对弈 `board`）；`_conf_schema.json` 在 `ultimate_ttt` 后追加 `nine_morris`（33/33/33）；`main.py` / `state.py` 新增 stage 21 `nine_morris_games_config_migrated`。`PVP_GAMES` 追加 `nine_morris`，PvP 10 → **11 款**；分类：轻松互动 4、文字益智 3、棋类对弈 **9**、益智挑战 12、故事创作 3、传统占卜 2。多人同乐仍支持全部 **33 款**内置及已启用工坊作品。
- **九子棋 party**：全队共同执**青**（`human`，先手），AI 执**朱**后手。7×7 网格 24 点（外环 0–7、中环 8–15、内环 16–23）；双方各 9 子，先摆放 9 子再行棋；成三必须提对方 1 子（不能提对方已成三的子，除非对方所有在盘棋子都在成三中；提子是独立动作、提完换手，双三也只提 1 子，对方在盘无子时直接换手）；行棋沿相邻点；恰 3 子可飞任意空点；对方在盘+待放不足 3 子或行棋时无合法移动即负；行棋阶段双方合计连续 40 手成功移动无提子判和（提子清零、提子动作不计、落子阶段不计，第 40 手成三先提子不判和）。任一已入座成员都可在我方回合落子/选子移动/选择提子目标/飞子，有效操作立刻同步全桌；AI 回合 `next="ai"` 时壳层禁用提示/认输并调度 AI 应手；任一成员可提示（只读建议）或认输：认输按 `bot_won` 全队计负；「放弃本局」/到期走停局不计胜负、不写记录/手账；无最佳字段、无秒表；`restart` 清空重开。每位入座成员按同队结果记 `party_*` 与手账一条；旁观只读。详见 [游戏手册](GAMES.md#九子棋nine_morris)。
- **成就 18 → 24 枚**：原有 18 枚不变，追加 6 枚（`curator` 如数家珍 15 款、`board-master` 棋高一着 10 棋类胜、`puzzle-master` 解谜宗师 10 益智胜、`win-legend` 百战成钢 25 胜、`party-devotee` 小队中坚 10 多人同乐胜或完成、`duel-master` 大桌王者 8 PvP 胜；图标 珍/匠/慧/钢/队/冠）。成就仍由 `web/game-picker.js` 从当前玩家已有战绩实时推导，不新增服务端字段/API，显示「已解锁 N / 24」；多人同乐每位入座成员同记，推动「小队中坚」、棋类/总胜场类徽章与既有多人徽章；PvP 逐席镜像的 `pvp_wins` 推动「大桌王者」；清空战绩会清零全部 24 枚的进度（历史战绩清空后不可恢复）。
- **帮助/手账/计数**：`HELP_NOTES` 新增 `nine_morris`，现 **8 款**手写要点（九子棋、终极井字棋、海战棋、猜珠、数织、西洋跳棋、五子棋、成语密语）+ 其余 25 款通用规则文本；大厅「玩法说明」/对局中「? 说明」/更多「玩法说明」沿用。九子棋 PvP 与 party 对局都写手账（PvP 按席位视角镜像，party 各席同记，旁观/放弃/停局不写）。游戏库「显示全部 33 款 / 仅看可开桌 11 款」、22 张不可开桌灰卡与 11 款 PvP 名单按 0.37 更新；历史 0.34–0.36 段的旧数保留。
- **测试**：新增 `tests/test_nine_morris.py`；`tests/test_web.py` 更新 33 款、stage 21 迁移、别名/分类与 `pvp` 11 款断言；`tests/test_library_tables.py` / `tests/test_party.py` / `tests/test_games.py` 更新 11 款名单。完整回归与浏览器验收**见 QA 报告**（待最终验收）。

## 已知边界
- **大厅不支持换游戏**：想换玩法请在大厅阶段重新 `/play_party 别的玩法`（新 ticket 替换大厅），或等当前局结束。活跃 party 中不同游戏请求会被拒绝，不会覆盖正在进行的局。
- 没有踢人/换座/旁观补位；席位一旦占定到局结束（again 沿用原席位）；想换人请等结束后重新 `/play_party`。
- 并发占座幂等依赖浏览器发送稳定 `client`（`web/app.js` 已带）；不执行 JS 的裸 HTTP 客户端请带同一 `client`，否则按不同朋友处理。
- 旁观只读是通用壳层（inert + 隐藏 + `send()` 拒绝 + 捕获阶段键盘拦截）加服务端 403：`app.js` 在 `document` capture 阶段对旁观者 `stopImmediatePropagation()`（`keydown`/`keyup`，保留 Tab 默认焦点移动、不拦 dialog 内事件），因此把快捷键绑在 `document`/`window` 冒泡阶段的游戏（如数字炸弹的数字键）也不会收到旁观者按键；`send()` 拒绝程序化提交，服务端 403 是最终防线。若未来某游戏把键盘监听注册在 `window` capture 阶段（早于 document capture），inert 拦不住该监听本身，但状态/网络仍由 `send()` + 403 保证不变。
- 语音只做了权限层放行（成员可各自用局内麦/独立语音），未做多人同时说话混音/发言权调度；旁观/共享票/非成员不会拿到语音能力。
- Party 不计个人最佳成绩；团队记录计入每个席位的普通 `game_records`（含 `party_played/party_wins/party_losses/party_draws/party_completed` 新字段，0 起恒返回），`clear_records` 按玩家清（含新字段）；同一浏览器跨新桌/新玩法累计同一 `player_id` 的记录。
- 0.32.0 改名仅在**大厅**可改自己的席位（开局/暂停后 409、结束后原席位 409，无踢人/改他人）；0.32.0 分享按钮只在大厅展示；0.33.0 起大厅用 `#multi-share`（「复制邀请链接」），playing/paused 用 `#multi-invite`（「邀请朋友」）；`invite_link` 刷新后可重新签发，ending 收尾窗口 409 不发票。
- 更窄更矮的极端视口（如 280×480）未专门适配；320×568 及以上已验证。
- 工坊动态游戏若依赖 `data["pvp"]` 之外的自定义人员字段，按 solo 逻辑运行；party 不注入任何游戏私有标志，仅房间壳层带 seats。
