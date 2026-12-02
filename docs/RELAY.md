# 公网网页游戏部署

[返回插件首页](../README.md) · [中继安装与 HTTPS 配置](https://github.com/1972124398/astrbot-play-together-relay#readme)

在自己的电脑或内网服务器运行 AstrBot，在云服务器运行中继。浏览器访问云端 HTTPS 入口，AstrBot 主动向中继建立 WebSocket 连接，网页游戏、存档和模型调用由本地插件处理。

## 先检查插件版本

网页中继功能从「陪它玩」**0.8.0** 开始支持。目前本仓库 GitHub `main` 是 **0.3.4**，公开发行包也早于 0.8.0。已有兼容版本的用户可以按下文配置。通过本仓库新安装时，请先在[插件发行页](https://github.com/1972124398/astrbot_plugin_play_together/releases)确认可取得 0.8.0 或更新的兼容版本，再部署网页中继。聊天小游戏可以按[快速开始](../README.md#快速开始)单独使用。

## 配置顺序

1. 在云服务器安装 [AstrBot 陪它玩中继](https://github.com/1972124398/astrbot-play-together-relay)，配置 HTTPS 入口，记下 `relay.env` 中的 `PLAY_RELAY_KEY`。
2. 在运行 AstrBot 的电脑打开「插件 → 陪它玩 → 配置」，填写下表设置，保存并重载插件。
3. 从 AstrBot 所在电脑访问公网健康检查，例如 `https://play.example.com/health`，使用 `/play` 前缀时则访问 `https://play.example.com/play/health`。返回 `astrbot_connected: true` 表示连接已经建立。
4. 在聊天里说“来一局五子棋”，用手机打开完整的游戏邀请，确认能进入游戏。使用公网入口期间，请保持 AstrBot 在线。

| 插件设置 | 示例 | 用途 |
| --- | --- | --- |
| `web_enabled` | `true` | 启用网页游戏 |
| `web_host` | `127.0.0.1` | 让本地网页服务只监听回环地址 |
| `web_port` | `8765` | 本地网页服务端口，端口冲突时可修改 |
| `web_relay_url` | `https://play.example.com/play` | 填公网 HTTPS 入口，含反代前缀时保留前缀 |
| `web_relay_key` | 云端生成的 `PLAY_RELAY_KEY` | 用于连接中继的独立密钥 |

启用中继后，邀请链接使用 `web_relay_url` 作为公网入口。清空该字段并重载后，插件会恢复使用原来的局域网或直连配置。`web_relay_key` 与模型 API 密钥独立，请通过安全渠道传递。

如果找不到以上设置，先检查插件版本。如果公网健康检查能打开但显示 `astrbot_connected: false`，请核对 URL、密钥和 WebSocket 反代配置。[中继排查指引](https://github.com/1972124398/astrbot-play-together-relay#更新与排查)
