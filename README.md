# CAYRememberYou（跨群记忆）

> **默认不消耗 Token**：纯本地关键词检索（只读 MaiBot 自己的 SQLite）。
> 向量语义是**可选开关**，只有你手动打开后才会产生 embedding 费用。

让麦麦记得你在**别的群**说过什么，并在合适的时机自然提起。

## 安装

**方式一：插件市场（推荐）**

MaiBot WebUI → 插件 → 插件市场 → 搜索「跨群记忆」→ 安装 → 启用 → 重启。

**方式二：手动安装**

把本仓库内容放进 `数据目录/plugins/CAYRememberYou/`，重启 MaiBot。

> `config.toml` 由 Runner 根据 `PluginConfigBase` 自动生成，**不要手动放在插件目录里**。


## QQ 空间动态（v3.10.0+，可选）

通过 **Maizone（麦麦空间）** 插件读取 QQ 空间说说。

```toml
[qzone]
enabled = false          # 打开后才调用 Maizone
target_qq = ""           # 默认读取的 QQ；留空则命令里指定
num = 5                  # 一次读几条
cache_ttl = 600          # 缓存秒数
include_in_memory = false # 是否把最新一条并入跨群记忆提示
```

### 主动读取（v3.12.0+）

```toml
[qzone]
auto_read_enabled = false      # 是否主动读取群友空间（不用命令）
llm_decide = false             # 由 LLM 根据聊天内容决定是否读（会多一次小模型调用）
auto_read_cooldown = 900       # 同一人两次读取的最小间隔（秒）
auto_read_allowed_qqs = []     # 只读这些 QQ；留空=所有群友
auto_read_private = false      # 私聊是否也读
```

开启 `auto_read_enabled` 后：群友发言 →（可选）LLM 判断值不值得读 → 读他的空间前 2 条 → 拼进记忆提示。

用法：

```
/跨群记忆 空间              # 所有好友的最新动态
/跨群记忆 空间 123456789    # 指定 QQ 的空间动态
/跨群记忆 空间搜 关键词      # 在好友动态里搜索
```

```
/跨群记忆 空间 123456789      # 读指定 QQ 的空间动态
/跨群记忆 空间               # 用配置里的默认 QQ
```

模型也能通过工具 `get_qzone_feeds` 主动读取。

> 要求：已安装并登录 `internetsb.maizone`，且它拿到了空间 cookie。

## 命令权限（v3.9.0+）

`/跨群记忆` 默认所有人都能用。要限制成**只有主人/管理员**可用，配置白名单：

```toml
[command]
allowed_users = ["1504935902", "123456789"]   # 你的 QQ 号，逗号分隔
```

- 留空 → 所有人可用（默认，向后兼容）
- 填写后 → 只有名单内的 QQ 能检索，其他人回复"这个命令仅限管理员使用"

MaiBot 1.4+ 还支持在 **WebUI 的命令权限**里按用户/聊天单独授权，可与本配置叠加使用。
## 功能

- **自动注入**：每条消息按内容检索其他群的相关片段，作为系统提示注入（不改你的原话）
- **记忆曲线**：默认按半衰期衰减（越久远越模糊），也可切到固定时间窗
- **模型工具** `search_cross_group_memory`：麦麦可以主动检索
- **命令** `/跨群记忆 <关键词>`、`/跨群记忆 统计`
- **隐私**：私聊是否作为来源、按群黑白名单、昵称打码
- **零侵入**：只读数据库，不建表、不写库

## 两套检索

| 模式 | 成本 | 能力 |
|---|---|---|
| 关键词（默认） | **0 Token** | 字面匹配 + 中文近义词扩展 + 子串模糊 + 时间衰减 |
| 向量语义（可选） | 每次检索 1 次 embedding | 同义、近义表达也能召回 |

## 配置要点

```toml
[memory]
inject_enabled = true
decay_mode = "记忆曲线 / Curve"
lookback_days = 30
min_score = 0.18

[semantic]
enabled = false          # 打开后才有 embedding 消耗
rerank_limit = 20        # 只重排 Top N，越小越省
min_similarity = 0.35
```

## 兼容性

- MaiBot 1.3.6 ~ 1.4.99（已在 1.4.x 上适配）
- 纯 Python 标准库，无第三方依赖

## 许可

MIT