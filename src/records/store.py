"""实验记录存储（P2 后端，页④支撑）。

落盘到 data/rag_export/records/rec_<YYYYMMDD>_<NNN>.json —— 即
App ↔ RAG 数据契约的单一数据源（schema 见 data/rag_export/README.md
Schema 2 experiment_record），不再另建 data/experiment_records/。

- record_id 独立编号体系（防 CV 泄漏教训）；
- 关联收藏的记录：favorite_id 必须指向已存在的收藏条目（单体对象与
  预测快照从收藏里取），创建后把 rec_id 回挂到 favorite 的
  experiment_record_ids；
- 游离记录（P3 扩展）：favorite_id=None 时必须显式给醛/胺 SMILES，
  单体对象按契约填充（cas/name 尝试内置库反查）、favorite_id 置 null、
  prediction_snapshot 置 null、不回挂任何收藏。
- 讨论关联（L1 全流程联动，v2.2.0.2）：记录可携带「这条实验是从哪次讨论 /
  哪几篇文献 / 哪几次 DFT / 哪些收藏卡来的」——见下方 LINK_FIELDS 注释；
  全部是**可选**字段，旧记录读出来缺字段时补默认空值（[] / None / ""），
  不影响既有字段语义与导出。
- 写边界（v2.2.0.1）：**所有**落盘都走 `_write()`，它在序列化前剥离
  「响应派生键」（experiment_date / date_source / date_label /
  date_confidence / duplicate_experiment_no，见 `_RESPONSE_ONLY_KEYS`）——
  这几个键只由读取路径就地派生，磁盘上不留副本（历史遗留值不追清，见该常量注释）。
"""

from __future__ import annotations

import json
import logging
import re
import uuid
from datetime import datetime
from pathlib import Path

from favorites import store as favorites_store

logger = logging.getLogger(__name__)

try:
    from src import runtime_config
except ImportError:
    import runtime_config  # type: ignore

PROJECT_ROOT = runtime_config.resource_root()
RECORDS_DIR = runtime_config.user_data_root() / "rag_export" / "records"
# 实验过程时间线附件目录（开发模式 data/experiment_records/attachments/，
# frozen 模式 %APPDATA%/COF-Film-Recommend/data/experiment_records/attachments/）
ATTACHMENTS_DIR = (
    runtime_config.user_data_root() / "experiment_records" / "attachments"
)

SCHEMA_VERSION = "1.0"
RECORD_TYPE = "experiment_record"
VALID_OUTCOMES = ("film", "partial", "failed")  # 成膜 / 部分 / 失败
VALID_STATUSES = ("draft", "final")             # 草稿 / 正式记录

# v2.2.0 新增：实验进展 progress（与 status 是两个维度：status 管校验宽松度与
# 导出行为，progress 管实验当前所处的阶段）。三者互斥，只能选一个。
PROGRESS_VALUES = ("running", "finished", "xrd_done")  # 实验进行中 / 实验结束 / XRD 已完成
PROGRESS_LABELS = {
    "running": "实验进行中",
    "finished": "实验结束",
    "xrd_done": "XRD 已完成",
}
DEFAULT_PROGRESS = "running"  # 旧记录缺该字段时的默认值（库里录入的都是进行中的实验）

# ---------------------------------------------------------------------------
# v2.2.0.1「进行中不记结果」：progress == running 时 outcome 必须为空
# ---------------------------------------------------------------------------
# 由来（用户原话）：「在实验记录板块当我选择实验进行中时不应该让我选择实验结果，
# 当我选择其他两个选项时才选择。」前端据此把「实验结果」选择器在「实验进行中」
# 时整组禁用并给出中文说明；本模块在**写盘边界**再兜一层：只要调用方表态了实验
# 进展为 running，outcome 一律归一为空（**规范化而非报错** —— 前端提交的正是
# 「running + 结果为空」的载荷，报错会导致根本存不下去）。
#
# 空值形态：空串 ""（不是 None）。与 outcome 字段既有默认值保持一致
# （create_record(outcome="") / api.schemas.RecordCreate.outcome = "" /
# 前端 OUTCOME_META 把 "" 显示为「未定」），JSON 里始终是字符串类型。
RUNNING_PROGRESS = "running"  # 「实验进行中」：不记结果的那个进展
EMPTY_OUTCOME = ""            # 进行中的实验结果形态（空串，与字段默认值一致）
# 注意：**读取路径不追溯清理**（_normalize_record 不动 outcome）——v2.2.0.1 之前
# 落盘的「running + 有结果」老记录保持原值可读，前端编辑弹窗会明确提示
# 「保存后结果会被清空」，不让用户在不知情的情况下丢数据。

# 附件约束：单文件 ≤20MB，常见图片 / pdf / 文档类型（按扩展名判定）
MAX_ATTACHMENT_BYTES = 20 * 1024 * 1024
ALLOWED_ATTACHMENT_EXTS = {
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp",
    ".pdf", ".doc", ".docx", ".txt", ".md", ".csv", ".xls", ".xlsx",
}
IMAGE_ATTACHMENT_EXTS = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp"}

_ID_RE = re.compile(r"^rec_(\d{8})_(\d{3})$")

# 契约 conditions 标准字段（未知留空字符串；额外字段原样保留）
# P4a：solvent 拆为 solvent_1 / solvent_2，新增 eluent（洗脱剂）；
# temperature_c / time_days / vessel 沿用 1.0 契约原名不变。
_CONDITION_KEYS = (
    "solvent_1",
    "solvent_2",
    "eluent",
    "modulator",
    "catalyst",
    "temperature_c",
    "time_days",
    "vessel",
    "addition_order",
)

# 旧键 → 新键兼容映射（仅当新键未提供时生效；旧键本身按"额外字段"原样保留）
_LEGACY_CONDITION_KEYS = {"solvent": "solvent_1"}

# ---------------------------------------------------------------------------
# v2.2.0.2（L1 全流程联动）讨论关联字段：把「聊出来的结论」落成有关联的记录
# ---------------------------------------------------------------------------
# 由来（用户原话）：「把聊出来的结论落成一条真正的实验记录（可开工、留痕、有关联）」。
# 这一组字段**全部可选**，只描述「这条记录关联了哪些既有资产」，不参与任何校验
# 分支，也不改变既有字段（favorite_id / prediction_snapshot / conditions / ...）
# 的任何语义：
# - source          : str          —— 记录来源说明（如「助手讨论 2026-09-19」）；
# - literature_refs : list[dict]   —— 文献关联，每项四键齐全（缺失为空串）：
#                                     {entry_id（知识库条目 ke_…）, doi, paper_id, label}；
# - dft_job_ids     : list[str]    —— DFT 任务 id（DFT 页跳转用 ?job=<id>）；
# - favorite_refs   : list[str]    —— **额外**关联的收藏卡 id（单体组）；
#                                     主关联仍是既有 favorite_id（不重复收进本字段）；
# - prediction_ref  : dict | None  —— 打分结果引用：{history_id, score, ood}。
#
# 兼容口径（旧记录必须照样能读）：
# · 读取路径 _normalize_record 对缺失/损坏值一律回落默认（"" / [] / None），
#   并把 literature_refs 逐项归一（坏项丢弃、四键补齐）——**不抛异常**；
# · 写盘边界（create_record / update_record）同样只做「形状归一」，不做存在性
#   校验（那属于调用方口径，见 src/assistant/tools/records.py：助手工具会在写入
#   前核验文献条目 / DFT 任务 / 收藏卡是否真实存在，核验不过的**丢弃**而不是
#   留下假引用）；
# · 老记录（无这些键）读出来后字段为默认值，导出 / 详情 / 列表行为完全不变；
# · 前端「字段全空 ⇒ 整块不显示」，老记录因此不会多出空区块。
LINK_FIELDS = ("source", "literature_refs", "dft_job_ids", "favorite_refs",
               "prediction_ref")
# literature_refs 单项的固定键（前端可稳定渲染，不受调用方给键多少影响）
_LITERATURE_REF_KEYS = ("entry_id", "doi", "paper_id", "label")
# 知识库条目 id（与 src/literature/knowledge.py 的 _ID_RE 同口径）
_ENTRY_ID_RE = re.compile(r"^ke_[0-9a-f]{12}$")
# DOI 粗校验（10.<4-9 位注册机构码>/<后缀>）——只做格式判断，不联网核验
_DOI_RE = re.compile(r"^10\.\d{4,9}/\S+$", re.IGNORECASE)
# dict 里可能出现的别名（不同调用方/LLM 的写法）
_REF_ALIASES = {
    "entry_id": ("entry_id", "entry", "entryid", "knowledge_entry_id"),
    "doi": ("doi",),
    "paper_id": ("paper_id", "paperid", "paper"),
    "label": ("label", "title", "name", "citation", "text"),
}
_PREDICTION_ALIASES = {
    "history_id": ("history_id", "historyid", "prediction_id", "record_id",
                   "id"),
    "score": ("score", "film_probability", "probability", "prob", "pred"),
    "ood": ("ood", "ood_level"),
}

# 契约示例文件不作为真实记录列出
_EXAMPLE_FILE = "example.json"


def _validate_progress(value: str) -> str:
    """校验实验进展取值（沿用 VALID_STATUSES 的写法）：非法值中文报错并列出允许值。"""
    if value not in PROGRESS_VALUES:
        allowed = "、".join(f"{v}（{PROGRESS_LABELS[v]}）" for v in PROGRESS_VALUES)
        raise ValueError(
            f"progress（实验进展）必须是 {allowed} 之一，收到: {value!r}"
        )
    return value


def _normalize_progress(value: object, default: str = DEFAULT_PROGRESS) -> str:
    """实验进展归一：留空 → 默认值，再走取值校验（非法值 ValueError）。"""
    text = str(value if value is not None else "").strip()
    return _validate_progress(text or default)


def _progress_stated(value: object) -> bool:
    """调用方是否**表态**了实验进展（显式传入且非空）。

    v2.2.0.1「进行中不记结果」规则的触发条件：只有在调用方表态进展时，才按该进展
    规范化结果。留空（未传 / None / ""）沿用本模块既有约定 —— create 落默认值
    running、update 视为不修改；此时不追溯清理结果，避免旧调用方（助手草稿工具、
    历史脚本）与老数据被静默改写。
    """
    return bool(str(value if value is not None else "").strip())


def _is_running(progress: object) -> bool:
    """进展是否为「实验进行中」（v2.2.0.1 规则判定口径，容错空值/None）。"""
    return str(progress if progress is not None else "").strip() == RUNNING_PROGRESS


def _normalize_outcome_for_progress(progress: str, outcome: object) -> str:
    """按「进行中不记结果」规则归一 outcome（v2.2.0.1）。

    progress == running（实验进行中）→ 一律返回空串 EMPTY_OUTCOME：调用方传来的
    取值被**静默丢弃（规范化），而不是报错** —— 任何走进展契约的调用方都绕不过去
    （前端/脚本/助手都一样）。其余进展返回 strip 后的原值，取值合法性由调用处
    照旧校验（不放松）。
    """
    if _is_running(progress):
        return EMPTY_OUTCOME
    return str(outcome or "").strip()


def _sanitize_timeline(timeline: list,
                       existing: dict[str, list] | None = None) -> list[dict]:
    """清洗时间点记录条目（时间线）。

    每条保留 entry_id（缺省生成 tl_<uuid8>）、time_label（第几天/第几小时
    或日期时间，纯文本）、description。attachments 不由客户端提供：existing
    传入 {entry_id: attachments} 时按 entry_id 回接服务端已登记附件元数据，
    其余条目附件为空列表（附件只经 add_attachment 登记，防伪造）。
    """
    existing = existing or {}
    out: list[dict] = []
    for item in timeline if isinstance(timeline, list) else []:
        if not isinstance(item, dict):
            continue
        entry_id = str(item.get("entry_id") or "").strip()
        if not entry_id:
            entry_id = f"tl_{uuid.uuid4().hex[:8]}"
        out.append({
            "entry_id": entry_id,
            "time_label": str(item.get("time_label") or "").strip(),
            "description": str(item.get("description") or "").strip(),
            "attachments": list(existing.get(entry_id) or []),
        })
    return out


def _dates_module():
    """records.dates（双命名空间兼容）。"""
    try:
        from src.records import dates as dates_module
    except ImportError:  # pragma: no cover
        from records import dates as dates_module  # type: ignore
    return dates_module


# ---------------------------------------------------------------------------
# 讨论关联字段的归一（写盘边界与读取兼容共用；**只归一形状，不校验存在性**）
# ---------------------------------------------------------------------------

def normalize_doi(value: object) -> str:
    """DOI 归一：去空白 + 去 https://doi.org 前缀（与 literature.resolver 同口径）。"""
    text = str(value if value is not None else "").strip()
    text = re.sub(r"^https?://(dx\.)?doi\.org/", "", text, flags=re.IGNORECASE)
    return text.strip()


def is_valid_doi(value: object) -> bool:
    """DOI 粗校验（格式：10.<4-9 位注册机构码>/<后缀>）；不联网核验存在性。"""
    return bool(_DOI_RE.match(normalize_doi(value)))


def _first_key(item: dict, aliases: tuple[str, ...]) -> object:
    """按别名顺序取第一个非空值（键名大小写不敏感）。"""
    lowered = {str(k).strip().lower(): v for k, v in item.items()}
    for key in aliases:
        if key in lowered and lowered[key] not in (None, ""):
            return lowered[key]
    return None


def _normalize_literature_refs(value: object) -> list[dict]:
    """文献关联归一 → [{entry_id, doi, paper_id, label}]（四键齐全，保序去重）。

    接受单条或列表，元素可以是 str（知识库 entry id / DOI / 纯文本标签）或
    dict（键名容错：entry_id/entry / doi / paper_id/paper / label/title/name）。
    **不校验存在性**（存在性由调用方核验）：四键全空的项丢弃；同一
    (entry_id, doi, label) 只保留第一次出现的项。旧记录没有该字段时调用方传
    None / 乱值（数字、嵌套 dict 等）也一律得到 []，绝不抛异常。
    """
    if value is None:
        return []
    items = value if isinstance(value, (list, tuple, set)) else [value]
    out: list[dict] = []
    seen: set[tuple[str, str, str]] = set()
    for item in items:
        ref = {k: "" for k in _LITERATURE_REF_KEYS}
        if isinstance(item, str):
            text = item.strip()
            if not text:
                continue
            if _ENTRY_ID_RE.match(text):
                ref["entry_id"] = text
            elif is_valid_doi(text):
                ref["doi"] = normalize_doi(text)
            else:
                ref["label"] = text  # 纯文本（如文献标题）：保留但不作链接
        elif isinstance(item, dict):
            entry_id = str(_first_key(item, _REF_ALIASES["entry_id"]) or "").strip()
            if _ENTRY_ID_RE.match(entry_id):
                ref["entry_id"] = entry_id
            elif entry_id:
                # 不像 entry id 的字符串：留作标签，不当成 id（避免假引用）
                ref["label"] = ref["label"] or entry_id
            doi = normalize_doi(_first_key(item, _REF_ALIASES["doi"]))
            if is_valid_doi(doi):
                ref["doi"] = doi
            ref["paper_id"] = str(
                _first_key(item, _REF_ALIASES["paper_id"]) or "").strip()
            label = str(_first_key(item, _REF_ALIASES["label"]) or "").strip()
            ref["label"] = ref["label"] or label
        else:
            continue
        if not any(ref.values()):
            continue
        key = (ref["entry_id"], ref["doi"], ref["label"])
        if key in seen:
            continue
        seen.add(key)
        out.append(ref)
    return out


def _normalize_str_list(value: object) -> list[str]:
    """id 列表归一：接受 str（按 , ; 、 ， 空白 拆分）或列表，去空白、保序去重。"""
    if value is None:
        return []
    items = value if isinstance(value, (list, tuple, set)) else [value]
    out: list[str] = []
    for item in items:
        if isinstance(item, dict):  # 宽松：收 {job_id: ...}/{id: ...} 形态
            item = item.get("job_id") or item.get("id") or ""
        for piece in re.split(r"[,;，；\s]+", str(item or "").strip()):
            part = piece.strip()
            if part and part not in out:
                out.append(part)
    return out


def _normalize_prediction_ref(value: object) -> dict | None:
    """打分结果引用归一 → {history_id, score, ood} 或 None（无有效内容）。

    接受 dict（history_id/score/ood，键名容错）、纯 history id 字符串、数字
    （成膜概率）。score 能转 float 才保留，否则置 None（不臆造数值）；
    **不校验存在性**（打分历史无稳定 id，属「值引用」）。
    """
    if value is None:
        return None
    ref = {"history_id": "", "score": None, "ood": ""}
    if isinstance(value, dict):
        ref["history_id"] = str(
            _first_key(value, _PREDICTION_ALIASES["history_id"]) or "").strip()
        score = _first_key(value, _PREDICTION_ALIASES["score"])
        ref["ood"] = str(
            _first_key(value, _PREDICTION_ALIASES["ood"]) or "").strip()
    elif isinstance(value, bool):
        return None
    elif isinstance(value, (int, float)):
        score = value
    else:
        text = str(value).strip()
        score = text
        try:
            float(text)
        except ValueError:
            ref["history_id"], score = text, None
    if score is not None:
        try:
            ref["score"] = float(score)
        except (TypeError, ValueError):
            ref["score"] = None
    if not ref["history_id"] and ref["score"] is None and not ref["ood"]:
        return None
    return ref


def _normalize_record(rec: dict) -> dict:
    """旧数据兼容：缺新字段（status/process_notes/timeline/progress）时补默认值。

    旧记录一律视为 final（草稿为本功能新增语义，历史记录全部是正式记录）。
    缺 self_summary/mistakes（自我总结/本人认为的失误，本功能新增字段）时补空串。
    v1.9.3：追加派生只读字段 experiment_date / date_source / date_label
    —— 实验时间取时间线第一个可解析时间点，取不到回退录入日期（date 语义不变）。
    v2.2.0.1：这四个派生键（含 date_confidence）**只存在于读取 / 响应**：
    本函数每次读取都按当前 timeline 重算，写入路径的 `_write()` 会把它们剥离，
    因此磁盘上不留副本（历史遗留值不追清，口径见 `_RESPONSE_ONLY_KEYS`）。
    v2.2.0：追加 progress（实验进展，三选一互斥）——老记录缺字段时补 running
    （库里已录入的都是进行中的实验）；落盘值损坏/为空时同样回落到默认值。
    v2.2.0.1：读取路径**不追溯清理** outcome —— 旧数据里「running + 有结果」的
    记录原样读出（前端编辑弹窗会提示「保存后结果会被清空」），清理只发生在
    调用方表态进展/结果的写入路径上（见 create_record / update_record）。
    v2.2.0.2（L1 全流程联动）：追加讨论关联字段 source / literature_refs /
    dft_job_ids / favorite_refs / prediction_ref —— 旧记录缺这些键时补默认值
    （"" / [] / [] / [] / None），literature_refs 逐项补齐四键；取值损坏
    （类型不对、坏项）时同样回落到安全默认，**绝不抛异常**（老记录必须照读）。
    """
    rec.setdefault("status", "final")
    rec.setdefault("process_notes", "")
    rec.setdefault("self_summary", "")
    rec.setdefault("mistakes", "")
    rec.setdefault("progress", DEFAULT_PROGRESS)
    if rec.get("progress") not in PROGRESS_VALUES:
        rec["progress"] = DEFAULT_PROGRESS
    # 讨论关联字段：缺失/损坏 → 默认空值（旧记录兼容的关键一行）
    rec["source"] = str(rec.get("source") or "").strip()
    rec["literature_refs"] = _normalize_literature_refs(
        rec.get("literature_refs"))
    rec["dft_job_ids"] = _normalize_str_list(rec.get("dft_job_ids"))
    rec["favorite_refs"] = [
        f for f in _normalize_str_list(rec.get("favorite_refs"))
        if f != rec.get("favorite_id")
    ]
    rec["prediction_ref"] = _normalize_prediction_ref(rec.get("prediction_ref"))
    tl = rec.get("timeline")
    rec["timeline"] = tl if isinstance(tl, list) else []
    try:
        exp_date, source, label, confidence = _dates_module().effective_date(rec)
    except Exception as exc:  # pragma: no cover - 派生失败不影响记录可用
        logger.warning("实验时间派生失败 %s: %s", rec.get("record_id"), exc)
        exp_date, source, label, confidence = str(rec.get("date") or ""), \
            "created", "", ""
    rec["experiment_date"] = exp_date
    rec["date_source"] = source
    rec["date_label"] = label
    rec["date_confidence"] = confidence
    return rec


def _today() -> str:
    return datetime.now().astimezone().date().isoformat()


def _next_id() -> str:
    """生成 rec_<YYYYMMDD>_<NNN>，按当日已有文件取最大序号 +1。"""
    today = datetime.now().strftime("%Y%m%d")
    max_n = 0
    if RECORDS_DIR.exists():
        for p in RECORDS_DIR.glob("rec_*.json"):
            m = _ID_RE.match(p.stem)
            if m and m.group(1) == today:
                max_n = max(max_n, int(m.group(2)))
    return f"rec_{today}_{max_n + 1:03d}"


def _read_file(path: Path) -> dict | None:
    try:
        obj = json.loads(path.read_text(encoding="utf-8"))
        return obj if isinstance(obj, dict) else None
    except Exception as exc:
        logger.warning("实验记录读取失败 %s: %s", path.name, exc)
        return None


# ---------------------------------------------------------------------------
# v2.2.0.1 写边界：剥离「响应派生键」（与收藏模块 v2.20 的 _RESPONSE_ONLY_KEYS 同源）
# ---------------------------------------------------------------------------
#: 只应由**读取 / 响应路径**产生、**不得落盘**的派生键。
#:
#: 由来（独立验收发现，与收藏模块 `archive_type`/`dft_labels` 是同一类缺陷）：
#: `_normalize_record()` 是**就地注入**派生字段的读取路径（get_record /
#: list_records / 助手日报等都过它），而所有写路径都是
#: 「`get_record()` → 改字段 → 落盘」——**同一个 dict 对象**，于是读取时算出的
#: 派生值被一起写进 rec_*.json，且是「本次写操作之前」算出的**陈旧值**：
#:   · `PUT /api/records/{id}` 改时间线后：磁盘 experiment_date 还是旧时间线的
#:     日期（实测：响应/磁盘 2025-03-09，而磁盘 timeline 已写成 2026-10-11
#:     → 文件自相矛盾；随后任何一次无关写入又会把它翻成 2026-10-11）；
#:   · 附件登记（add_attachment / remove_attachment）是同一 `_write` 模式，
#:     同样会把读取期的派生值写盘（本轮一并收口）。
#:
#: 判定依据（谁产生 / 谁消费）：
#: · 产生者唯一 —— `_normalize_record()` 末尾经 `records.dates.effective_date()`
#:   算出 experiment_date / date_source / date_label / date_confidence：
#:   experiment_date = 时间线第一个**可解析**时间点，取不到回退 `date`（录入日期）；
#:   date_source = "timeline" | "created"；date_label = 那个时间点的原始标注文本；
#:   date_confidence = high | medium | low | ""。**写入路径从不生产它们**
#:   （create_record 造的新记录里根本没有这几个键，见下方 create_record）。
#: · 消费者全部走读取路径 —— GET 详情 / 列表排序与筛选（list_records 排序键）/
#:   Word 导出（records/export_docx.py）/ 助手工具与上下文（assistant/tools/
#:   records.py、assistant/context.py）/ 日报（assistant/brief.py）/ 日记索引
#:   （diary/store.py）/ 前端（GET 响应）。它们**每次读取都会重算**，因此磁盘上
#:   留副本对任何消费者都没有价值，只会给「直接读 json」的消费者（如
#:   src/recommend/generated_plans.py）留下与 timeline 自相矛盾的数据。
#: · 契约层面 —— data/rag_export/README.md 的 Schema 2 experiment_record 里
#:   **没有**这几个键：它们是响应字段，不是落盘契约字段（`date` 才是契约字段，
#:   语义仍是录入日期，本模块不动它）。
#:
#: 兼容口径（**不追溯清理用户数据**）：磁盘上历史遗留的陈旧副本不主动扫描 / 不迁移
#: 清除 —— 读取路径照旧无条件重算（老记录读、导出、排序行为完全不变）；只保证
#: **新一轮写入不再产生新副本**：该记录下次被写时，这几个键不再被序列化出去
#: （老记录里的旧副本随之自然消失，用户数据里真正的字段一个都不动）。
#: `duplicate_experiment_no` 是第二类「响应专用」键（create_record 只把编号重复警告
#: 挂在返回值上，注释与前端都承诺「不落盘」），它不经过写边界，此处一并列入作为
#: 兜底，防止异常路径（第三方调用方回写整份响应）把它带进磁盘。
_RESPONSE_ONLY_KEYS = (
    "experiment_date", "date_source", "date_label", "date_confidence",
    "duplicate_experiment_no",
)


def _write(rec: dict) -> dict:
    """**唯一落盘边界**：写 rec_<record_id>.json，序列化前剥离响应派生键。

    任何写路径（create_record / update_record / add_attachment /
    remove_attachment）都必须经此函数落盘：派生键在这里统一剥离，调用方即使拿着
    读取路径返回的（带派生键的）dict 也**写不进磁盘**。
    与收藏模块 `favorites.store._write` 同口径：返回值就是传入的 rec 本身（不改
    内存对象）；需要响应里带**新鲜**派生值的调用方自行重算（见 update_record 末尾）。
    """
    RECORDS_DIR.mkdir(parents=True, exist_ok=True)
    payload = {k: v for k, v in rec.items() if k not in _RESPONSE_ONLY_KEYS}
    path = RECORDS_DIR / f"{rec['record_id']}.json"
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=1) + "\n", encoding="utf-8"
    )
    return rec


def create_record(
    favorite_id: str | None = None,
    aldehyde_smiles: str = "",
    amine_smiles: str = "",
    conditions: dict | None = None,
    outcome: str = "",
    strength: str = "",
    notes: str = "",
    operator: str = "",
    experiment_no: str = "",
    status: str = "final",
    process_notes: str = "",
    timeline: list | None = None,
    self_summary: str = "",
    mistakes: str = "",
    progress: str | None = None,
    source: str = "",
    literature_refs: list | str | dict | None = None,
    dft_job_ids: list | str | None = None,
    favorite_refs: list | str | None = None,
    prediction_ref: dict | str | float | None = None,
) -> dict:
    """创建实验记录并按 RAG 契约落盘，返回完整记录 dict。

    - status="final"（默认）：走完整校验 —— experiment_no 必填（空串
      ValueError）、outcome 必须 film|partial|failed、游离记录醛/胺
      SMILES 必填；落盘为独立字段并并入 notes 前缀；
    - status="draft"（草稿暂存）：宽松校验 —— experiment_no / outcome /
      游离 SMILES 均可留空，notes 不加编号前缀，之后经 update_record
      继续编辑或转正式；
    - progress（v2.2.0，实验进展，三选一互斥）：running 实验进行中（默认，
      不传即此值）| finished 实验结束 | xrd_done XRD 已完成；非法值
      ValueError（中文提示并列出允许值）。与 status 是两个维度，互不影响；
    - progress（v2.2.0.1「进行中不记结果」）：**显式传入** progress 且为
      running 时，outcome 一律规范化为空串 ""（不报错，见
      _normalize_outcome_for_progress），且 final 的「结果必填」校验随之
      解除 —— 否则前端「进行中 + 结果为空」的载荷根本存不下去。
      未传 progress 的调用保持原契约（助手草稿工具等宽松路径不受影响）；
      走 HTTP 的调用由 api.routers.records 显式传 progress（缺省即 running），
      因此 REST 写入口径上该规则始终生效，不存在绕过路径；
    - 关联收藏（favorite_id 非 None）：favorite_id 必须指向已存在的收藏
      条目，否则 KeyError（单体对象与 prediction_snapshot 从收藏冗余），
      成功后把 record_id 回挂到收藏条目的 experiment_record_ids；
    - 游离记录（favorite_id=None）：final 时 aldehyde_smiles / amine_smiles
      必须非空，否则 ValueError；favorite_id 置 null、prediction_snapshot
      置 null、不回挂任何收藏。
    - 讨论关联（v2.2.0.2，全部可选；只归一形状，**不校验存在性**）：
      source（来源说明文本）、literature_refs（文献关联，str/dict 或列表，
      归一为 [{entry_id, doi, paper_id, label}]）、dft_job_ids（DFT 任务 id
      列表）、favorite_refs（**额外**关联的收藏卡 id，主关联仍走 favorite_id，
      收进本字段时自动去掉 favorite_id 自身）、prediction_ref（打分引用
      {history_id, score, ood}）。旧调用不传这些参数 → 落默认值
      （"" / [] / [] / [] / None），既有字段与校验分支完全不变。

    向后兼容：旧签名 create_record(favorite_id, conditions, outcome,
    strength, notes, operator) 的位置调用（第二个位置参数是 dict）仍然
    可用，参数自动按旧语义重排；conditions 里的旧键 "solvent" 自动映射
    到新标准键 "solvent_1"（新键已提供时不动）。
    """
    # 旧位置调用检测：create_record(fid, conditions_dict, outcome, ...)
    if isinstance(aldehyde_smiles, dict):
        legacy_cond = aldehyde_smiles
        legacy_outcome = amine_smiles if isinstance(amine_smiles, str) else ""
        legacy_strength = conditions if isinstance(conditions, str) else ""
        legacy_notes = outcome if isinstance(outcome, str) else ""
        legacy_operator = strength if isinstance(strength, str) else ""
        aldehyde_smiles, amine_smiles = "", ""
        conditions = legacy_cond
        outcome = legacy_outcome
        # 旧位置槽位为空时保留显式传入的关键字值（混合调用友好）
        strength = legacy_strength or strength
        notes = legacy_notes or notes
        operator = legacy_operator or operator

    status = (status or "final").strip()
    if status not in VALID_STATUSES:
        raise ValueError(f"status 必须是 {VALID_STATUSES} 之一，收到: {status!r}")
    is_draft = status == "draft"

    # 实验进展（独立维度）：不传/留空 → running；非法值中文报错
    progress_stated = _progress_stated(progress)  # 调用方是否表态了进展（决定是否套用下条规则）
    progress = _normalize_progress(progress)
    # 「进行中不记结果」（v2.2.0.1）：表态进展为 running 时结果一律归一为空串
    running_rule = progress_stated and _is_running(progress)

    experiment_no = (experiment_no or "").strip()
    if not is_draft and not experiment_no:
        raise ValueError("experiment_no 为必填字段（如 A5、G2-3），不能为空")

    outcome = _normalize_outcome_for_progress(progress, outcome) if running_rule \
        else (outcome or "").strip()
    if is_draft:
        if outcome and outcome not in VALID_OUTCOMES:
            raise ValueError(
                f"outcome 必须是 {VALID_OUTCOMES} 之一或留空，收到: {outcome!r}"
            )
    elif not running_rule and outcome not in VALID_OUTCOMES:
        # 进行中（running）已按规则归一为空串，不再要求「结果必填」；
        # 其余进展（finished / xrd_done）的 final 记录仍必须给出合法结果。
        raise ValueError(
            f"outcome 必须是 {VALID_OUTCOMES} 之一，收到: {outcome!r}"
        )

    if favorite_id is not None:
        fav = favorites_store.get_favorite(favorite_id)
        if fav is None:
            raise KeyError(f"收藏条目不存在，无法创建实验记录: {favorite_id}")
        aldehyde = fav.get("aldehyde", {"smiles": "", "cas": "", "name": ""})
        amine = fav.get("amine", {"smiles": "", "cas": "", "name": ""})
        snap = fav.get("latest_prediction")
        prediction_snapshot = (
            {
                "score": snap.get("score"),
                "std": snap.get("std"),
                "ood": snap.get("ood", ""),
            }
            if isinstance(snap, dict)
            else None
        )
    else:
        aldehyde_smiles = (aldehyde_smiles or "").strip()
        amine_smiles = (amine_smiles or "").strip()
        if not is_draft and (not aldehyde_smiles or not amine_smiles):
            raise ValueError(
                "游离记录（favorite_id=None）必须提供非空的醛/胺 SMILES"
            )
        aldehyde = favorites_store._monomer_obj(aldehyde_smiles)
        amine = favorites_store._monomer_obj(amine_smiles)
        prediction_snapshot = None

    cond = {k: "" for k in _CONDITION_KEYS}
    extra = dict(conditions or {})
    for old, new in _LEGACY_CONDITION_KEYS.items():
        if old in extra and not extra.get(new):
            extra[new] = extra[old]
    cond.update(extra)

    notes = (notes or "").strip()
    if not is_draft:
        notes = (
            f"实验编号：{experiment_no}" if not notes
            else f"实验编号：{experiment_no}；{notes}"
        )

    rec = {
        "schema_version": SCHEMA_VERSION,
        "record_type": RECORD_TYPE,
        "record_id": _next_id(),
        "experiment_no": experiment_no,
        "status": status,
        "progress": progress,
        "favorite_id": favorite_id,
        "aldehyde": aldehyde,
        "amine": amine,
        "prediction_id": None,
        "prediction_snapshot": prediction_snapshot,
        "conditions": cond,
        "outcome": outcome,
        "failure_class": None,
        "strength": strength or "",
        "notes": notes,
        "process_notes": (process_notes or "").strip(),
        "timeline": _sanitize_timeline(timeline or []),
        "self_summary": (self_summary or "").strip(),
        "mistakes": (mistakes or "").strip(),
        "attachments": [],
        "operator": operator or "",
        "date": _today(),
        "minimax_plan_no": None,
        # 讨论关联（v2.2.0.2）：只描述来源与关联资产，不参与任何校验分支
        "source": (source or "").strip(),
        "literature_refs": _normalize_literature_refs(literature_refs),
        "dft_job_ids": _normalize_str_list(dft_job_ids),
        "favorite_refs": [f for f in _normalize_str_list(favorite_refs)
                          if f != favorite_id],
        "prediction_ref": _normalize_prediction_ref(prediction_ref),
    }

    # 实验编号重复警告：同 favorite 下已存在相同 experiment_no 的记录时，
    # 仅在返回 dict 上加 duplicate_experiment_no=True（不落盘、不拦截保存，
    # 用户可能有意重复实验）
    duplicate = False
    if experiment_no and favorite_id is not None:
        duplicate = any(
            r.get("experiment_no") == experiment_no
            for r in list_records(favorite_id=favorite_id)
        )

    # 落盘经唯一写边界（v2.2.0.1）：新建记录本身不含响应派生键（experiment_date
    # 等由读取路径按 timeline 现算），返回值的键集与磁盘完全一致（既有契约）。
    _write(rec)

    # 回挂到收藏条目（游离记录不回挂）
    if favorite_id is not None:
        ids = list(fav.get("experiment_record_ids") or [])
        ids.append(rec["record_id"])
        favorites_store.update_favorite(favorite_id, experiment_record_ids=ids)

    if duplicate:
        rec["duplicate_experiment_no"] = True   # 响应专用标记：在落盘之后才挂上
    return rec


def list_records(favorite_id: str | None = None,
                 progress: str | None = None) -> list[dict]:
    """全部实验记录（可按 favorite_id / progress 过滤），按实验时间升序（时间线）。

    排序键用派生的 experiment_date（时间线首个时间点），取不到时回退 date；
    契约示例文件 example.json 不作为真实记录列出；损坏文件跳过。
    v2.2.0：progress 非空时只返回该实验进展的记录（留空/None 不筛选）；
    取值须属 PROGRESS_VALUES，否则 ValueError（中文提示并列出允许值）。
    """
    want_progress = ""
    if progress is not None:
        want_progress = str(progress).strip()
        if want_progress:
            want_progress = _validate_progress(want_progress)
    if not RECORDS_DIR.exists():
        return []
    recs = []
    for p in sorted(RECORDS_DIR.glob("rec_*.json")):
        if p.name == _EXAMPLE_FILE:
            continue
        rec = _read_file(p)
        if rec and _ID_RE.match(str(rec.get("record_id", ""))):
            if favorite_id is not None and rec.get("favorite_id") != favorite_id:
                continue
            rec = _normalize_record(rec)
            if want_progress and rec.get("progress") != want_progress:
                continue
            recs.append(rec)
    recs.sort(key=lambda r: (str(r.get("experiment_date")
                                 or r.get("date", "")),
                             str(r.get("record_id", ""))))
    return recs


def get_record(rec_id: str) -> dict | None:
    """按 record_id 取记录；不存在/损坏返回 None。"""
    if not rec_id or not isinstance(rec_id, str) or not _ID_RE.match(rec_id):
        return None
    path = RECORDS_DIR / f"{rec_id}.json"
    rec = _read_file(path) if path.exists() else None
    return _normalize_record(rec) if rec is not None else None


def delete_record(rec_id: str) -> bool:
    """删除记录：移除落盘文件，并从关联收藏的 experiment_record_ids 解挂。

    返回是否实际删除（记录不存在/损坏返回 False）。
    """
    rec = get_record(rec_id)
    if rec is None:
        return False
    fid = rec.get("favorite_id")
    if fid:
        fav = favorites_store.get_favorite(fid)
        if fav:
            ids = [r for r in (fav.get("experiment_record_ids") or [])
                   if r != rec_id]
            try:
                favorites_store.update_favorite(fid, experiment_record_ids=ids)
            except Exception as exc:  # 解挂失败不阻塞文件删除，仅告警
                logger.warning("删除记录 %s 时解挂收藏 %s 失败: %s", rec_id, fid, exc)
    try:
        (RECORDS_DIR / f"{rec_id}.json").unlink()
    except OSError as exc:
        logger.warning("删除记录文件 %s 失败: %s", rec_id, exc)
        return False
    # 一并清理该记录的附件目录（失败仅告警，不阻塞删除结果）
    att_dir = ATTACHMENTS_DIR / rec_id
    if att_dir.is_dir():
        import shutil
        try:
            shutil.rmtree(att_dir)
        except OSError as exc:
            logger.warning("删除记录 %s 附件目录失败: %s", rec_id, exc)
    return True


# ---------------------------------------------------------------------------
# 草稿编辑 / 转正式（update）
# ---------------------------------------------------------------------------

_UPDATABLE_FIELDS = (
    "experiment_no", "outcome", "strength", "notes", "operator",
    "process_notes", "self_summary", "mistakes",
)


def update_record(rec_id: str, fields: dict | None = None, **kwargs) -> dict:
    """更新记录字段（草稿继续编辑 / 转正式；正式记录同样支持全字段整体修改）。

    fields（或关键字）可含：
    - status："draft" 继续暂存（宽松校验）；"final" 转正式（走与创建一致
      的完整校验：experiment_no 必填、outcome 三选、游离记录 SMILES 非空，
      并把编号并入 notes 前缀）；
    - progress（v2.2.0，实验进展三选一互斥）：running / finished / xrd_done，
      非法值 ValueError（中文提示并列出允许值）；不传该字段则保持不变，
      传空串/None 亦视为不修改（沿用当前进展）；
    - progress / outcome（v2.2.0.1「进行中不记结果」）：本次写入**表态了**
      进展或结果，且写入后的进展为 running 时，outcome 一律规范化为空串 ""
      （不报错）；同时 final 的「结果必填」校验在进行中时解除。未表态进展
      的无关写入（备注 / 时间线 / 附件静默落盘等）不动 outcome，避免旧数据
      被静默清掉（前端编辑弹窗在进展为进行中且已有结果时会显式提示）；
    - experiment_no / outcome / strength / notes / operator / process_notes
      / self_summary / mistakes；
    - conditions：与现有 conditions 合并（九键外的额外键原样保留）；
    - timeline：时间点记录条目（附件元数据按 entry_id 回接服务端登记值）；
    - 讨论关联（v2.2.0.2，全部可选、仅在**显式传入**时覆盖，同样只归一形状
      不校验存在性）：source / literature_refs / dft_job_ids / favorite_refs
      / prediction_ref（口径见 create_record 与 LINK_FIELDS 注释）。
      传 None 的语义与各自字段的「空」一致（source→""、
      literature_refs/dft_job_ids/favorite_refs→[]、prediction_ref→None）。

    记录不存在 KeyError；校验失败 ValueError；返回更新后的完整记录。
    """
    rec = get_record(rec_id)
    if rec is None:
        raise KeyError(f"记录 {rec_id} 不存在")

    payload = dict(fields or {})
    payload.update(kwargs)

    target_status = str(payload.pop("status", rec.get("status", "final"))).strip()
    if target_status not in VALID_STATUSES:
        raise ValueError(
            f"status 必须是 {VALID_STATUSES} 之一，收到: {target_status!r}"
        )
    is_draft = target_status == "draft"
    # 写入前的状态：用于判断本次是否为「草稿转正式」（见下方必填豁免的说明）
    previous_status = str(rec.get("status") or "final").strip()
    # 本次写入是否表态了进展 / 结果（「进行中不记结果」规则的触发条件）
    progress_stated = _progress_stated(payload.get("progress"))
    outcome_stated = "outcome" in payload

    # 实验进展（与 status 独立）：显式传入才改，留空视为不修改
    if "progress" in payload:
        rec["progress"] = _normalize_progress(
            payload.pop("progress"), str(rec.get("progress") or DEFAULT_PROGRESS)
        )

    for key in _UPDATABLE_FIELDS:
        if key in payload:
            val = payload.pop(key)
            rec[key] = (val or "").strip() if isinstance(val, str) else (val or "")

    # 讨论关联字段（v2.2.0.2）：显式传入才覆盖，缺字段的记录保持原值不动
    if "source" in payload:
        rec["source"] = str(payload.pop("source") or "").strip()
    if "literature_refs" in payload:
        rec["literature_refs"] = _normalize_literature_refs(
            payload.pop("literature_refs"))
    if "dft_job_ids" in payload:
        rec["dft_job_ids"] = _normalize_str_list(payload.pop("dft_job_ids"))
    if "favorite_refs" in payload:
        rec["favorite_refs"] = [
            f for f in _normalize_str_list(payload.pop("favorite_refs"))
            if f != rec.get("favorite_id")
        ]
    if "prediction_ref" in payload:
        rec["prediction_ref"] = _normalize_prediction_ref(
            payload.pop("prediction_ref"))

    if "conditions" in payload:
        cond = dict(rec.get("conditions") or {})
        extra = dict(payload.pop("conditions") or {})
        for old, new in _LEGACY_CONDITION_KEYS.items():
            if old in extra and not extra.get(new):
                extra[new] = extra[old]
        cond.update(extra)
        rec["conditions"] = cond

    if "timeline" in payload:
        existing = {
            str(e.get("entry_id")): list(e.get("attachments") or [])
            for e in rec.get("timeline") or []
            if isinstance(e, dict)
        }
        rec["timeline"] = _sanitize_timeline(payload.pop("timeline"), existing)

    # 「进行中不记结果」（v2.2.0.1）：本次写入表态了进展或结果，且写入后的进展是
    # 「实验进行中」→ 结果一律归一为空串（""）。既挡住显式传入的结果，也清掉与
    # 「实验进行中」相矛盾的既有结果（前端切换进展时会给明确提示，不静默丢数据）。
    if (progress_stated or outcome_stated) and _is_running(rec.get("progress")):
        rec["outcome"] = EMPTY_OUTCOME

    # 草稿→正式 时补 notes 编号前缀（草稿保存时不加）
    rec["experiment_no"] = str(rec.get("experiment_no") or "").strip()
    if not is_draft:
        if not rec["experiment_no"]:
            raise ValueError("experiment_no 为必填字段（如 A5、G2-3），不能为空")
        outcome = str(rec.get("outcome") or "").strip()
        # 取值合法性：非空结果永远要求 film|partial|failed（进行中已归一为空串）
        if outcome and outcome not in VALID_OUTCOMES:
            raise ValueError(
                f"outcome 必须是 {VALID_OUTCOMES} 之一，收到: {outcome!r}"
            )
        # 「结果必填」豁免（v2.2.0.1）：进展为 running，且本次写入表态了进展/结果
        # （前端提交的正是「progress=running + outcome 为空」）或该记录本就是正式
        # 记录（例如新 UI 建的进行中记录在上传附件时静默落盘时间线）时，结果可为空。
        # 草稿转正式且调用方既未表态进展也未给结果时仍要求结果 —— 旧契约不放松，
        # 避免把「转正」做成一条没有结果记录。
        outcome_optional = _is_running(rec.get("progress")) and (
            progress_stated or outcome_stated or previous_status == "final"
        )
        if not outcome and not outcome_optional:
            raise ValueError(
                f"outcome 必须是 {VALID_OUTCOMES} 之一，收到: {outcome!r}"
            )
        if rec.get("favorite_id") is None:
            ald = str((rec.get("aldehyde") or {}).get("smiles") or "").strip()
            amine = str((rec.get("amine") or {}).get("smiles") or "").strip()
            if not ald or not amine:
                raise ValueError(
                    "游离记录（favorite_id=None）必须提供非空的醛/胺 SMILES"
                )
        prefix = f"实验编号：{rec['experiment_no']}"
        notes = str(rec.get("notes") or "").strip()
        if notes.startswith("实验编号："):
            # 正式记录整体编辑时若修改了 experiment_no，刷新 notes 中残留的旧编号前缀
            body = re.sub(r"^实验编号：[^；\n]*；?", "", notes).strip()
            rec["notes"] = prefix if not body else f"{prefix}；{body}"
        else:
            rec["notes"] = prefix if not notes else f"{prefix}；{notes}"
    else:
        outcome = str(rec.get("outcome") or "").strip()
        if outcome and outcome not in VALID_OUTCOMES:
            raise ValueError(
                f"outcome 必须是 {VALID_OUTCOMES} 之一或留空，收到: {outcome!r}"
            )
        rec["outcome"] = outcome

    rec["status"] = target_status

    # 唯一写边界（v2.2.0.1）：落盘时剥离 experiment_date / date_source /
    # date_label / date_confidence —— 本函数拿到的 rec 来自 get_record()，里面带的是
    # **本次改动之前**算出的派生值，直接写盘会与刚改过的 timeline 自相矛盾
    # （实测：PUT 改时间线后磁盘 experiment_date 仍是旧时间线的日期）。
    _write(rec)
    # 响应补回**重算后**的派生值（与 GET 读回、与读取路径 _normalize_record 同一口径）：
    # 改动后的 timeline 已经在 rec 上，重算即新鲜值，避免「PUT 响应比磁盘旧、
    # 下一次无关写入又把它翻新」这种两次写之间来回跳的不一致。
    return _normalize_record(rec)


# ---------------------------------------------------------------------------
# 实验过程时间线附件（上传 / 下载 / 删除）
# ---------------------------------------------------------------------------


def _attachment_meta(rec: dict, attachment_id: str) -> tuple[dict, dict] | None:
    """在记录时间线中定位附件，返回 (entry, meta)；找不到返回 None。"""
    for entry in rec.get("timeline") or []:
        if not isinstance(entry, dict):
            continue
        for meta in entry.get("attachments") or []:
            if isinstance(meta, dict) and meta.get("attachment_id") == attachment_id:
                return entry, meta
    return None


def add_attachment(rec_id: str, entry_id: str,
                   filename: str, data: bytes) -> dict:
    """给某时间点条目登记附件：写盘 + 元数据并入记录 json，返回附件元数据。

    限制：单文件 ≤20MB（ValueError）；扩展名须属常见图片/pdf/文档类型
    （ValueError）；entry_id 必须已存在于记录时间线（KeyError）。
    """
    rec = get_record(rec_id)
    if rec is None:
        raise KeyError(f"记录 {rec_id} 不存在")
    entry = next(
        (e for e in rec.get("timeline") or []
         if isinstance(e, dict) and e.get("entry_id") == entry_id),
        None,
    )
    if entry is None:
        raise KeyError(f"时间点条目 {entry_id} 不存在于记录 {rec_id}")

    if len(data) > MAX_ATTACHMENT_BYTES:
        raise ValueError(
            f"附件超过大小限制（{MAX_ATTACHMENT_BYTES // 1024 // 1024}MB）"
        )
    safe_name = Path(filename or "file").name
    ext = Path(safe_name).suffix.lower()
    if ext not in ALLOWED_ATTACHMENT_EXTS:
        raise ValueError(f"不支持的附件类型: {ext or '（无扩展名）'}")

    attachment_id = f"att_{uuid.uuid4().hex[:10]}"
    dest_dir = ATTACHMENTS_DIR / rec_id
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / f"{attachment_id}{ext}"
    dest.write_bytes(data)

    meta = {
        "attachment_id": attachment_id,
        "filename": safe_name,
        "ext": ext,
        "is_image": ext in IMAGE_ATTACHMENT_EXTS,
        "size": len(data),
        "uploaded_at": datetime.now().astimezone().isoformat(timespec="seconds"),
    }
    entry.setdefault("attachments", []).append(meta)
    # 经唯一写边界落盘（v2.2.0.1）：rec 来自 get_record()、带读取期派生键，
    # 直接写盘会把它们（陈旧或与附件无关的副本）留在文件里。
    _write(rec)
    return meta


def get_attachment_path(rec_id: str,
                        attachment_id: str) -> tuple[Path, dict] | None:
    """按附件 id 返回 (文件路径, 元数据)；记录/附件不存在或文件丢失返回 None。"""
    rec = get_record(rec_id)
    if rec is None:
        return None
    found = _attachment_meta(rec, attachment_id)
    if found is None:
        return None
    _, meta = found
    path = ATTACHMENTS_DIR / rec_id / f"{attachment_id}{meta.get('ext', '')}"
    if not path.is_file():
        return None
    return path, meta


def remove_attachment(rec_id: str, attachment_id: str) -> bool:
    """删除附件：移除文件并从记录时间线元数据中摘除；返回是否实际删除。"""
    rec = get_record(rec_id)
    if rec is None:
        return False
    found = _attachment_meta(rec, attachment_id)
    if found is None:
        return False
    entry, meta = found
    entry["attachments"] = [
        m for m in entry.get("attachments") or []
        if m.get("attachment_id") != attachment_id
    ]
    path = ATTACHMENTS_DIR / rec_id / f"{attachment_id}{meta.get('ext', '')}"
    try:
        if path.is_file():
            path.unlink()
    except OSError as exc:
        logger.warning("删除附件文件 %s 失败: %s", path.name, exc)
    _write(rec)   # 唯一写边界：同 add_attachment，剥离读取期派生键
    return True
