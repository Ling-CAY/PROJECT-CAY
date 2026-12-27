# 更新日志 / Changelog

## v4.0.2 · 2026-12-27

- **修复**：关键词命令 `/跨群记忆 <关键词>`、按人检索 `/跨群记忆 关于 <...>` 与模型工具 `search_cross_group_memory`
  现在都传入当前会话的 `is_private` / `current_group`，执行与自动注入一致的接收方策略
  （`privacy.private_as_target`、`groups.mode`）
- **修复**：命令 / 工具回调缺少会话上下文（无法判定私聊还是群聊）时安全拒绝，不再默认放行；
  工具只有 stream_id 时查 `chat_sessions` 判定会话类型
- **修复**：`_person_memories()` 调用 `_source_allowed()` 时补传 `now=now`（及 window/half_life/min_weight），
  `lookback_days` 回溯上限与记忆曲线衰减在按人检索中也生效

## v4.0.1 · 2026-12-27

- **修复**：按人检索 `_person_memories()` 现在与 `_search()` 共用同一套来源过滤 `_source_allowed()`：
  排除会话 `privacy.blocked_stream_ids`、屏蔽词 `muted_keywords`、媒体/引用占位
  （`_MEDIA_RE` / `file_ref:`）、私聊来源开关、群组范围、跳过命令/机器人消息，不会再绕过隐私边界
- **修复**：`/跨群记忆 忘掉 / 想起来` 修改全局屏蔽词仅限 `command.allowed_users` 白名单内的管理员；
  白名单为空时默认禁止修改（此前任意成员都可以改掉管理员设置的屏蔽词）
- **变更**：`command.allowed_users` 留空仅表示所有用户可检索，不再允许修改全局屏蔽词

## v4.0.0 · 2026-12-26

- 基于 3.9.0 重新出发（不含 3.10–3.12 的 QQ 空间功能）
- **新增** 记忆管理命令：`/跨群记忆 关于 <昵称/QQ>`、`/跨群记忆 忘掉 <关键词>`、`/跨群记忆 想起来 <关键词>`
- **新增** 相似记忆去重：bigram Jaccard ≥ 0.72 的近似片段只注入一次
- **新增** 智能触发 `memory.smart_trigger`（默认开）：只对提问/话题类消息检索
- **新增** 自定义同义词 `memory.extra_synonyms`（如 `["特技机=3D机"]`）
- **兼容** MaiBot 1.5.0：Context Item 使用 `SystemMessageItem`

## v3.12.0 · 2026-12-01

- **新增**：主动读取群友 QQ 空间（`qzone.auto_read_enabled`），无需命令触发
- **新增**：由 LLM 根据聊天内容决定是否值得读取（`qzone.llm_decide`，只回一个字，Token 消耗极低）
- **新增**：主动读取的冷却（`auto_read_cooldown`）、QQ 白名单（`auto_read_allowed_qqs`）、私聊开关（`auto_read_private`）
- 读到的空间动态会并入跨群记忆的系统提示，不会污染用户消息

## v3.11.0 · 2026-12-01

- **新增**：`/跨群记忆 空间` 读取所有好友的空间动态（聚合流）
- **新增**：`/跨群记忆 空间搜 关键词` 在好友动态里搜索
- **修复**：Maizone 自带的好友动态解析返回空（改为自研 HTML 解析：json5 解析响应 + bs4 提取正文与图片，过滤广告与头像）
- 动态显示昵称与 QQ，时间支持「N 天前」

## v3.10.1 · 2026-12-01

- **修复**：空间动态时间为 `YYYY-MM-DD HH:MM:SS` 字符串时无法显示相对时间

## v3.10.0 · 2026-12-01

- **新增**：接入 Maizone（麦麦空间），通过 `ctx.api.call` 读取指定 QQ 的空间动态
- **新增**：工具 `get_qzone_feeds`，模型可主动读取空间
- **新增**：可选把最新空间动态并入记忆提示（`qzone.include_in_memory`）
- **修复**：声明 `api.call` 与 `llm.embed` 能力（此前语义检索会因能力未授权而失败）

## v3.9.0 · 2026-11-06

- **适配** MaiBot 1.4.x（host 1.3.6 ~ 1.4.99，sdk 2.9.0 ~ 2.21.99）
- **新增**：`/跨群记忆` 命令白名单（`command.allowed_users`），只允许管理员/主人使用
- 补充 LICENSE、i18n、README

## v3.8.0 · 2026-11-06

- **新增**：向量语义检索可选开关（默认关闭），附 Token 消耗提示
- 移除 Ollama 依赖，向量化只走宿主 embedding 能力，失败自动退回关键词
- **优化**：语义结果降权保留，避免召回率下降

## v3.7.0 · 2026-11-04

- **修复**：记忆注入改为系统提示，不再改写用户消息（解决答非所问/错群感）
- **修复**：planner / replyer 双阶段都能拿到记忆
- **优化**：查询缓存、10 分钟去重、planner 精简注入、SQL 时间窗

## v3.6.0 及更早

- 跨群记忆检索、记忆曲线衰减、隐私开关、群白名单、`search_cross_group_memory` 工具
