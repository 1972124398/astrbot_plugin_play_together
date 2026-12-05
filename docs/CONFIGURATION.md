# 配置参考

[首页](../README.md) · [网页部署](WEB.md) · [公网中继](RELAY.md)

## 阿里云百炼语音

以下设置位于 AstrBot 的「插件 → 陪它玩 → 配置」，同时用于游戏内语音和独立语音页。

| 配置 | 填写方式 |
| --- | --- |
| 阿里云百炼 ASR 模型 ID | 填 `fun-asr-realtime` 或 `paraformer-realtime-v2`。留空跟随上面选择的 AstrBot ASR。小屋上传的是 16 kHz 单声道录音。 |
| 阿里云百炼 TTS 模型 ID | 例如 `cosyvoice-v3-flash` 或 `qwen3-tts-flash`。已选 AstrBot 的 DashScope TTS 时可以留空，沿用该提供商的模型。 |
| 阿里云百炼 TTS 音色 ID | 填阿里云对应模型的 `voice` 参数。可用系统音色，也可粘贴已创建且适配该模型的自定义音色 ID。留空时可沿用同一模型已有的 AstrBot 音色配置。 |
| 阿里云百炼 API Key | 留空时先使用选中的 DashScope TTS 的密钥，再读取 AstrBot 进程的 `DASHSCOPE_API_KEY`。单独填写时，小屋的直连请求优先用这里的密钥。 |
| 地域与业务空间 ID | 地域选北京或新加坡，与密钥、模型及音色一致。使用工作空间专属域名时填写其 Workspace ID。 |

一组示例是 ASR `fun-asr-realtime`、TTS `cosyvoice-v3-flash`、音色 `longanyang`。另一组可将 TTS 改成 `qwen3-tts-flash`，音色填 `Cherry`。保存后重载插件，在小屋点「语音」试说一句。这里设置的音色覆盖只用于小屋网页语音。

[Fun-ASR SDK](https://help.aliyun.com/zh/model-studio/fun-asr-realtime-websocket-sdk-python) · [CosyVoice 音色列表](https://help.aliyun.com/zh/model-studio/cosyvoice-voice-list) · [Qwen3-TTS-Flash](https://help.aliyun.com/zh/model-studio/qwen3-tts-flash)

## 小说朗读

「开放小说朗读」控制普通聊天栏和独立语音页的「听小说」入口。朗读使用同会话的网页 TTS 设置，包括阿里云音色。原文可按章粘贴，每章最多 6000 字。

要现写小说，可以在「小说写作专用 AstrBot 模型」里选一个已配置的模型。也可以填专用的 OpenAI 兼容 API Base URL、模型 ID，以及服务要求的 API Key。Base URL 可填 `https://api.example.com/v1` 或完整的 `/chat/completions` 地址。填写专用 API 地址时优先使用它。API 只接收用户填写的题材及续写所需要的剧情上下文，小说剧情与普通主聊天使用各自的模型设置。

「让聊天伙伴亲自讲小说」开启后，播放器默认使用「伙伴讲述」。它会用原会话当前的聊天模型、人格与近期交流，把书面句子讲顺，合适的时候顺口插一句。「即兴演绎」给伙伴更多重写措辞、对白及次要细节的空间。「原文朗读」直接交给 TTS。听众可随时切换讲法，或在播放时点「看原文」对照。

可以在「伙伴讲故事时的偏好」填写诸如「像夜里坐在旁边慢慢讲，吐槽少一点」。偏好用于还未生成的讲述段落。讲述稿和作者原稿分别保存，写作 API 继续从作者原稿续章。讲述模型不可用时，这一段会直接播放原文。

朗读会保存正在听的章节和已播完的段落。同一浏览器还会记住段内播放位置和语速。章节目录可以回听旧章，段落按钮可以回听已读片段或返回当前进度。听完后可续写或粘贴下一章。回到原聊天时，模型可以接住同一玩家最近 30 分钟实际听过的讲述和插话。

## 通用配置

在 AstrBot 插件 → 陪它玩 → 配置修改，监听地址、端口与公开 URL 修改后重载插件。

| 字段 | 默认值 | 用途 |
| --- | --- | --- |
| enabled | true | 启用辅助功能 |
| web_enabled | false | 开放网页服务，所有游戏均需网页 |
| web_host | 127.0.0.1 | 监听地址，手机直连或容器通常用 0.0.0.0 |
| web_port | 8765 | 独立于 AstrBot 管理面板 |
| web_public_url | 空 | 玩家可访问的 HTTP(S) 地址，支持路径前缀 |
| web_relay_url | 空 | 可选云服务器入口，例如 `https://play.example.com/play`；非空时替代 web_public_url，本地主动连接 |
| web_relay_key | 空 | 云端 relay.env 中的 PLAY_RELAY_KEY，独立于模型密钥 |
| save_days | 7 | 暂停游戏保留天数和邀请有效天数 |
| games | number,rps,story,gomoku,xiangqi | 网页开放的五种玩法，可按需勾选。已有配置可勾选“中国象棋”恢复入口 |
| provider_id | 空 | 留空跟随邀请会话模型 |
| model_voice | true | 规则结果由人格化模型接话，关闭则本地事实话术；故事和聊天仍使用模型 |
| web_game_voice_enabled | true | 在游戏页提供可随时开关的麦克风按钮 |
| web_voice_enabled | true | 开放独立语音对话页及 `/play_voice` 入口 |
| web_asr_provider_id | 空 | 两个语音入口使用的 ASR 模型，留空跟随原会话的 STT |
| web_tts_provider_id | 空 | 两个语音入口使用的 TTS 模型，留空跟随原会话的 TTS |
| comment_gap_seconds | 30 | 额外棋局感想的最短间隔；选着法已有接话就不再请求，直接聊天不受限制 |
| natural_play | true | 允许原聊天模型获取网页邀请，需要工具调用；不允许原聊天出招 |
| play_preferences | 空 | 游戏语气、故事和互动偏好 |
| auto_invite | true | 网页可用时向已选目标自然邀玩 |
| targets | [] | 群聊和私聊统一选择，无目标则不主动邀请 |
| idle_min_minutes / idle_max_minutes | 30 / 90 | 空闲多久考虑邀约 |
| target_gap_minutes | 240 | 同一目标邀请间隔 |
| daily_invites | 3 | 每天所有目标合计，0 不限 |
| active_start_hour / active_end_hour | 9 / 23 | 主机本地活动时段，相同代表全天 |
| invitation_minutes | 5 | 邀请无人接住时收起 |
| game_idle_minutes | 15 | 游戏无操作多久自动暂停 |
| number_upper / number_attempts | 30 / 6 | 猜数字规则 |
| rps_best_of | 3 | 1、3、5，先赢过半局 |
| story_rounds | 4 | 网页接龙轮数 |
| voice_timeout_seconds | 8 | 模型最长等待，超时使用本地接话 |
| send_timeout_seconds | 30 | 平台邀请发送等待 |
| interop_enabled | true | 自动联动可用拟人插件 |
| interop_gap_minutes | 10 | 主动行为的共享开口间隔 |
| link_daily_routine | true | 可选参考日常调查作息 |

旧 pause_minutes 无需手动删除，新版只使用 save_days。旧文字游戏和输入偏好不再生效，旧进行中对局保留为暂停状态，在网页继续。

网页不可用时不会主动邀玩或回退文字游戏，原聊天照常处理。/play 返回配置提示。手机打不开先检查公开 URL、监听地址、端口映射和防火墙；详见部署文档。

网页使用原会话人格与模型，聊天区和游戏区分开。用户可在原平台继续聊其他话题，或回小屋边玩边聊，互不抢输入。

棋类选着法和随口接话复用同一次模型请求；强制应手或模型未给接话时，才按间隔补充额外评论。正在聊天时取消旧的后台感想，避免重复接话。`model_voice=false` 时棋类由本地策略完成，游戏评论不请求模型，网页聊天和故事仍可正常使用。

网页模型请求只携带一份近期对话，过滤重复记录与传输元数据；普通聊天最多保留约 3600 字的网页历史，游戏接话约 1500 字，另带少量原聊天背景。当前用户消息、原人格不按此历史预算截断。棋盘以紧凑公开位置表示，去掉完整合法着法表和网页按钮结构；规则判定与候选着法仍在本地校验。节省量随人格、模型及对话长度变化。
