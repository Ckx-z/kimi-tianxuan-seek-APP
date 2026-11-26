"""query_graphrag 工具：主进程内走 minimax 检索链（只读调用，不改其核心逻辑）。

两路证据（各自独立降级，一路失败不拖垮另一路）：
1. search_local_pdfs 五路召回（反馈库 / 历史方案 / embedding / tianxuan /
   本地 PDF 文件名），format_results_for_prompt 格式化；
2. query_graphrag 图检索（graph_v2 优先 + 用户实验侧车图合并），取 top
   reaction / literature 节点做摘要。
图资产缺失、缺 networkx、embedding 不可用等情况按 minimax 既有语义静默
降级；两路都失败才返回 is_error。
"""

from __future__ import annotations

import logging
import sys
from pathlib import Path

logger = logging.getLogger(__name__)

try:
    from src import runtime_config
except ImportError:  # pragma: no cover
    import runtime_config  # type: ignore

_MAX_TEXT = 8000  # 工具返回 text 限长（v1.9.6：3000→8000。原值会让「五路召回 + 图谱命中」
                  # 里的实验记录/文献证据被**静默腰斩**；现放宽并在截断时如实标注）


def _bootstrap_bridge_path() -> Path:
    """把 minimax/bridge 加进 sys.path（与 iterate_suggest.py 的引导一致）。"""
    bridge = runtime_config.resource_root() / "minimax" / "bridge"
    p = str(bridge)
    if p not in sys.path:
        sys.path.insert(0, p)
    return bridge


def _local_search_block(question: str) -> str:
    """五路召回块；整体失败返回空串（由调用方决定是否报错）。"""
    import search_local_pdfs  # minimax/bridge 下，经 _bootstrap_bridge_path

    results = search_local_pdfs.search({
        "aldehyde_cas": None,
        "amine_cas": None,
        "keywords": [question],
        "query_text": question,
        "max_pdf_results": 5,
        "top_k_embedding": 5,
    })
    return search_local_pdfs.format_results_for_prompt(results)


def _resolve_paper(paper_id):
    """literature.resolver 解析 paper_id → 文献视图；失败/缺失返回 None。"""
    pid = str(paper_id or "").strip()
    if not pid:
        return None
    try:
        try:
            from literature import resolver  # type: ignore
        except ImportError:
            from src.literature import resolver
        return resolver.resolve_paper(pid)
    except Exception as exc:
        logger.info("文献解析降级 paper_id=%s: %s", pid, exc)
        return None


def _cite_suffix(paper: dict) -> str:
    """文献引用后缀：标题 + DOI 链接；DOI 缺失如实说明（人格规则红线）。"""
    title = paper.get("title") or f"paper {paper.get('paper_id')}"
    policy = paper.get('identity_policy') or {}
    detail = (f"；版本：{policy.get('publication_status', 'unknown')}，"
              f"研究分组：{policy.get('work_id')}" if policy else '')
    if paper.get("url"):
        return f"（文献：{title} {paper['url']}{detail}）"
    if policy.get('source_url'):
        return f"（文献：{title}，未登记DOI；资料来源：{policy['source_url']}{detail}）"
    return f"（文献：{title}，该文献暂无 DOI{detail}）"


def _graph_block(question: str) -> str:
    """GraphRAG 图检索块；失败返回空串。"""
    import query_graphrag  # minimax/bridge 下

    G = query_graphrag.load_graph(app_root=str(runtime_config.user_app_root()))
    gres = query_graphrag.query(question, G=G)
    lines: list[str] = []
    reactions = (gres or {}).get("reactions") or []
    from src.literature.provenance import is_generated
    reactions = [hit for hit in reactions if not is_generated(hit.get('data') or {})]
    literatures = (gres or {}).get("literatures") or []
    if reactions:
        lines.append("## 图谱反应节点命中")
        cited: set[str] = set()
        for hit in reactions[:5]:
            d = hit.get("data") or {}
            desc = " ".join(str(d.get(k, "")) for k in
                            ("aldehyde", "amine", "solvent", "temperature",
                             "product", "outcome")).strip()
            line = f"- [{hit.get('id')}] {desc[:160]}"
            pid = str(d.get("paper_id") or "").strip()
            if pid and pid not in cited:
                paper = _resolve_paper(pid)
                if paper:
                    line += _cite_suffix(paper)
                    cited.add(pid)
            lines.append(line)
    if literatures:
        lines.append("## 图谱文献节点命中")
        for hit in literatures[:5]:
            d = hit.get("data") or {}
            title = d.get("title") or d.get("innovation") or ""
            line = f"- [{hit.get('id')}] {str(title)[:160]}"
            pid = str(d.get("paper_id") or "").strip()
            if pid:
                paper = _resolve_paper(pid)
                if paper:
                    line += _cite_suffix(paper)
            lines.append(line)
    return "\n".join(lines)


def _knowledge_search_block(question: str) -> tuple[str, dict]:
    """Retrieve full, event-scoped knowledge separately from legacy indexes."""
    from src.literature.evidence_search import search_evidence, format_evidence_results
    result = search_evidence(question)
    block = (format_evidence_results(result, max_chars=6500)
             if result.get("results") or result.get("clues") else "")
    return block, result


def query_graphrag_tool(question: str) -> dict:
    """GraphRAG / 本地证据检索。question 为自由文本问题。"""
    question = (question or "").strip()
    if not question:
        return {"text": "参数缺失：question 不能为空",
                "details": {}, "is_error": True}

    _bootstrap_bridge_path()
    blocks: list[str] = []
    failures: list[str] = []
    knowledge_result: dict = {}

    try:
        knowledge, knowledge_result = _knowledge_search_block(question)
        if knowledge:
            # Put source-located events before legacy excerpts in the budget.
            blocks.append(knowledge)
    except Exception as exc:
        logger.info("query_graphrag 知识事件检索降级: %s", exc)
        failures.append(f"科研知识库事件检索失败: {type(exc).__name__}: {exc}")

    try:
        local = _local_search_block(question)
        if local and local != "(无匹配)":
            blocks.append("## 历史索引召回线索（未核准配方）\n"
                          "旧索引、历史标签及截短摘要仅用于找来源；未核对具体实验条件和原文，"
                          "不得据此判定成膜失败或作为已核准配方。\n" + local)
    except Exception as exc:
        logger.info("query_graphrag 本地召回降级: %s", exc)
        failures.append(f"本地五路召回失败: {type(exc).__name__}: {exc}")

    try:
        graph = _graph_block(question)
        if graph:
            blocks.append("## 历史图谱召回线索（未核准实验结果）\n"
                          "图标签及摘要可能来自旧提取；粉末、凝胶、低晶或未尝试成膜"
                          "不能直接视为成膜失败，须回读具体事件及原文。\n" + graph)
    except Exception as exc:
        logger.info("query_graphrag 图检索降级: %s", exc)
        failures.append(f"GraphRAG 图检索失败: {type(exc).__name__}: {exc}")

    if not blocks and failures:
        return {"text": "检索失败：" + "；".join(failures),
                "details": {"failures": failures}, "is_error": True}
    if not blocks:
        return {"text": "系统内未查到相关证据（五路召回与图谱检索均无命中）。",
                "details": {"hits": 0}, "is_error": False}

    text = "\n\n".join(blocks)
    if len(text) > _MAX_TEXT:
        text = text[:_MAX_TEXT] + (f"\n\n……（检索结果共 {len(text)} 字已截断；"
                                   "如需完整内容请缩小问题范围或指定文献/记录编号）")
    return {"text": text,
            "details": {"hits": len(blocks), "failures": failures,
                        "evidence_events": [{"paper_id": e["paper_id"],
                                             "experiment_event_id": e["experiment_event_id"],
                                             "event_namespace": e.get("event_namespace"),
                                             "review_levels": e.get("review_levels") or [],
                                             "evidence_ref": e["evidence_ref"],
                                             "read_url": e["read_url"]}
                                            for e in knowledge_result.get("results") or []],
                        "warnings": knowledge_result.get("warnings") or []},
            "is_error": False}
