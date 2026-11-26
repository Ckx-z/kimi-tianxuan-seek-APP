"""get_daily_brief 工具：今日科研日报聚合（只读，V2.2 主动能力）。

回答"我今天做了什么 / 最近进展如何"类问题：聚合当日新建/更新的实验
记录、DFT 计算任务、新收藏、新录入文献。工具本身不调 LLM 生成点评
（对话里的 LLM 会基于本工具返回的事实自己组织语言）。

v2.2.0.1 汇报口径（与实验记录新规则「进行中不记结果」一致）：实验记录部分
**按实验进展分三段**——「实验进行中 N 条」「实验结束 N 条」「XRD 已完成 N 条」。
进行中的实验不记结果（后端写盘边界把 outcome 归一为空串），因此那一段只报
"做到哪一步"（单体组 / 实验编号 / 已做步骤 / 附件数 / 创建或更新日期），
**不出现任何结果字样**（库里「running + 有结果」的老记录也不显示）；
只有实验结束 / XRD 已完成的记录才写「结果：成膜 / 部分成膜 / 失败」。

分段数据来自 src/assistant/brief.py 的 records_by_progress；老数据模块没有该
字段时整段回退到原渲染（计数行 + 明细行），不会因为缺字段而报错。
"""

from __future__ import annotations

# 分段顺序（与 records.store.PROGRESS_VALUES / assistant.brief.PROGRESS_ORDER 同序）
_PROGRESS_KEYS = ("running", "finished", "xrd_done")

# 空日报文案（既有口径不变：只多了一句"没有新记录"的提示）
_EMPTY_HINT = "当日系统内没有新的实验记录、DFT 计算、收藏或文献录入。"


def _brief_mod():
    try:
        from src.assistant import brief
    except ImportError:  # pragma: no cover
        from assistant import brief  # type: ignore
    return brief


def _segments(data: dict) -> dict:
    """records_by_progress（缺字段/形态异常时返回空 dict → 走回退渲染）。"""
    segments = data.get("records_by_progress")
    return segments if isinstance(segments, dict) else {}


def _progress_suffix(data: dict, field: str) -> str:
    """「（实验进行中 1、实验结束 2）」式的进展分布后缀；无数据返回空串。

    field 取 count / created_count / updated_count，分别对应全部 / 新建 / 更新。
    """
    segments = _segments(data)
    parts: list[str] = []
    for key in _PROGRESS_KEYS:
        seg = segments.get(key)
        if not isinstance(seg, dict):
            continue
        try:
            count = int(seg.get(field))
        except (TypeError, ValueError):
            continue
        if count > 0:
            parts.append(f"{str(seg.get('label') or '').strip() or key} {count}")
    return f"（{'、'.join(parts)}）" if parts else ""


def _progress_details(data: dict) -> dict:
    """工具 details 里的分段计数（不含明细，避免把整份日报塞回上下文）。"""
    segments = _segments(data)
    out: dict[str, dict] = {}
    for key in _PROGRESS_KEYS:
        seg = segments.get(key)
        if not isinstance(seg, dict):
            continue
        out[key] = {
            "label": str(seg.get("label") or ""),
            "count": seg.get("count"),
            "created_count": seg.get("created_count"),
            "updated_count": seg.get("updated_count"),
        }
    return out


def _legacy_record_lines(data: dict) -> list[str]:
    """回退渲染：老数据模块（无 records_by_progress）时按 v2.2.0 原样输出。

    这里保留「结果：<中文>」的旧口径 —— 老后端没有进展分段信息，无法判定
    哪些记录属于"进行中"，只能照旧汇报，保证不炸而不是改写历史语义。
    """
    lines: list[str] = []
    if data["records_created_count"]:
        lines.append(f"- 新建实验记录 {data['records_created_count']} 条：")
        for r in data["records_created"]:
            bit = (f"  · {r['record_id']}（{r['monomers']}，"
                   f"结果：{r['outcome_zh']}）")
            if r.get("self_summary"):
                bit += f" 自我总结：{r['self_summary']}"
            lines.append(bit)
    if data["records_updated_count"]:
        ids = "、".join(str(r["record_id"]) for r in data["records_updated"])
        lines.append(f"- 更新历史记录 {data['records_updated_count']} 条：{ids}")
    return lines


def get_daily_brief(date: str | None = None) -> dict:
    """当日科研日报。date 可选（YYYY-MM-DD），缺省今天。

    记录部分按实验进展分三段输出（进行中段无结果字样），DFT / 收藏 / 文献
    与空日报文案沿用既有口径；details 既有字段不变，新增 records_by_progress
    分段计数。
    """
    try:
        brief = _brief_mod()
        data = brief.build_daily_brief(date, generate_commentary=False)
    except Exception as exc:
        return {"text": f"日报聚合失败：{type(exc).__name__}: {exc}",
                "details": {}, "is_error": True}

    lines = [f"### {data['date']} 科研日报"]
    empty = True

    records_total = (data["records_created_count"]
                     + data["records_updated_count"])
    if records_total:
        empty = False
        if _segments(data):
            # 新口径：计数行带进展分布，明细走三段
            if data["records_created_count"]:
                lines.append(f"- 新建实验记录 {data['records_created_count']} 条"
                             f"{_progress_suffix(data, 'created_count')}")
            if data["records_updated_count"]:
                lines.append(f"- 更新历史记录 {data['records_updated_count']} 条"
                             f"{_progress_suffix(data, 'updated_count')}")
        else:
            lines.extend(_legacy_record_lines(data))

    if data["dft_count"]:
        empty = False
        line = f"- DFT 计算 {data['dft_count']} 个任务"
        if data["dft_best_e_bind_kcal"] is not None:
            line += (f"，最佳结合能 {data['dft_best_e_bind_kcal']} kcal/mol"
                     "（半经验方法，仅供相对比较）")
        lines.append(line)
    if data["favorites_count"]:
        empty = False
        names = "、".join(f["monomers"] for f in data["favorites"])
        lines.append(f"- 新收藏 {data['favorites_count']} 组：{names}")
    if data["literature_count"]:
        empty = False
        lines.append(f"- 新录入文献 {data['literature_count']} 篇：")
        for lit in data["literature"][:10]:
            lines.append(f"  · {lit['title']}（paper_id={lit['paper_id']}）")

    # 三段明细：实验进行中 / 实验结束 / XRD 已完成（进行中段无任何结果字样）
    if records_total and _segments(data):
        for title, item_lines in brief.progress_blocks(data, include_empty=True):
            lines.append("")
            lines.append(f"#### {title}")
            for item_line in item_lines:
                lines.append(f"  · {item_line}")

    if empty:
        lines.append(_EMPTY_HINT)

    return {
        "text": "\n".join(lines),
        "details": {
            "date": data["date"],
            "records_created_count": data["records_created_count"],
            "records_updated_count": data["records_updated_count"],
            # v2.2.0.1 增量：分段计数（running / finished / xrd_done）
            "records_by_progress": _progress_details(data),
            "dft_count": data["dft_count"],
            "favorites_count": data["favorites_count"],
            "literature_count": data["literature_count"],
        },
        "is_error": False,
    }
