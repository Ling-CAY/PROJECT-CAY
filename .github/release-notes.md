## 跨群记忆 v4.0.2

隐私修复版本：修复接收方访问策略（私聊 / 群组范围）在关键词命令、按人检索与模型工具入口未生效的问题。

### 修复

- **接收方策略全覆盖**：`/跨群记忆 <关键词>`、`/跨群记忆 关于 <昵称或QQ>`、模型工具 `search_cross_group_memory` 现在都会带上当前会话的 `is_private` / `current_group`，与自动注入走同一套接收方检查：
  - `privacy.private_as_target = false` 时，私聊里这些入口不再能读出记忆
  - `groups.mode` 为 none / whitelist / blacklist 时，不在允许范围内的群不能通过命令或工具绕过
- **安全默认**：命令 / 工具回调缺少会话字段、无法判定当前会话时直接拒绝检索（不再默认放行）。
  工具只带 stream_id 时，会查 `chat_sessions` 判断该会话是群聊还是私聊。
- **按人检索补齐时间过滤**：`_person_memories()` 现在会把 `now` 传给 `_source_allowed()`，
  `lookback_days` 回溯上限与记忆曲线衰减在按人检索里同样生效。

完整变更见 [CHANGELOG](https://github.com/Ling-CAY/PROJECT-CAY/blob/main/CHANGELOG.md)
