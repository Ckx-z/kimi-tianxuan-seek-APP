"""Read-only physical catalogue listing, including notes without paper links.

Catalogue numbers identify archive directories. They never replace stable paper
IDs used by scientific references, experiments or model data. Reads neither
initialize a library nor open/serve any path stored in the registry.
"""
from __future__ import annotations

import json
import re

from fastapi import APIRouter, HTTPException, Query

try:
    from src import runtime_config
except ImportError:  # pragma: no cover
    import runtime_config  # type: ignore

router = APIRouter(prefix="/api/library/catalogue", tags=["library"])


def _resolver():
    try:
        from literature import resolver
    except ImportError:  # pragma: no cover
        from src.literature import resolver
    return resolver


def _registry() -> list[dict] | None:
    path = runtime_config.user_data_root() / "literature" / "catalogue_registry.json"
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except (OSError, UnicodeError) as exc:
        raise HTTPException(500, "文献目录登记表 catalogue_registry.json 无法读取，请检查文件权限与编码。") from exc
    try:
        records = json.loads(text)
    except json.JSONDecodeError as exc:
        raise HTTPException(500, "文献目录登记表 catalogue_registry.json 格式无效：JSON解析失败，请核对登记表。") from exc
    if not isinstance(records, list):
        raise HTTPException(500, "文献目录登记表格式无效：顶层必须是目录记录数组。")
    # Preserve the published 1..N ordering. Never silently sort, skip damaged
    # rows or drop notes merely because they have no parent paper.
    for position, rec in enumerate(records, 1):
        if not isinstance(rec, dict) or type(rec.get("catalogue_number")) is not int or \
                rec["catalogue_number"] != position:
            raise HTTPException(500, f"文献目录登记表格式无效：第{position}条的目录号必须按1至N连续排列。")
        if type(rec.get("old_number")) is not int or rec["old_number"] < 1:
            raise HTTPException(500, f"文献目录登记表格式无效：第{position}条缺少有效旧编号。")
        if not isinstance(rec.get("new_path"), str) or not rec["new_path"].strip():
            raise HTTPException(500, f"文献目录登记表格式无效：第{position}条缺少新目录路径。")
        ids = rec.get("paper_ids")
        if not isinstance(ids, list) or any(not isinstance(pid, str) or not pid.strip() for pid in ids):
            raise HTTPException(500, f"文献目录登记表格式无效：第{position}条的paper_ids必须是稳定编号字符串数组。")
    return records


@router.get("")
def library_catalogue(q: str = "", limit: int = Query(50, ge=1, le=500),
                      offset: int = Query(0, ge=0)):
    query = q.strip()
    if query and re.fullmatch(r"#?[0-9]+", query) is None:
        raise HTTPException(422, "目录检索仅支持新目录号（例如16或#16）；留空可浏览全部目录。")
    # Parse only after validating the text. Do not convert arbitrarily long
    # digit strings to Python int, whose input limit may raise a server error.
    number = (query.lstrip("#").lstrip("0") or "0") if query else None
    registry = _registry()
    result = {"available": registry is not None, "total": 0, "count": 0,
              "limit": limit, "offset": offset, "records": []}
    if registry is None:
        return result
    selected = [rec for rec in registry if number is None or str(rec["catalogue_number"]) == number]
    result["total"] = len(selected)
    page = selected[offset:offset + limit]
    if not page:
        return result
    resolver = _resolver()
    for rec in page:
        papers = []
        for pid in rec["paper_ids"]:
            metadata = resolver.resolve_paper(pid)
            paper = {"paper_id": pid, "title": None, "doi": "", "url": None, "has_doi": False}
            if metadata:
                # Keep the registry's stable identity even if metadata contains
                # a conflicting display number or unrelated future fields.
                for key in ("title", "doi", "url", "has_doi"):
                    if key in metadata:
                        paper[key] = metadata[key]
            papers.append(paper)
        result["records"].append({
            "catalogue_number": rec["catalogue_number"], "old_number": rec["old_number"],
            "new_path": rec["new_path"], "paper_ids": list(rec["paper_ids"]), "papers": papers,
        })
    result["count"] = len(result["records"])
    return result
