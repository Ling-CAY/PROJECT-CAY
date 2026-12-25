"""CAYRememberYou —— 跨群记忆插件（MaiBot 1.3+ / maibot_sdk v2）

做什么：
    把「别的群聊过什么」变成麦麦的记忆。三个入口：
    1. 钩子 chat.receive.before_process：每条入站消息，按内容检索其他群的相关片段，
       以文本段形式追加到消息里（模型直接能看到）；
    2. 工具 search_cross_group_memory：模型可以主动去查；
    3. 命令 /跨群记忆 <关键词> 与 /跨群记忆 统计。

数据来源：
    直接只读 MaiBot 自己的 SQLite（mai_messages / 旧版 messages），
    不新建表、不写库、不依赖 ORM 类，所以跨版本不会因为模型改名而崩。
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Literal, Optional, Tuple

from pydantic import field_validator

from maibot_sdk import Command, Field, HookHandler, MaiBotPlugin, PluginConfigBase, Tool
from maibot_sdk.types import ErrorPolicy, HookMode, HookOrder, ToolParameterInfo, ToolParamType

PLUGIN_VERSION = "3.12.1"


# ---------------------------------------------------------------- 配置模型 ----


class PluginSection(PluginConfigBase):
    """插件基础配置 / Plugin basics."""

    __ui_label__ = "插件 / Plugin"
    __ui_order__ = 0

    enabled: bool = Field(
        default=True,
        description="是否启用跨群记忆 / Enable cross-group memory",
        json_schema_extra={"label": "启用插件 / Enabled"},
    )
    config_version: str = Field(
        default=PLUGIN_VERSION,
        description="配置版本号，改结构时递增 / Config schema version",
        json_schema_extra={"label": "配置版本 / Config version"},
    )


class MemorySection(PluginConfigBase):
    """检索与注入参数 / Retrieval and injection."""

    __ui_label__ = "记忆检索 / Memory retrieval"
    __ui_order__ = 10

    inject_enabled: bool = Field(
        default=True,
        description="每条入站消息自动检索其他群的相关片段 / Auto-inject related snippets from other chats",
        json_schema_extra={"label": "自动注入 / Auto inject"},
    )
    decay_mode: Literal["记忆曲线 / Curve", "固定窗口 / Window"] = Field(
        default="记忆曲线 / Curve",
        description="window=固定时间窗，超过即忘；curve=拟人记忆曲线，越久远越模糊 / "
        "window=fixed cutoff; curve=human-like forgetting curve",
        json_schema_extra={"label": "回溯方式 / Recall mode"},
    )

    @field_validator("decay_mode", mode="before")
    @classmethod
    def _coerce_decay_mode(cls, value: Any) -> Any:
        """兼容旧配置里的 window / curve。"""
        if isinstance(value, str):
            return "固定窗口 / Window" if _norm_decay(value) == "window" else "记忆曲线 / Curve"
        return value
    lookback_days: int = Field(
        default=30,
        ge=1,
        le=365,
        description="固定窗口=只看最近多少天；记忆曲线=最长回溯上限 / "
        "window mode: days to look back; curve mode: hard upper bound",
        json_schema_extra={"label": "回溯天数 / Lookback days"},
    )
    half_life_days: float = Field(
        default=7.0,
        ge=0.5,
        le=365.0,
        description="记忆曲线半衰期：每过这么多天权重减半 / Half-life: weight halves every N days",
        json_schema_extra={"label": "记忆半衰期(天) / Half-life (days)"},
    )
    min_decay_weight: float = Field(
        default=0.05,
        ge=0.0,
        le=1.0,
        description="记忆曲线遗忘下限，低于该值视为想不起来 / Forget floor: below this weight a memory is dropped",
        json_schema_extra={"label": "遗忘下限 / Forget floor"},
    )
    scan_limit: int = Field(
        default=2000,
        ge=100,
        le=5000,
        description="每次扫描最近多少条消息，越大越慢 / Recent messages scanned per query",
        json_schema_extra={"label": "扫描条数 / Scan limit"},
    )
    max_snippets: int = Field(
        default=4,
        ge=1,
        le=10,
        description="最多注入几条记忆 / Max snippets injected",
        json_schema_extra={"label": "最多条数 / Max snippets"},
    )
    min_score: float = Field(
        default=0.18,
        ge=0.0,
        le=1.0,
        description="相关度阈值，越高越严格 / Relevance threshold, higher is stricter",
        json_schema_extra={"label": "相关度阈值 / Min score"},
    )
    min_message_chars: int = Field(
        default=6,
        ge=2,
        le=100,
        description="忽略短于该长度的消息 / Ignore messages shorter than this",
        json_schema_extra={"label": "最短消息长度 / Min message length"},
    )
    max_chars_per_message: int = Field(
        default=120,
        ge=20,
        le=400,
        description="单条记忆的截断长度 / Truncate each snippet to this length",
        json_schema_extra={"label": "单条截断长度 / Max chars per snippet"},
    )
    skip_bot_messages: bool = Field(
        default=True,
        description="忽略机器人自己的发言 / Ignore the bot's own messages",
        json_schema_extra={"label": "跳过机器人发言 / Skip bot messages"},
    )
    skip_commands: bool = Field(
        default=True,
        description="忽略命令消息 / Ignore command messages",
        json_schema_extra={"label": "跳过命令消息 / Skip commands"},
    )


class PrivacySection(PluginConfigBase):
    """隐私保护 / Privacy."""

    __ui_label__ = "隐私 / Privacy"
    __ui_order__ = 20

    private_as_source: bool = Field(
        default=False,
        description="私聊内容是否可被检索并外传 / Allow private chats to be used as memory",
        json_schema_extra={"label": "私聊内容可被检索 / Private as source"},
    )
    private_as_target: bool = Field(
        default=True,
        description="私聊里是否显示跨群记忆 / Show cross-group memory inside private chats",
        json_schema_extra={"label": "私聊可接收记忆 / Private as target"},
    )
    mask_nicknames: bool = Field(
        default=False,
        description="注入时隐去发言人昵称 / Hide sender nicknames in snippets",
        json_schema_extra={"label": "隐藏昵称 / Mask nicknames"},
    )
    blocked_stream_ids: list[str] = Field(
        default_factory=list,
        description="完全不参与的会话 ID，一行一个 / Chat ids excluded entirely",
        json_schema_extra={"label": "排除的会话 / Blocked chats"},
    )


class GroupsSection(PluginConfigBase):
    """群组访问控制 / Group access control."""

    __ui_label__ = "群组范围 / Groups"
    __ui_order__ = 25

    mode: Literal["全部群 / All", "全部禁止 / None", "仅白名单 / Whitelist", "除黑名单外 / Blacklist"] = Field(
        default="全部群 / All",
        description="all=全部群参与；none=全禁；whitelist=仅名单；blacklist=除名单外 / "
        "all, none, whitelist, blacklist",
        json_schema_extra={"label": "群组模式 / Group mode"},
    )

    @field_validator("mode", mode="before")
    @classmethod
    def _coerce_mode(cls, value: Any) -> Any:
        """兼容旧配置里的 all / none / whitelist / blacklist。"""
        if isinstance(value, str):
            norm = _norm_group_mode(value)
            return {
                "none": "全部禁止 / None",
                "whitelist": "仅白名单 / Whitelist",
                "blacklist": "除黑名单外 / Blacklist",
            }.get(norm, "全部群 / All")
        return value
    group_ids: list[str] = Field(
        default_factory=list,
        description="名单：群号或群名，一行一个 / Group ids or names, one per line",
        json_schema_extra={"label": "群号/群名名单 / Group list"},
    )


class CommandSection(PluginConfigBase):
    """命令开关 / Commands."""

    __ui_label__ = "命令 / Commands"
    __ui_order__ = 30

    enabled: bool = Field(
        default=True,
        description="启用 /跨群记忆 命令 / Enable the /跨群记忆 command",
        json_schema_extra={"label": "启用命令 / Enable command"},
    )
    allowed_users: List[str] = Field(
        default_factory=list,
        description=(
            "允许使用 /跨群记忆 的 QQ 号，逗号分隔（主人 / 管理员）。"
            "留空表示所有人都能用；填写后仅名单内的用户可用。"
            "MaiBot 1.4+ 也可在 WebUI 的命令权限中按用户/聊天单独限制。"
        ),
        json_schema_extra={
            "label": "命令白名单（QQ号，逗号分隔）",
            "placeholder": "1504935902,123456789",
        },
    )


class SemanticSection(PluginConfigBase):
    """向量语义检索（可选）。"""

    __ui_label__ = "语义向量 / Semantic"
    __ui_order__ = 50

    enabled: bool = Field(
        default=False,
        description=(
            "是否连接记忆向量库做语义检索。⚠ 开启后每次检索会多一次 embedding 请求，"
            "Token 与额度消耗随之增长（首次建缓存时更明显）；关闭则只用关键词匹配，零额外开销。"
        ),
        json_schema_extra={"label": "启用向量语义（会增加 Token 消耗）"},
    )
    rerank_limit: int = Field(
        default=20, ge=4, le=100,
        description="只对关键词召回的 Top N 条做向量重排，控制成本",
        json_schema_extra={"label": "重排条数（越小越省）"},
    )
    min_similarity: float = Field(
        default=0.35, ge=0.0, le=1.0,
        description="余弦相似度阈值，低于它不采用",
        json_schema_extra={"label": "相似度阈值"},
    )


class QzoneSection(PluginConfigBase):
    """QQ 空间动态（通过 Maizone / 麦麦空间）。"""

    __ui_label__ = "QQ 空间 / QZone"
    __ui_order__ = 60

    enabled: bool = Field(
        default=False,
        description=(
            "通过 Maizone（麦麦空间）插件读取 QQ 空间动态。需要先安装并登录 internetsb.maizone，"
            "否则调用会返回失败。"
        ),
        json_schema_extra={"label": "启用 QQ 空间读取"},
    )
    target_qq: str = Field(
        default="",
        description="默认读取哪个 QQ 的空间动态；留空则每次需在命令里指定号码",
        json_schema_extra={"label": "默认空间 QQ（可留空）", "placeholder": "123456789"},
    )
    num: int = Field(
        default=5, ge=1, le=20,
        description="一次读取多少条动态",
        json_schema_extra={"label": "读取条数"},
    )
    friends_num: int = Field(
        default=10, ge=1, le=30,
        description="读取所有好友的最新动态条数（/跨群记忆 空间 不带号码时使用）",
        json_schema_extra={"label": "好友动态条数"},
    )
    auto_read_enabled: bool = Field(
        default=False,
        description="无需命令，自动根据群聊内容去读群友的空间动态（仍受冷却与名单限制）",
        json_schema_extra={"label": "主动读取群友空间"},
    )
    llm_decide: bool = Field(
        default=False,
        description=(
            "由 LLM 根据聊天内容判断是否值得去读这个人空间（会多一次小模型调用，产生少量 Token）；"
            "关闭时按冷却时间直接读取"
        ),
        json_schema_extra={"label": "由 LLM 决定是否读取"},
    )
    auto_read_cooldown: int = Field(
        default=900, ge=60, le=86400,
        description="同一个人两次主动读取之间的最小间隔（秒）",
        json_schema_extra={"label": "主动读取冷却（秒）"},
    )
    auto_read_allowed_qqs: List[str] = Field(
        default_factory=list,
        description="只主动读取这些 QQ 的空间；留空表示所有群友都允许",
        json_schema_extra={"label": "允许主动读取的 QQ", "placeholder": "123456789,987654321"},
    )
    auto_read_private: bool = Field(
        default=False,
        description="私聊时是否也主动读取对方空间",
        json_schema_extra={"label": "私聊也读取"},
    )
    cache_ttl: int = Field(
        default=600, ge=0, le=86400,
        description="结果缓存秒数，避免频繁请求空间（0 = 不缓存）",
        json_schema_extra={"label": "缓存秒数"},
    )
    include_in_memory: bool = Field(
        default=False,
        description="是否把最新一条空间动态一起拼进跨群记忆的提示里",
        json_schema_extra={"label": "并入记忆提示"},
    )


class CAYConfig(PluginConfigBase):
    """完整配置 / Full config."""

    plugin: PluginSection = Field(default_factory=PluginSection)
    memory: MemorySection = Field(default_factory=MemorySection)
    privacy: PrivacySection = Field(default_factory=PrivacySection)
    groups: GroupsSection = Field(default_factory=GroupsSection)
    command: CommandSection = Field(default_factory=CommandSection)
    semantic: SemanticSection = Field(default_factory=SemanticSection)
    qzone: QzoneSection = Field(default_factory=QzoneSection)


# `from __future__ import annotations` 会把注解变成字符串，pydantic 需要在
# 所有模型类都定义完之后重建一次，否则会报 "not fully defined"。
for _model in (PluginSection, MemorySection, PrivacySection, GroupsSection, CommandSection, SemanticSection, QzoneSection, CAYConfig):
    _model.model_rebuild()

# ---------------------------------------------------------------- 文本工具 ----

_SEGMENT_RE = re.compile(r"[\s，。！？、,.!?;；:：~～…\-—\[\]()（）<>《》\"'“”‘’]+")
_REPLY_RE = re.compile(r"^\[回复<[^\]]*>.*?说[：:]\s*")
_REPLY2_RE = re.compile(r"^\[回复<[^\]]*>[：:]\s*")
_MENTION_RE = re.compile(r"^(?:@<[^>]*>|@\S+)\s*")
_URL_RE = re.compile(r"https?://\S+")
_MEDIA_RE = re.compile(r"^\[(表情包|图片|文件|动图|语音|视频|红包|转账|卡片|分享)")
_SCRIPT_RE = re.compile(r"[a-zA-Z0-9]+|[\u4e00-\u9fff]+")

_STOPWORDS = (
    "哪个好", "哪个", "哪些", "什么", "怎么", "怎样", "为什么", "是不是", "要不要", "有没有",
    "这个", "那个", "这些", "那些", "这样", "那样", "这里", "那里", "现在", "今天", "昨天",
    "明天", "刚才", "就是", "不是", "还是", "但是", "可是", "所以", "因为", "如果", "虽然",
    "而且", "然后", "已经", "可以", "真的", "一下", "一点", "有点", "非常", "特别", "比较",
    "应该", "可能", "知道", "觉得", "我们", "你们", "他们", "自己", "大家", "东西", "事情",
    "问题", "时候", "地方", "样子", "感觉", "请问", "帮忙", "帮我", "怎么选", "咋办",
)


def _clean(text: Any) -> str:
    """去掉引用前缀、@ 提及、链接，合并空白。"""
    value = str(text or "")
    value = _REPLY_RE.sub("", value)
    value = _REPLY2_RE.sub("", value)
    value = _MENTION_RE.sub("", value)
    marker = value.find("【转发消息】")
    if marker > 0:
        value = value[:marker]
    value = _URL_RE.sub(" ", value)
    return " ".join(value.replace("\r", " ").replace("\n", " ").split())


# 中文近义词组：命中任一个就带上同组其它词（弱权重），提升语义召回
_SYNONYM_GROUPS = [
    {"飞机", "飞机模型", "航模", "机", "飞行器"},
    {"电机", "马达", "驱动电机"},
    {"电池", "电芯", "锂电", "锂聚合物"},
    {"螺旋桨", "桨", "桨叶"},
    {"遥控", "摇控", "RC"},
    {"机翼", "翼", "翼面"},
    {"机身", "机体"},
    {"尾翼", "垂尾", "平尾", "尾轮"},
    {"起落架", "轮", "轮子"},
    {"3D", "三维", "3d"},
    {"陀螺仪", "陀螺", "飞控"},
    {"舵机", "伺服"},
    {"焊接", "焊", "锡焊"},
    {"碳纤维", "碳板", "碳管"},
    {"摔机", "坠机", "炸机"},
    {"重量", "减重", "轻量化"},
]

_SYNONYM_MAP: dict[str, set[str]] = {}
for _group in _SYNONYM_GROUPS:
    for _word in _group:
        _SYNONYM_MAP.setdefault(_word.lower(), set()).update(_group)


def _content_terms(query: str) -> set[str]:
    """剔除口语停用词后按中英文切分取词，避免跨字界产生垃圾词。"""
    text = str(query or "")
    for word in sorted(_STOPWORDS, key=len, reverse=True):
        text = text.replace(word, " ")
    terms: set[str] = set()
    for chunk in _SEGMENT_RE.split(text):
        for run in _SCRIPT_RE.findall(chunk):
            run = run.lower()
            if len(run) < 2:
                continue
            if run.isascii():
                terms.add(run)
                continue
            for size in (2, 3, 4):
                if len(run) < size:
                    break
                for start in range(len(run) - size + 1):
                    terms.add(run[start : start + size])
    return terms


def _age_text(ts: Any) -> str:
    """把纪元秒或 "YYYY-MM-DD HH:MM:SS" 字符串转成「N 天前」。"""

    if not ts:
        return ""
    try:
        if isinstance(ts, (int, float)) or str(ts).isdigit():
            return _fmt_age(float(ts))
        text = str(ts).strip()
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d"):
            try:
                dt = datetime.strptime(text, fmt)
                return _fmt_age(dt.timestamp())
            except ValueError:
                continue
    except Exception:  # noqa: BLE001
        return ""
    return ""


def _fmt_age(ts: float) -> str:
    delta = max(0.0, time.time() - ts) if ts else 0.0
    if delta < 3600:
        return f"{int(delta // 60)} 分钟前"
    if delta < 86400:
        return f"{int(delta // 3600)} 小时前"
    return f"{int(delta // 86400)} 天前"


# ---------------------------------------------------------------- 数据读取 ----


def _db_candidates() -> List[Path]:
    paths: List[Path] = []
    env = os.environ.get("CAY_REMEMBER_DB")
    if env:
        paths.append(Path(env))
    try:
        paths.append(Path.cwd() / "data" / "MaiBot.db")
    except Exception:  # noqa: BLE001
        pass
    try:
        paths.append(Path(__file__).resolve().parents[2] / "data" / "MaiBot.db")
    except Exception:  # noqa: BLE001
        pass
    try:
        appdata = os.environ.get("APPDATA")
        if appdata:
            root = Path(appdata) / "MaiBotOneKeyDesktop"
            if root.is_dir():
                for child in root.iterdir():
                    candidate = child / "modules" / "MaiBot" / "data" / "MaiBot.db"
                    if candidate.is_file():
                        paths.append(candidate)
    except Exception:  # noqa: BLE001
        pass
    seen: set[str] = set()
    unique: List[Path] = []
    for p in paths:
        key = str(p)
        if key not in seen:
            seen.add(key)
            unique.append(p)
    return unique


def _find_db_path() -> Optional[Path]:
    for p in _db_candidates():
        try:
            if p.is_file():
                return p
        except OSError:
            continue
    return None


def _parse_ts(value: Any) -> float:
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value or "").strip()
    if not text:
        return 0.0
    try:
        return float(text)
    except ValueError:
        pass
    for fmt in ("%Y-%m-%d %H:%M:%S.%f", "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S.%f", "%Y-%m-%dT%H:%M:%S"):
        try:
            return datetime.strptime(text[:26], fmt).timestamp()
        except ValueError:
            continue
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp()
    except Exception:  # noqa: BLE001
        return 0.0


def _first(row: Dict[str, Any], keys: Tuple[str, ...], default: Any = None) -> Any:
    for key in keys:
        value = row.get(key)
        if value not in (None, ""):
            return value
    return default


def _read_rows(limit: int, since: float = 0.0) -> List[Dict[str, Any]]:
    db_path = _find_db_path()
    if not db_path:
        raise FileNotFoundError("没有找到 MaiBot.db")
    con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=5)
    try:
        con.row_factory = sqlite3.Row
        tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        params: List[Any] = []
        if "mai_messages" in tables:
            sql = "SELECT * FROM mai_messages"
            col = "timestamp"
        elif "messages" in tables:
            sql = "SELECT * FROM messages"
            col = "time"
        else:
            raise RuntimeError("数据库里没有消息表")
        numeric = False
        for r in con.execute(f"PRAGMA table_info({sql.split()[3]})"):
            if str(r[1]) == col:
                numeric = "INT" in str(r[2]).upper() or "REAL" in str(r[2]).upper() or "NUM" in str(r[2]).upper()
                break
        if since and since > 0 and numeric:
            sql += f" WHERE {col} >= ?"
            params.append(float(since))
        sql += f" ORDER BY {col} DESC LIMIT ?"
        params.append(int(limit))
        return [dict(r) for r in con.execute(sql, tuple(params))]
    finally:
        con.close()


def _normalize_row(row: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "chat_id": str(_first(row, ("chat_id", "session_id", "group_id"), "") or "").strip(),
        "text": str(_first(row, ("processed_plain_text", "plain_text", "raw_content", "content"), "") or "").strip(),
        "time": _parse_ts(_first(row, ("time", "timestamp", "received_at", "created_at"), 0)),
        "user_id": str(_first(row, ("user_id", "account_id"), "") or "").strip(),
        "user": str(_first(row, ("user_cardname", "user_nickname", "sender_name", "nickname"), "") or "").strip(),
        "group": str(_first(row, ("chat_info_group_name", "group_name"), "") or "").strip(),
        "is_command": bool(_first(row, ("is_command",), False)),
        "group_id": str(_first(row, ("group_id", "chat_info_group_id"), "") or "").strip(),
        "is_private": _first(row, ("group_id", "chat_info_group_id"), None) in (None, "")
        and _first(row, ("group_name", "chat_info_group_name"), None) in (None, ""),
    }


def _norm_decay(value: Any) -> str:
    """把双语选项或旧值统一成 window / curve。"""
    text = str(value or "").strip().lower()
    if "window" in text or "固定" in text:
        return "window"
    return "curve"


def _norm_group_mode(value: Any) -> str:
    """把双语选项或旧值统一成 all / none / whitelist / blacklist。"""
    text = str(value or "").strip().lower()
    if "whitelist" in text or "白名单" in text:
        return "whitelist"
    if "blacklist" in text or "黑名单" in text:
        return "blacklist"
    if "none" in text or "禁止" in text:
        return "none"
    return "all"


def _group_allowed(group_id: str, group_name: str, cfg: Any) -> bool:
    """按 all / none / whitelist / blacklist 判断某个群是否参与记忆。"""
    mode = _norm_group_mode(getattr(cfg.groups, "mode", "all"))
    if mode == "all":
        return True
    if mode == "none":
        return False
    rules = {str(x).strip() for x in (getattr(cfg.groups, "group_ids", []) or []) if str(x).strip()}
    if not rules:
        return mode == "blacklist"
    keys = {str(group_id or "").strip(), str(group_name or "").strip()} - {""}
    hit = bool(keys & rules)
    return hit if mode == "whitelist" else not hit


def _rank(
    query: str, candidates: List[Tuple[Dict[str, Any], str]], min_score: float
) -> List[Tuple[float, Dict[str, Any]]]:
    import math

    terms = _content_terms(query)
    if not terms or not candidates:
        return []

    # 语义扩展：同义词组带来弱权重候选词
    expanded: dict[str, float] = {t: 1.0 for t in terms}
    for term in terms:
        for synonym in _SYNONYM_MAP.get(term.lower(), ()):
            key = synonym.lower()
            if key not in expanded:
                expanded[key] = 0.6

    total = max(1, len(candidates))
    lowered = [(row, text.lower()) for row, text in candidates]

    df = {t: 0 for t in expanded}
    for _row, text in lowered:
        for term in expanded:
            if term in text:
                df[term] += 1

    active = {t for t in expanded if df[t] > 0}
    if not active:
        return []

    weight = {
        t: (math.log((total + 1) / (df[t] + 1)) + 0.05) * len(t) * expanded[t]
        for t in active
    }
    total_weight = sum(weight.values()) or 1.0

    ranked: List[Tuple[float, Dict[str, Any]]] = []
    for row, text in lowered:
        hit = [t for t in active if t in text]
        # 子串模糊：三字以上的词只命中前两字（如「垂尾」vs「垂直尾翼」）算半分
        fuzzy = 0.0
        if len(hit) < len(active):
            for term in active:
                if term in hit or len(term) < 3:
                    continue
                head = term[:2]
                if head and head in text:
                    fuzzy += weight[term] * 0.5
        if not hit and fuzzy <= 0:
            continue
        score = (sum(weight[t] for t in hit) + fuzzy) / total_weight
        if score < min_score:
            continue
        ranked.append((score, row))
    return ranked


# ------------------------------------------------------------------ 插件 ----


class CAYRememberYou(MaiBotPlugin):
    """跨群记忆插件。"""

    config_model = CAYConfig

    def __init__(self) -> None:
        super().__init__()
        self._search_cache: Dict[str, Any] = {}
        self._injected_at: Dict[str, float] = {}
        self._bot_account = ""
        self._pending: Dict[str, Tuple[str, float]] = {}
        self._qzone_cache: Dict[str, Tuple[float, List[Dict[str, Any]]]] = {}
        self._auto_read_at: Dict[str, float] = {}

    # ------------------------------------------------------------ 生命周期 --
    async def on_load(self) -> None:
        db = _find_db_path()
        self.ctx.logger.info(
            "跨群记忆已加载 v%s；数据库: %s", PLUGIN_VERSION, db if db else "未找到（仅工具/命令可用）"
        )

    async def on_config_update(self, scope: str, config_data: dict[str, object], version: str) -> None:
        del config_data, version
        self.ctx.logger.info("跨群记忆配置已更新（scope=%s）", scope)

    async def on_unload(self) -> None:
        """插件卸载：无持久化状态，仅记录日志。"""
        self.ctx.logger.info("跨群记忆已卸载")

    # ---------------------------------------------------------------- 检索 --
    # ------------------------------------------------------- 向量语义（可选）--
    async def _embed(self, texts: List[str]) -> List[List[float]]:
        """用 MaiBot 的 embedding 任务取向量（会产生 embedding 消耗）。"""

        if not texts:
            return []
        fn = getattr(self.ctx.llm, "embed", None)
        if fn is None:
            return []
        try:
            result = await fn(texts=list(texts))
            vectors = self._vectors_from(result)
            if len(vectors) == len(texts):
                return vectors
        except Exception as exc:  # noqa: BLE001
            self.ctx.logger.warning("[跨群记忆] embedding 失败，退回纯关键词: %s", exc)
        return []

    @staticmethod
    def _vectors_from(result: Any) -> List[List[float]]:
        """从多种返回结构里取出向量列表。"""

        if isinstance(result, dict):
            for key in ("embeddings", "vectors", "data", "results", "embedding"):
                value = result.get(key)
                if isinstance(value, list):
                    if value and isinstance(value[0], dict):
                        return [list(x.get("embedding") or []) for x in value]
                    if value and isinstance(value[0], (int, float)):
                        return [list(value)]
                    return [list(x) for x in value if isinstance(x, list)]
        if isinstance(result, list):
            return [list(x) for x in result if isinstance(x, list)]
        return []

    @staticmethod
    def _cosine(a: List[float], b: List[float]) -> float:
        if not a or not b or len(a) != len(b):
            return 0.0
        dot = sum(x * y for x, y in zip(a, b))
        na = sum(x * x for x in a) ** 0.5
        nb = sum(y * y for y in b) ** 0.5
        return dot / (na * nb) if na and nb else 0.0

    async def _semantic_rerank(self, query: str, ranked: List[Tuple[float, Dict[str, Any]]]) -> List[Tuple[float, Dict[str, Any]]]:
        """对关键词召回的前 N 条做向量重排，语义相近但字面不同的也能提上来。"""

        cfg = self.config.semantic
        if not cfg.enabled or not ranked:
            return ranked
        limit = max(4, min(int(cfg.rerank_limit), len(ranked)))
        head = ranked[:limit]
        tail = ranked[limit:]
        texts = [str(row.get("text") or "") for _s, row in head]
        vectors = await self._embed([query] + texts)
        if len(vectors) != len(texts) + 1:
            return ranked
        qv = vectors[0]
        blended: List[Tuple[float, Dict[str, Any]]] = []
        dropped: List[Tuple[float, Dict[str, Any]]] = []
        for (score, row), vec in zip(head, vectors[1:]):
            sim = self._cosine(qv, vec)
            if sim < float(cfg.min_similarity):
                # 语义不相关也不直接丢，降权保留，避免召回率下降
                dropped.append((float(score) * 0.5, row))
                continue
            blended.append((0.5 * float(score) + 0.5 * float(sim), row))
        blended.sort(key=lambda item: -item[0])
        dropped.sort(key=lambda item: -item[0])
        return blended + dropped + tail

    async def _search(
        self,
        query: str,
        current_chat_id: str = "",
        limit: int | None = None,
        is_private: bool = False,
        current_group: str = "",
    ) -> List[Dict[str, Any]]:
        cfg = self.config
        privacy = cfg.privacy
        if is_private and not privacy.private_as_target:
            return []
        if (not is_private) and current_group and not _group_allowed(current_group, current_group, cfg):
            return []
        query = _clean(query)
        if len(query) < 2:
            return []

        scan_limit = min(int(limit or cfg.memory.scan_limit), 5000)
        now = time.time()
        cache_key = f"{current_chat_id}|{int(is_private)}|{query[:80]}"
        cache_hit = self._search_cache.get(cache_key)
        if cache_hit and now - cache_hit[0] < 60:
            return list(cache_hit[1])
        window_mode = _norm_decay(cfg.memory.decay_mode) == "window"
        lookback_seconds = float(cfg.memory.lookback_days) * 86400
        since = now - lookback_seconds
        half_life = max(0.5, float(cfg.memory.half_life_days)) * 86400
        min_weight = float(cfg.memory.min_decay_weight)

        try:
            rows = [_normalize_row(r) for r in _read_rows(scan_limit, since)]
        except Exception as exc:  # noqa: BLE001
            self.ctx.logger.warning("跨群记忆读取数据库失败: %s", exc)
            return []

        candidates: List[Tuple[Dict[str, Any], str]] = []
        for row in rows:
            text = _clean(row["text"])
            if len(text) < int(cfg.memory.min_message_chars):
                continue
            if _MEDIA_RE.match(text) or "file_ref:" in text:
                continue
            if row["time"]:
                age = now - row["time"]
                if age > lookback_seconds:
                    continue
                if (not window_mode) and min_weight > 0:
                    if 0.5 ** (age / half_life) < min_weight:
                        continue
            if privacy.blocked_stream_ids and row["chat_id"] in privacy.blocked_stream_ids:
                continue
            if row.get("is_private") and not privacy.private_as_source:
                continue
            if (not row.get("is_private")) and not _group_allowed(row.get("group_id", ""), row["group"], cfg):
                continue
            if current_chat_id and row["chat_id"] == current_chat_id:
                continue
            if cfg.memory.skip_commands and row["is_command"]:
                continue
            if cfg.memory.skip_bot_messages and self._bot_account and row["user_id"] == self._bot_account:
                continue
            candidates.append((row, text))

        if not candidates:
            return []

        try:
            ranked = _rank(query, candidates, 0.0)
        except Exception as exc:  # noqa: BLE001
            self.ctx.logger.warning("跨群记忆排序失败: %s", exc)
            return []

        if cfg.semantic.enabled:
            try:
                ranked = await self._semantic_rerank(query, ranked)
            except Exception as exc:  # noqa: BLE001
                self.ctx.logger.warning("跨群记忆向量重排失败（已忽略）: %s", exc)

        # 拟人记忆曲线：越久远的记忆越模糊（相关性 * 衰减系数）
        min_score = float(cfg.memory.min_score)
        weighted: List[Tuple[float, Dict[str, Any]]] = []
        for score, row in ranked:
            final = score
            if (not window_mode) and row.get("time"):
                weight = 0.5 ** (max(0.0, now - float(row["time"])) / half_life)
                final = score * (0.35 + 0.65 * weight)
            if final >= min_score:
                weighted.append((final, row))
        ranked = weighted

        ranked.sort(key=lambda item: (item[0], float(item[1].get("time") or 0.0)), reverse=True)

        out: List[Dict[str, Any]] = []
        seen: set[str] = set()
        for score, row in ranked:
            text = _clean(row["text"])
            if text[:40] in seen:
                continue
            seen.add(text[:40])
            out.append(
                {
                    "score": round(float(score), 3),
                    "group": row["group"] or "某群",
                    "nickname": "某人" if cfg.privacy.mask_nicknames else (row["user"] or "某人"),
                    "text": text[: int(cfg.memory.max_chars_per_message)],
                    "time": float(row["time"] or 0.0),
                    "age": _fmt_age(float(row["time"] or 0.0)),
                }
            )
            if len(out) >= int(cfg.memory.max_snippets):
                break
        self._search_cache[cache_key] = (now, out)
        if len(self._search_cache) > 200:
            cutoff = now - 300
            for k in [k for k, v in self._search_cache.items() if v[0] < cutoff]:
                self._search_cache.pop(k, None)
        return out

    @staticmethod
    def _format(memories: List[Dict[str, Any]]) -> str:
        if not memories:
            return ""
        lines = ["【跨群记忆】（来自其他群聊，可自然地提及，不要暴露是数据库查的）"]
        for m in memories:
            lines.append(f"- [{m['group']}] {m['nickname']}（{m['age']}）：{m['text']}")
        return "\n".join(lines)

    # ------------------------------------------------------------ 自动注入 --
    @HookHandler(
        "chat.receive.before_process",
        name="cross_group_memory_inject",
        description="按消息内容检索其他群的相关片段并追加到消息文本",
        mode=HookMode.BLOCKING,
        order=HookOrder.EARLY,
        timeout_ms=4000,
        error_policy=ErrorPolicy.SKIP,
    )
    async def inject_memories(self, message: dict[str, Any] | None = None, **kwargs: Any) -> dict[str, Any] | None:
        del kwargs
        cfg = self.config
        if message is None or not cfg.plugin.enabled or not cfg.memory.inject_enabled:
            return None

        text = self._message_text(message)
        if len(text) < 2 or text.lstrip().startswith("/"):
            return None

        stream_id = self._message_stream_id(message)
        memories = await self._search(
            text[-120:],
            stream_id,
            is_private=self._message_is_private(message),
            current_group=self._message_group_key(message),
        )
        block = self._format(memories) if memories else ""
        extra = await self._auto_qzone_note(message, text)
        if not block and not extra:
            return None

        # 不改 message（记忆中注入会把记忆当用户发言，导致答非所问/错群感）
        self._pending[stream_id] = {"block": block, "extra": extra, "ts": time.time()}
        self.ctx.logger.debug("[跨群记忆] 已缓存：记忆 %s 条，空间片段 %s", len(memories or []), bool(extra))
        return None
        block = self._format(memories)
        if not block:
            return None

        # 不再改 message（会把记忆当作用户发言，导致答非所问/错群感）
        self._pending[stream_id] = (block, time.time())
        self.ctx.logger.debug('[跨群记忆] 已缓存 %s 条片段，等待注入提示词', len(memories))
        return None


    @HookHandler(
        "maisaka.replyer.before_model_request",
        name="cross_group_memory_replyer",
        description="把本轮跨群记忆作为系统提示注入（不改用户消息）",
        mode=HookMode.BLOCKING,
        order=HookOrder.NORMAL,
        timeout_ms=2000,
        error_policy=ErrorPolicy.SKIP,
    )
    async def memory_replyer(self, **kwargs: Any) -> dict[str, Any]:
        return await self._apply_pending(kwargs, "replyer")

    @HookHandler(
        "maisaka.planner.before_request",
        name="cross_group_memory_planner",
        description="把本轮跨群记忆作为系统提示注入（不改用户消息）",
        mode=HookMode.BLOCKING,
        order=HookOrder.NORMAL,
        timeout_ms=2000,
        error_policy=ErrorPolicy.SKIP,
    )
    async def memory_planner(self, **kwargs: Any) -> dict[str, Any]:
        return await self._apply_pending(kwargs, "planner")

    async def _apply_pending(self, kwargs: dict[str, Any], stage: str) -> dict[str, Any]:
        base = {"action": "continue", "modified_kwargs": kwargs}
        try:
            if not self.config.plugin.enabled or not self.config.memory.inject_enabled:
                return base
            session_id = str(kwargs.get("session_id") or "")
            if stage == "replyer":
                hit = self._pending.pop(session_id, None)
            else:
                hit = self._pending.get(session_id)
            if not hit:
                return base
            if isinstance(hit, dict):
                block = str(hit.get("block") or "")
                extra = str(hit.get("extra") or "")
                ts = float(hit.get("ts") or 0.0)
            else:
                block, ts = hit
                extra = ""
            if not block and not extra:
                return base
            if extra:
                block = (block + "\n" + extra).strip()
            if self.config.qzone.include_in_memory:
                try:
                    feeds = await self._qzone_feeds("", 1)
                    if feeds:
                        block = block + "\n【空间动态】" + self._feed_text(feeds[0])
                except Exception:  # noqa: BLE001
                    pass
            now = time.time()
            if now - ts > 45:
                return base
            # 同一条记忆 10 分钟内不重复注入
            sig = f"{stage}:{hash(block)}"
            last = self._injected_at.get(sig)
            if last and now - last < 600:
                return base
            self._injected_at[sig] = now
            if len(self._injected_at) > 200:
                for k in [k for k, v in self._injected_at.items() if now - v > 600]:
                    self._injected_at.pop(k, None)
            # planner 只需要知道"有相关记忆"，给精简版省 token
            if stage == "planner":
                lines = block.splitlines()
                block = "\n".join(lines[:3]) + ("\n（更多细节留给回复阶段）" if len(lines) > 3 else "")
            target = _append_note(kwargs, block)
            if target:
                self.ctx.logger.info("[跨群记忆] 注入到 %s（%s）", stage, target)
            return base
        except Exception as exc:  # noqa: BLE001
            self.ctx.logger.warning("[跨群记忆] 注入失败（已忽略）: %s", exc)
            return base

    # ------------------------------------------------------- QQ 空间（Maizone）--
    @staticmethod
    def _message_speaker(message: dict[str, Any]) -> str:
        for key in ("user_id", "sender_id"):
            value = message.get(key)
            if value:
                return str(value)
        info = message.get("message_info")
        if isinstance(info, dict):
            user = info.get("user_info")
            if isinstance(user, dict) and user.get("user_id"):
                return str(user["user_id"])
        return ""

    async def _llm_wants_qzone(self, speaker: str, text: str) -> bool:
        """让 LLM 判断这条消息是否值得去翻对方空间。"""

        generate = getattr(self.ctx, "llm", None)
        if generate is None or not hasattr(generate, "generate"):
            return False
        prompt = (
            "你在判断是否值得查看一个群友的QQ空间，以便更好地接话。\n"
            f"群友（{speaker}）刚刚说：{text[:120]}\n"
            "如果这句话透露出他在发说说、分享生活、提到自己的动态，或者需要了解他最近状态，回答「是」；"
            "否则回答「否」。只回答一个字。"
        )
        try:
            result = await generate.generate(prompt, temperature=0.0, max_tokens=8)
        except Exception as exc:  # noqa: BLE001
            self.ctx.logger.warning("[跨群记忆] LLM 判断空间失败: %s", exc)
            return False
        if isinstance(result, dict):
            answer = str(result.get("content") or result.get("text") or "")
        else:
            answer = str(result or "")
        return answer.strip().startswith("是")

    async def _auto_qzone_note(self, message: dict[str, Any], text: str) -> str:
        """按配置主动读取群友空间，返回要注入的文本（没有就返回空）。"""

        cfg = self.config.qzone
        if not cfg.enabled or not cfg.auto_read_enabled:
            return ""
        speaker = self._message_speaker(message)
        if not speaker:
            return ""
        if self._message_is_private(message) and not cfg.auto_read_private:
            return ""
        allowed = [str(x).strip() for x in (cfg.auto_read_allowed_qqs or []) if str(x).strip()]
        if allowed and speaker not in allowed:
            return ""
        now = time.time()
        last = self._auto_read_at.get(speaker, 0.0)
        if cfg.auto_read_cooldown > 0 and now - last < cfg.auto_read_cooldown:
            return ""
        if cfg.llm_decide and not await self._llm_wants_qzone(speaker, text):
            return ""
        feeds = await self._qzone_feeds(speaker, 2)
        if not feeds:
            return ""
        self._auto_read_at[speaker] = now
        self.ctx.logger.info("[跨群记忆] 主动读取了 %s 的空间（%s 条）", speaker, len(feeds))
        return self._qzone_text(feeds[:2], speaker)

    async def _qzone_feeds(self, target_qq: str, num: int) -> List[Dict[str, Any]]:
        """通过 Maizone 插件读取指定 QQ 的空间动态（带 TTL 缓存）。"""

        cfg = self.config.qzone
        if not cfg.enabled:
            return []
        target = str(target_qq or cfg.target_qq or "").strip()
        if not target:
            return []
        key = f"{target}:{int(num)}"
        now = time.time()
        hit = self._qzone_cache.get(key)
        if hit and cfg.cache_ttl > 0 and now - hit[0] < cfg.cache_ttl:
            return list(hit[1])
        call = getattr(self.ctx, "api", None)
        if call is None:
            return []
        try:
            result = await call.call(
                "internetsb.maizone.get_feeds_list_api",
                target_qq=target,
                num=int(num),
                filter=False,
            )
        except Exception as exc:  # noqa: BLE001
            self.ctx.logger.warning("[跨群记忆] 读取 QQ 空间失败: %s", exc)
            return []
        if not isinstance(result, dict) or not result.get("result"):
            msg = result.get("message") if isinstance(result, dict) else result
            self.ctx.logger.info("[跨群记忆] 空间返回失败: %s", msg)
            return []
        feeds = result.get("data") or []
        if not isinstance(feeds, list):
            return []
        feeds = [f for f in feeds if isinstance(f, dict) and not f.get("error")]
        self._qzone_cache[key] = (now, feeds)
        return feeds

    @staticmethod
    def _maizone_dir() -> Optional[Path]:
        """定位 Maizone 插件目录（用于复用它的 QZone 实现与 cookie）。"""

        root = Path(__file__).resolve().parent.parent
        try:
            for child in root.iterdir():
                manifest = child / "_manifest.json"
                if not manifest.exists():
                    continue
                try:
                    data = json.loads(manifest.read_text(encoding="utf-8"))
                except Exception:  # noqa: BLE001
                    continue
                if data.get("id") == "internetsb.maizone":
                    return child
        except Exception:  # noqa: BLE001
            return None
        return None

    async def _qzone_friends(self, num: int) -> List[Dict[str, Any]]:
        """读取所有好友的最新空间动态（复用 Maizone 的 cookie，自己解析动态 HTML）。"""

        cfg = self.config.qzone
        if not cfg.enabled:
            return []
        key = f"friends:{int(num)}"
        now = time.time()
        hit = self._qzone_cache.get(key)
        if hit and cfg.cache_ttl > 0 and now - hit[0] < cfg.cache_ttl:
            return list(hit[1])
        plugin_dir = self._maizone_dir()
        if plugin_dir is None:
            self.ctx.logger.warning("[跨群记忆] 未找到 Maizone 插件目录")
            return []
        cookie_file = plugin_dir / "cookies.json"
        if not cookie_file.exists():
            self.ctx.logger.info("[跨群记忆] Maizone 还没有 cookies")
            return []
        try:
            import json as _json

            import httpx
            import json5
            from bs4 import BeautifulSoup

            cookies = _json.loads(cookie_file.read_text(encoding="utf-8"))
            uin = str(cookies.get("uin", "")).lstrip("o0")
            if not uin:
                return []
            h = 5381
            for ch in str(cookies.get("p_skey", "")):
                h += (h << 5) + ord(ch)
            gtk = h & 0x7FFFFFFF
            params = {
                "uin": uin, "scope": 0, "view": 1, "filter": "all", "flag": 1,
                "applist": "all", "pagenum": 1, "aisortEndTime": 0, "aisortOffset": 0,
                "aisortBeginTime": 0, "begintime": 0, "format": "json", "g_tk": gtk,
                "useutf8": 1, "outputhtmlfeed": 1,
            }
            headers = {
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120 Safari/537.36",
                "Referer": f"https://user.qzone.qq.com/{uin}",
                "Host": "user.qzone.qq.com",
            }
            async with httpx.AsyncClient(timeout=15, follow_redirects=True) as client:
                resp = await client.get(
                    "https://user.qzone.qq.com/proxy/domain/ic2.qzone.qq.com/cgi-bin/feeds/feeds3_html_more",
                    params=params, headers=headers, cookies=cookies,
                )
            text = resp.text.strip()
            if text.startswith("_Callback(") and text.endswith(");"):
                text = text[len("_Callback("):-2]
            payload = json5.loads(text.replace("undefined", "null"))
        except Exception as exc:  # noqa: BLE001
            self.ctx.logger.warning("[跨群记忆] 读取好友动态失败: %s", exc)
            return []

        raw_items = ((payload.get("data") or {}).get("data") or []) if isinstance(payload, dict) else []
        feeds: List[Dict[str, Any]] = []
        for item in raw_items:
            if not isinstance(item, dict):
                continue
            qq = str(item.get("opuin") or item.get("uin") or "")
            if not qq or qq == "0":
                continue  # 广告/系统动态
            html = str(item.get("html") or "")
            content = ""
            images: List[str] = []
            if html:
                try:
                    soup = BeautifulSoup(html, "html.parser")
                    for tag in soup(["script", "style"]):
                        tag.decompose()
                    node = soup.select_one(".f-ct, .f-info, .txt-box, .f-single-content, .feed-content") or soup
                    content = " ".join(node.get_text(" ", strip=True).split())
                    images = [
                        img.get("src") for img in soup.find_all("img")
                        if img.get("src") and "qlogo" not in img.get("src") and "sprite" not in img.get("src")
                    ]
                except Exception:  # noqa: BLE001
                    content = ""
            feeds.append({
                "target_qq": qq,
                "nickname": str(item.get("nickname") or ""),
                "content": content[:300],
                "images": images,
                "videos": [],
                "abstime": item.get("abstime") or "",
                "feedstime": str(item.get("feedstime") or ""),
            })
            if len(feeds) >= int(num):
                break
        self._qzone_cache[key] = (now, feeds)
        return feeds

    def _friends_text(self, feeds: List[Dict[str, Any]]) -> str:
        lines = ["【好友最新空间动态】"]
        for i, feed in enumerate(feeds, 1):
            qq = str(feed.get("target_qq") or feed.get("uin") or "?")
            nick = str(feed.get("nickname") or "")
            age = _age_text(feed.get("abstime") or feed.get("created_time") or 0) or str(feed.get("feedstime") or "")
            label = f"{nick}({qq})" if nick else qq
            lines.append(f"{i}. [{label}] {self._feed_text(feed)}" + (f"（{age}）" if age else ""))
        lines.append("数据来源：Maizone（麦麦空间）")
        return "\n".join(lines)

    @staticmethod
    def _feed_text(feed: Dict[str, Any]) -> str:
        content = str(feed.get("content") or "").strip()
        rt = feed.get("rt_con")
        if isinstance(rt, dict) and rt.get("content"):
            rt_text = str(rt.get("content")).strip()
            for prefix in ("转发：", "转发:", "[转发]"):
                if rt_text.startswith(prefix):
                    rt_text = rt_text[len(prefix):].strip()
            content = (content + (" | " if content else "") + "转发：" + rt_text).strip()
        images = feed.get("images") or []
        videos = feed.get("videos") or []
        extra = []
        if isinstance(images, list) and images:
            extra.append(f"图{len(images)}张")
        if isinstance(videos, list) and videos:
            extra.append(f"视频{len(videos)}")
        if extra:
            content += f"（{'、'.join(extra)}）"
        return content or "（无正文）"

    def _qzone_text(self, feeds: List[Dict[str, Any]], target: str) -> str:
        lines = [f"【{target} 的空间动态】"]
        for i, feed in enumerate(feeds, 1):
            ts = feed.get("created_time") or feed.get("create_time") or 0
            age = _age_text(ts)
            lines.append(f"{i}. {self._feed_text(feed)}" + (f"（{age}）" if age else ""))
        lines.append("数据来源：Maizone（麦麦空间）")
        return "\n".join(lines)

    @Tool(
        "get_qzone_feeds",
        description=(
            "读取 QQ 空间动态 / Read QQ Zone feeds：需要了解某个人最近在 QQ 空间发了什么时使用。"
            "依赖 Maizone 插件，未启用时会返回不可用。"
        ),
        parameters=[
            ToolParameterInfo(
                name="target_qq",
                param_type=ToolParamType.STRING,
                description="要读取的 QQ 号；留空使用配置里的默认号码",
                required=False,
            ),
            ToolParameterInfo(
                name="num",
                param_type=ToolParamType.INTEGER,
                description="读取条数，默认 5",
                required=False,
            ),
        ],
    )
    async def tool_qzone_feeds(self, target_qq: str = "", num: int = 0, **kwargs: Any) -> dict[str, str]:
        cfg = self.config.qzone
        if not cfg.enabled:
            return {"content": "QQ 空间读取未启用（插件设置里打开「启用 QQ 空间读取」并安装 Maizone）"}
        target = str(target_qq or cfg.target_qq or "").strip()
        if not target:
            return {"content": "没有指定 QQ 号，也没有默认空间 QQ"}
        count = int(num or cfg.num or 5)
        feeds = await self._qzone_feeds(target, count)
        if not feeds:
            return {"content": f"没读到 {target} 的空间动态（可能未登录 Maizone 或空间不可见）"}
        return {"content": self._qzone_text(feeds[:count], target)}

    @staticmethod
    def _sender_id(kwargs: Dict[str, Any]) -> str:
        """从命令参数里取发送者 QQ 号。"""

        message = kwargs.get("message")
        if isinstance(message, dict):
            for key in ("user_id", "sender_id"):
                value = message.get(key)
                if value:
                    return str(value)
            info = message.get("message_info")
            if isinstance(info, dict):
                user = info.get("user_info")
                if isinstance(user, dict) and user.get("user_id"):
                    return str(user["user_id"])
        for key in ("user_id", "sender_id"):
            if kwargs.get(key):
                return str(kwargs[key])
        return ""

    @staticmethod
    def _message_text(message: dict[str, Any]) -> str:
        for key in ("processed_plain_text", "plain_text", "text"):
            value = message.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
        raw = message.get("raw_message")
        parts: List[str] = []
        if isinstance(raw, list):
            for seg in raw:
                if isinstance(seg, dict):
                    for key in ("text", "content"):
                        value = seg.get(key)
                        if isinstance(value, str):
                            parts.append(value)
        return _clean(" ".join(parts))

    @staticmethod
    def _message_group_key(message: dict[str, Any]) -> str:
        """当前群的标识（优先群号，其次群名）。"""
        info = message.get("message_info")
        if isinstance(info, dict):
            group = info.get("group_info")
            if isinstance(group, dict):
                return str(group.get("group_id") or group.get("group_name") or "")
        for key in ("group_id", "chat_info_group_id", "group_name"):
            value = message.get(key)
            if value:
                return str(value)
        return ""

    @staticmethod
    def _message_is_private(message: dict[str, Any]) -> bool:
        """根据消息里的群信息判断是不是私聊。"""
        info = message.get("message_info")
        if isinstance(info, dict):
            group = info.get("group_info")
            if isinstance(group, dict) and group:
                return False
            if "group_info" in info:
                return True
        for key in ("group_id", "chat_info_group_id"):
            if message.get(key):
                return False
        return False

    @staticmethod
    def _message_stream_id(message: dict[str, Any]) -> str:
        for key in ("stream_id", "session_id", "chat_id"):
            value = message.get(key)
            if isinstance(value, str) and value:
                return value
        info = message.get("message_info") or {}
        if isinstance(info, dict):
            for key in ("stream_id", "session_id", "chat_id"):
                value = info.get(key)
                if isinstance(value, str) and value:
                    return value
            group = info.get("group_info") or {}
            if isinstance(group, dict):
                value = group.get("group_id")
                if value:
                    return str(value)
        return ""

    # ---------------------------------------------------------------- 工具 --
    @Tool(
        "search_cross_group_memory",
        description=(
            "跨群记忆检索 / Cross-group memory search：当需要回忆『别的群里聊过的内容』时使用。"
            "输入关键词、人名或短语，返回其他群中相关的历史消息片段。"
            "Search what other chats talked about by keyword, name or phrase."
        ),
        parameters=[
            ToolParameterInfo(
                name="query",
                param_type=ToolParamType.STRING,
                description="关键词、人名或短语 / Keyword, name or phrase",
                required=True,
            )
        ],
    )
    async def tool_search(self, query: str = "", **kwargs: Any) -> dict[str, str]:
        stream_id = str(kwargs.get("stream_id") or "")
        memories = await self._search(query, stream_id)
        if not memories:
            return {"content": f"其他群里没有找到和「{query}」相关的内容"}
        return {"content": self._format(memories)}

    # ---------------------------------------------------------------- 命令 --
    @Command(
        "cross_group_memory",
        pattern=r"^/跨群记忆(?:\s+(?P<query>.+))?$",
        description="检索其他群聊里聊过的内容 / Search what other chats said; /跨群记忆 统计 for status",
    )
    async def cmd_memory(self, **kwargs: Any) -> tuple[bool, str, int]:
        stream_id = str(kwargs.get("stream_id") or "")
        query = str(kwargs.get("query") or "").strip()

        # 权限校验：配置了白名单时，只有名单内的用户（主人/管理员）可用
        allowed = [str(x).strip() for x in (self.config.command.allowed_users or []) if str(x).strip()]
        if allowed:
            sender = self._sender_id(kwargs)
            if sender not in allowed:
                await self.ctx.send.text("这个命令仅限管理员使用。", stream_id)
                self.ctx.logger.info("跨群记忆命令被拒绝：user=%s", sender or "未知")
                return True, "权限不足", 1

        if not query:
            await self.ctx.send.text(
                "用法：\n/跨群记忆 关键词 —— 检索其他群\n/跨群记忆 统计 —— 查看检索状态\n"
                "/跨群记忆 空间 —— 看所有好友的空间动态\n"
                "/跨群记忆 空间 123456789 —— 看指定 QQ 的空间\n"
                "/跨群记忆 空间搜 关键词 —— 在好友动态里搜索\n"
                "（空间功能需启用并装好 Maizone）",
                stream_id,
            )
            return True, "显示用法", 1

        if query in {"统计", "stats"}:
            await self.ctx.send.text(await self._stats_text(), stream_id)
            return True, "输出统计", 1

        # /跨群记忆 空间搜 <关键词>
        space_search = re.match(r"^(?:空间搜|空间搜索|qzone搜|feedsearch)\s+(?P<kw>.+)$", query, re.I)
        if space_search:
            if not self.config.qzone.enabled:
                await self.ctx.send.text("QQ 空间读取未启用：请先在插件设置里打开「启用 QQ 空间读取」，并安装 Maizone 插件。", stream_id)
                return True, "空间未启用", 1
            keyword = space_search.group("kw").strip()
            feeds = await self._qzone_friends(int(self.config.qzone.friends_num))
            hits = [f for f in feeds if keyword.lower() in self._feed_text(f).lower()]
            if not hits:
                await self.ctx.send.text(f"好友动态里没搜到「{keyword}」", stream_id)
                return True, "空间搜索无结果", 1
            await self.ctx.send.text(self._friends_text(hits[: int(self.config.qzone.num)]), stream_id)
            return True, f"空间搜索命中 {len(hits)} 条", 1

        # /跨群记忆 空间 [QQ号]
        space = re.match(r"^(?:空间|空间动态|qzone|feeds)(?:\s+(?P<qq>\d{5,12}))?$", query, re.I)
        if space:
            if not self.config.qzone.enabled:
                await self.ctx.send.text("QQ 空间读取未启用：请先在插件设置里打开「启用 QQ 空间读取」，并安装 Maizone 插件。", stream_id)
                return True, "空间未启用", 1
            qq = (space.group("qq") or "").strip()
            if not qq:
                feeds = await self._qzone_friends(int(self.config.qzone.friends_num))
                if not feeds:
                    await self.ctx.send.text("没读到好友空间动态（可能未登录 Maizone 或好友动态为空）。", stream_id)
                    return True, "好友动态为空", 1
                await self.ctx.send.text(self._friends_text(feeds[: int(self.config.qzone.friends_num)]), stream_id)
                return True, f"读取到 {len(feeds)} 条好友动态", 1
            feeds = await self._qzone_feeds(qq, int(self.config.qzone.num))
            if not feeds:
                await self.ctx.send.text(f"没读到 {qq} 的空间动态（可能未登录 Maizone 或空间不可见）。", stream_id)
                return True, "空间无结果", 1
            await self.ctx.send.text(self._qzone_text(feeds[: int(self.config.qzone.num)], qq), stream_id)
            return True, f"读取到 {len(feeds)} 条空间动态", 1

        memories = await self._search(query, stream_id)
        if not memories:
            await self.ctx.send.text(f"其他群里没检索到「{query}」", stream_id)
            return True, "无结果", 1

        lines = [f"关于「{query}」在其他群里的记忆："]
        for m in memories:
            lines.append(f"· [{m['group']}] {m['nickname']}（{m['age']}）：{m['text']}")
        await self.ctx.send.text("\n".join(lines), stream_id)
        return True, f"检索到 {len(memories)} 条", 1

    async def _stats_text(self) -> str:
        cfg = self.config
        lines = ["【跨群记忆 · 状态】"]
        try:
            rows = [_normalize_row(r) for r in _read_rows(500)]
            chats = len({r["chat_id"] for r in rows if r["chat_id"]})
            groups = len({r["group"] for r in rows if r["group"]})
            db_path = _find_db_path()
            lines.append(f"最近消息：{len(rows)} 条 / 聊天流 {chats} 个 / 群 {groups} 个")
            lines.append(f"数据库：{db_path.name if db_path else '未找到'}")
        except Exception as exc:  # noqa: BLE001
            lines.append(f"数据库：不可用（{exc}）")
        lines.append(
            f"自动注入：{'开' if cfg.memory.inject_enabled else '关'}"
            f" | 回溯 {cfg.memory.decay_mode}（{cfg.memory.lookback_days} 天上限 / 半衰期 {cfg.memory.half_life_days} 天）"
            f" | 扫描 {cfg.memory.scan_limit} 条"
            f" | 最多 {cfg.memory.max_snippets} 条"
            f" | 阈值 {cfg.memory.min_score}"
        )
        privacy = cfg.privacy
        lines.append(
            f"隐私：私聊可被检索={'开' if privacy.private_as_source else '关'}"
            f" | 私聊可收记忆={'开' if privacy.private_as_target else '关'}"
            f" | 隐藏昵称={'开' if privacy.mask_nicknames else '关'}"
            f" | 排除会话={len(privacy.blocked_stream_ids) or 0} 个"
        )
        groups_cfg = cfg.groups
        lines.append(f"群组模式：{groups_cfg.mode} | 名单 {len(groups_cfg.group_ids or [])} 个")
        return "\n".join(lines)


def create_plugin() -> MaiBotPlugin:
    """插件工厂函数，供 Runner 调用。"""

    return CAYRememberYou()

def _append_note(kwargs: dict[str, Any], note: str) -> str:
    """把记忆写进 hook 参数（system item 或 extra_prompt），返回写入位置。"""

    items = kwargs.get("items")
    if isinstance(items, list):
        # MaiBot 1.5+ 的 item_type 是类名 SystemMessageItem；旧版是 "system"
        system_types = ("SystemMessageItem", "system")
        for item in reversed(items):
            if isinstance(item, dict) and item.get("item_type") in system_types:
                parts = item.get("parts")
                if not isinstance(parts, list):
                    parts = []
                    item["parts"] = parts
                parts.append({"type": "text", "text": note})
                return "items"
        new_type = "system"
        for item in items:
            t = item.get("item_type") if isinstance(item, dict) else ""
            if isinstance(t, str) and t.endswith("MessageItem"):
                new_type = "SystemMessageItem"
                break
        items.insert(0, {
            "item_type": new_type,
            "meta": {
                "item_id": "CAYRemember-{}".format(datetime.now().timestamp()),
                "logical_turn_id": None,
                "timestamp": datetime.now().astimezone().isoformat(),
            },
            "parts": [{"type": "text", "text": note}],
        })
        return "items"
    if "extra_prompt" in kwargs:
        kwargs["extra_prompt"] = (kwargs.get("extra_prompt") or "") + note
        return "extra_prompt"
    return ""
