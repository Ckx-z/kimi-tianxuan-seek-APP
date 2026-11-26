"""Read-only, event-scoped retrieval of complete literature evidence.

The knowledge entries remain the source of truth. Graphs and embeddings may
recall candidates, but must not merge recipes from different experimental
events or promote an existing reference into verified scientific support.
"""

from __future__ import annotations

from collections import defaultdict
from copy import deepcopy
from functools import lru_cache
import json
from pathlib import Path
import re
from urllib.parse import quote

CHECKED_REVIEWS = frozenset({"agent_checked", "human_verified"})
EXCLUDED_REVIEWS = frozenset({"disputed", "rejected"})
_FILTER_FIELDS = {"film_type", "outcome_state", "synthesis_method", "technique"}


def _load_entries() -> list[dict]:
    # list_entries only reads JSONL; do not call graph/DB initializers here.
    from . import knowledge
    return knowledge.list_entries()


def _read_entries(entries_path: str | Path | None = None) -> list[dict]:
    """An explicit library path never falls back to another application's data.

    F4：显式路径也走 knowledge 的同一套解析函数，避免出现两套 JSONL 解析器
    （历史上两处默认值/容错行为就已经开始不一致）。
    """
    if entries_path is None:
        from .review_store import list_entries
        legacy = _load_entries()
        pilot = list_entries()
        ids = {r.get('entry_id') for r in legacy}
        if any(r.get('entry_id') in ids for r in pilot):
            raise ValueError('审核候选与历史条目ID冲突，未自动覆盖')
        return legacy + pilot
    from . import knowledge
    return knowledge.load_entries_from(entries_path)


def _event_id(entry: dict) -> str:
    return str(entry.get("experiment_event_id") or entry.get("group_id") or "").strip()


def _review(entry: dict) -> str:
    # Legacy status=confirmed conveys no scientific verification.
    return str(entry.get("review_status") or "unreviewed")


def _checked_fact(entry: dict) -> bool:
    return (_review(entry) in CHECKED_REVIEWS
            and entry.get("claim_type") == "reported_fact"
            and not _pending_fields(entry))


def _pending_fields(entry: dict) -> list[str]:
    statuses = entry.get("field_review_status") or {}
    if not isinstance(statuses, dict):
        return ["field_review_status格式待核对"]
    if not statuses:
        # F3：空/缺失表示“尚未逐字段核验”，不能当作“没有待核项”。
        return ["字段核验未开始"]
    return [str(field) for field, state in statuses.items()
            if str(state) not in CHECKED_REVIEWS]


def _evidence_ref(paper_id: str, event_id: str, namespace: str) -> str:
    prefix = "legacy:" if namespace == "legacy" else ""
    return f"kb:{quote(paper_id, safe='')}:{prefix}{quote(event_id, safe='')}"


def _packet(paper_id: str, event_id: str, entries: list[dict],
            namespace: str = "event", identity_ledger_path=None) -> dict:
    entries = deepcopy(entries)
    warnings = []
    from .provenance import classify, is_generated
    if any(is_generated(e) for e in entries):
        warnings.append('增强/规则样本仅保留来源追溯，不计入文献实验事实、条件或失败记录。')
    from .identity_views import policy_summary, unsafe_for_automatic_evidence
    identity = policy_summary(paper_id, ledger_path=identity_ledger_path)
    unsafe_identity = unsafe_for_automatic_evidence(identity)
    if identity:
        warnings.append('文献身份/版本：' + str(identity.get('publication_status', 'unknown')) +
                        '；研究分组：' + str(identity.get('work_id')) +
                        '。版本登记不升级实验结论审核或训练资格。')
    if unsafe_identity:
        warnings.append('来源身份或版本存在限制；原核验记录保留，当前仅用于追溯，未列为可自动采用的实验事实。')
    if any(not e.get("experiment_event_id") for e in entries):
        warnings.append("旧条目按group_id组织；尚未确认该组是否仅含一次实验，不能据此拼接统一配方。")
    if any(_review(e) == "agent_checked" for e in entries):
        warnings.append("agent_checked表示Agent核对，不代表人工核准。")
    if any(_review(e) not in CHECKED_REVIEWS for e in entries):
        warnings.append("包含未核准或有争议条目；这些内容仅为待核验线索。")
    for e in entries:
        pending_fields = _pending_fields(e)
        if pending_fields:
            warnings.append(f"条目 {e.get('entry_id') or '?'} 的字段核验尚未通过："
                            + "、".join(pending_fields) + "；未列入已报道事实证据。")
    facts, interpretations, hypotheses, pending, excluded = [], [], [], [], []
    conditions = []
    values = defaultdict(list)
    locators = []
    for e in entries:
        e['provenance'] = classify(e)
        if is_generated(e):
            excluded.append(e)
            continue
        claim = e.get("claim_type")
        if _review(e) in EXCLUDED_REVIEWS:
            excluded.append(e)
        elif claim == "exploration_hypothesis":
            hypotheses.append(e)
        elif claim == "author_interpretation":
            interpretations.append(e)
        elif _checked_fact(e) and not unsafe_identity:
            facts.append(e)
        else:
            pending.append(e)
        if isinstance(e.get("conditions"), dict):
            item = {"entry_id": e.get("entry_id"), "values": e["conditions"],
                    "review_status": _review(e), "claim_type": claim or "unspecified"}
            conditions.append(item)
            for key, value in e["conditions"].items():
                if value not in (None, ""):
                    values[key].append({"value": value, "entry_id": e.get("entry_id"),
                                        "review_status": _review(e),
                                        "claim_type": claim or "unspecified"})
        locator = e.get("source_locator") or {}
        locators.append({"entry_id": e.get("entry_id"),
                         "source_file": e.get("source_file") or "",
                         "locator": locator,
                         "source_locators": e.get("source_locators") or [],
                         "field_evidence": e.get("field_evidence") or {}})
    conflicts = {key: vals for key, vals in values.items()
                 if len({json.dumps(v["value"], ensure_ascii=False, sort_keys=True)
                         for v in vals}) > 1}
    if conflicts:
        warnings.append("同一事件存在条件候选值冲突，保留全部值及来源，未覆盖或自动选值。")
    if any(not (x["locator"] or x["source_locators"] or x["field_evidence"])
           for x in locators):
        warnings.append("部分条目缺少PDF页级定位，引用前需回原文核对。")
    event_ref = _evidence_ref(paper_id, event_id, namespace)
    read_url = ("/api/literature/evidence/experiment/"
                f"{quote(paper_id, safe='')}/{quote(event_id, safe='')}")
    if namespace == "legacy":
        read_url += "?event_namespace=legacy"
    result = {
        "paper_id": paper_id, "experiment_event_id": event_id,
        "event_namespace": namespace,
        "group_ids": sorted({str(e.get("group_id") or "") for e in entries}),
        "evidence_ref": event_ref,
        "read_url": read_url,
        "entry_ids": [e.get("entry_id") for e in entries if e.get("entry_id")],
        "entries": entries, "conditions": conditions,
        "condition_conflicts": conflicts,
        "claims": {"reported_facts": facts, "author_interpretations": interpretations,
                   "exploration_hypotheses": hypotheses, "pending_or_calculated": pending,
                   "excluded": excluded},
        "source_locators": locators,
        "review_levels": sorted({_review(e) for e in entries}),
        # Reading and retrieval never grant training eligibility.
        "training_eligible": False, "warnings": warnings,
    }
    if identity is not None:
        result['identity_policy'] = identity
    return result


def _all_events(entries: list[dict]) -> dict[tuple[str, str, str], list[dict]]:
    groups = defaultdict(list)
    for e in entries:
        paper, event = str(e.get("paper_id") or "").strip(), _event_id(e)
        if paper and event:
            namespace = "event" if str(e.get("experiment_event_id") or "").strip() else "legacy"
            groups[paper, namespace, event].append(e)
    return groups


def read_experiment_evidence(paper_id: str, experiment_event_id: str,
                             event_namespace: str | None = None, *,
                             entries_path: str | Path | None = None) -> dict:
    """Return a complete event; a group alias is accepted only if unambiguous."""
    paper_id, event_id = str(paper_id).strip(), str(experiment_event_id).strip()
    groups = _all_events(_read_entries(entries_path))
    key = paper_id, event_namespace or "event", event_id
    if event_namespace not in (None, "event", "legacy"):
        return {"found": False, "warnings": ["event_namespace必须为event或legacy。"]}
    # Explicit stable IDs take priority; aliases are only considered when there
    # is no such event. Legacy keys never share the stable-ID namespace.
    if key not in groups and event_namespace is None:
        matches = [k for k, rows in groups.items() if k[0] == paper_id
                   and any(str(e.get("group_id") or "") == event_id for e in rows)]
        if len(matches) > 1:
            return {"found": False, "ambiguous": True, "paper_id": paper_id,
                    "experiment_event_id": event_id,
                    "results": [{"paper_id": p, "event_namespace": ns,
                                 "experiment_event_id": ev} for p, ns, ev in matches],
                    "warnings": ["该group_id关联多个实验事件，请指定experiment_event_id；未合并配方。"]}
        if matches:
            key = matches[0]
    if key not in groups:
        return {"found": False, "paper_id": paper_id, "experiment_event_id": event_id,
                "warnings": ["未查到此文献实验事件。"]}
    identity_path = Path(entries_path).parent / 'identity_ledger.json' if entries_path is not None else None
    return {"found": True, **_packet(key[0], key[2], groups[key], namespace=key[1], identity_ledger_path=identity_path)}


def _query_parts(query: str) -> tuple[list[str], dict[str, str], str | None]:
    filters = {}
    pattern = r"\b(film_type|outcome_state|synthesis_method|technique):([^\s]+)"
    for match in re.finditer(pattern, query, flags=re.I):
        filters[match.group(1).lower()] = match.group(2).casefold()
    query = re.sub(pattern, " ", query, flags=re.I)
    sm = re.search(r"\bsmiles:([^\s]+)", query, flags=re.I)
    smiles = sm.group(1) if sm else None
    if sm:
        query = query[:sm.start()] + " " + query[sm.end():]
    query = re.sub(r"未审核|未核准|unreviewed", " ", query, flags=re.I)
    tokens = [t.casefold() for t in re.findall(r"[\w\u4e00-\u9fff.+-]+", query)
              if t.strip()]
    return tokens, filters, smiles


@lru_cache(maxsize=4096)
def _canonical(smiles: str) -> str | None:
    try:
        from rdkit import Chem
        mol = Chem.MolFromSmiles(smiles)
        return Chem.MolToSmiles(mol) if mol is not None else None
    except ImportError:
        return None


def _matches(rows: list[dict], tokens: list[str], filters: dict,
             smiles: str | None) -> tuple[bool, float]:
    for field, wanted in filters.items():
        if field in _FILTER_FIELDS and not any(
                str(e.get(field) or "").casefold() == wanted for e in rows):
            return False, 0.0
    if smiles:
        canonical = _canonical(smiles)
        structures = [str(e.get(k) or "") for e in rows
                      for k in ("ald_smiles", "amine_smiles", "monomer_smiles")]
        if not any(s == smiles or (canonical and _canonical(s) == canonical)
                   for s in structures if s):
            return False, 0.0
    haystack = json.dumps(rows, ensure_ascii=False).casefold()
    hits = sum(t in haystack for t in tokens)
    # A shared materials page or multi-sample caption mentions many systems.
    # Keep those source-only matches, but rank the event's own identity and
    # actual conditions ahead of incidental words in attached quotations.
    identity_fields = ("experiment_event_id", "experiment", "group_id",
                       "monomer_pair_names", "aldehyde_name", "ald_name",
                       "amine_name", "monomer_name")
    identities = [{k: e[k] for k in identity_fields if k in e} for e in rows]
    identities.extend({k: m[k] for k in ("name", "full_name") if k in m}
                      for e in rows for m in (e.get("monomer_identity_candidates") or [])
                      if isinstance(m, dict))
    identity_text = json.dumps(identities, ensure_ascii=False).casefold()
    condition_text = json.dumps([e.get("conditions") or {} for e in rows],
                                ensure_ascii=False).casefold()
    observation_text = json.dumps([e.get("evidence") or "" for e in rows],
                                  ensure_ascii=False).casefold()
    identity_hits = sum(t in identity_text for t in tokens)
    condition_hits = sum(t in condition_text for t in tokens)
    observation_hits = sum(t in observation_text for t in tokens)
    return (not tokens or hits > 0), float(hits + identity_hits * 8 +
                                         condition_hits * 4 + observation_hits * 2 +
                                         bool(smiles) * 3)


def search_evidence(query: str, paper_id: str | None = None,
                    experiment_event_id: str | None = None,
                    include_unreviewed: bool = False, top_k: int = 5, *,
                    entries_path: str | Path | None = None) -> dict:
    """Keyword/exact-structure retrieval followed by complete-event reading.

    Supported filters are explicit ``field:value`` tokens; this function does
    not claim chemical similarity search. Unreviewed clues are never silently
    promoted into factual results. Only an explicit option/query enables them.
    """
    query = str(query or "").strip()
    top_k = max(1, min(int(top_k), 20))
    requested_unreviewed = include_unreviewed or bool(
        re.search(r"未审核|未核准|\bunreviewed\b", query, re.I))
    tokens, filters, smiles = _query_parts(query)
    groups = _all_events(_read_entries(entries_path))
    identity_path = Path(entries_path).parent / 'identity_ledger.json' if entries_path is not None else None
    ranked, clues = [], []
    from .provenance import is_generated
    excluded_generated = 0
    for key, rows in groups.items():
        if paper_id and key[0] != str(paper_id):
            continue
        if experiment_event_id and key[2] != str(experiment_event_id):
            continue
        excluded_generated += sum(is_generated(e) for e in rows)
        rows = [e for e in rows if not is_generated(e)]
        if not rows:
            continue
        from .identity_views import policy_summary, unsafe_for_automatic_evidence
        identity = policy_summary(key[0], ledger_path=identity_path)
        if unsafe_for_automatic_evidence(identity):
            match, _ = _matches(rows, tokens, filters, smiles)
            if match:
                clues.append({'paper_id': key[0], 'experiment_event_id': key[2],
                              'event_namespace': key[1],
                              'evidence_ref': _evidence_ref(key[0], key[2], key[1]),
                              'identity_policy': identity,
                              'warning': '身份/版本受限，仅可追溯原记录，未列为可自动采用的事实。'})
            continue
        allowed = [e for e in rows if _review(e) not in EXCLUDED_REVIEWS
                   and (requested_unreviewed or _review(e) in CHECKED_REVIEWS)]
        match, score = _matches(allowed, tokens, filters, smiles) if allowed else (False, 0)
        if match:
            ranked.append((score, key, rows))
        elif not allowed:
            match, score = _matches(rows, tokens, filters, smiles)
            if match:
                clues.append({"paper_id": key[0], "experiment_event_id": key[2],
                              "event_namespace": key[1],
                              "evidence_ref": _evidence_ref(key[0], key[2], key[1]),
                              "review_levels": sorted({_review(e) for e in rows}),
                              "source_located": any(bool(e.get('source_locators') or e.get('source_locator')) for e in rows),
                              "warning": "未核准线索，不能作为已证实事实或训练样本。"})
    ranked.sort(key=lambda x: (-x[0], x[1]))
    clues.sort(key=lambda clue: not clue.get('source_located', False))
    results = [{**_packet(key[0], key[2], rows, namespace=key[1], identity_ledger_path=identity_path), "retrieval_score": score}
               for score, key, rows in ranked[:top_k]]
    warnings = ["检索采用关键词、显式过滤及SMILES结构精确匹配；未实现化学相似性排序。"]
    if requested_unreviewed:
        warnings.append("已显式包含未审核线索；请核对原文后再用于事实判断。")
    if not results and clues:
        warnings.append("没有已核准命中；仅提供未核准条目的ID线索，可显式查未审核或按ID回读。")
    return {"query": query, "results": results, "count": len(results),
            "excluded_generated_entries": excluded_generated,
            "matched_count": len(ranked), "clues": clues[:top_k] if not results else [],
            "warnings": warnings}


def search_review_candidates(query: str, *, review_root=None, top_k: int = 3) -> dict:
    """Explicit pilot-only candidate lane for plan exploration, never approval.

    An explicit review root never reads another app's legacy knowledge/ledger.
    """
    from .review_store import load_current
    data = load_current(review_root)
    tokens, filters, smiles = _query_parts(str(query))
    rows = (data or {}).get('entries', [])
    ranked = []
    from .identity_views import policy_summary,unsafe_for_automatic_evidence
    from .provenance import is_generated
    identity_path = Path(review_root).parent/'identity_ledger.json' if review_root is not None else None
    for key, entries in _all_events(rows).items():
        entries = [entry for entry in entries if not is_generated(entry)]
        if not entries:
            continue
        if unsafe_for_automatic_evidence(policy_summary(key[0],ledger_path=identity_path)):
            continue
        match, score = _matches(entries,tokens,filters,smiles)
        if match:ranked.append((score,key,entries))
    ranked.sort(key=lambda row:(-row[0],row[1]))
    return {'results':[_packet(k[0],k[2],entries,namespace=k[1],identity_ledger_path=identity_path)
                       for _,k,entries in ranked[:max(1,min(int(top_k),5))]],'clues':[],
            'warnings':['首批文献待核候选，仅用于标明待验证的探索方案；不得当作已核准配方或新配对成功证据。']}


def format_evidence_results(result: dict, max_chars: int = 16000) -> str:
    """Render full event packets; clipping is explicit and leaves a read-back ID."""
    blocks = ["## 科研知识库实验级证据（事实、解释与探索假设分开）"]
    blocks.extend(f"- 注意：{w}" for w in result.get("warnings") or [])
    for event in result.get("results") or []:
        blocks.append(f"可引用事件 [{event['evidence_ref']}]；全文回读：{event['read_url']}")
    for event in result.get("results") or []:
        header = (f"### [{event['evidence_ref']}] 文献 {event['paper_id']} / "
                  f"事件 {event['experiment_event_id']}\n"
                  f"全文回读：{event['read_url']}\n"
                  f"核验级别：{', '.join(event['review_levels'])}\n")
        payload = {k: event[k] for k in ("entries", "condition_conflicts",
                                        "source_locators", "warnings")}
        payload["claim_groups"] = {k: [e.get("entry_id") for e in rows]
                                   for k, rows in event["claims"].items()}
        body = json.dumps(payload, ensure_ascii=False, indent=2)
        remaining = max_chars - sum(len(x) for x in blocks) - len(header)
        if len(body) > max(0, remaining):
            body = body[:max(0, remaining)] + (
                f"\n【全文过长已截断；按 {event['evidence_ref']} 或上方接口回读完整事件。】")
        blocks.append(header + body)
        if remaining <= len(body):
            break
    for clue in result.get("clues") or []:
        blocks.append("未核准线索（非事实证据）：" + json.dumps(clue, ensure_ascii=False))
    return "\n\n".join(blocks)
