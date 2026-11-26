"""科研知识库条目入图（v1.9.0）：文献结构化条目 → 用户侧车图增量。

复用 minimax/bridge/user_graph.py 的侧车图（graph_user.pkl）与节点 ID
方案：单体 M-<md5(SMILES)> 与包内图对齐；文献按「文献 + 实验组」建
LIT-<paper_id>-<group_id> reaction 节点（source='literature'），
characterization/property/dft/conclusion 作为节点属性挂载；
film_outcome 挂 O-film/O-partial/O-failed 边（负样本 O-failed）。

入图是**组级同步**（幂等）：sync_group(paper_id, group_id) 按当前条目
重建该组节点（无条目则删除节点），更新/删除条目后调用即保持一致。
检索侧无需额外接线：助手 query_graphrag 与方案迭代的 load_graph
均已 merge 侧车图（src/assistant/tools/graphrag.py / iterate_suggest.py）。
"""

from __future__ import annotations

import hashlib
import json
import logging
import sys
from pathlib import Path

try:
    from src import runtime_config
except ImportError:  # pragma: no cover
    import runtime_config  # type: ignore

logger = logging.getLogger(__name__)

_BRIDGE = runtime_config.resource_root() / "minimax" / "bridge"
if str(_BRIDGE) not in sys.path:
    sys.path.insert(0, str(_BRIDGE))

import user_graph  # noqa: E402  (bridge 模块按裸名 import，同 adapters 口径)

_SEP_CHARS = '/、;；,，'
_OUTCOME_NODE = {1.0: "O-film", 0.5: "O-partial", 0.0: "O-failed"}


def _app_root() -> Path:
    """侧车图所属应用根（frozen 时 %APPDATA%，源码态项目根；测试可打桩）。"""
    return runtime_config.user_app_root()


def lit_node_id(paper_id: str, group_id: str, experiment_event_id: str = "") -> str:
    legacy = f"LIT-{paper_id}-{group_id}"
    if not experiment_event_id:
        return legacy
    suffix = hashlib.sha256(str(experiment_event_id).encode("utf-8")).hexdigest()[:16]
    return f"{legacy}-EV-{suffix}"


def paper_node_id(paper_id: str) -> str:
    """文献（论文）节点 ID：与包内 `L-<md5(literature_id)>` 同类但独立前缀，
    避免与内置节点 ID 冲突（侧车图合并时按 ID 去重）。"""
    return f"LITP-{paper_id}"


def _paper_meta(paper_id: str) -> dict:
    """文献库元数据（references.titles），失败返回空 dict。"""
    try:
        from references import titles
    except ImportError:  # pragma: no cover
        from src.references import titles  # type: ignore
    entry = titles.resolve_entry(paper_id) or {}
    return entry if isinstance(entry, dict) else {}


def upsert_paper_node(paper_id: str, meta: dict | None = None) -> bool:
    """写入/更新「文献节点」（v1.9.3 第 7 点：新老文献都进知识图谱）。

    - 节点 ID `LITP-<paper_id>`，node_type='literature'，source='literature'；
    - 字段对齐内置文献节点：`journal` / `system`（= 标题）/ `innovation`
      （= 摘要或结论）—— query_graphrag 扫这三个字段做关键词命中，
      因此新入库文献**仅凭标题/摘要即可被助手检索到**，无需等条目解析；
    - meta 为 None 时从文献库（paper_titles）实时读取；
    - 幂等：已存在则合并（新值非空才覆盖），返回是否有写入。
    """
    pid = str(paper_id or "").strip()
    if not pid:
        return False
    entry = dict(meta) if isinstance(meta, dict) else _paper_meta(pid)
    title = str(entry.get("title") or "").strip()
    journal = str(entry.get("journal") or "").strip()
    doi = str(entry.get("doi") or "").strip()
    abstract = str(entry.get("abstract") or "").strip()
    authors = entry.get("authors") or []
    if isinstance(authors, list):
        authors_txt = "，".join(str(a).strip() for a in authors if str(a).strip())
    else:
        authors_txt = str(authors or "").strip()
    url = str(entry.get("url") or "").strip() or (
        f"https://doi.org/{doi}" if doi else "")

    G = _load_graph()
    nid = paper_node_id(pid)
    attrs = {
        "node_type": "literature",
        "source": "literature",
        "literature_id": f"paper:{pid}",
        "paper_id": pid,
        "title": title,
        "system": title,          # 检索字段（内置口径）
        "innovation": abstract[:1200],  # 检索字段（内置口径）
        "journal": journal,
        "doi": doi,
        "url": url,
        "year": entry.get("year"),
        "authors": authors_txt,
        "added_at": entry.get("added_at") or "",
    }
    changed = False
    if nid not in G:
        G.add_node(nid, **attrs)
        changed = True
    else:
        merged = dict(G.nodes[nid])
        for key, value in attrs.items():
            if value not in (None, "", [], {}):
                if merged.get(key) != value:
                    merged[key] = value
                    changed = True
        if changed:
            G.nodes[nid].update(merged)
    if changed:
        _save_graph(G, _count_lit(G))
    return changed


def _md5_id(prefix: str, text: str) -> str:
    return prefix + "-" + hashlib.md5(text.encode()).hexdigest()[:12]


def _split_components(text: str) -> list[str]:
    text = str(text or "").strip()
    if not text:
        return []
    parts = [text]
    for ch in _SEP_CHARS:
        parts = [p2 for p in parts for p2 in p.split(ch)]
    return [p.strip() for p in parts if p.strip()]


def _group_attrs(paper_id: str, group_id: str, entries: list[dict]) -> dict:
    """一组条目 → LIT 节点属性（聚合单体对/条件/表征/结论）。"""
    conflicts: list[dict] = []

    def one(field, values, default=""):
        choices = []
        for value in values:
            if value is not None and value != "" and value not in choices:
                choices.append(value)
        if len(choices) > 1:
            conflicts.append({"field": field, "values": choices})
            return default
        return choices[0] if choices else default

    ald = one("ald_smiles", [e.get("ald_smiles") for e in entries], None)
    amine = one("amine_smiles", [e.get("amine_smiles") for e in entries], None)
    outcomes = [e for e in entries if e.get("kind") == "film_outcome"]
    film_label = one("film_label", [e.get("film_label") for e in outcomes], None)
    outcome_state = one("outcome_state", [e.get("outcome_state", "uncertain")
                                         for e in outcomes], "uncertain")
    experiment = next((str(e["experiment"]) for e in entries if e.get("experiment")), "")
    stoichiometry = one("stoichiometry", [e.get("stoichiometry") for e in entries])
    topology = one("topology", [e.get("topology") for e in entries])
    method = one("synthesis_method", [e.get("synthesis_method") for e in entries])
    condition_values: dict[str, list] = {}
    characterizations: list[dict] = []
    properties: list[dict] = []
    dfts: list[dict] = []
    conclusions: list[str] = []
    evidences: list[str] = []
    evidence_records: list[dict] = []
    for e in entries:
        evidences.append(str(e.get("evidence") or ""))
        evidence_records.append({k: e.get(k) for k in (
            "entry_id", "kind", "evidence", "source_file", "source_locator",
            "source_locators", "field_evidence", "claim_type", "review_status",
            "candidate_source_locators", "field_review_status", "identity_review_status",
            "observation", "outcome_definition", "film_type_observed", "film_type_sought",
            "reviewed_by", "reviewed_at", "revision", "training_eligible")})
        if e.get("conditions"):
            for k, v in (e.get("conditions") or {}).items():
                condition_values.setdefault(k, []).append(v)
        if e.get("kind") == "characterization":
            characterizations.append({
                "technique": e.get("technique"),
                "sample": e.get("sample") or "",
                "metrics": e.get("metrics") or [],
                "conclusion": e.get("conclusion") or "",
            })
        if e.get("kind") == "property":
            properties.append({
                "property_name": e.get("property_name") or "",
                "metrics": e.get("metrics") or [],
                "conclusion": e.get("conclusion") or "",
            })
        if e.get("kind") == "dft":
            dfts.append({
                "dft_method": e.get("dft_method") or "",
                "dft_target": e.get("dft_target") or "",
                "metrics": e.get("metrics") or [],
                "conclusion": e.get("conclusion") or "",
            })
        if e.get("kind") == "conclusion" and e.get("conclusion"):
            conclusions.append(e["conclusion"])
    conditions = {k: one(f"conditions.{k}", values, None)
                  for k, values in condition_values.items()}
    conditions = {k: v for k, v in conditions.items() if v is not None}
    film_type = one("film_type", [e.get("film_type", "unknown") for e in outcomes],
                    "unknown")
    # Conflicting identity, recipe, or outcome cannot become a single success/
    # failure edge. Keep all claims available to retrieval for review instead.
    if conflicts:
        outcome_state = "uncertain"
    attrs = {
        "node_type": "reaction",
        "source": "literature",
        "paper_id": paper_id,
        "group_id": group_id,
        "experiment": experiment,
        "experiment_event_id": entries[0].get("experiment_event_id") or "",
        "stoichiometry": stoichiometry,
        "topology": topology,
        "synthesis_method": method,
        "film_label": film_label,
        "outcome_state": outcome_state,
        "film_type": film_type,
        "ald_smiles": ald,
        "amine_smiles": amine,
        "conditions": json.dumps(conditions, ensure_ascii=False),
        "characterizations": json.dumps(characterizations, ensure_ascii=False),
        "properties": json.dumps(properties, ensure_ascii=False),
        "dft": json.dumps(dfts, ensure_ascii=False),
        "conclusions": json.dumps(conclusions, ensure_ascii=False),
        "evidence": "；".join(evidences),
        "evidence_records": json.dumps(evidence_records, ensure_ascii=False),
        "entry_ids": [e["entry_id"] for e in entries if e.get("entry_id")],
        "conflicts": conflicts,
    }
    return attrs, ald, amine, film_label, conditions


def _load_graph() -> "object":
    import networkx as nx
    G = user_graph.load_user_graph(app_root=_app_root())
    return G if G is not None else nx.MultiDiGraph()


def _save_graph(G, n_lit: int) -> None:
    fp = user_graph.user_graph_path(app_root=_app_root())
    fp.parent.mkdir(parents=True, exist_ok=True)
    with open(fp, "wb") as f:
        import pickle
        pickle.dump(G, f, pickle.HIGHEST_PROTOCOL)
    meta = {
        "updated_at": __import__("datetime").datetime.now()
        .isoformat(timespec="seconds"),
        "n_nodes": G.number_of_nodes(),
        "n_edges": G.number_of_edges(),
        "n_literature_nodes": n_lit,
    }
    user_graph.user_meta_path(app_root=_app_root()).write_text(
        json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")


def sync_group(paper_id: str, group_id: str,
               entries: list[dict] | None = None) -> bool:
    """组级同步（幂等）：按当前条目重建/删除 LIT 节点。返回是否发生写入。

    entries=None 时从 knowledge 库读取该组当前条目。
    """
    from literature import knowledge
    persisted = [e for e in knowledge.list_entries(paper_id=paper_id)
                 if str(e.get("group_id")) == str(group_id)]
    if entries is None:
        entries = persisted
    elif not entries:
        entries = persisted
    elif entries:
        # API append batches may contain only one new characterization. Always
        # rebuild from the complete group rather than erasing its prior recipe.
        merged = {e.get("entry_id") or json.dumps(e, sort_keys=True): e
                  for e in persisted}
        for e in entries:
            merged[e.get("entry_id") or json.dumps(e, sort_keys=True)] = e
        entries = list(merged.values())
    from .provenance import is_generated
    entries = [entry for entry in entries if not is_generated(entry)]
    # Generated rows must not lose their origin when aggregated into a new
    # literature reaction node, or create a spurious paper node.
    if entries:
        try:
            upsert_paper_node(paper_id)
        except Exception as exc:  # pragma: no cover
            logger.warning("文献节点写入失败 paper=%s: %s", paper_id, exc)
    G = _load_graph()
    changed = False
    legacy_nid = lit_node_id(paper_id, group_id)
    for nid, attrs in list(G.nodes(data=True)):
        if nid == legacy_nid or (attrs.get("source") == "literature"
                and attrs.get("node_type") == "reaction"
                and str(attrs.get("paper_id")) == str(paper_id)
                and str(attrs.get("group_id")) == str(group_id)):
            G.remove_node(nid)
            changed = True
    if not entries:
        if changed:
            _save_graph(G, _count_lit(G))
        return changed

    events: dict[str, list[dict]] = {}
    for entry in entries:
        events.setdefault(str(entry.get("experiment_event_id") or ""), []).append(entry)
    for event_id, event_entries in events.items():
        attrs, ald, amine, film_label, conditions = _group_attrs(
            paper_id, group_id, event_entries)
        nid = lit_node_id(paper_id, group_id, event_id)
        G.add_node(nid, **attrs)
        edges: list[tuple[str, str, str]] = []
        for smi, role in ((ald, "aldehyde"), (amine, "amine")):
            if not smi:
                continue
            mid = _md5_id("M", smi)
            if mid not in G:
                G.add_node(mid, node_type="monomer", source="literature",
                           smiles=smi, role=role, best_name="")
            edges.append((nid, mid, f"reaction_uses_{role}"))
        for s in _split_components(str(conditions.get("solvent") or "")):
            sid = _md5_id("S", s.lower())
            if sid not in G:
                G.add_node(sid, node_type="solvent", name=s, source="literature")
            edges.append((nid, sid, "reaction_uses_solvent"))
        for c in _split_components(str(conditions.get("catalyst") or "")
                                   + " " + str(conditions.get("modulator") or "")):
            cid = _md5_id("C", c.lower())
            if cid not in G:
                G.add_node(cid, node_type="catalyst", name=c, source="literature")
            edges.append((nid, cid, "reaction_uses_catalyst"))
        state = attrs["outcome_state"]
        oid = (_OUTCOME_NODE.get(film_label) if state == "success" and film_label != 0.0
               else "O-failed" if state == "failed" and film_label == 0.0 else None)
        if oid and not attrs["conflicts"]:
            if oid not in G:
                G.add_node(oid, node_type="outcome", name=str(film_label), source="literature")
            edges.append((nid, oid, "reaction_produces"))
        pnode = paper_node_id(paper_id)
        if pnode in G:
            edges.append((nid, pnode, "reaction_cited_in"))
        for u, v, etype in edges:
            G.add_edge(u, v, edge_type=etype)
    _save_graph(G, _count_lit(G))
    return True


def sync_groups_report(entries: list[dict]) -> dict:
    """Sync full affected groups and report success precisely to the API."""
    groups: dict[tuple[str, str], list[dict]] = {}
    for e in entries:
        key = (str(e.get("paper_id") or ""), str(e.get("group_id") or ""))
        if key[0]:
            groups.setdefault(key, []).append(e)
    n = 0
    synced_ids: set[str] = set()
    failed_groups = []
    for (paper_id, group_id), rows in groups.items():
        try:
            sync_group(paper_id, group_id, entries=rows)
            from literature import knowledge
            current = [e for e in knowledge.list_entries(paper_id=paper_id)
                       if str(e.get("group_id")) == group_id]
            synced_ids.update(str(e["entry_id"]) for e in current + rows
                              if e.get("entry_id"))
            n += 1
        except Exception as exc:  # 入图失败不阻塞入库
            logger.warning("组 %s/%s 入图失败: %s", paper_id, group_id, exc)
            failed_groups.append({"paper_id": paper_id, "group_id": group_id,
                                  "error": f"{type(exc).__name__}: {exc}"})
    return {"synced_entry_ids": sorted(synced_ids), "failed_groups": failed_groups,
            "group_count": n}


def sync_groups(entries: list[dict]) -> int:
    """Compatibility wrapper returning the number of successfully synced groups."""
    return sync_groups_report(entries)["group_count"]


def _count_lit(G) -> int:
    return sum(1 for _, d in G.nodes(data=True)
               if d.get("source") == "literature"
               and d.get("node_type") == "reaction")
