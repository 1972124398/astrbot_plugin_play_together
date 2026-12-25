# 多人大桌 / 好友对战（0.30.0；0.31.0 起 7 款，0.32.0 起 8 款，0.34.0 起 9 款，0.36.0 起 10 款，0.37.0 起 11 款 PvP 玩法）

多人大桌让两位真人共用一张桌子、通过同一条共享链接对弈；打开链接的第三位及之后的朋友进入只读旁观席。
单人 AI 模式（`/play`、`/play_web`、游戏库）完全保持原样。

支持的玩法（0.37.0 共 **11 款**）：五子棋 `gomoku`、中国象棋 `xiangqi`、四子棋 `connect_four`、黑白棋 `reversi`、斗兽棋 `jungle_chess`、数字炸弹 `number_bomb`、记忆对决 `memory_duel`（0.31.0 新增）、点格棋 `dots_boxes`（0.32.0 新增）、0.34.0 新增的西洋跳棋 `checkers`，0.36.0 新增的终极井字棋 `ultimate_ttt`，以及 0.37.0 新增的九子棋 `nine_morris`（`framework.PVP_GAMES`；`pvp_games()` 只列出已注册且已启用的玩法，未注册/停用时自动跳过）。
只有已启用且属于以上列表的游戏可以开多人大桌；其他游戏不能选入多人大桌（数织 `nonogram`、海战棋 `battleship`、猜珠 `mastermind` 仅支持单人与多人同乐，不在 PvP 名单中）。
想和 2–4 位朋友一起玩**任意已启用玩法**（共用人方/同一队），请看 [多人同乐 / 好友协作](PARTY.md)（`/play_party`，与多人大桌互斥、不共用房间）。

## 怎么玩

1. 在群聊或私聊发 `/play_multi 五子棋`（也可以只发 `/play_multi` 查看支持的玩法）。
   模型在用户表达“叫朋友/群里一起玩/好友对战”时会调用 `play_together_turn` 工具，`action="multi"`、`value=玩法`。
2. 机器人回复一条共享链接。把它转发到群里或给朋友：
   - 前两位**打开链接的浏览器**入座：第一位是席位 0（先手，执游戏的 `human` 侧），第二位是席位 1（后手，执 `ai` 侧）。
   - 第三位及之后打开链接的浏览器自动进入旁观席（`旁观者`，只读）。
   - 链接在有效期内可重复打开；同一浏览器重开不会重复占座。
3. 两位都入座后，任意一席在页面上点“开始游戏”。（大厅隐藏游戏库，开局前不能换成其他玩法。）
4. 对局中：轮到哪一席就只有那一席能落子/提示/认输；任一席都可以暂停、继续或放弃本局（界面「放弃本局」需在弹窗中二次确认，提交 `stop`）；两席都可以在“桌边聊天”里和伙伴聊天。
5. 结束后双方都会看到结果（各自视角的结果条）和“再来一局”：任一席都可以点，新局沿用同样两席、同样玩法和同一条共享票；多出的旁观者继续观战。
6. 想再拉一桌新的人：等旧桌结束/放弃本局后重新发 `/play_multi`，会得到新的共享链接和新的票。

同一会话里已有单人/其他玩法正在进行时，`/play_multi` 会友好提示先收尾；已有 PvP 桌时，`/play`（单人）也会被提示去大桌。

## 房间与身份模型

重启后仍兼容旧存档；所有新字段都有缺省值。

- `Room.mode`: `"solo"`（默认）或 `"pvp"`。
- `Room.seats`: PvP 时为 `[{"seat": 0, "player_id": "web:...", "name": "玩家 1"}, {"seat": 1, ...}]`，按入座顺序；旧的/损坏数据会被清洗（只接受 seat 0/1、去重、缺少的名字补 `玩家 N`）。
- `Room.ticket`: 共享票的“血统”标识，创建大厅时等于大厅 `uid`，跨开局和“再来一局”保留。`/play_multi` 重发链接、老成员继续入座都靠它判断是不是同一张桌子；旧桌的共享票不能进入后来新开的另一张桌。
- `room.player_id` / `room.player_name` 保持等于席位 0 的玩家，兼容旧的单人字段（`target.last_player` 等同理）。
- `WebAccess.multi`: 共享票本身，`player_id=""`、`invitation=<lobby/ticket uid>`。它只在 `POST /api/session` 里被兑换，**不能**作为 cookie 调 `/api/state`、`/api/action`（会 403）。
- `WebAccess.spectator`: 旁观 access（自动名 `旁观者`，`invitation=<ticket>`，仅能读状态）。旁观者在所有写操作（含聊天、清除战绩、暂停、放弃本局、再来一局）上一律 403“这桌正在对战，先观战吧。”。
- `session` 兑换共享票时总是新建 per-browser access（`web:<hex>`，`multi=False`、成员 `invitation=""`），cookie 指向新 access；共享票本身不消耗，可被多人反复打开。

### 防止同一浏览器重复占座

浏览器在 `localStorage` 里存一个随机 `play-together-client`（不可用时退回 `play_client` cookie/内存），`/api/session` 的请求体附带 `client`。
服务端用 `sha256("seat\0" + ticket + "\0" + client)` 派生该浏览器在这张桌上的稳定玩家 id：

- 双击/双开/刷新重放时，同一 `client` 在同一个 ticket 上得到同一个 `player_id`；已入座就直接复用座位（发一个新的 access/ cookie），不会把两席都烧掉。
- 不同浏览器有不同的 `client`，因此不可能共享一个座位；请求不带 `client` 时退回“每次新随机 id”的旧行为（两个匿名请求会被视为两位不同朋友，各占一席）。
- 这是匿名随机标识，不含个人信息；服务端不信任客户端传入的 player id 本身。

### 生命周期

- 大厅 `phase="invite"`：共享票可反复打开。有人入座或重发共享链接时，大厅有效期续到 `now + invitation_minutes`，避免最后几秒入座来不及开始。
- 两席到齐后任一席 `start`/`switch`：新建 `phase="playing"` 的 PvP 房间（新 uid，沿用 ticket、两席和游戏），**不**走单人 `create_room` 的替换路径，不会把大厅记成一局已结束的游戏。大厅里的桌边聊天会带入新局。
- 对局闲置到期与单人一样先转 `paused` 并保留席位；暂停保留期过后按 `stopped` 收桌（不结算任何人的胜负、不产生记录、不伪造赢家；不调用 pvp `concede`）。
- 大厅到期：移除房间并忽略该会话的主动邀玩（沿用旧行为），共享票过期/房间不在时再打开会得到“这桌多人大桌已经结束…”的 401 提示。

## 对局权限与回合

服务端在 `perform` 与 `main.process` 两处都判定，不能靠前端绕过：

| 动作 | 谁可以 |
| --- | --- |
| 大厅 `start` / `switch` | 任一已入座席位，且两席都在 |
| 对局 `move` / `hint` / `concede` | 仅当前行动席位（`playing` 且未终局时 `view.next == "human"` → 席 0，`"ai"` → 席 1） |
| `pause` / `resume` | 任一已入座席位 |
| `stop`（界面「放弃本局」，二次确认后提交） | 任一已入座席位 |
| `chat` | 任一已入座席位（旁观者 403） |
| `again` / `start`（已结束的 PvP 桌） | 两位席位都可以；新局沿用同两席、同玩法、同 ticket |
| 旁观者 / 共享票 / 同会话未入座的其他 access | 全部写操作 403；不会看到 PvP 房间、消息或结果 |

- 错席的错误示例：“还没轮到你，等 玩家 1 走完这一手。”（409，不改状态、不推进 revision）。
- 暂停时移动/提示/认输会被拒绝（“这局先放着呢…”）；终局同样拒绝。
- 终局判定先看 `room.phase` / `room.outcome` / `view.status` / `view.outcome` / `view.next == "finished"`，不只看 `next`：四子棋、黑白棋、斗兽棋终局后 `next` 仍可能是 `human`/`ai`。
- 双席几乎同时点“开始游戏”：先到者创建对局，后到请求因 `room_id == ticket（原大厅 uid）` 被识别为同一次开始并返回当前新局快照；两席几乎同时点“再来一局”同理（后到者得到正在进行的那个重赛局，而不是第二个房间）。
- PvP 不调度任何伙伴 AI/语音：`ai_due` 恒 0、`ai_tasks`/`speeches` 为空，不调用 `prepare_start`/`complete`/`runtime.view`/`runtime.generate`（桌边聊天除外），不把规则事实改写成伙伴口吻，也不写 PvP 最佳成绩。事实文本由规则层返回，双方视角按 `winner_seat` 呈现。

## 快照（`/api/state`、`/api/session`、`/api/action` 的返回）

PvP 房间对象（`room` 或 `previous`）在公共投影上按访问者追加字段（永不写回存储）：

- `pvp: true`、`mode: "pvp"`、`seats: [{"seat": 0, "name": ...}, {"seat": 1, "name": ...}]`（只给名字，不给 `player_id`；`ticket` 仅对被允许看到该桌的成员/旁观者出现）。
- `my_seat`: 0 / 1 / `null`（旁观者）。
- `spectator`: bool。
- `turn_seat`: 0 / 1；暂停、终局、大厅时为 `null`。
- `my_turn`: bool；只在对局进行中且当前侧属于本人时为 true；旁观者恒 false。
- `winner_seat`: 0 / 1；和棋、未结束为 `null`。
- `can_start`: 大厅里需两席都在；成员在 playing/paused 及已结束的 `previous` 上为 true（沿用单人“房主在 playing 时 can_start 也是 true”的旧语义以兼容前端）；旁观者恒 false；对局中不允许通过 `start/switch` 换游戏。
- `can_chat`: 成员（含大厅）可以；旁观者/其他未入座 access 为 false。`can_voice`、`can_dialogue` 对 PvP 恒 false。
- `occupied`: 成员与旁观者为 false；同会话未入座的其他 access 在一张 PvP 桌进行中时为 true（看不到房间/消息/结果）；旧桌旁观席不会看到后来新开的 PvP 桌。
- `previous`: 已结束的 PvP 桌对两席和旁观者可见。对席位 1 深拷贝并镜像 `outcome`（`user_won` ↔ `bot_won`），`winner_seat` 仍是绝对席位；旁观者保持席 0 视角；`my_seat`/`spectator`/`winner_seat`/`turn_seat=null`/`my_turn=false` 一并附加。旧桌旁观者只能看自己 ticket 的结果，旧席也不能看新桌结果。单人 `previous` 规则不变。
- `messages`：PvP 成员拿到桌子共享记录（含两席的桌边聊天与棋局记录；聊天/棋步带 `seat`、`name`，规则叙述 `role="system"`）；旁观者恒为空；已结束的桌会把保存的记录与该席赛后和伙伴的聊天合并。
- 聊天归属：`main.process_chat` 在 PvP 下给 `human` 消息写 `seat`/`name`，`app.js` 用 `message.seat === room.my_seat` 判定“你”与 `own`，对方显示其席名；`previous` 中保留归属。

前端（`web/game-room.js`、`web/app.js`、`web/multi*.js` 如新增）：

- 大厅显示两个座位槽（先手/后手、名字、“你”）、状态文案（等朋友/已到齐）与“开始游戏”按钮（仅两席入座且是成员时可点）；**0.32.0 起“复制邀请链接”对大厅成员常显**（刷新后页面不再记得原共享票时自动调用 `invite_link` 让服务端签发新共享票，不再消失；非成员/旁观不显示）；自己的座位旁有“改名”按钮（✎，`#multi-rename`），仅大厅内可改自己的昵称；大厅隐藏游戏库。
- 对局页在标题下显示“多人大桌 · 好友对战”条：两个席名、当前行动席位高亮、旁观徽标与状态（轮到你 / 等待 XX / 观战中 / 已暂停 / 本局结束·胜者）。
- 旁观者没有“更多”菜单、没有输入框/“再来一局”按钮，游戏渲染器读取 `room.spectator`/`room.my_turn` 并保持棋盘只读；成员在非自己回合时“提示/认输”呈禁用态（服务端仍会兜底拒绝）。
- 结果条：PvP 用中性/视角文案（“你赢了这局。”/“「玩家 2」拿下了这局。”/“这局打成平手。”/“这局已放弃，未计入胜负。”），旁观者看到“「胜者名」拿下了这局。”；`data-tone` 按 `winner_seat` 与 `my_seat` 计算（旁观者 `done`）。停局（`stopped`）时重开按钮统一显示「开新一局」。
- 游戏库入口在**活跃**的 PvP 桌（大厅/对局/暂停）隐藏；`canChooseGame()` 也会拒绝；结束后（`previous`）恢复可见，只有新开单人桌或结束后的选新游戏才显示。
- 矮屏（`max-height: 640px`，如 844×390、320×568）的 PvP/party 大厅使用紧凑版式（隐藏大图标与提示行、压缩座位/按钮），保证“复制邀请链接”和“开始游戏”都在首屏内且无需滚动；该规则只作用于 `welcome-stage[data-mode="lobby"]`，单人 welcome 与 390×844、1366×768 等视口不受影响。

## 命令与模型工具

- `/play_multi [game]`（`priority=1000`）：`game` 可用中文名/别名（`五子棋`、`象棋`、`四子棋`、`黑白棋`、`斗兽棋`、`点格棋`、`西洋跳棋`、`数字炸弹`、`记忆对决` 或 key）。
  - 缺省或无效：列出当前启用的多人玩法与用法；没有任何可用玩法时说明需要启用哪些游戏。
  - 当前会话已有 PvP 桌（大厅/对局/暂停）：为同一桌再发一张共享票并返回链接，不新建房间。
  - 当前会话已有单人桌：友好错误，先收尾。
  - 成功：创建 `Room(scope, origin, key, "invite", now, now+invitation_minutes*60, mode="pvp", seats=[], player_id="", player_name="")`，`ticket=uid`，发共享票（`multi=True, invitation=ticket, game=key, player_id=""`），返回包含玩法、入座规则、链接和有效期的说明。
- `play_together_turn(action="multi", value=game)`：与 `/play_multi` 同一实现与文案；其余 `web/start/switch/invite/read` 行为不变。

## 结果与记录（`state.py`）

- 结束的 PvP 桌在 `target.last_room` 顶层写 `pvp=True`、`mode="pvp"`、`seats`（完整席位、供内部绑定与 `again`）、`ticket`。发给模型前 `model_game` 会剥掉 `seats`/`ticket`/`players` 等内部字段，`committed_scene` 只输出席位名。
- `record_result` 对 PvP：
  - `user_won`：席 0 `wins+1`、席 1 `losses+1`；
  - `bot_won`：席 0 `losses+1`、席 1 `wins+1`；
  - `draw`：两席各 `draws+1`；
  - `stopped`/未知/损坏数据：不计任何人；
  - 幂等：`Room.recorded` 保证同一局只计一次（`finish` 重复调用不会双计）；
  - 不写 `game_bests`（PvP 不计最佳成绩）。
  - 单人记录逻辑与 `game_bests` 不变。
- “再来一局”：`again` 或 `start` 配 `body.room_id == target.last_room_id` 时，对新局调用 `handler.start`（不是 `restart`/previous_view），随后注入 `data["pvp"]=True`、`data["seat_names"]=[席 0 名, 席 1 名]`。新局不继承旧棋盘与胜负，不写新记录，`ticket` 保持不变。`Room.recorded` 只在真正结束时计数。

## 模型聊天上下文

- `conversation_scene` / `committed_scene` 对 PvP 用 `seats` 生成：`player_roles = {"human": "席位 0 · 名（先手）", "ai": "席位 1 · 名（后手）"}`（`human`/`ai` 仅沿用规则侧键名，不代表 AI 棋手）；`result` 是 `"{名}（席位 0）获胜"` / `"{名}（席位 1）获胜"` / `"和棋"` / `"这局已收起"` / `"尚未结束"`，带 `pvp=True`、`seat_names`、`winner_seat`。席位 1 的 `previous` 已镜像 `outcome`，scene 优先用绝对 `winner_seat` 得出同一结果。
- `normal_request` 注入的 `<play_together_committed_scene>` 提示在 PvP 下说明“这是两位真人在网页多人大桌实际下过的棋局记录……你只是桌边的聊天伙伴，没有执子”，不再声称 `ai` 是模型自己走的棋。
- 桌边聊天模型能看到 `game`（含 `pvp`/`seat_names`/`seats` 的公开投影，模型前剥离内部 id）、`player_roles`（两席名）、整桌聊天 `recent_chat`（两席发言合并，人类发言带“玩家 1: …”/“玩家 2: …”席名，不再各看半段历史；已结束的桌把保存 transcript 与赛后聊天合并）；进行中的 PvP 不注入单人 `play_scene`，赛后聊天注入中性 PvP scene。
- PvP 桌（含已结束的 `previous`）的 `can_voice`/`can_dialogue` 始终为 false：前端不显示语音按钮/独立语音入口，避免把两位真人误当成“和伙伴语音”。

## 持久化与兼容

- `PlayState.from_dict` 用 dataclass 缺省补齐：旧 `play.json` 的房间自动 `mode="solo"`、`seats=[]`、`ticket=""`，旧 access `multi=False`、`spectator=False`。新字段随 `asdict` 原样保存；损坏的 `seats`/`mode`/布尔值在读取时被清洗，不会让 join/结束/快照崩溃。
- 旧单人 access、邀请领取、`/play_web`、`/play_voice`、独立语音、小说、故事、工坊、云中继等路径不经过 PvP 分支，语义不变。
- 旧存档里的单人房间/记录/最佳成绩保持可读可续玩。单人开同款游戏时 `create_room` 会删掉 `previous_view` 里的 `pvp`/`seat_names`/`sides`/`outcome`，不会把旧 PvP 视图误带入单人局。

## 测试

`tests/test_multi.py`（SDK aiohttp 集成 + 纯 state 测试）：

- 共享票→两席+第三及以后旁观；同浏览器 cookie/`client` 重开不占新席；5 个并发同 browser 请求只占 1 席；两个不同 browser 并发得到不同席；共享票当 cookie 调 state/action 被 403；旁观者只读、occupied=false、无消息。
- 1 席不能 start、2 席任一席可 start/switch；非 PvP 游戏被拒并列出支持玩法；双席并发 start 只建一局；对局中不能 start/switch/again 换局。
- 错席 409 不改状态；席 0/1 轮转；暂停/继续；暂停与终局拒绝 move/hint/concede；提示不改棋盘；任一席 pause/resume/stop；正确席 concede；旁观者所有写操作 403。
- 结束：双方 `game_records` 镜像正确、只计一次、不计 bests；`stopped` 不计；两席与旁观者 `previous` 视角/winner_seat 正确；胜利用五连（user_won）+ 席 1 认输（user_won）/席 0 认输（bot_won）+ 纯 state draw。
- 两席都能 `again`/`start`；席 1 `again` 新局保留 seats/game/ticket；席 0 的旧 `again` 幂等成功不建第二局；重复请求/再次对局中 `again` 被拒；旧桌/旧旁观者不能读新桌；lobby 续期与聊天继承。
- 双席聊天均 200、消息带 seat/name、seat 1 使用自己的 view；旁观者聊天 403；棋步归属/规则叙述 role=system；无 AI/voice 调用。
- `/play_multi` 命令、`play_together_turn` `multi` 工具、缺省/非法玩法列表、已有 PvP 桌复用、solo 桌互斥；持久化往返/重载后继续；旧存档默认 solo；PvP 空闲过期/收桌不编造赢家；`committed_scene`/`normal_request` 双真人语义；`model_game` 剥离内部席位 id。

0.34.0 的新增与调整：

- `tests/test_checkers.py`（**100 项**）：西洋跳棋的规则、AI、PvP 与投影契约——初始局面/红先/深色格、兵斜走、必吃、前后跳吃、连跳锁定同一子、升王即停、短王走法、吃光/无合法步判负、连续 40 个半回合判和与计数清零；非法/错席输入零改动；`public` 白名单不泄漏搜索状态；单人/多人同乐/双人 PvP 的开场、提示、认输、记录与 `seat_names`；连跳期间 `next` 保持在同一席位、PvP `pvp_turn_state` 契约。`tests/test_nonogram.py`（**151 项**）：唯一解题库、公共投影、计时/暂停冻结、各档最佳、撤销/重来/提示与 PvP 不支持。两套测试均为纯标准库，可直接 `python -m unittest tests.test_checkers tests.test_nonogram -v`。
- `tests/test_library_tables.py` 仍为 6 项，其中 `snapshot.games[].pvp` 断言更新为 **9 款**（新增 `checkers`；`nonogram.pvp` 为 false）；`tests/test_party.py` 17 项中的 PvP 名单与 `/play_multi` 非法列表断言更新为 9 款（含 `西洋跳棋` 可开 party）；`tests/test_web.py` 83 项更新 catalog=29、新别名/分类、静态资源与 stage 16/17 迁移；`tests/test_games.py` 28 项补充两个新名的 `game_key` 断言。最终全量数字以发布时的 QA 报告为准。

运行（两套 SDK venv 均可；`ASTRBOT_ROOT`、`TEMP`/`TMP` 指向可写目录，见插件开发说明）：

```powershell
# 在插件仓库根目录
python -m unittest discover -s tests -p "test_multi.py" -q
python -m unittest discover -s tests -p "test_web.py" -q
python -m unittest discover -s tests -p "test_games.py" -q
```

## 0.32.0：多人大桌 2.0（刷新后邀请链接、大厅改名、多人战绩）

### A1 刷新后重新获取邀请链接（`invite_link`）

- 问题：0.31.0 的 `sharedLink` 只存在于首次带 `#token` 打开的页面内存里；同一浏览器刷新/重开大厅后“复制邀请链接”消失（留席与开始正常）。
- 新动作 `invite_link`（JSON body 同现有约定：`action/id/value/room_id/revision`；`value` 忽略）：
  - 仅**当前 pvp/party 房间的已入座成员**（`seats` 内、非 spectator、非共享票）可调用；大厅/`playing`/`paused` 均可（`ending` 等收尾窗口 → 409“正在收尾…”，不会签发将失效的票）。solo、无房间、旁观、共享票、非成员/旧席 → 403；`room_id` 或 `revision` 过期 → 409“进度刚刚变了…”，不发票。
  - 服务端以**当前房间**的 `room.scope`、`room.origin`、`invitation=room.ticket`、`game=room.game`、`multi=True`、`player_id=""` 调 `web.issue(...)` 生成一张**新的共享票**（`WebAccess(multi=True, invitation=<当前 ticket>, ...)`），返回**正常 snapshot + 顶层 `invite_url`**（与 `/play_multi` / `/play_party` 链接同 base/base_url；非成员永远拿不到该字段）。
  - 大厅（`invite`）签发同时把大厅 `expires/updated` 续到 `now + invitation_minutes`（与重新 `/play_multi` 重发一致）；`playing`/`paused` **绝不**延长 idle/retention（不调用 `touch`、不改棋局 data、不 enqueue、不 bump revision、不记对局记录）。
  - **幂等/重放**：`invite_link` 的结果按 action id 存入该 access 的 `invite_urls`（含 `url/room_id/ticket`，持久化、与 receipts 同为最近 40 条）；同一 action id 重放（含并发同 id：同一 access 两个请求共享 pending 任务）返回**同一个 URL**、不重复发票；仅当当前房间的 ticket 仍匹配（共享票随桌面血统跨 start/rematch 保留：大厅签发的 URL 在开局后/重赛时用同 action id 重放仍返回同一 URL，不重复发票）、access 仍是成员时才回该 URL；房间已结束（无 room）或新桌（新 ticket）只返回 snapshot（不带旧 URL，不把旧桌链接当新桌链接）。不同 id 各自签发新票（旧票继续有效，新票同样只属于当前 `room.ticket`）。
  - 新票可被新浏览器入座：PvP 两席已满 → 旁观；party 4 席未满（大厅/playing/paused）→ 补进下一个空席，满 4 席 → 旁观；旧共享票/旧旁观/旧席隔离规则不变。
- 前端：大厅成员（非旁观）**始终显示** `#multi-share`（“复制邀请链接”）；点击时若本页有 `sharedLink` 直接复制，否则调用 `inviteLink()`（app.js 发 `invite_link`，409 时刷新 state 用新 revision 重试一次，成功后把返回的 `invite_url` 写入 `sharedLink` 并 `apply(snapshot)`）；`navigator.clipboard` 不可用时先沿用选中 textarea 的 `execCommand("copy")` 兜底，若仍失败则打开 **`#invite-link-dialog`**（只读 `#invite-link-url` 自动聚焦全选 + “复制链接”`#invite-link-copy` + 关闭 `#invite-link-close`），绝不静默失败；获取失败在 `#multi-share-error`（`role="alert"`）可见提示并可重试。非成员/旁观大厅不渲染开始/分享/改名。
- 测试：`tests/test_multi_records.py::MultiV2Tests::test_invite_link_*`（大厅刷新后签发/新票旁观/旧票仍可用/同 id 重放与并发只发一张票/陈旧 room_id·revision 409/续期/持久化 reload；party playing/paused 4 席未满补席、满 4 旁观、不延 idle；solo/无房/其他会话/旧 receipt 不返回旧 URL 等）。

### A2 大厅自定义席位昵称（`rename_seat`）

- 新动作 `rename_seat`（`value`=新昵称字符串，`room_id/revision` 同现有约定）：
  - 仅**当前 pvp/party 房间的成员**且 **`phase == "invite"`**；spectator/共享票/非成员/solo/无房 → 403；`playing`/`paused` → 409；**已结束桌（无 live room）的原席位成员也返回 409**“开局后就不能改昵称了…”（旁观/非成员仍 403）。只按 access 的 `player_id` 定位**自己的**席位；body 里的 `seat/player_id/sender` 等一律忽略，不能改他人。
  - 校验：必须是 `str`（非字符串 400）；**在 strip 之前**先拒绝原始串中的控制字符/换行（`\x00-\x1f`、`\x7f`）和 **lone UTF-16 surrogate**（`0xD800–0xDFFF`，JSON 里 `"\ud800"` 这类无法 UTF-8 保存的字符；否则会在 persist 时 500）；`strip` 并把连续空白折叠为单空格；去空白后 Python `len` 1–16；可保留中文/emoji/普通标点/HTML 字面量（前端只以 textContent 渲染，不解释 HTML）。空/纯空白/17 字/控制字符/surrogate/非字符串 → 400 友好错误且**不改状态、不 bump revision、后续 persist 正常**。
  - **通用 UTF-8 防线**：`perform` 对所有动作的 `value`（chat/move/…）以及 `action()` 的 `id` 都先做 UTF-8 可编码校验，lone surrogate → 400（不会写入 state/receipt/消息，也不会让保存失败）。
  - 效果：更新 `room.seats[my_seat]["name"]`；若 `my_seat==0` 同步 `room.player_name`；同步该玩家同 scope 的所有非 spectator/multi access 的 `player_name`；`room.revision += 1`、`room.updated=now`、`changed()` + `persist`（不 `touch`、不延长 expires）。同席同名调用是幂等 no-op（返回 snapshot，不 bump）。成功返回正常 snapshot。
  - 生效范围：`create_multi_room` 从 seats 生成 `data["seat_names"]`、PvP `view.seat_names` 与开局 `opening`、双方 multi bar 席名、聊天 `seat/name` 归属（新消息用新名，旧消息保留旧名；`process_chat` 优先 `room.seat_name`，不依赖 access label）、`previous.seats`、`again` 重赛的新局/新 opening 均用新名；party 用 `room.seats`/聊天/previous/rematch 新名（solo 开局文案本不含名字）。reload 后名字保留，旧档无新字段照常默认“玩家 N”。
- 前端：自己座位内渲染 `#multi-rename`（✎ 按钮，`aria-label="修改我的昵称（当前：…）"`，仅大厅成员、旁观无按钮）；点击打开 `<dialog id="rename-dialog">`（`#rename-form`/`#rename-input` `maxlength=16`/`#rename-error` `role="alert"`/`#rename-save`/`#rename-cancel`）：自动填入当前名、聚焦选中；Enter 提交（`form submit`）、Esc/取消关闭（原生 dialog cancel + `close` 事件把焦点还给 `#multi-rename`）；前端先校验空/控制字符/`[...trimmed].length>16` 并显示错误，再调用 `renameSeat()`（app.js 发 `rename_seat`；409 时刷新 state 并保留错误信息可重试）；保存时禁用保存按钮防重复提交；成功后用返回 snapshot 刷新；长名用 `overflow-wrap:anywhere` + `title`，4 席 2×2 / 320 窄屏 / 16 字不溢出；旁观无按钮也不能调接口。

### B 多人战绩扩展（`game_records` 新字段）

- `Target.game_records[player_id][game]` 在既有 `played/wins/losses/draws/completed` 外新增**扁平计数器**（并行，不参与 `played=sum(...)` 的计算）：
  - PvP：`pvp_played`、`pvp_wins`、`pvp_losses`、`pvp_draws`（没有 `pvp_completed`）。
  - Party：`party_played`、`party_wins`、`party_losses`、`party_draws`、`party_completed`。
- 计数：PvP 每席旧总字段按 `user_won→seat0 wins/seat1 losses`、`bot_won→seat0 losses/seat1 wins`、`draw→双方 draws` 镜像不变，同时 `pvp_played+1` 且对应 `pvp_wins/losses/draws+1`；Party 每席旧总字段按 `RECORD_OUTCOMES` 同记，同时 `party_played+1` 且按总字段映射 `party_wins/party_losses/party_draws/party_completed+1`（`puzzle_win/chain_complete`→wins；`puzzle_over/adventure_loss`→losses；`story_finished/adventure_end/web_finished/divination_finished/tarot_finished`→completed）。幂等沿用 `room.recorded`；`stop`/`expire`/未知/旁观不计；bests 不变；`clear_records` 清除当前玩家该会话全部 game_records（含新字段），他人不受影响。
- 写入原始形状：solo 完成只写旧 5 字段（raw 不含新 key）；PvP 完成写旧 5 + 完整 PvP 4 件套；party 完成写旧 5 + 完整 party 5 件套。已有损坏新字段在下次写入时按 `record_count` 归一。
- **读取保证**：`WebService.records_for(access)`/`snapshot.game_records` 对每个已玩玩法**总是返回** 旧 5 + 新 9 共 14 键（缺省/旧档/损坏补 0），归一同 `record_count`（bool/str/负/浮点→0，上限 `10^9`）；`played` 仍只由旧 4 个结果字段求和；没有旧结果的“只有新字段”损坏记录不返回。`clear_records`、跨 target 合并同样处理新字段。成就（`game-picker.js`）只读这些字段：`pvp_played`/`pvp_wins`/`party_played`/`party_wins`/`party_completed` 等；旧 12 枚仍只读旧总字段。
- **身份跨桌稳定（成就可达性）**：`_client_seat_id` 现为 `"web:" + sha256("seat\0"+client)[:24]`（不再把 ticket 混入）。同一浏览器在同一个会话开新桌（新 ticket）仍是同一个 `player_id`，因此同一玩家在不同玩法/不同桌的 `game_records` 会累计（`multi-versatile` 同玩家 ≥3 个玩法有 `pvp_played+party_played>0`、`social-ten` 等可达）；同桌占座幂等/并发/旧票隔离仍按 `room.seats` 查找该 id；旁观 id 仍为 `hash("watch\0"+ticket+client)` 且不参与记录。
- 测试：`tests/test_multi_records.py`（18 项：PvP/party/solo/stopped/expire 纯状态；record 归一/上限/损坏；`normalize_seat_name` 含控制符/surrogate；invite_link/rename/记录 HTTP 全流程；跨 ticket 两游戏累计；clear_records；lone surrogate 文本/ID 400 不脏盘；invite_link ending 409；结束后从库离开开 solo / `again` 重赛 / 旁观拒绝等）；已有 `test_web/test_multi/test_party` 的精确 records 断言已更新。


### 结束后游戏库入口与“离开大桌去玩别的”（0.32.0 修复）

- 0.31.0 遗留：PvP/party 结束后（结果由 `previous` 展示）`#open-library` 被隐藏、`#welcome-stage` 也隐藏，玩家只剩“再来一局”，看不到游戏库 / 18 枚成就 / 新多人战绩，也无法离开大桌。0.32.0：
  - `web/app.js`：`#open-library` 只在**活跃** `value.room` 为 pvp/party 时隐藏；`previous.pvp/party` 时保持可见。`canChooseGame()` 同样只看活跃桌；结束后成员 `can_start` 为 true → 可在游戏库正常选新游戏；旁观 `can_start=false` → 卡片禁用，`#library-status` 提示“旁观不能开始新游戏；回聊天自己开一桌吧。”。刷新结果页后入口依旧可见（`previous` 来自 state）。游戏库内 18 枚成就面板、多人战绩卡片、清空战绩（`#library-records-clear`）均可用。
  - 服务端已结束桌分支（`web_service.perform`，`previous` 为 pvp/party 且 `room_id` 匹配、调用者是原席位成员）：
    - `again`，或 `start` 且 `value` 为空 → 原班重赛（`_again_multi`，保持原 2–4 席/game/ticket）。
    - `start` 且 `value` 是**明确的游戏名/别名/key** → 视为**离开大桌**：为调用者创建**新单人局**（`plugin.create_room(...)`，任意席位成员均可；即使是同一游戏也按 solo 开；“再来一局”是 `again` 不是 `start`）。必须解析到已启用玩法，未知游戏 → 400 且不改变结果页；未入座/非成员不能（`seat_for_player` 校验）；旁观顶层 403“先观战”。
    - `start` 携带与当前重赛桌**不同**的游戏名、而另一席已先 `again` 开了重赛时 → 不当作幂等重赛，返回 409 让页面同步当前重赛（不静默吞掉/不误开 solo）；同游戏/空 value 的并发 `start` 仍走 `_multi_start_in_flight`/`_multi_rematch_in_flight` 幂等返回同一局（保留 0.31 两席同时点“开始游戏”只建一局的回归）。
    - 离开后旧大桌记录不变（PvP/party 计数不再增长）；新 solo 局只按旧总字段计 `game_records`（新多人字段保持 0）；旧桌 `again` 自然不再适用（`previous` 已被新 solo 局取代）。旁观/其他会话不受影响。
- 测试：`tests/test_multi_records.py` 的 `test_finished_pvp_library_start_leaves_for_solo_while_again_rematches`、`test_finished_party_library_start_leaves_for_solo_and_again_keeps_party`（seat0/非 starter 席离开开 solo、同 game 也 solo、`again` 仍原班、旁观/外会话/未知游戏拒绝、stale 不同 game start 409、旧计数不变）；`test_multi.py::test_both_seats_click_start_at_once_creates_one_room` 保留并发带 value 的 start 幂等；真实 Edge `v2_ui_check.mjs` 覆盖刷新后结果页可见 `#open-library` → 开库看到 18 成就/清空战绩 → 点“数字炸弹”离开大桌开 solo。

## 0.33.0：从游戏库开桌（`create_table`）+ 活跃桌“邀请朋友”按钮

### A. 从游戏库直接开多人大桌/多人同乐（`create_table`）

- 新 action `create_table`（Web 游戏库专用；旧 `/play_multi`、`/play_party` 与工具路径不变）：
  - `value` 为 `{"mode":"pvp"|"party","game":"<key>"}`，**JSON 字符串或 dict 都接受**；`room_id/revision` 不参与校验（body 里传什么都被忽略，服务端不依赖旧桌）。
  - 仅**个人 access**（`access.player_id` 非空）；共享票（`access.multi`）、旁观 `access.spectator`、无 `player_id` → 403。仅当 `state.rooms[scope]` **无任何活跃房**（无 room 或只有已完成 `previous`）可开；已有活跃 solo/pvp/party（任意 phase，含 lobby/ending）→ 409“这张小桌现在有一局…在进行…”。不开新桌、不改现有房。
  - `mode` 必须精确 `pvp`/`party`（未知 → 400）；`game` 用 `game_key` 解析（key/中文名/别名均可）且必须已启用：`pvp` 还须属于 `PVP_GAMES`（0.33.0 时 8 款；0.34.0 起 **9 款**，新增 `checkers`，否则 400 并提示）；`party` 任意已启用玩法；未知/空/非字符串/禁用 → 400，不建房、不发票、不写记录。坏 JSON / 数组 / 数字 / bool / 缺字段 → 400。
  - 建房：新 uid/ticket、`phase="invite"`、`mode`、`game`、`player_id=creator`、`player_name="玩家 1"`，**creator 即 seat 0**（`seats=[{seat:0, player_id:access.player_id, name:"玩家 1"}]`，可大厅 `rename_seat` 改名；`ticket = room.uid` 沿用 multi lobby ticket 血统）。用 `web.issue(scope, origin, invitation=room.uid, game=key, multi=True)` 生成共享票并持久化；`access.invite_urls[action id]` 记录 URL（与 invite_link 同样的 40 条/持久化），响应 = 正常 snapshot + 顶层 **`invite_url`**。
  - **幂等/并发**：`create_table` 用独立 pending lane `"table"`；同 action id 并发只建一房、返回同一 URL；同 action id 重放（含响应丢失后、start 后、rematch 后）只回当前 snapshot + 同 `invite_url`（同 ticket 血统，不重复建房/发新票；旧桌已结束无 room 或已换新 ticket 则不回旧 URL，也不同时建新房）；同 id 不同 payload 仍走 receipt、不建新房/不改当前房。不同 action id 并发：第一个建房，第二个 409（“还在接上一步”或“已有活跃房”）。`_action_response` 对 `create_table`/`invite_link` 都附 `invite_url`（仅成员）。
  - **旧 previous 处理**：成功建房时清 `target.last_room / last_room_id / last_player / last_result / last_game`（并 `ignored=False`），**不清** `game_records`/`game_bests`/`recent`/聊天。这样从已结束结果页开新桌时旧结果立即隐藏；若新大厅过期/被替换，旧 `previous` **不会复活**（回到普通欢迎页，可重新开桌）。新桌 `start` 后与 `/play_multi`/`/play_party` 开出的房间完全一致：2 席 PvP / 4 席 party、共享票可入座/补席/旁观、`rename_seat`、`invite_link`、`again`/`stop`、记录/成就、AI、语音、旁观 inert 等全部沿用。
  - 不产生 `game_records`/`best`，不调度 AI；`target.last_room` 只在结束时由正常 `finish` 写入。
  - 测试：`tests/test_library_tables.py`（6 项）覆盖 pvp 全流程（create_table→1 席 start 409→rename→新浏览器入座/旁观→start→走子/认输→双方记录新字段→again 保席/改名/ticket→stop 不加记录）、party 全流程（dict value→3 席补满→第 5 旁观→非 seat0 start→任意成员猜中→4 席 party_* 同记→again 4 席→再认输 party 计数→stop 不计）、非法 mode/game/坏值/禁用/无 player_id/共享票/旁观/已有 solo·pvp·party 冲突、幂等/并发同·不同 id/start 后 replay/结束后 replay/新桌旧票隔离/旧旁观旧席隔离、`previous` 清理与过期不复活、旧 `/play_multi`/`/play_party` 回归、`snapshot.games[].pvp`。
- `snapshot.games[]`：每项新增布尔 **`"pvp"`**（true ⇔ key 在当前 `PVP_GAMES` 且已启用；0.33.0 时为 8 款，0.34.0 起为 **9 款**：五子棋、中国象棋、四子棋、黑白棋、斗兽棋、点格棋、西洋跳棋、数字炸弹、记忆对决；`nonogram` 等其余玩法为 false）。**只在 Web snapshot 的 catalog 副本附加**；`framework.catalog()`（其他调用方）不变、无该键；禁用/未注册的 PvP 不会为 true。`app.js` 把整个 `games` 原样传给 `gamePicker`。
- 前端：`gamePicker($, selectGame, canChooseGame, { clearRecords, createTable })`，`createTable(mode, key)` 为固定回调（library-ui-dev 的 `web/game-picker.js` 负责“单人 / 双人对战 / 多人同乐”模式切换；core 不改该文件）。`app.js` 的 `createTable(mode,key)`：仅当无 `current.room`、非 occupied、无 `sending/pending`、非 busy 才发（`creatingTable` 防重入）；body `{action:"create_table", value: JSON.stringify({mode, game:key}), room_id:null, revision:null}`；成功 → `sharedLink = invite_url || ""`（不保留旧桌链接）、关闭 `#library-dialog`（`dialog.close("create")`）、`notice("")`、`apply(snapshot)`、**`revealGame()`**（若聊天抽屉/面板遮住游戏则切回游戏）；返回 `true`。失败 → `notice(error.message, true)`，游戏库保持打开，返回 `false`；若 409 会先拉一次 state，若已出现 pvp/party 房（响应丢失/另一席刚开）则按成功 apply+close+reveal 返回 `true`，否则保留原错误。成功/失败后 library 自行恢复卡片可点。
- 旧路径回归：`/play_multi`、`/play_party` 与 `play_together_turn(multi/party)` 行为不变（仍由命令创建空座 lobby、首次打开链接者入座 seat 0；`test_multi` 28、`test_party` 17 全绿）。

### B. 活跃桌“邀请朋友”按钮（`#multi-invite`）

- `#multi-bar` 的 `.multi-bar-head` 内新增按钮 `<button id="multi-invite" class="multi-invite" hidden>邀请朋友</button>` 与行内错误 `<p id="multi-invite-error" role="alert" hidden>`；仅在 **已入座成员** 且 `phase in {"playing","paused"}` 且非 `finished/spectator` 时显示（`game-room.js` 的 `canInvite`：`showBar && liveRoom && !finished && !spectator && Number.isInteger(my_seat) && phase playing/paused`）。大厅仍用 `#multi-share`；旁观、共享票、已结束 `previous` 不渲染可见按钮；`previous`/大厅/旁观时 `hidden=true` 且错误行清空。
- 点击复用大厅邀请逻辑：若本页内存有 `sharedLink` 直接复制（不再调用 `invite_link`）；刷新/无内存链接时调 app.js `inviteLink()` → `invite_link`（409 自动刷新重试一次）→ 得到 URL 写入 `sharedLink`；`navigator.clipboard` 失败先用 textarea `execCommand` 兜底，仍失败则打开既有 **`#invite-link-dialog`**（只读 `#invite-link-url` 自动聚焦全选 + “复制链接” + 关闭），不会静默失败；成功后按钮短暂显示“已复制”（2.6s 后回“邀请朋友”），剪贴板失败显示“请手动复制链接”；`invite_link` 失败（如 ending 409/网络）→ `#multi-invite-error` 可见提示 + 按钮“获取链接失败”，不改棋局/revision/AI。对话框关闭时焦点回到可见的触发按钮（playing 时 `#multi-share` 处于隐藏 lobby 内，会回到 `#multi-invite`）。
- 行为：party 未满 4 席时新打开链接的浏览器补进空席（playing/paused 均可，见 0.32 入座规则），满 4 席 / PvP 两位已满 → 新浏览器旁观；`invite_link` 在 playing/paused 可用、不延长 idle/retention、不 bump revision、不写记录（0.32 语义），`ending` 收尾窗口 409。
- 布局：按钮紧凑（min-height 26px、圆角、`margin-left:auto` 贴 head 右侧），`#multi-bar` 既有 badge/席位/status 布局与 4 席响应式不变；844×390、320×568、390×844、1366×768 实测按钮在 bar/视口内、游戏区仍可见、无横向溢出（`v3_ui_check.mjs`）。
- 测试：`v3_ui_check.mjs`（真实 Edge + 后端，5 个隔离浏览器 context）覆盖（0.33.0 时）：从 `/play` 欢迎页开库 → 双人对战模式（8 张 PvP 卡可点、非 PvP 禁用）→ 点五子棋真实 `create_table` → 大厅 creator 玩家 1 → 复制邀请链接 → 新浏览器 seat1 → start；playing 中成员看到 `#multi-invite`；剪贴板失败弹 dialog（URL 选中/聚焦），关闭回焦 `#multi-invite`；新浏览器开该 URL 成为 PvP 旁观且无邀请按钮；剪贴板可用时二次点击复用内存 URL（“已复制”）；刷新后 `#multi-invite` 重新调 `invite_link` 发票且新 URL 可旁观；认输结束 → 结果页 `#multi-invite` 隐藏、`#open-library` 可见；从结束页开库 → 多人同乐模式（全部卡片可点）→ 猜数字 `create_table` → 2 席 start → 刷新后邀请朋友 → 新浏览器补席 seat2/seat3（玩家 3/玩家 4）、第 5 位旁观且无邀请；暂停时邀请仍可见、继续恢复；party 4 席 + 按钮在 844×390/320×568/1366×768 布局；收起结束 → 邀请隐藏、party 计数不增、库再次可开；0 console error。
- 测试计数（0.33.0 发布时）：`tests/test_library_tables.py` 6 项（新）；`test_web` 82、`test_multi` 28、`test_party` 17、`test_multi_records` 18 保持全绿（两套 SDK venv）；0.33.0 新增 `idiom_wordle`（GAMES 26→27，PVP 仍 8）：state/main 迁移 stage 15 `idiom_wordle_games_config_migrated`（旧默认在 `dots_boxes` 后追加；`test_web` catalog=27/别名/迁移、`test_multi_records`/`test_party` 不把 wordle 当 PvP）。

## 0.34.0：PvP 9 款（新增西洋跳棋）、游戏库 PvP 默认筛选与整体体验

### A. PvP 第 9 款：西洋跳棋（`checkers`）

- 注册与配置：`framework.PVP_GAMES` 追加 `checkers`（9 款 = 原 8 款 + checkers）；`games.py` 注册 `CheckersGame`、`CHECKERS_KEYS=("checkers",)`；`_conf_schema.json` 的 `games.default/options/labels` 末尾按序新增 `nonogram`、`checkers`（共 29 项，均为默认启用）。`main.py` / `state.py` 新增 stage 16 `nonogram_games_config_migrated` 与 stage 17 `checkers_games_config_migrated`：旧默认（到 0.33 的 `idiom_wordle` 为止）升级时按 schema 顺序追加 `nonogram, checkers`，自定义玩法选择保持不动。`game_key("数织") → "nonogram"`、`game_key("西洋跳棋") → "checkers"`。
- 能力标记：`snapshot.games[].pvp` 现在有 **9 款**为 true（旧 8 款 + `checkers`），`nonogram` 为 false；只有 Web snapshot 的 catalog 副本带 `pvp` 字段，`framework.catalog()` 不变。
- 规则侧契约（`checkers.py`，详细规则见 [游戏手册](GAMES.md#西洋跳棋checkers)）：8×8 只有深色格可走；席位 0 / `human` 执红方（下方）先手，席位 1 / `ai` 执黑方（上方）后手；兵斜前走一格，吃子可向前向后；有吃必吃；连跳必须同一枚棋子走完；兵到最底线立即升王且这一手结束；王为短王；吃光对方或对方无合法着法即胜；连续 40 个半回合无吃子、无升王判和（`no_progress` 在吃子/升王时清零）。`legal_moves` 只列当前合法步（含 `capture/captured/promoted/seat`）；非法、错席、乱序等输入被拒绝且不改状态。
- PvP 回合：两位真人都可能走子，但 `next` 仍沿用全仓规则侧约定（`"human"`=席 0 红方，`"ai"`=席 1 黑方）。**连跳期间 `next` 保持在正在连跳的同一席位**，`chain` 指明必须继续跳的棋子，`turn_seat`/`my_turn` 也继续指向该席位；走完连跳或升王后才切换 `next`。`pvp_turn_state`/共享房间壳层不需要特判，按 `view.next` 把回合交给同一席（PvP 下两席都是真人，不调度 AI）。
- 提示、认输、停局：`hint` 由本地搜索给当前行动席位一步建议（文字含行/列与 a1–h8 坐标、吃子/连跳/升王说明），**只读、不改棋盘**；非当前席位/结束/暂停由壳层禁用 + 服务端拒绝。`concede` 在 PvP 由**当前行动席位**认输、对方胜（`user_won` 席 0 胜、`bot_won` 席 1 胜），单人/多人同乐沿用 solo 语义（`bot_won`，计负）。`stop`（界面「放弃本局」）任一席位可提交，结果 `stopped` 不计记录。没有计时、最佳成绩或撤销/重置；PvP 不写 `game_bests`。
- 记录：`user_won`/`bot_won`/`draw` 按既有 PvP 规则镜像计入两席旧总字段与 `pvp_played` + `pvp_wins/pvp_losses/pvp_draws`；`stopped` 不计；旁观不计；`again` 保留两席、玩法、ticket，新局重新摆盘。`scene_details` 输出 `move_count`、`last_move`/`recent_moves`、`pieces`、`end_reason`（`captured_all/no_moves/forty_moves/resigned`）与合计摘要；`seats`/`seat_names` 沿用 0.32/0.33 契约。
- 命令与建桌：`/play_multi 西洋跳棋`、`play_together_turn(action="multi", value="西洋跳棋")`、`create_table` 的 `mode="pvp"` 都按更新后的 `PVP_GAMES` 校验并接受 `checkers`；`/play_multi` 缺省/非法列表动态列出全部 9 款（含 `西洋跳棋`）。`nonogram` 不属于 `PVP_GAMES`，`create_table` 以 pvp 开数织仍 400，但 `/play_party 数织`、`create_table` 的 `mode="party"` 可开。
- 测试：`tests/test_checkers.py` **100 项**（规则/AI/连跳/PvP/提示/认输/记录/投影白名单）；`tests/test_library_tables.py`、`tests/test_party.py`、`tests/test_web.py`、`tests/test_games.py` 的 PvP 数量与目录断言已改为 9 / 29（见上文「测试」）。

### B. 游戏库「双人对战」默认只展示可开桌（只影响 UI）

- `web/game-picker.js` 新增 `onlyEligible`：切到 `mode === "pvp"` 时默认 `true`，`filteredGames()` 只保留 `modeAllows(game)` 的卡片（当前为 9 张，全部可点）；`recentGames` 同样只在可开桌池里展示；`renderChips()` 的「全部」、收藏与各分类计数改用 PvP 合格池（当前 9 款 = 棋类对弈 7 + 轻松互动 1 + 益智挑战 1；没有可开桌玩法的分类 chip 隐藏，当前选中分类仍保留）；统计行显示「共 9 款可开双人桌」。
- 摘要行新增 `#library-eligible-toggle`：默认显示「显示全部 29 款」，点击后 `onlyEligible=false`，列出全部 29 张卡并把不可开桌的 20 张置灰（`data-table-blocked="true"`，仍写明「仅单人 / 多人同乐」），按钮变为「仅看可开桌 9 款」，统计变为「共 29 款游戏 · 可开双人桌 9 款」；再点切回。切模式、重新打开/关闭游戏库都会把 `onlyEligible` 复位为 `true`。
- 空态：搜索、收藏或分类筛选后没有可开桌玩法时，说明原因并提供「查看全部玩法」（`setEligible(false)`）与「清除筛选，重新逛逛」；当 `onlyEligible=false` 且当前筛选全为不可开桌玩法时，仍走原有「看全部可对战」空态，点击后回到可开桌视图并清筛选。「随机挑一款」只从当前可见、可开桌的池子里抽取。
- **这不是服务端能力变化**：`onlyEligible` 只是游戏库前端的展示与统计默认值；`/play_multi`、`create_table` 仍按 `PVP_GAMES`（9 款）校验/开桌，`snapshot.games[].pvp` 仍只有那 9 款为 true；「显示全部」只是把其余玩法以灰卡展示，不能借它开 PvP；多人同乐（party）仍可选任意已启用玩法。`tests/test_library_tables.py` / `v3` 等测试中由「点 PvP 模式后 8 张可点 + 19 张灰卡」的断言，0.34 起改为默认 9 张可开桌 + 切换显示全部 29 张（20 张置灰）；lead 的 `lead_034/check_lead.mjs` 与 QA 浏览器脚本覆盖了计数、切换、空态与无 console error。

### C. 房间壳层与全局体验（0.34.0）

- **玩法说明**：进行中的房间（含准备/暂停）`更多` 菜单最上方新增 `#room-help`「玩法说明」；`#help-dialog` 只读展示简介、模式（当前房间为双人/多人同乐/单人）、分类、预计时长、手写要点与本局规则（优先 `view.rules`，否则取本局最长规则消息 ≤2400 字）。不发送任何 action，不 bump revision；旁观者无菜单；Esc/「知道了」/遮罩关闭并回焦「更多」。详见 [WEB.md](WEB.md#玩法说明)。
- **声音与触感**：`web/feedback.js` 全局 WebAudio 合成音效（开新局/轻点/落子/吃子/提示/轮到你/胜/负/和/错误）与可选震动；默认开，`localStorage["play-together-experience"]` 只存当前浏览器；顶栏 `#experience-toggle` 与游戏库 `#library-experience` 打开 `#experience-dialog`；无音频资源、无上传、被拦截时静默降级；独立语音页隐藏入口。详见 [WEB.md](WEB.md#声音与触感)。
- **放弃本局**：原「收起这局」菜单项改名「放弃本局」（`#room-abandon`），点击先弹 `#abandon-dialog`（「放弃这一局？」/「继续本局」/「放弃本局」）；取消、Esc 不发请求；确认后才 `send("stop")`，结果 `stopped`。公共结果条文案改为「这局已放弃，未计入胜负。」（含 PvP/旁观），停局后重开按钮统一为「开新一局」；「暂停」仍是可继续的保留态。确认框由前端壳层提供；服务端 `stop` 的席位权限不变（任一成员可提交），即直接调用 API 仍会按原契约停局。后端给模型上下文的 `committed_scene` 结果字符串仍保留旧文案「这局已收起」（`framework.py` 未改），玩家可见界面与记录口径以公共结果条为准。
- **切换玩法确认**：`#switch-dialog` 标题改为点明当前与目标玩法（形如 `从「五子棋」换到「猜数字」？`）；正文「当前这局会结束，且不会保存进度（不计胜负）。」；按钮「继续当前这局」/「确认切换」。取消不变。
- **移动端与可访问性**：按真实浏览器实测落地的条目更新——五子棋等 `.board-container` 棋盘类在 844×390 的四人多人条不再挤在右栏、改为 2×2（四席昵称可读到约 6 个汉字并保留「邀请朋友」）；320×568 压缩重复 chrome、五子棋棋盘由约 130px 放大到 258px（约 17px/格）；≤720 游戏库 chips 单行横滑、首屏密度提升（320×568 首屏可见 2 张完整卡片、844×390 可见完整首卡）；焦点环改为高对比双环、小字与灰卡解释文字对比度提升；320/390 棋盘房间重复的回合状态只保留棋盘内一处；rename 输入 16px、短横屏触控高度提升。这些均为浏览器视口与真实 Edge 检查，不代表微信真机验收；西洋跳棋采用自己的 `.checkers` 布局（见 `web/games-checkers.css`），其四人横屏表现以 QA 实测为准。
- **计数与测试**：内置游戏 27 → **29**；PvP 8 → **9**；多人同乐仍支持全部 29 款；成就仍为 **18 枚**（未新增，PvP/party 字段不变）。已知计数：`test_nonogram.py` 151、`test_checkers.py` 100、`test_web.py` 83、`test_multi.py` 28、`test_party.py` 17、`test_multi_records.py` 18、`test_library_tables.py` 6、`test_games.py` 28；最终全量以 QA 报告为准。

## 0.35.0：仍 9 款 PvP、对局手账、帮助新入口与认输/放弃视图修复

### A. 31 款 / PvP 仍 9 款

- 内置游戏 29 → **31**：`GAMES` 末尾新增 `battleship`（海战棋，`casual`，轻松互动）与 `mastermind`（猜珠，`puzzle`，益智挑战）；`_conf_schema.json` 的 `default/options/labels` 在 `checkers` 后按序追加 `battleship, mastermind`（共 31 项）；`main.py` / `state.py` 新增 stage 18 `battleship_games_config_migrated` 与 stage 19 `mastermind_games_config_migrated`（旧默认按序追加，自定义选择不动）。分类：轻松互动 4、文字益智 3、棋类对弈 7、益智挑战 12、故事创作 3、传统占卜 2。
- `framework.PVP_GAMES` **不变**，仍为 9 款；`snapshot.games[].pvp` 仍只有那 9 款为 true，`battleship.pvp` 与 `mastermind.pvp` 均为 false。`/play_multi`、`play_together_turn(action="multi")` 与 `create_table(mode="pvp")` 对这 2 款返回「不可开 PvP」，但 `mode="party"` 可开。游戏库「双人对战」默认仍 9 张；「显示全部 31 款」切全库（22 张不可开桌灰卡），PvP 分类计数仍为 棋类对弈 7 / 轻松互动 1 / 益智挑战 1（海战棋、猜珠不计入 PvP 池）。

### B. 对局手账（`game_history`，PvP 按席位镜像）

- 服务端：`Target.game_history`（`{player_id: [entry, ...]}`，字段 `game, mode, result, outcome, time, players`），仅由 `PlayState.record_history()` 在 `record_result` 真实计数（`counted`）时追加；`stopped`/放弃/过期/未知结局/旁观者不写；同一局只写一次。`HISTORY_LIMIT=30`，每玩家每条目保留最新 30 条；`mode` 为 `solo`/`pvp`/`party`，`result` 为 `win`/`loss`/`draw`/`completed`。
- PvP：按**每个席位的视角**镜像记录——`user_won` 时席 0 写 `result="win"`、`outcome="user_won"`，席 1 写 `result="loss"`、`outcome="bot_won"`；`bot_won` 反之；`draw` 两席各写 `draw`；`players=2`。只写各自 `player_id` 的行，另一席看不到；`stopped`（含任一席放弃本局）不写。`party` 每个入座席位各写一条（`players=入座席数`，同结果、同 outcome）；旁观与共享票不写。`solo` 写 `room.player_id` 一条。
- 快照/清空：`WebService.snapshot(access)` 顶层新增 `game_history`，由 `WebService.history_for(access)` 读取——只取该 `access.player_id`，按同一原聊天会话（`conversation_key`）合并去重排序，最新在前，最多 30 条；无 `player_id`（共享票）返回 `[]`；旧存档/旧服务器没有该字段按空数组处理。`clear_records`（游戏库「清空战绩」）会同时移除当前玩家在当前会话的 `game_history`，其他玩家与其他会话不动；bests、收藏、最近记录不受影响。
- 前端：`web/game-picker.js` 从 `library.update(..., value.game_history || [])` 读取并再次清洗；游戏库头部 `#library-history`「手账」pill（`#library-history-count` 徽标，0 隐藏）打开 `#history-dialog`（`history.css`）；行含图标/名称/模式（多人同乐带人数）/胜-负-和-完成/本地时区时间；空态有引导与「去挑一款」；顶部汇总为「最近 N 场 · 胜 X · 负 Y · 和 Z [· 完成 C] · 只显示当前会话里你自己的对局」；只读，不发 action。详见 [WEB.md](WEB.md#对局手账)。
- 测试：新增 `tests/test_history.py`（14 个测试方法：solo 各结局、放弃/未知不写、幂等、PvP 镜像、party 各席、上限 30/最新保留、asdict、损坏清洗、同会话合并、清空）。最终通过数以 QA 报告为准。

### C. 认输 vs 放弃本局视图修复（checkers / battleship）

- 共用 `stop` 与空闲到期走的 `_settle_stopped_room(room, registry)` 现在优先调用游戏的 `abandon(data)`（若存在），没有该钩子的旧游戏仍回退 `concede(data)`。这样「放弃本局」和「认输」在各游戏视图里不再混用。
- **西洋跳棋**（`checkers.py`）：`concede` 保持不变（单人/多人同乐 `bot_won` 计负；PvP 当前行动席位认输、对方胜）；新增 `abandon(data)` → `status/outcome="stopped"`、`end_reason="abandoned"`，不计胜负。`checkers.js` 的 `stopped` 视图改为「本局已放弃 / 这局已放弃，未计入胜负。想再玩时点“再来一局”。」，不再显示「本局已收起」「伙伴获胜」或认输。
- **海战棋**（`battleship.py`）：`concede` → `bot_won`（`end_reason="conceded"`，认输、计负）；新增 `abandon(data)` → `stopped`（`end_reason="abandoned"`，冻结海图、不分胜负）；`battleship.js` 对 stopped 只显示中性「已放下 / 本局已放下，不算胜负。」，不显示胜负横幅或庆祝；对 `conceded` 才显示认输结果。公共结果条仍显示「这局已放弃，未计入胜负。」、「开新一局」由公共壳层提供。
- 其它游戏不提供 `abandon` 的继续走原 `concede` 回退；PvP 的胜负/`stopped` 记录口径不变，`stopped` 不计 `pvp_*` 与手账。

### D. 帮助入口与长昵称/无障碍细节

- **欢迎页与大厅**：`#welcome-help`「玩法说明」按钮（欢迎页、PvP/party 大厅内已入座成员可见；大厅旁观者、occupied 桌不显示）→ `openHelp("welcome", trigger)`。只显示玩法简介、模式/分类/时长与手写要点，**不显示本局规则**；`openHelp` 仅在真实 live/finished 房间时才带 `view.rules`，大厅（`phase="invite"`）不带规则文本，不误用 `previous` 的规则。关闭后焦点回到实际触发按钮。
- **对局中**：`#room-help-top`「? 说明」（`aria-label/title="玩法说明"`）在 room-heading 的 room-tools 内，仅 active 且非旁观者显示；点击直达 `#help-dialog`；`更多 → 玩法说明`（`#room-help`）保留。旁观者无「? 说明」、无「更多」，欢迎/大厅也不显示说明按钮。页脚文案改为「游戏开始前、对局中都能打开这页说明；对局中也可从「更多 → 玩法说明」查看。」
- **`HELP_NOTES`**：新增 `battleship`、`mastermind`，现为 6 款（海战棋、猜珠、数织、西洋跳棋、五子棋、成语密语）；其余 25 款不写手写要点，局中沿用 `view.rules` 或最长规则消息的通用文本。
- **长昵称**：`boardStage`（`web/games/board.js` + `games.css`）的棋盘信息栏玩家名加 `title`，CSS 单行省略（`.board-player strong { overflow:hidden; text-overflow:ellipsis; white-space:nowrap }`），16 字昵称在棋盘信息栏不再挤压回合/按钮；多人大条点名仍保留 title。
- **顶栏/320**：`#open-library` 增加 `aria-label="打开游戏库"` 与 `title="游戏库"`（图标化按钮仍可被读屏/悬停识别）；`help.css` 在 ≤380 宽让帮助标题单行省略；库头新增「手账」pill。
- 测试：`tests/test_web.py` 更新 31 款 catalog/别名/分类与 stage 18/19 迁移断言（`battleship`/`mastermind` 为非 PvP）；`tests/test_history.py` 见上；新增游戏的规则/UI 测试见 `tests/test_battleship.py`、`tests/test_mastermind.py`。完整回归与浏览器验收**见 QA 报告**（待最终验收；文档不写未确认的通过数）。

## 0.36.0：PvP 第 10 款「终极井字棋」、32 款与 UI 细节

### A. PvP 第 10 款：终极井字棋（`ultimate_ttt`，棋类对弈）

- 注册与配置：`framework.PVP_GAMES` 追加 `ultimate_ttt`（**10 款** = 原 9 款 + 终极井字棋）；`games.py` 注册 `UltimateTttGame`（`ultimate_ttt`，棋类对弈 `board`，5–10 分钟；名称「终极井字棋」/简称「终极井字」，icon「九」，description「九宫连九宫，送子定去向，三线小盘定大局。」，aliases 含 `uttt`/`ultimate`/`终极井字`/`九宫井字棋`，`companion_speech=False`；`controls` 为 `concede_label="认输"`、`again_label="再来一局"`）；`_conf_schema.json` 的 `default/options/labels` 末尾追加 `ultimate_ttt`（32/32/32 项、标签「终极井字棋」）；`main.py` / `state.py` 新增 stage 20 `ultimate_ttt_games_config_migrated`（旧默认在 `mastermind` 后追加，自定义选择不动）。分类：轻松互动 4、文字益智 3、棋类对弈 **8**、益智挑战 12、故事创作 3、传统占卜 2。
- 规则：9 个 3×3 小盘组成 3×3 井字大盘；席位 0 / `human` 执 **X 先手**，席位 1 / `ai` 执 **O 后手**。第一手可下在任意开放小盘的空格；之后每次落子的**格子 index（相对位置）**决定对手下一手必须去的小盘（例如落在左上角，就把对手送去左上小盘）。若被送去的小盘已经分出胜负或下满（关闭），**或你刚落子的小盘因此关闭（胜/平）**，对手可**自由选择**任意仍开放的小盘。小盘内先三连者为该小盘赢家（之后该小盘关闭）；先在大盘上以横、竖或斜线连成 3 个赢下的小盘者赢得整局；9 个小盘全部关闭仍无人三连则平局。非法落子、落进已关闭/已满的小盘、非当前回合、终局后落子都会被拒绝且不改状态。`restart` 清空全部棋盘与回合重新开始。
- PvP 对局：两位真人轮流落子，`next` 仍用规则侧键名（`human`=席 0 X，`ai`=席 1 O），没有 AI 调度；由规则层按「被送去的小盘」与「自由选盘」约束合法落点（`legal_moves` 只列当前可落格），锁定的小盘不能下。规则状态 `boards` 为 9×9（0/1/2），`macro` 9 项（0 开放/1 X 胜/2 O 胜/3 平），`active=-1` 自由选盘、`0..8` 指定宫；`end_reason ∈ macro_line/all_closed/resigned/abandoned`。单人 AI 用本地迭代加深 alpha-beta（negamax）搜索；提示只给当前行动席位一个只读建议（不改棋盘/不代走）；只有当前行动席位可提示或认输。`concede` 为当前行动席位认输、对方胜（`user_won`/`bot_won`）；`stop`（「放弃本局」）任一席位可提交，结果为 `stopped`，无胜负。无最佳成绩字段、无秒表；PvP 不写 `game_bests`，`restart` 不继承棋盘/胜负。结局按既有 PvP 规则写入两席总字段与 `pvp_*`，并各自写入手账（逐席视角镜像）；`stopped` 不计。
- 命令与建桌：`/play_multi 终极井字棋`、`play_together_turn(action="multi", value="终极井字棋")`、`create_table(mode="pvp", game="ultimate_ttt")` 均按 `PVP_GAMES`（10 款）接受；`/play_multi` 缺省/非法列表动态列出全部 10 款（含「终极井字棋」）。`snapshot.games[].pvp` 现有 **10 款**为 true；`battleship`、`mastermind` 仍为 false。
- 游戏库：双人对战默认 **10 张可开桌卡片**（棋类对弈 8 + 轻松互动 1 + 益智挑战 1）；摘要行「显示全部 32 款」→「仅看可开桌 10 款」，全库 32 张中 **22 张**不可开桌灰卡。多人同乐仍支持全部 **32 款**；成就仍 **18 枚**（不新增）；`HELP_NOTES` 现有 **7 款**（新增 `ultimate_ttt`），其余 25 款在局中用通用规则文本。
- 测试：新增 `tests/test_ultimate_ttt.py`（规则/非法输入/AI/提示/PvP/party/`abandon` 语义）；`tests/test_web.py` 更新 catalog=32、别名/分类/stage 20 迁移与 `pvp` 10 款断言。完整回归与浏览器验收**见 QA 报告**（待最终验收）。

### B. 0.36.0 UI 细节（`ui-polish-036`）

- **触感能力检测**（`feedback.js`）：每次打开「声音与触感」检查 `navigator.vibrate`；不支持时触感开关 `disabled` 且不勾选，说明改为「当前浏览器或设备不支持震动，此开关已停用」，行变灰并提示音效照常可用。已保存的触感偏好保持不动（换到支持设备上仍生效），`setPreference` 也不会在不支持设备上写入虚构开关。
- **320 顶栏对齐**（`style.css`）：≤380 窄屏下把 `.topbar-actions` 的间距改为 6px（按钮内 gap 4px），让圆形图标钮与文字胶囊的间距/高度不再挤在一起。
- **无 JS 兜底**（`index.html` + `style.css`）：`<noscript>` 整页卡片显示「需要浏览器启用 JavaScript 才能开始游戏」、说明与「刷新本页」按钮；仅在禁用脚本时出现，不影响正常布局。
- **游戏库 chips 横滑渐隐**（`library.css`）：窄屏/短横屏单行横滑容器使用纯 CSS `mask-image` 在右缘 28px 渐隐，提示还有未显示的 chip；配有 `scroll-padding` 让键盘焦点不被渐隐遮住。
- **帮助弹窗滚动提示**（`help.css`）：`.help-scroll` 在可滚动时底部 24px 渐隐（纯 CSS `mask-image`），提示下面还有规则/页脚；内容不满一屏时不渐隐、不改变原有布局。
- 以上为最终落盘文件的实际实现（`ui_polish_036/REPORT.md` 待出；未写像素测量/未确认测试数字）。

## 0.37.0：PvP 第 11 款「九子棋」、33 款与 24 枚成就

### A. PvP 第 11 款：九子棋（`nine_morris`，棋类对弈）

- 注册与配置：`framework.PVP_GAMES` 追加 `nine_morris`（**11 款** = 原 10 款 + 九子棋）；`games.py` 注册 `NineMorrisGame` 并导出 `NINE_MORRIS_KEYS=("nine_morris",)`；`_conf_schema.json` 的 `default/options/labels` 末尾追加 `nine_morris`（33/33/33 项、标签「九子棋」）；`main.py` / `state.py` 新增 stage 21 `nine_morris_games_config_migrated`（旧默认在 `ultimate_ttt` 后追加，自定义不动）；`metadata.yaml` 0.37.0。元数据：name/short_name「九子棋」、icon「子」、description「落子成三，提走一子；九子归位后沿线路步步为营。」、board、duration「5–10 分钟」、`web_script="games/nine-morris.js"`、`companion_speech=False`、`controls={"type":"custom","concede_label":"认输","again_label":"再来一局"}`；aliases 含 `nine_morris`/`nine men's morris`/`nine mens morris`/`nine-morris`/`morris`/`nine men morris`/`九子棋`/`九子莫里斯`/`磨坊棋`/`成三棋`。分类：轻松互动 4、文字益智 3、棋类对弈 **9**、益智挑战 12、故事创作 3、传统占卜 2。
- 规则：7×7 网格上的 **24 个点**（外环 0–7、中环 8–15、内环 16–23；沿环邻居与 4 条辐条连线移动）；双方各 **9 子**，青（`human` / 席 0 / 多人同乐全队）**先手**、朱（`ai` / 席 1）后手。先**摆放** 9 子（轮流在空点落子），成三（16 条磨坊三连线之一）必须立刻提走对方 1 子——**不能提对方已成三的子，除非对方所有在盘棋子都在成三中**；提子是独立动作、提完才换手，同时成两条三线也只提 1 子，对方在盘无子时无需提子直接换手；9 子摆完后进入**行棋**，每步沿相邻点连线走一格到空点，成三同样必须提子。只剩**恰好 3 子**时行棋可**飞**到任意空点（不受相邻限制）。把对方打到 **在盘 + 待放总子数不足 3**，或对方在行棋时**无合法移动**即获胜（`end_reason` ∈ `fewer_than_three`/`no_moves`/`move_limit`/`resigned`/`abandoned`）；**和棋**：行棋阶段双方合计**连续 40 手成功移动**无提子（每方走一步算 1 手，不是 20 回合）；提子成功清零并重计，提子动作本身不计，落子阶段不计，第 40 手成三则先提子（提完清零）不判和。认输计负；「放弃本局」为 `stopped`/`abandoned`，无胜负、不计记录；无最佳成绩、无秒表。
- PvP 对局：席位 0 执青先手、席位 1 执朱后手；`next` 仍用 `human`=席 0、`ai`=席 1 的规则侧键名（PvP 两席皆真人，不调度 AI）；非法/非回合/终局操作拒绝且不改状态。单人 AI 用本地迭代加深 negamax + alpha-beta（24 点位掩码）+ 启发式（约 0.36 秒/步、提子约 0.12 秒、节点上限 36000，不调用模型）。提示只给当前行动席位建议（不代走/不改盘）；只有当前行动席位可提示或认输。`concede` 为 PvP 当前行动席位认输、对方胜（`user_won`/`bot_won`）；`stop` 任一席位可提交，结果 `stopped`；`restart` 清空重开。结局写入两席总字段与 `pvp_*`，各按席位视角写入手账；`stopped` 不计。`snapshot.games[].pvp` 现有 **11 款**为 true。
- 建桌与游戏库：`/play_multi 九子棋`、`play_together_turn(action="multi", value="九子棋")`、`create_table(mode="pvp", game="nine_morris")` 均按 `PVP_GAMES`（11 款）接受。双人对战默认 **11 张可开桌卡片**（棋类对弈 9 + 轻松互动 1 + 益智挑战 1）；摘要行「显示全部 33 款」/「仅看可开桌 11 款」，全库 33 张中 **22 张**不可开桌灰卡。多人同乐仍支持全部 **33 款**；`HELP_NOTES` 现有 **8 款**（新增 `nine_morris`），其余 25 款通用规则文本。
- 测试：新增 `tests/test_nine_morris.py`（规则、成三提子/禁提成三子、飞子、无子可动/少于 3 子、40 手和、AI/提示、PvP/party、认输/放弃）；`tests/test_web.py` 更新 catalog=33、stage 21 迁移/别名分类与 `pvp` 11 款；`tests/test_library_tables.py` / `tests/test_party.py` / `tests/test_games.py` 更新 11 款名单。完整回归与浏览器验收**见 QA 报告**（待最终验收）。

### B. 成就 18 → 24 枚（追加 6 枚）

- 原有 18 枚不变，追加 6 枚（图标：珍、匠、慧、钢、队、冠）：`curator`「如数家珍」玩过 ≥15 款不同游戏（`distinctGames ≥ 15`）；`board-master`「棋高一着」棋类对弈累计 ≥10 胜（`winsByCategory.board ≥ 10`）；`puzzle-master`「解谜宗师」益智挑战累计 ≥10 胜（`winsByCategory.puzzle ≥ 10`）；`win-legend`「百战成钢」累计 ≥25 胜（`wins ≥ 25`）；`party-devotee`「小队中坚」多人同乐获胜或通关 ≥10 场（`partyWins + partyCompleted ≥ 10`）；`duel-master`「大桌王者」多人大桌累计 ≥8 胜（`pvpWins ≥ 8`）。
- 实现仍在前端 `web/game-picker.js` 的 `ACHIEVEMENTS`：只读取 `snapshot.game_records` 已有的总战绩、分类胜场、`pvp_*`/`party_*` 计数，**不新增服务端字段或 API**；显示「已解锁 N / 24」，进度由当前会话本人战绩实时推导；清空战绩会一并清零全部 24 枚的进度。PvP 的 `pvp_wins`（含九子棋的逐席镜像胜负）会推动「大桌王者」等；多人同乐每个入座席位同记，推动「小队中坚」；九子棋的胜负也计入棋类胜场与总胜场。
- 测试/验收：成就 UI 的 24 枚计数、6 枚新条件边界与四视口由 QA 浏览器套件验收；完整结果**见 QA 报告**。

## 已知边界
- 没有“踢人/换座/中途加入”：两席一旦占定，旁观者不会自动补位；想换人请等本桌结束后重新 `/play_multi`。
- 共享链接过期后需重新发 `/play_multi`；同一会话已有 PvP 桌时重发只会续发链接，不会另开一桌。
- 并发占座幂等依赖浏览器发送稳定的 `client`（`web/app.js` 已带）；不执行 JS 的裸 HTTP 客户端请自行带同一个 `client` 才能表达“同一浏览器”。
- 客户端缺少 `client`/`localStorage` 且禁用 cookie 时退化为每次新 id，这与“不同朋友”无法区分，属浏览器能力边界。
- PvP 没有语音聊天/语音棋盘；桌边聊天仍是文字（可调用伙伴模型），规则事实不经过模型改写。
- 旧的单人 `previous` 语义、游戏库排序、`game_records` 上限等均未改动；游戏库「双人对战」的**默认展示**只列可开桌的 11 款（0.37.0 起「显示全部」为 33 款，其中 22 张不可开桌），不改变 `/play_multi`/`create_table` 的 11 款 PvP 能力。
- 0.32.0 为按 action id 重放不重复发票，WebAccess.invite_urls 会把最近 40 条已签发的共享票 URL（含随机 token）明文存进本机 play.json；这是本机状态文件、与现有 access/ticket 同级的低安全面。旧桌结束/新桌换 ticket 后不再返回旧 URL；如介意可减少 invite_urls 保留数或重放时改为只回 200 无 URL（当前为体验保留）。
- 结束后游戏库入口只在 previous 展示时可见，活跃大桌（大厅/进行中/暂停）仍隐藏；旁观结束后可开库看 24 枚成就但卡片禁用（不能代开新局）。
