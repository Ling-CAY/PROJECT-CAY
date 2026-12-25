## 跨群记忆 v4.0.0

基于 **3.9.0** 的轻量路线（默认零 Token、只读本地关键词检索）。

### 新增

- **记忆管理命令**
  - `/跨群记忆 关于 <昵称或QQ>` —— 看某人在其他群说过什么（按人聚合）
  - `/跨群记忆 忘掉 <关键词>` —— 以后不再检索包含这个词的记忆
  - `/跨群记忆 想起来 <关键词>` —— 取消屏蔽
- **相似记忆去重**：bigram Jaccard ≥ 0.72 的近似片段只注入一次，同一话题不反复说
- **智能触发** `memory.smart_trigger`（默认开）：只对提问 / 话题类消息检索，省 CPU、少噪声；关闭 = 每条消息都检索
- **自定义同义词** `memory.extra_synonyms`：如 `["特技机=3D机", "电机=马达"]`
- **MaiBot 1.5.0 兼容**：Context Item 使用 `SystemMessageItem`

### 配置示例

```toml
[memory]
smart_trigger = true
extra_synonyms = ["特技机=3D机"]
```

完整变更见 [CHANGELOG](https://github.com/Ling-CAY/PROJECT-CAY/blob/main/CHANGELOG.md)