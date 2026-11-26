"""科研知识库结构化条目（v1.9.0）：文献 LLM 提取 → 分组审核 → 入库检索。

落盘：user_data_root()/literature/knowledge_entries.jsonl（追加式）。

条目 schema（详见 docs/科研知识库文献结构化提取与入图方案.md §2）：
- 所有条目必须挂 group_id（文献内实验组编号）与 evidence（原文依据）；
- kind ∈ monomer/monomer_pair/film_outcome/condition/characterization/
  property/conclusion/dft；
- characterization 带 technique（15 类，含 separation_selectivity 与 dft）
  与 metrics[{name, value, unit}]（数值化，可跨文献检索）；
- film_outcome 含负样本（film_label=0）。
"""

from __future__ import annotations

import hashlib
import copy
import json
import logging
import re
import threading
import uuid
from datetime import datetime
from pathlib import Path

try:
    from src import runtime_config
except ImportError:  # pragma: no cover
    import runtime_config  # type: ignore

logger = logging.getLogger(__name__)

ENTRIES_PATH = runtime_config.user_data_root() / "literature" / "knowledge_entries.jsonl"

ALLOWED_KINDS = {
    "monomer", "monomer_pair", "film_outcome", "condition",
    "characterization", "property", "conclusion", "dft",
}
ALLOWED_TECHNIQUES = {
    "PXRD", "FTIR", "BET", "SEM", "TEM", "AFM", "PL", "UVVis", "NMR",
    "TGA", "XPS", "contact_angle", "separation_flux",
    "separation_selectivity", "mechanical", "photocatalysis",
    "electrochem", "dft",
}
ALLOWED_LABELS = {0.0, 0.5, 1.0}
CLAIM_TYPES = {"reported_fact", "author_interpretation", "calculated_value",
               "exploration_hypothesis"}
REVIEW_STATUSES = {"unreviewed", "agent_checked", "human_verified", "disputed",
                   "rejected"}
OUTCOME_STATES = {"success", "failed", "not_attempted", "not_reported", "uncertain"}
UNKNOWN_OUTCOMES = OUTCOME_STATES - {"success", "failed"}
FILM_TYPES = {"freestanding", "supported", "unknown"}
_EVIDENCE_DEFAULTS = {
    "evidence_schema_version": 1, "experiment_event_id": "", "source_locator": {},
    "source_locators": [], "field_evidence": {},
    "candidate_source_locators": [], "field_review_status": {},
    "identity_review_status": "", "observation": {}, "film_type_observed": "",
    "film_type_sought": "", "outcome_definition": "",
    "claim_type": "reported_fact", "review_status": "unreviewed",
    "reviewed_by": "", "reviewed_at": "", "outcome_state": "uncertain",
    "film_type": "unknown", "raw_values": {}, "normalized_values": {},
    "condition_entry_ids": [], "training_eligible": False, "revision": 1,
    "revision_history": [],
}
_ID_RE = re.compile(r"^ke_[0-9a-f]{12}$")
_lock = threading.Lock()

# 表征技术别名（v1.9.3 修复）：LLM 常写 XRD / IR / UV-Vis / DSC 等变体，
# 统一映射到 ALLOWED_TECHNIQUES 的规范写法。
_TECHNIQUE_ALIASES = {
    "XRD": "PXRD", "POWDER_XRD": "PXRD", "WAXD": "PXRD", "GIWAXS": "PXRD",
    "IR": "FTIR", "FT_IR": "FTIR", "ATR_FTIR": "FTIR", "ATR": "FTIR",
    "UV_VIS": "UVVis", "UV_VISIBLE": "UVVis", "UVVIS": "UVVis",
    "UV_VIS_SPECTROSCOPY": "UVVis", "UV": "UVVis",
    "SOLID_STATE_NMR": "NMR", "SSNMR": "NMR", "13C_NMR": "NMR",
    "TG": "TGA", "TGA_DSC": "TGA", "TG_DSC": "TGA", "DSC": "TGA",
    "FE_SEM": "SEM", "FESEM": "SEM", "HRTEM": "TEM", "TEM_EDS": "TEM",
    "N2_ADSORPTION": "BET", "N2_SORPTION": "BET", "BJH": "BET",
    "SURFACE_AREA": "BET", "POROSIMETRY": "BET",
    "CONTACT_ANGLE": "contact_angle", "WATER_CONTACT_ANGLE": "contact_angle",
    "FLUX": "separation_flux", "WATER_FLUX": "separation_flux",
    "PERMEANCE": "separation_flux", "PERMEABILITY": "separation_flux",
    "SELECTIVITY": "separation_selectivity",
    "REJECTION": "separation_selectivity", "SIEVING": "separation_selectivity",
    "TENSILE": "mechanical", "YOUNG_MODULUS": "mechanical",
    "MECHANICAL_STRENGTH": "mechanical",
    "PHOTOCATALYTIC": "photocatalysis", "PHOTOCATALYSIS": "photocatalysis",
    "ELECTROCHEMICAL": "electrochem", "EIS": "electrochem",
    "DFT_CALCULATION": "dft", "DFT_CALCULATIONS": "dft",
    "COMPUTATIONAL": "dft", "COMPUTATION": "dft",
}


def normalize_technique(raw) -> str:
    """表征技术 → 规范写法（大小写/连字符/别名容错）；无法识别返回空串。

    v1.9.3 修复：旧实现 `upper()` 后与白名单直接比对，导致白名单里小写混合的
    规范名（UVVis / contact_angle / separation_flux / separation_selectivity /
    mechanical / photocatalysis / electrochem / dft）**永远校验失败**——
    而解析 prompt 恰好要求这些写法，导致大量 characterization 条目被拒。
    """
    key = re.sub(r"[\s\-]+", "_", _clean_str(raw)).upper()
    if not key:
        return ""
    if key in _TECHNIQUE_ALIASES:
        return _TECHNIQUE_ALIASES[key]
    lookup = {t.upper(): t for t in ALLOWED_TECHNIQUES}
    return lookup.get(key, "")


def _now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _new_id() -> str:
    return f"ke_{uuid.uuid4().hex[:12]}"


_LOAD_CACHE: dict = {"stamp": None, "rows": None}


def _parse_entries_file(path: Path) -> list[dict]:
    """解析条目 JSONL（唯一实现，检索层与入库层共用，避免两套解析器漂移）。"""
    out: list[dict] = []
    if not path.is_file():
        return out
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except Exception:
                continue
            if isinstance(obj, dict):
                out.append(evidence_view(obj))
    except Exception as exc:
        logger.warning("条目库读取失败（按空处理）: %s", exc)
    return out


def load_entries_from(path: str | Path) -> list[dict]:
    """只读解析指定 JSONL（与 _load 同一套保守默认），供检索层复用。"""
    return _parse_entries_file(Path(path))


def _load() -> list[dict]:
    # F4：按 (路径, mtime, size) 缓存解析结果。检索/入库每次都会调 _load，
    # 全库 1.1 万条时重解析是主要延迟来源。
    try:
        st = ENTRIES_PATH.stat()
        stamp = (str(ENTRIES_PATH), st.st_mtime_ns, st.st_size)
    except OSError:
        stamp = None
    if (stamp is not None and _LOAD_CACHE.get("stamp") == stamp
            and _LOAD_CACHE.get("rows") is not None):
        return [dict(r) for r in _LOAD_CACHE["rows"]]
    rows = _parse_entries_file(ENTRIES_PATH)
    if stamp is not None:
        _LOAD_CACHE["stamp"] = stamp
        _LOAD_CACHE["rows"] = rows
    return [dict(r) for r in rows]


def _save(rows: list[dict]) -> None:
    _LOAD_CACHE["stamp"] = None
    _LOAD_CACHE["rows"] = None
    ENTRIES_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = ENTRIES_PATH.with_name(ENTRIES_PATH.name + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    tmp.replace(ENTRIES_PATH)


def _clean_str(v) -> str:
    return str(v or "").strip()


def evidence_view(rec: dict) -> dict:
    """Add conservative metadata to a legacy record without writing or relabeling it."""
    out = copy.deepcopy(_EVIDENCE_DEFAULTS)
    out.update(copy.deepcopy(rec))
    from .provenance import classify
    out['provenance'] = classify(rec)
    # F2：区分“显式判定为 uncertain”与“老条目根本没有该字段”，
    # 供前端避免把存量条目一律显示成“结果待核验”。
    out["outcome_state_explicit"] = "outcome_state" in rec
    return out


def _normalize_locator(value: dict) -> dict:
    if not isinstance(value, dict):
        raise ValueError("source_locator 必须是对象")
    locator = copy.deepcopy(value)
    for field in ("file_id", "source_file", "sha256", "printed_page", "table",
                  "figure", "row", "quote"):
        if field in locator:
            locator[field] = _clean_str(locator[field])
    if locator.get("sha256"):
        locator["sha256"] = locator["sha256"].lower()
        if not re.fullmatch(r"[0-9a-f]{64}", locator["sha256"]):
            raise ValueError("source_locator.sha256 必须为64位十六进制")
    if locator.get("pdf_page") is not None:
        page = locator["pdf_page"]
        if isinstance(page, bool) or not re.fullmatch(r"[1-9][0-9]*", str(page)):
            raise ValueError("source_locator.pdf_page 必须为从1开始的整数")
        locator["pdf_page"] = int(page)
    return locator


def _evidence_metadata(rec: dict) -> dict:
    out = copy.deepcopy(_EVIDENCE_DEFAULTS)
    for field, allowed in (("claim_type", CLAIM_TYPES),
                           ("review_status", REVIEW_STATUSES),
                           ("outcome_state", OUTCOME_STATES),
                           ("film_type", FILM_TYPES)):
        value = _clean_str(rec.get(field)) or out[field]
        if value not in allowed:
            raise ValueError(f"{field} 必须是 {sorted(allowed)} 之一")
        out[field] = value
    for field in ("experiment_event_id", "reviewed_by", "reviewed_at",
                  "identity_review_status", "film_type_observed", "film_type_sought",
                  "outcome_definition"):
        out[field] = _clean_str(rec.get(field))
    for field in ("source_locator", "raw_values", "normalized_values",
                  "field_review_status", "observation"):
        value = rec.get(field, {})
        if not isinstance(value, dict):
            raise ValueError(f"{field} 必须是对象")
        out[field] = copy.deepcopy(value)
    out["source_locator"] = _normalize_locator(out["source_locator"])
    locators = rec.get("source_locators", [])
    if not isinstance(locators, list):
        raise ValueError("source_locators 必须是列表")
    out["source_locators"] = [_normalize_locator(value) for value in locators]
    candidates = rec.get("candidate_source_locators", [])
    if not isinstance(candidates, list):
        raise ValueError("candidate_source_locators 必须是列表")
    out["candidate_source_locators"] = [_normalize_locator(value) for value in candidates]
    field_evidence = rec.get("field_evidence", {})
    if not isinstance(field_evidence, dict):
        raise ValueError("field_evidence 必须是对象")
    for field, values in field_evidence.items():
        if not isinstance(values, list):
            raise ValueError("field_evidence 每个字段必须为定位对象列表")
        out["field_evidence"][str(field)] = [_normalize_locator(value) for value in values]
    ids = rec.get("condition_entry_ids", [])
    if not isinstance(ids, list):
        raise ValueError("condition_entry_ids 必须是列表")
    out["condition_entry_ids"] = list(dict.fromkeys(
        _clean_str(value) for value in ids if _clean_str(value)))
    requested = rec.get("training_eligible", False)
    if not isinstance(requested, bool):
        raise ValueError("training_eligible 必须是布尔值")
    out["training_eligible"] = requested
    return out


def _same_experiment(left: dict, right: dict) -> bool:
    if str(left.get("paper_id") or "") != str(right.get("paper_id") or ""):
        return False
    event = _clean_str(left.get("experiment_event_id"))
    if event:
        return event == _clean_str(right.get("experiment_event_id"))
    return (not right.get("experiment_event_id") and
            str(left.get("group_id") or "") == str(right.get("group_id") or ""))


def training_readiness(entry: dict, *, related_entries: list[dict] | None = None) -> dict:
    """Return an explicit opt-in gate; storage/graph status is never scientific review.

    Related conditions must belong to the same paper and experimental event.
    Stable condition_entry_ids alone are not proof that those records exist.
    """
    reasons = []
    from .provenance import is_generated
    if is_generated(entry):
        reasons.append('generated_sample_not_reported_experiment')
    related_entries = [row for row in (related_entries or []) if not is_generated(row)]
    if entry.get("training_eligible") is not True:
        reasons.append("training_not_requested")
    if entry.get("kind") != "film_outcome":
        reasons.append("not_film_outcome")
    if entry.get("review_status") != "human_verified":
        reasons.append("human_review_required")
    if not _clean_str(entry.get("reviewed_by")):
        reasons.append("reviewer_required")
    if not _clean_str(entry.get("experiment_event_id")):
        reasons.append("experiment_event_id_required")
    locator = entry.get("source_locator") or {}
    if not isinstance(locator, dict):
        locator = {}
    if not (locator.get("file_id") or locator.get("source_file")):
        reasons.append("source_file_required")
    if not re.fullmatch(r"[0-9a-fA-F]{64}", str(locator.get("sha256") or "")):
        reasons.append("source_sha256_required")
    page = locator.get("pdf_page")
    if isinstance(page, bool) or not re.fullmatch(r"[1-9][0-9]*", str(page or "")):
        reasons.append("source_page_required")
    if not _clean_str(locator.get("quote")):
        reasons.append("source_quote_required")
    state = entry.get("outcome_state")
    if state not in {"success", "failed"}:
        reasons.append("explicit_outcome_required")
    label = entry.get("film_label")
    if label not in ALLOWED_LABELS or (state == "failed" and label != 0.0) or (
            state == "success" and label == 0.0):
        reasons.append("outcome_label_inconsistent")
    if entry.get("claim_type") != "reported_fact":
        reasons.append("reported_fact_required")
    field_reviews = entry.get("field_review_status")
    if not isinstance(field_reviews, dict) or not field_reviews:
        # F3：逐字段核验必须是显式动作。空/缺失不再等同于“没有待核项”。
        reasons.append("field_review_required")
    elif any(status != "human_verified" for status in field_reviews.values()):
        reasons.append("field_review_incomplete")
    if entry.get("identity_review_status") not in (None, "", "human_verified"):
        reasons.append("identity_review_incomplete")
    try:
        from rdkit import Chem
        valid_pair = all(_clean_str(entry.get(key)) and
                         Chem.MolFromSmiles(entry[key]) is not None
                         for key in ("ald_smiles", "amine_smiles"))
    except Exception:
        valid_pair = False
    if not valid_pair:
        reasons.append("valid_monomer_structures_required")
    linked = bool(entry.get("conditions")) and isinstance(entry.get("conditions"), dict)
    requested_ids = set(entry.get("condition_entry_ids") or [])
    for other in related_entries or []:
        if (other.get("kind") == "condition" and other.get("conditions")
                and _same_experiment(entry, other)
                and (not requested_ids or other.get("entry_id") in requested_ids)
                and other.get("review_status") == "human_verified"
                and _clean_str(other.get("reviewed_by"))
                and all(status == "human_verified" for status in
                        (other.get("field_review_status") or {}).values())):
            linked = True
    if not linked:
        reasons.append("experiment_conditions_required")
    # A disputed experimental identity or recipe must be resolved/split before
    # one of its claims can be copied to a training queue.
    related = [other for other in related_entries or [] if _same_experiment(entry, other)]
    for field in ("ald_smiles", "amine_smiles", "film_label"):
        own = entry.get(field)
        if any(other.get(field) is not None and other.get(field) != ""
               and own is not None and other[field] != own for other in related):
            reasons.append(f"conflicting_{field}")
    known_states = {other.get("outcome_state") for other in related
                    if other.get("outcome_state") in {"success", "failed"}}
    if state in {"success", "failed"}:
        known_states.add(state)
    if len(known_states) > 1:
        reasons.append("conflicting_outcome_state")
    conditions_by_key = {}
    for other in [entry] + related:
        for key, value in (other.get("conditions") or {}).items():
            if value not in (None, ""):
                conditions_by_key.setdefault(key, set()).add(
                    json.dumps(value, ensure_ascii=False, sort_keys=True))
    if any(len(values) > 1 for values in conditions_by_key.values()):
        reasons.append("conflicting_conditions")
    return {"eligible": not reasons, "reasons": reasons}


_CONTENT_FIELDS = (
    "kind", "group_id", "experiment_event_id", "experiment", "evidence", "source", "source_db",
    "source_file", "source_locator", "source_locators", "field_evidence",
    "claim_type", "ald_smiles", "amine_smiles",
    "stoichiometry", "topology", "synthesis_method", "film_label", "outcome_state",
    "film_type", "monomer_smiles", "monomer_role", "monomer_cas", "conditions",
    "technique", "sample", "metrics", "conclusion", "property_name", "dft_method",
    "dft_target", "figure_ids", "raw_values", "normalized_values", "condition_entry_ids",
    "candidate_source_locators", "observation", "film_type_observed",
    "film_type_sought", "outcome_definition",
)


def _content_key(rec: dict) -> str:
    view = evidence_view(rec)
    body = {key: view.get(key) for key in _CONTENT_FIELDS}
    return json.dumps(body, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def validate_entry(rec: dict, *, related_entries: list[dict] | None = None) -> dict:
    """逐字段校验并规范化；失败抛 ValueError（中文原因）。"""
    kind = _clean_str(rec.get("kind"))
    if kind not in ALLOWED_KINDS:
        raise ValueError(f"kind 必须是 {sorted(ALLOWED_KINDS)} 之一")
    group_id = _clean_str(rec.get("group_id"))
    if not group_id:
        raise ValueError("group_id（文献内实验组编号）不能为空")
    evidence = _clean_str(rec.get("evidence"))
    if not evidence:
        raise ValueError("evidence（原文依据）不能为空")
    out = {
        "kind": kind,
        "group_id": group_id,
        "experiment": _clean_str(rec.get("experiment")),
        "evidence": evidence,
        "source": _clean_str(rec.get("source")) or "llm_extract",
        "status": "confirmed",
        "graph_indexed": False,
    }
    out.update(_evidence_metadata(rec))
    if 'source_db' in rec:
        out['source_db'] = _clean_str(rec['source_db'])
    # 按 kind 校验关键字段
    if kind in ("monomer_pair", "film_outcome"):
        ald = _clean_str(rec.get("ald_smiles"))
        amine = _clean_str(rec.get("amine_smiles"))
        if not ald or not amine:
            raise ValueError(f"{kind} 必须提供 ald_smiles 与 amine_smiles")
        out["ald_smiles"] = ald
        out["amine_smiles"] = amine
        out["stoichiometry"] = _clean_str(rec.get("stoichiometry"))
        out["topology"] = _clean_str(rec.get("topology"))
        out["synthesis_method"] = _clean_str(rec.get("synthesis_method"))
    if kind == "film_outcome":
        if rec.get("film_label") is None and rec.get("outcome_state") in UNKNOWN_OUTCOMES:
            out["film_label"] = None
        else:
            try:
                label = float(rec.get("film_label"))
            except (TypeError, ValueError):
                raise ValueError("film_outcome 必须提供 film_label（0/0.5/1）")
            if label not in ALLOWED_LABELS:
                raise ValueError(f"film_label 必须是 {sorted(ALLOWED_LABELS)} 之一")
            out["film_label"] = label
    if kind == "monomer":
        smi = _clean_str(rec.get("monomer_smiles"))
        if not smi:
            raise ValueError("monomer 必须提供 monomer_smiles")
        out["monomer_smiles"] = smi
        out["monomer_role"] = _clean_str(rec.get("monomer_role"))
        out["monomer_cas"] = _clean_str(rec.get("monomer_cas"))
    if kind == "condition" or "conditions" in rec:
        cond = rec.get("conditions")
        if not isinstance(cond, dict):
            cond = {}
        out["conditions"] = {
            k: _clean_str(v) for k, v in cond.items() if _clean_str(v)
        }
    if kind == "characterization":
        technique = normalize_technique(rec.get("technique"))
        if not technique:
            raise ValueError(
                f"technique 必须是 {sorted(ALLOWED_TECHNIQUES)} 之一"
                f"（或常见别名，如 XRD→PXRD / IR→FTIR / UV-Vis→UVVis）")
        out["technique"] = technique
        out["sample"] = _clean_str(rec.get("sample"))
        metrics = rec.get("metrics")
        if not isinstance(metrics, list):
            metrics = []
        cleaned = []
        for m in metrics:
            if not isinstance(m, dict):
                continue
            name = _clean_str(m.get("name"))
            if not name:
                continue
            try:
                value = float(m["value"])
            except (TypeError, ValueError, KeyError):
                continue
            cleaned.append({"name": name, "value": value,
                            "unit": _clean_str(m.get("unit"))})
        conclusion = _clean_str(rec.get("conclusion"))
        if not cleaned and not conclusion:
            raise ValueError(
                "characterization 必须至少一条 metrics[{name,value}]，"
                "或给出定性结论（conclusion）")
        out["metrics"] = cleaned
        out["conclusion"] = conclusion
        # 无定量指标、仅定性描述的条目如实标注（前端/检索可区分）
        out["qualitative"] = not cleaned
    if kind == "property":
        out["property_name"] = _clean_str(rec.get("property_name"))
        out["conclusion"] = _clean_str(rec.get("conclusion"))
        metrics = rec.get("metrics")
        if isinstance(metrics, list):
            cleaned = []
            for m in metrics:
                if not isinstance(m, dict):
                    continue
                name = _clean_str(m.get("name"))
                if not name:
                    continue
                try:
                    value = float(m["value"])
                except (TypeError, ValueError, KeyError):
                    continue
                cleaned.append({"name": name, "value": value,
                                "unit": _clean_str(m.get("unit"))})
            out["metrics"] = cleaned
    if kind == "conclusion":
        out["conclusion"] = _clean_str(rec.get("conclusion"))
    if kind == "dft":
        out["dft_method"] = _clean_str(rec.get("dft_method"))
        out["dft_target"] = _clean_str(rec.get("dft_target"))
        metrics = rec.get("metrics")
        if isinstance(metrics, list):
            cleaned = []
            for m in metrics:
                if not isinstance(m, dict):
                    continue
                name = _clean_str(m.get("name"))
                if not name:
                    continue
                try:
                    value = float(m["value"])
                except (TypeError, ValueError, KeyError):
                    continue
                cleaned.append({"name": name, "value": value,
                                "unit": _clean_str(m.get("unit"))})
            out["metrics"] = cleaned
        out["conclusion"] = _clean_str(rec.get("conclusion"))
    fig_ids = rec.get("figure_ids")
    if isinstance(fig_ids, list):
        out["figure_ids"] = [str(x).strip() for x in fig_ids if str(x).strip()]
    # v1.9.3（问题 2）：来源附件标注（主文 / SI 第 n 份），便于核对证据出处
    out["source_file"] = _clean_str(rec.get("source_file"))
    if out["training_eligible"]:
        gate = training_readiness({**out, "paper_id": _clean_str(rec.get("paper_id"))},
                                  related_entries=related_entries)
        if not gate["eligible"]:
            raise ValueError("training_eligible 门禁未通过：" + ", ".join(gate["reasons"]))
    return out


def annotate_entries(records: list[dict]) -> list[dict]:
    """给 LLM 解析预览的条目逐条做**试校验**标注（v1.9.3）。

    背景：批量入库是原子操作（一条不合法整批失败）。LLM 常输出字段不全的条目
    （如 monomer_pair 但 SMILES 为空），前端若默认全选会导致「入库失败」而看不出
    是哪一条的问题。本函数返回带 `valid` / `invalid_reason` 的副本，供前端默认
    只勾选合法条目、并标出不合法原因。
    """
    out: list[dict] = []
    for rec in records or []:
        item = dict(rec) if isinstance(rec, dict) else {}
        try:
            validate_entry(item)
            item["valid"] = True
            item["invalid_reason"] = ""
        except ValueError as exc:
            item["valid"] = False
            item["invalid_reason"] = str(exc)
        out.append(item)
    return out


def add_entries(paper_id: str, records: list[dict]) -> list[dict]:
    """批量入库（原子：全部校验通过才写入）。返回带 entry_id 的条目列表。

    校验失败时 ValueError 带**条目序号与 kind**，便于前端定位问题条目。
    """
    paper_id = _clean_str(paper_id)
    if not paper_id:
        raise ValueError("paper_id 不能为空")
    if not records:
        raise ValueError("条目列表为空")
    with _lock:
        rows = _load()
        # Related raw rows are used only for the explicit training gate. Every row
        # is still independently validated before any write occurs.
        related = rows + [{**rec, "paper_id": paper_id} for rec in records
                          if isinstance(rec, dict)]
        validated = []
        for idx, rec in enumerate(records, 1):
            kind = _clean_str((rec or {}).get("kind")) if isinstance(rec, dict) else ""
            try:
                validated.append(validate_entry({**rec, "paper_id": paper_id},
                                                related_entries=related))
            except (ValueError, TypeError) as exc:
                raise ValueError(f"第 {idx} 条（kind={kind or '未知'}）校验失败：{exc}")
        existing = {(str(row.get("paper_id")), _content_key(row)): row for row in rows}
        now = _now()
        result = []
        changed = False
        for rec in validated:
            key = (paper_id, _content_key(rec))
            if key in existing:
                # Re-extraction must not replace a reviewer decision or allocate
                # a second id for the same scientific claim and source location.
                result.append(copy.deepcopy(existing[key]))
                continue
            rec["entry_id"] = _new_id()
            rec["paper_id"] = paper_id
            rec["created_at"] = now
            rec["updated_at"] = now
            rows.append(rec)
            existing[key] = rec
            result.append(copy.deepcopy(rec))
            changed = True
        if changed:
            _save(rows)
    return result


def get_entry(entry_id: str) -> dict | None:
    if not _ID_RE.match(entry_id or ""):
        return None
    for r in _load():
        if r.get("entry_id") == entry_id:
            return dict(r)
    return None


def list_entries(paper_id: str | None = None, kind: str | None = None,
                 technique: str | None = None, film_label: float | None = None,
                 metric: str | None = None, min_value: float | None = None,
                 max_value: float | None = None) -> list[dict]:
    """跨文献检索（含数值范围）。paper_id 精确过滤，其余按需组合。"""
    out = []
    for r in _load():
        if paper_id and r.get("paper_id") != str(paper_id):
            continue
        if kind and r.get("kind") != kind:
            continue
        if technique and (r.get("technique") or "").upper() != technique.upper():
            continue
        if film_label is not None:
            if r.get("kind") != "film_outcome" \
                    or r.get("film_label") is None \
                    or float(r.get("film_label", -1)) != float(film_label):
                continue
        if metric:
            matched = False
            for m in (r.get("metrics") or []):
                if m.get("name") != metric:
                    continue
                v = float(m.get("value"))
                if min_value is not None and v < min_value:
                    continue
                if max_value is not None and v > max_value:
                    continue
                matched = True
                break
            if not matched:
                continue
        out.append(dict(r))
    out.sort(key=lambda r: r.get("created_at") or "", reverse=True)
    return out


def update_entry(entry_id: str, rec: dict) -> dict | None:
    """编辑条目（整体重校验后替换）；不存在返回 None。"""
    with _lock:
        rows = _load()
        for i, r in enumerate(rows):
            if r.get("entry_id") == entry_id:
                merged = {**r, **{k: v for k, v in rec.items()
                                 if k not in {"entry_id", "paper_id", "revision",
                                              "revision_history", "created_at"}}}
                changed = _content_key(merged) != _content_key(r)
                if changed:
                    # A prior review applies to the prior claim. A separate review
                    # action is required after changing conditions/identity/evidence.
                    merged.update(review_status="unreviewed", reviewed_by="",
                                  reviewed_at="", training_eligible=False)
                    merged["field_review_status"] = {
                        field: "unreviewed" for field in
                        (merged.get("field_review_status") or {})}
                    if merged.get("identity_review_status"):
                        merged["identity_review_status"] = "unreviewed"
                validated = validate_entry(merged, related_entries=rows)
                validated["entry_id"] = entry_id
                validated["paper_id"] = r.get("paper_id")
                validated["created_at"] = r.get("created_at") or _now()
                validated["updated_at"] = _now()
                validated["graph_indexed"] = False if changed else r.get("graph_indexed", False)
                history = copy.deepcopy(r.get("revision_history") or [])
                previous = {k: copy.deepcopy(v) for k, v in r.items()
                            if k != "revision_history"}
                previous["archived_at"] = _now()
                history.append(previous)
                validated["revision_history"] = history
                validated["revision"] = int(r.get("revision") or 1) + 1
                rows[i] = validated
                _save(rows)
                return dict(validated)
    return None


def delete_entry(entry_id: str) -> dict | None:
    """删除条目（返回被删条目供撤图回调）。"""
    with _lock:
        rows = _load()
        for i, r in enumerate(rows):
            if r.get("entry_id") == entry_id:
                del rows[i]
                _save(rows)
                return dict(r)
    return None


def mark_graph_indexed(entry_id: str, indexed: bool = True) -> bool:
    return mark_graph_indexed_many([entry_id], indexed) > 0


def mark_graph_indexed_many(entry_ids: list[str], indexed: bool = True) -> int:
    """Update only derived graph state in one atomic save, without re-reviewing claims."""
    targets = set(entry_ids)
    matched = 0
    changed = False
    with _lock:
        rows = _load()
        for r in rows:
            if r.get("entry_id") in targets:
                matched += 1
                if bool(r.get("graph_indexed")) != bool(indexed):
                    r["graph_indexed"] = bool(indexed)
                    r["updated_at"] = _now()
                    changed = True
        if changed:
            _save(rows)
    return matched


def group_by(entries: list[dict]) -> dict[str, list[dict]]:
    """按 group_id 分组（保持传入顺序）。"""
    groups: dict[str, list[dict]] = {}
    for e in entries:
        groups.setdefault(str(e.get("group_id") or "未分组"), []).append(e)
    return groups


# ---------------------------------------------------------------- 图谱历史导入（v1.9.2）

# 旧图谱 outcome → 成膜三档（film=明确成膜；crystal=结晶但未明确成膜；
# powder=粉末未成膜；unknown=不导入成膜结论）
_OUTCOME_LABEL = {"film": 1.0, "crystal": 0.5, "powder": 0.0}


def _graph_nodes() -> list[dict]:
    """加载随包知识图谱（graph_v2.pkl，不含用户侧车图）的反应节点。"""
    import sys
    from src import runtime_config
    bridge = runtime_config.resource_root() / "minimax" / "bridge"
    if str(bridge) not in sys.path:
        sys.path.insert(0, str(bridge))
    import query_graphrag  # noqa: F401  # 确保 bridge 路径可用
    graph_path = bridge / "graphrag" / "graph_v2.pkl"
    if not graph_path.is_file():
        return []
    import pickle
    with open(graph_path, "rb") as f:
        G = pickle.load(f)
    out = []
    for n, d in G.nodes(data=True):
        if d.get("node_type") != "reaction":
            continue
        rec = dict(d)
        # 大量节点 group_id 属性为空字符串但 id 形如 R-<paper>-<group>，
        # 兜底解析；尾部为空（如 R-aug_848-）则用 id 哈希生成稳定组号
        if not rec.get("group_id"):
            parts = str(n).split("-", 2)
            g = parts[2].strip() if len(parts) == 3 else ""
            rec["group_id"] = g or ("imp-" + hashlib.md5(
                str(n).encode()).hexdigest()[:8])
        if not rec.get("paper_id"):
            parts = str(n).split("-", 2)
            if len(parts) >= 2:
                rec["paper_id"] = parts[1]
        if rec.get("paper_id"):
            out.append(rec)
    return out


def import_from_graph(limit: int | None = None) -> dict:
    """把随包知识图谱的反应节点转换为结构化条目（幂等：可重复执行）。

    - film/crystal/powder → film_outcome（1.0/0.5/0.0），unknown 跳过成膜结论；
    - 每个反应 → monomer_pair（名称/计量比/合成模式）+ condition
      （溶剂/温度/催化剂/界面类型）；
    - 图谱节点自身已在包内图中：导入条目标记 graph_indexed=true，
      不再重复同步侧车图；
    - 去重键 (paper_id, group_id, kind, source=graph_import)。
    返回统计 {graph_nodes, papers, imported, skipped}。
    """
    from .provenance import is_generated
    all_nodes = _graph_nodes()
    nodes = [node for node in all_nodes if not is_generated(node)]
    excluded_generated = len(all_nodes) - len(nodes)
    if limit:
        nodes = nodes[:limit]
    existing_keys: set[tuple] = set()
    for r in _load():
        if r.get("source") == "graph_import":
            existing_keys.add((str(r.get("paper_id")), str(r.get("group_id")),
                               str(r.get("kind"))))
    now = _now()
    imported = 0
    new_rows: list[dict] = []
    pending_keys: set[tuple] = set()
    for node in nodes:
        paper_id = str(node.get("paper_id") or "")
        group_id = str(node.get("group_id") or "")
        if not paper_id:
            continue
        ald = str(node.get("aldehyde_smiles") or "").strip()
        amine = str(node.get("amine_smiles") or "").strip()
        a_name = str(node.get("aldehyde_name") or "").strip()
        b_name = str(node.get("amine_name") or "").strip()
        experiment = (f"{a_name} + {b_name}" if a_name or b_name
                      else "图谱导入体系")
        evidence = ("知识图谱历史条目（构建自旧结构化文献库 "
                    f"{node.get('source_db') or ''}；yaml: "
                    f"{node.get('yaml_lid') or ''}）")[:300]
        outcome = str(node.get("outcome") or "unknown").strip()

        def _emit(kind: str, extra: dict) -> None:
            nonlocal imported
            key = (paper_id, group_id, kind)
            if key in existing_keys or key in pending_keys:
                return
            pending_keys.add(key)
            rec = {
                "kind": kind,
                "group_id": group_id,
                "experiment": experiment,
                "evidence": evidence,
                "source": "graph_import",
                "status": "confirmed",
                "graph_indexed": True,
                **extra,
            }
            try:
                validated = validate_entry(rec)
            except ValueError:
                return
            validated["entry_id"] = _new_id()
            validated["paper_id"] = paper_id
            validated["created_at"] = now
            validated["updated_at"] = now
            validated["graph_indexed"] = True  # 图谱节点已在包内图中
            new_rows.append(validated)
            imported += 1

        if ald and amine:
            _emit("monomer_pair", {
                "ald_smiles": ald, "amine_smiles": amine,
                "stoichiometry": str(node.get("stoichiometry") or ""),
                "topology": "",  # 旧图谱无拓扑字段
                "synthesis_method": str(node.get("synthesis_mode") or ""),
            })
            if outcome in _OUTCOME_LABEL:
                _emit("film_outcome", {
                    "ald_smiles": ald, "amine_smiles": amine,
                    "film_label": _OUTCOME_LABEL[outcome],
                    "stoichiometry": str(node.get("stoichiometry") or ""),
                    "synthesis_method": str(node.get("synthesis_mode") or ""),
                })
        conditions = {
            "solvent": str(node.get("solvent") or ""),
            "temperature": str(node.get("temperature") or ""),
            "catalyst": str(node.get("catalyst") or ""),
            "interface": str(node.get("interface_type") or ""),
            "synthesis_mode": str(node.get("synthesis_mode") or ""),
        }
        conditions = {k: v for k, v in conditions.items() if v}
        if conditions:
            _emit("condition", {"conditions": conditions})

    if new_rows:
        with _lock:
            rows = _load()
            rows.extend(new_rows)
            _save(rows)
    return {
        "graph_nodes": len(nodes),
        "excluded_generated_nodes": excluded_generated,
        "papers": len({str(n.get("paper_id")) for n in nodes}),
        "imported": imported,
        "skipped": len(nodes) * 3 - imported,
        "total_entries": len(_load()),
    }
