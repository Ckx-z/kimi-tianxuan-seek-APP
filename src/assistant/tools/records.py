"""read_experiment_records 工具：读 src/records/store 的实验记录（只读）。

favorite_id 给定时只看该单体组；缺省时返回最近若干条（全局面貌）。
输出含**完整实验流程（process_notes）**、**全部时间线条目**、实验起始时间
（时间线首点派生的 experiment_date）、自我总结（self_summary）、本人认为的
失误（mistakes），全部是实验级事实（人填的 ground truth），供助手引用。

v1.9.3（问题 4.1）：此前只输出最近 5 条时间点、每条截 120 字且**完全不含
process_notes**，导致助手答不出「完整实验流程」。现在列表输出给流程要点 +
全部时间点（按字符预算截断并提示），并新增 `read_experiment_record` 针对
单条记录给出全文（含全部时间线与附件清单）。
"""

from __future__ import annotations

_MAX_RECORDS = 10      # 单次最多返回条数（token 成本控制）
_MAX_FIELD = 200       # 长文本字段截断长度
# v1.9.6：原 1200/6000/4000/8000/600 的预算会让「迭代意见」里引用的实验记录被腰斩，
# 现整体放宽（列表仍为摘录并注明，单条工具给近全文）。
_MAX_PROCESS = 2500    # 列表输出中「完整实验流程」注入上限（单条全量见下方工具）
_FULL_PROCESS = 12000  # 单条工具：流程全文上限
_MAX_TIMELINE_CHARS = 6000   # 列表输出：全部时间点的总字符预算
_MAX_TIMELINE_CHARS_FULL = 16000  # 单条工具：时间线总字符预算
_MAX_SEGMENT = 900     # 单条时间点描述截断长度

_OUTCOME_ZH = {"film": "成膜", "partial": "部分成膜", "failed": "失败"}


def _cut(s: str, n: int = _MAX_FIELD) -> str:
    s = (s or "").strip()
    return s if len(s) <= n else s[:n] + "…"


def _fmt_timeline(timeline: list, budget: int,
                  max_segment: int = _MAX_SEGMENT) -> list[str]:
    """全部时间点（按顺序，含第一条）；超出字符预算时截断并如实注明。"""
    lines: list[str] = []
    used = 0
    shown = 0
    total = len(timeline)
    for entry in timeline:
        if not isinstance(entry, dict):
            continue
        label = str(entry.get("time_label") or "?").strip()
        desc = (str(entry.get("description") or "")).strip().replace("\n", " ")
        if len(desc) > max_segment:
            desc = desc[:max_segment] + "…"
        line = f"  · {label}：{desc}"
        atts = entry.get("attachments") or []
        if atts:
            names = [str(a.get("filename") or "") for a in atts
                     if isinstance(a, dict)]
            names = [n for n in names if n]
            if names:
                line += f"［附件：{'，'.join(names[:5])}］"
        if used + len(line) > budget and shown > 0:
            lines.append(f"  …（余 {total - shown} 条因长度省略，"
                         "需要全文请调 read_experiment_record）")
            break
        lines.append(line)
        used += len(line)
        shown += 1
    return lines


def _fmt_record(rec: dict) -> str:
    outcome = _OUTCOME_ZH.get(rec.get("outcome"), rec.get("outcome") or "未填")
    status_zh = "草稿" if rec.get("status") == "draft" else "正式"
    exp_date = rec.get("experiment_date") or rec.get("date") or "日期未知"
    date_bit = f"实验时间 {exp_date}"
    if rec.get("date_source") == "created":
        date_bit += f"（时间线无可解析时间点，回退录入日期；录入 {rec.get('date') or '?'}）"
    elif rec.get("date") and exp_date != rec.get("date"):
        date_bit += f"（录入 {rec['date']}）"
    lines = [
        f"### {rec.get('record_id')}（{date_bit}，{status_zh}，结果：{outcome}）",
        f"- 实验编号：{rec.get('experiment_no') or '（未填）'}；"
        f"操作人：{rec.get('operator') or '（未填）'}",
    ]
    ald = rec.get("aldehyde") or {}
    amine = rec.get("amine") or {}
    lines.append(
        f"- 单体：醛 {ald.get('name') or ald.get('cas') or '?'}"
        f" / 胺 {amine.get('name') or amine.get('cas') or '?'}")
    cond = rec.get("conditions") or {}
    cond_bits = [f"{k}={v}" for k, v in cond.items()
                 if isinstance(v, str) and v.strip()]
    if cond_bits:
        lines.append("- 条件：" + "；".join(cond_bits[:8]))
    if rec.get("notes"):
        lines.append(f"- 备注：{_cut(rec['notes'])}")
    if rec.get("self_summary"):
        lines.append(f"- 自我总结：{_cut(rec['self_summary'])}")
    if rec.get("mistakes"):
        lines.append(f"- 本人认为的失误：{_cut(rec['mistakes'])}")
    process = str(rec.get("process_notes") or "").strip()
    if process:
        truncated = len(process) > _MAX_PROCESS
        lines.append(f"- 实验流程（原文共 {len(process)} 字"
                     + ("，以下为要点摘录" if truncated else "，全文")
                     + "）：" + (process[:_MAX_PROCESS] + "…" if truncated else process))
    timeline = rec.get("timeline") or []
    if timeline:
        lines.append(f"- 实验过程时间线（共 {len(timeline)} 条，按顺序）：")
        lines.extend(_fmt_timeline(timeline, _MAX_TIMELINE_CHARS))
    else:
        lines.append("- 实验过程时间线：（未填写）")
    return "\n".join(lines)


def read_experiment_records(favorite_id: str | None = None) -> dict:
    """读实验记录。favorite_id 可选；无记录时如实说"系统内未查到"。"""
    try:
        try:
            from src.records import store as rec_store
        except ImportError:  # pragma: no cover
            from records import store as rec_store  # type: ignore

        fid = (favorite_id or "").strip() or None
        recs = rec_store.list_records(favorite_id=fid)
    except Exception as exc:
        return {"text": f"实验记录读取失败：{type(exc).__name__}: {exc}",
                "details": {}, "is_error": True}

    if not recs:
        scope = f"收藏 {fid} 名下" if fid else "系统内"
        return {"text": f"{scope}未查到实验记录。",
                "details": {"count": 0, "favorite_id": fid}, "is_error": False}

    # 新的在前（list_records 按实验时间升序，反转载取最近 N 条）
    recent = list(reversed(recs))[:_MAX_RECORDS]
    header = (f"共 {len(recs)} 条实验记录"
              + (f"（收藏 {fid}）" if fid else "")
              + f"，以下为最近 {len(recent)} 条：")
    text = header + "\n\n" + "\n\n".join(_fmt_record(r) for r in recent)
    return {
        "text": text,
        "details": {
            "count": len(recs),
            "favorite_id": fid,
            "record_ids": [r.get("record_id") for r in recent],
            "timeline_counts": {str(r.get("record_id")):
                                len(r.get("timeline") or []) for r in recent},
        },
        "is_error": False,
    }


def read_experiment_record(record_id: str,
                           include_timeline: bool = True) -> dict:
    """单条实验记录全文（v1.9.3）：完整实验流程 + 全部时间点 + 附件清单。

    列表工具（read_experiment_records）会截断长流程/长时间线；需要「完整实验
    流程」细节时用本工具按 record_id 取全文。
    """
    rid = str(record_id or "").strip()
    if not rid:
        return {"text": "参数缺失：需要 record_id（如 rec_20260902_006）",
                "details": {}, "is_error": True}
    try:
        try:
            from src.records import store as rec_store
        except ImportError:  # pragma: no cover
            from records import store as rec_store  # type: ignore
        rec = rec_store.get_record(rid)
    except Exception as exc:
        return {"text": f"实验记录读取失败：{type(exc).__name__}: {exc}",
                "details": {}, "is_error": True}
    if not rec:
        return {"text": f"未查到实验记录 {rid}（记录不存在或编号有误）。",
                "details": {"record_id": rid}, "is_error": False}
    try:
        try:
            from src.records import store as rec_store2
        except ImportError:  # pragma: no cover
            from records import store as rec_store2  # type: ignore
        rec = rec_store2._normalize_record(rec)
    except Exception:
        pass

    outcome = _OUTCOME_ZH.get(rec.get("outcome"), rec.get("outcome") or "未填")
    exp_date = rec.get("experiment_date") or rec.get("date") or "日期未知"
    ald = rec.get("aldehyde") or {}
    amine = rec.get("amine") or {}
    lines = [
        f"## {rid}（实验时间 {exp_date}，结果：{outcome}）",
        f"- 录入日期：{rec.get('date') or '?'}"
        + (f"；时间线首个时间点：{rec.get('date_label')}"
           if rec.get("date_source") == "timeline" and rec.get("date_label")
           else "；时间线无可解析时间点（显示录入日期）"),
        f"- 实验编号：{rec.get('experiment_no') or '（未填）'}；"
        f"操作人：{rec.get('operator') or '（未填）'}；状态："
        + ("草稿" if rec.get("status") == "draft" else "正式"),
        f"- 单体：醛 {ald.get('name') or ald.get('cas') or '?'}"
        f" / 胺 {amine.get('name') or amine.get('cas') or '?'}",
    ]
    cond = rec.get("conditions") or {}
    cond_bits = [f"{k}={v}" for k, v in cond.items()
                 if isinstance(v, str) and v.strip()]
    if cond_bits:
        lines.append("- 条件：" + "；".join(cond_bits))
    if rec.get("notes"):
        lines.append(f"- 备注：{rec['notes']}")
    if rec.get("self_summary"):
        lines.append(f"- 自我总结：{rec['self_summary']}")
    if rec.get("mistakes"):
        lines.append(f"- 本人认为的失误：{rec['mistakes']}")
    process = str(rec.get("process_notes") or "").strip()
    if process:
        truncated = len(process) > _FULL_PROCESS
        lines.append(f"\n### 完整实验流程（原文 {len(process)} 字"
                     + ("，已截断" if truncated else "") + "）\n"
                     + (process[:_FULL_PROCESS] + "…" if truncated else process))
    timeline = rec.get("timeline") or []
    if include_timeline and timeline:
        lines.append(f"\n### 实验过程时间线（共 {len(timeline)} 条，完整）")
        lines.extend(_fmt_timeline(timeline, _MAX_TIMELINE_CHARS_FULL))
    attachments = rec.get("attachments") or []
    if attachments:
        names = [str(a.get("filename") or "") for a in attachments
                 if isinstance(a, dict)]
        lines.append("\n### 记录级附件\n- " + "；".join(
            n for n in names if n))
    return {
        "text": "\n".join(lines),
        "details": {"record_id": rid,
                    "timeline_count": len(timeline),
                    "process_chars": len(process),
                    "outcome": rec.get("outcome"),
                    "experiment_date": rec.get("experiment_date"),
                    "date_source": rec.get("date_source")},
        "is_error": False,
    }


# ---------------------------------------------------------------- 草稿（写）

def _rec_store():
    try:
        from src.records import store as rec_store
    except ImportError:  # pragma: no cover
        from records import store as rec_store  # type: ignore
    return rec_store


# ---------------------------------------------------------------- 讨论关联
# v2.2.0.2（L1 全流程联动）：讨论结论落成的实验记录要「有关联」——文献条目 /
# DFT 任务 / 收藏卡 / 打分结果都作为**可选**参数一起写入记录（字段定义见
# src/records/store.py 的 LINK_FIELDS 注释）。
#
# 核验口径（本工具负责；store 只归一形状）：
# · 知识库 entry id（ke_…）与 DFT 任务 id、收藏卡 id 都是**内部 id**，查不到
#   就是假引用 → **丢弃**并在返回文本/details 里如实列出（不报错、不中断起草）；
# · DOI 是对外可解析的文献标识（https://doi.org/…），只做**格式**归一与本地
#   文献库命中回填（paper_id/标题），**不联网核验存在性**（离线可用、不拖慢
#   助手），因此格式合法的 DOI 一律保留；
# · 打分引用是「值引用」（打分历史没有稳定 id），只归一形状，不核验存在性。
#
# 说明：与本仓库既有做法一致，模块按 src.* 优先 + 裸命名空间兜底解析
# （两种 sys.path 布局下都存在同名模块实例，测试可对任一处打桩生效）。

def _modules(*names: str) -> list:
    """按名字逐个 import，返回可用模块对象（src.* 优先，裸名兜底，去重）。"""
    import importlib
    mods: list = []
    for name in names:
        try:
            mod = importlib.import_module(name)
        except Exception:
            continue
        if all(mod is not m for m in mods):
            mods.append(mod)
    return mods


def _paper_brief(res_mods: list, paper_id: str) -> dict:
    """从文献库取 {title, doi}（取不到返回空值；任何异常都吞掉）。"""
    if not paper_id:
        return {"title": "", "doi": ""}
    for mod in res_mods:
        try:
            paper = mod.resolve_paper(paper_id)
        except Exception:
            paper = None
        if isinstance(paper, dict) and paper:
            return {"title": str(paper.get("title") or ""),
                    "doi": str(paper.get("doi") or "")}
    return {"title": "", "doi": ""}


def _same_literature_target(old: dict, ref: dict) -> bool:
    """两条文献关联是否指向同一目标（用于合并重复写法）。

    规则（保守）：两条都有 entry id 时**只有 id 相同**才算同一目标（同一篇文献的
    两个不同条目必须保留为两条）；否则按 paper_id / DOI（大小写不敏感）判定。
    """
    if old.get("entry_id") and ref.get("entry_id"):
        return old["entry_id"] == ref["entry_id"]
    if old.get("paper_id") and ref.get("paper_id"):
        return old["paper_id"] == ref["paper_id"]
    if old.get("doi") and ref.get("doi"):
        return old["doi"].lower() == ref["doi"].lower()
    return False


def _merge_literature_ref(kept: list[dict], ref: dict) -> None:
    """把 ref 并入 kept：同一目标已存在则只补空字段（不改已有值），否则追加。"""
    for old in kept:
        if not _same_literature_target(old, ref):
            continue
        for key in ("entry_id", "doi", "paper_id", "label"):
            if not old.get(key) and ref.get(key):
                old[key] = ref[key]
        return
    kept.append(ref)


def _verify_literature_refs(raw: object) -> tuple[list[dict], list[str]]:
    """归一 + 核验文献关联 → (保留的 refs, 丢弃说明列表)。

    entry id 查不到 → 抹掉该 id（若该条只剩空值则整条丢弃）并记一条说明；
    DOI 合法即保留，本地文献库命中时回填 paper_id / 标题 / 规范 DOI。
    同一目标的重复写法（例如既给 entry id 又给该文献 DOI）会合并成一条。
    """
    store = _rec_store()
    refs = store._normalize_literature_refs(raw)
    if not refs:
        return [], []
    know_mods = _modules("src.literature.knowledge", "literature.knowledge")
    res_mods = _modules("src.literature.resolver", "literature.resolver")
    kept: list[dict] = []
    dropped: list[str] = []
    for ref in refs:
        entry_id = ref.get("entry_id") or ""
        if entry_id:
            entry = None
            for mod in know_mods:
                try:
                    entry = mod.get_entry(entry_id)
                except Exception:
                    entry = None
                if entry:
                    break
            if not entry:
                reason = "知识库不可用，无法核验" if not know_mods else "不存在"
                dropped.append(f"文献条目 {entry_id}（{reason}）")
                ref["entry_id"] = ""
            else:
                paper_id = str(entry.get("paper_id") or "")
                brief = _paper_brief(res_mods, paper_id)
                ref["paper_id"] = ref.get("paper_id") or paper_id
                tag = str(entry.get("experiment") or entry.get("kind") or "")
                label = brief["title"] or ""
                ref["label"] = ref.get("label") or (
                    f"{label}·{tag}" if label and tag else (label or tag))
                ref["doi"] = ref.get("doi") or brief["doi"]
        if ref.get("doi") and not ref.get("paper_id"):
            # DOI 合法即保留（外链可解析）；本地命中则回填编号与标题
            for mod in res_mods:
                try:
                    hit = mod.find_by_doi(ref["doi"])
                except Exception:
                    hit = None
                if hit:
                    paper_id, paper = hit
                    ref["paper_id"] = str(paper_id or "")
                    ref["label"] = ref.get("label") or str(
                        (paper or {}).get("title") or "")
                    break
        if not ref.get("label"):
            ref["label"] = ref.get("doi") or ref.get("entry_id") or ""
        if any(ref.values()):
            _merge_literature_ref(kept, ref)
    return kept, dropped


def _verify_dft_job_ids(raw: object) -> tuple[list[str], list[str]]:
    """归一 + 核验 DFT 任务 id → (保留的 id, 丢弃说明列表)。

    只有任务注册表（src/dft/jobs，服务重启后由 dft_jobs.json 恢复）里查得到
    的 id 才写入记录；查不到的一律丢弃（DFT 页 ?job=<id> 跳过去不会空跳）。
    """
    store = _rec_store()
    ids = store._normalize_str_list(raw)
    if not ids:
        return [], []
    mods = _modules("src.dft.jobs", "dft.jobs")
    if not mods:
        return [], [f"DFT 任务 {jid}（DFT 模块不可用，无法核验）" for jid in ids]
    kept: list[str] = []
    dropped: list[str] = []
    for job_id in ids:
        found = False
        for mod in mods:
            try:
                found = bool(mod.get_job(job_id))
            except Exception:
                found = False
            if found:
                break
        if found:
            kept.append(job_id)
        else:
            dropped.append(f"DFT 任务 {job_id}（不存在）")
    return kept, dropped


def _verify_favorite_refs(raw: object,
                          primary_id: str | None) -> tuple[list[str], list[str]]:
    """归一 + 核验「额外关联」的收藏卡 id（主关联 favorite_id 不重复收集）。"""
    store = _rec_store()
    ids = [i for i in store._normalize_str_list(raw)
           if i and i != (primary_id or "")]
    if not ids:
        return [], []
    mods = _modules("src.favorites.store", "favorites.store")
    if not mods:
        return [], [f"收藏卡 {fid}（收藏模块不可用，无法核验）" for fid in ids]
    kept: list[str] = []
    dropped: list[str] = []
    for fid in ids:
        found = False
        for mod in mods:
            try:
                found = bool(mod.get_favorite(fid))
            except Exception:
                found = False
            if found:
                break
        if found:
            kept.append(fid)
        else:
            dropped.append(f"收藏卡 {fid}（不存在）")
    return kept, dropped


def _dedupe_merge(existing: dict, kept: dict) -> bool:
    """把新关联并入已存在的同内容草稿（讨论新增的文献/DFT/收藏不丢）。

    仅并**新增**项（原有项与顺序不动），返回是否实际发生合并；无新增时返回
    False（重复调用完全无副作用，幂等语义不变）。
    """
    merged: dict = {}
    for key in ("literature_refs", "dft_job_ids", "favorite_refs"):
        old = [dict(x) if isinstance(x, dict) else x
               for x in (existing.get(key) or [])]
        seen = {(x.get("entry_id"), x.get("doi"), x.get("label"))
                if isinstance(x, dict) else x for x in old}
        for item in kept.get(key) or []:
            token = (item.get("entry_id"), item.get("doi"), item.get("label")) \
                if isinstance(item, dict) else item
            if token not in seen:
                old.append(item)
                seen.add(token)
        merged[key] = old
    old_ref = existing.get("prediction_ref")
    merged["prediction_ref"] = old_ref or kept.get("prediction_ref")
    merged["source"] = existing.get("source") or kept.get("source") or ""
    if (merged["literature_refs"] == (existing.get("literature_refs") or [])
            and merged["dft_job_ids"] == (existing.get("dft_job_ids") or [])
            and merged["favorite_refs"] == (existing.get("favorite_refs") or [])
            and merged["prediction_ref"] == old_ref
            and merged["source"] == (existing.get("source") or "")):
        return False
    _rec_store().update_record(str(existing.get("record_id")), merged)
    return True


def _fmt_ref_label(ref: dict, n: int = 40) -> str:
    """文献关联的中文标签（供摘要引用）：优先标题，其次 DOI，最后 entry id。"""
    text = str(ref.get("label") or ref.get("doi") or ref.get("entry_id") or "?")
    return text if len(text) <= n else text[:n] + "…"


def _find_dup_draft(rec_store, favorite_id: str | None,
                    canon_ald: str | None, canon_amine: str | None,
                    notes: str) -> dict | None:
    """幂等去重：同收藏（或同单体对的游离草稿）且 notes 相同的草稿直接复用。"""
    try:
        if favorite_id:
            candidates = rec_store.list_records(favorite_id=favorite_id)
        else:
            candidates = [r for r in rec_store.list_records()
                          if not r.get("favorite_id")]
    except Exception:
        return None
    for r in candidates:
        if r.get("status") != "draft":
            continue
        if (r.get("notes") or "").strip() != notes:
            continue
        if favorite_id:
            return r
        ra = str((r.get("aldehyde") or {}).get("smiles") or "")
        rm = str((r.get("amine") or {}).get("smiles") or "")
        if canon_ald and canon_amine:
            try:
                from src.favorites import store as fav_store
            except ImportError:  # pragma: no cover
                from favorites import store as fav_store  # type: ignore
            if fav_store._canonical(ra) == canon_ald \
                    and fav_store._canonical(rm) == canon_amine:
                return r
    return None


def draft_experiment_record(args: dict) -> dict:
    """起草实验记录（草稿态）。favorite_id 或醛/胺 SMILES 至少给其一。

    草稿校验宽松（experiment_no / outcome 可留空），用户后续在实验记录页
    编辑转正。幂等：同收藏（或同单体对游离记录）且 notes 相同的草稿
    不重复创建（新增的关联会并入该草稿，不丢）。

    v2.2.0.2（L1 全流程联动）新增可选参数（详见文件头「讨论关联」注释）：
    - source：来源说明（如「助手讨论 2026-09-19」）；
    - literature_refs：文献关联（知识库 entry id 或 DOI，单条/多条均可）；
    - dft_job_ids：DFT 任务 id（可多条）；
    - favorite_ids：**额外**关联的收藏卡 id（单体组，可多个；主关联仍用
      favorite_id）；
    - prediction_ref：打分结果引用（如 {"history_id": ..., "score": 0.78}）；
    - conditions：沿用记录既有 conditions 结构（溶剂/温度/时间/用量…），
      不另造平行结构。

    新建记录一律 progress="running"（实验进行中）且 outcome=""（进行中的
    实验不记结果，v2.2.0.1 规则）——因此本工具**不落结果**：调用方仍可传
    outcome 做输入兼容，但不会写入记录，返回文本会如实说明。
    """
    args = args if isinstance(args, dict) else {}
    favorite_id = (args.get("favorite_id") or "").strip() or None
    ald = (args.get("aldehyde_smiles") or "").strip()
    amine = (args.get("amine_smiles") or "").strip()
    if not favorite_id and (not ald or not amine):
        return {"text": "参数缺失：需要 favorite_id，或同时提供 "
                        "aldehyde_smiles 与 amine_smiles（游离记录）",
                "details": {}, "is_error": True}
    outcome = (args.get("outcome") or "").strip()
    if outcome and outcome not in ("film", "partial", "failed"):
        return {"text": f"outcome 必须是 film / partial / failed 之一或留空，"
                        f"收到: {outcome}",
                "details": {}, "is_error": True}
    notes = (args.get("notes") or "").strip()

    rec_store = _rec_store()
    # 讨论关联：先核验（查不到的内部 id 丢弃，不留假引用），再写盘
    try:
        lit_refs, lit_dropped = _verify_literature_refs(args.get("literature_refs"))
        dft_ids, dft_dropped = _verify_dft_job_ids(args.get("dft_job_ids"))
        fav_refs, fav_dropped = _verify_favorite_refs(args.get("favorite_ids"),
                                                      favorite_id)
        # 打分引用：prediction_ref（对象）与扁平写法（prediction_score /
        # prediction_history_id，schema 面向 LLM 的主推写法）等价
        prediction_raw = args.get("prediction_ref")
        if prediction_raw in (None, ""):
            hist = str(args.get("prediction_history_id") or "").strip()
            score = args.get("prediction_score")
            if hist or score not in (None, ""):
                prediction_raw = {"history_id": hist, "score": score}
        prediction_ref = rec_store._normalize_prediction_ref(prediction_raw)
        source = (args.get("source") or "").strip()
    except Exception as exc:  # 核验环节绝不阻塞起草（退化为「不写关联」）
        lit_refs, dft_ids, fav_refs, prediction_ref, source = [], [], [], None, ""
        lit_dropped = [f"关联核验失败：{type(exc).__name__}: {exc}"]
        dft_dropped = fav_dropped = []
    dropped = lit_dropped + dft_dropped + fav_dropped
    links = {"source": source, "literature_refs": lit_refs,
             "dft_job_ids": dft_ids, "favorite_refs": fav_refs,
             "prediction_ref": prediction_ref}

    try:
        canon_ald = canon_amine = None
        if not favorite_id:
            try:
                from src.favorites import store as fav_store
            except ImportError:  # pragma: no cover
                from favorites import store as fav_store  # type: ignore
            canon_ald = fav_store._canonical(ald)
            canon_amine = fav_store._canonical(amine)
        dup = _find_dup_draft(rec_store, favorite_id, canon_ald, canon_amine,
                              notes)
        if dup is not None:
            merged = False
            try:
                merged = _dedupe_merge(dup, links)
            except Exception:  # 合并失败不影响幂等结论（仍返回既有草稿）
                merged = False
            return {"text": f"已存在相同内容的草稿（{dup.get('record_id')}），"
                            "未重复创建。"
                            + ("已把本次新增的关联并入该草稿。"
                               if merged else ""),
                    "details": {"record_id": dup.get("record_id"),
                                "deduplicated": True,
                                "merged_links": merged,
                                "favorite_id": dup.get("favorite_id")},
                    "is_error": False}

        rec = rec_store.create_record(
            favorite_id=favorite_id,
            aldehyde_smiles=ald, amine_smiles=amine,
            conditions=args.get("conditions")
            if isinstance(args.get("conditions"), dict) else None,
            # 进行中的实验不记结果：一律以 progress=running + 空结果起始
            outcome="",
            notes=notes,
            operator=(args.get("operator") or "").strip(),
            experiment_no=(args.get("experiment_no") or "").strip(),
            status="draft",
            self_summary=(args.get("self_summary") or "").strip(),
            mistakes=(args.get("mistakes") or "").strip(),
            progress=rec_store.RUNNING_PROGRESS,
            **links,
        )
    except (ValueError, KeyError) as exc:
        return {"text": str(exc), "details": {}, "is_error": True}
    except Exception as exc:
        return {"text": f"草稿保存失败：{type(exc).__name__}: {exc}",
                "details": {}, "is_error": True}

    ald_label = (rec.get("aldehyde") or {}).get("name") or \
        (rec.get("aldehyde") or {}).get("smiles") or "?"
    amine_label = (rec.get("amine") or {}).get("name") or \
        (rec.get("amine") or {}).get("smiles") or "?"
    # 关联摘要（供助手在回复里直接引用）
    link_bits: list[str] = []
    if lit_refs:
        link_bits.append(f"文献 {len(lit_refs)} 条（"
                         + "；".join(_fmt_ref_label(r) for r in lit_refs[:3])
                         + ("…" if len(lit_refs) > 3 else "") + "）")
    if dft_ids:
        link_bits.append(f"DFT 任务 {len(dft_ids)} 个（"
                         + "、".join(dft_ids[:3])
                         + ("…" if len(dft_ids) > 3 else "") + "）")
    if fav_refs:
        link_bits.append(f"收藏卡 {len(fav_refs)} 个（"
                         + "、".join(fav_refs[:3])
                         + ("…" if len(fav_refs) > 3 else "") + "）")
    if prediction_ref is not None:
        score = prediction_ref.get("score")
        link_bits.append("打分引用（成膜概率 "
                         + (f"{float(score):.3f}" if isinstance(score, (int, float))
                            else "未给数值")
                         + (f"，历史 {prediction_ref.get('history_id')}"
                            if prediction_ref.get("history_id") else "")
                         + "）")
    if source:
        link_bits.append(f"来源：{source}")
    text = (f"已起草实验记录草稿 {rec['record_id']}（醛 {ald_label} / 胺 "
            f"{amine_label}，状态：草稿，实验进展：实验进行中）。")
    text += ("关联：" + "；".join(link_bits) + "。") if link_bits else "未提供关联。"
    if outcome:
        text += f"进行中的实验不记结果，本次传入的 outcome={outcome} 未写入。"
    if dropped:
        text += f"已丢弃 {len(dropped)} 条无法核验的关联：" + "；".join(dropped) + "。"
    text += "可到「实验记录」页补充细节并转正；草稿不会进入正式统计。"
    return {
        "text": text,
        "details": {"record_id": rec["record_id"], "status": "draft",
                    "favorite_id": rec.get("favorite_id"),
                    "progress": rec.get("progress"),
                    "outcome": rec.get("outcome"),
                    "source": rec.get("source"),
                    "literature_refs": rec.get("literature_refs"),
                    "dft_job_ids": rec.get("dft_job_ids"),
                    "favorite_refs": rec.get("favorite_refs"),
                    "prediction_ref": rec.get("prediction_ref"),
                    "dropped_refs": dropped},
        "is_error": False,
    }


def draft_experiment_record_impact(args: dict) -> str:
    args = args if isinstance(args, dict) else {}
    fid = (args.get("favorite_id") or "").strip()
    target = f"收藏卡 {fid}" if fid else "游离记录（指定 SMILES）"
    extra: list[str] = []
    try:
        store = _rec_store()
        n_lit = len(store._normalize_literature_refs(args.get("literature_refs")))
        n_dft = len(store._normalize_str_list(args.get("dft_job_ids")))
        n_fav = len(store._normalize_str_list(args.get("favorite_ids")))
        if n_lit:
            extra.append(f"文献 {n_lit} 条")
        if n_dft:
            extra.append(f"DFT 任务 {n_dft} 个")
        if n_fav:
            extra.append(f"收藏卡 {n_fav} 个")
        prediction_arg = args.get("prediction_ref")
        if prediction_arg in (None, ""):
            prediction_arg = {
                "history_id": args.get("prediction_history_id"),
                "score": args.get("prediction_score"),
            }
        if store._normalize_prediction_ref(prediction_arg):
            extra.append("打分引用 1 条")
    except Exception:  # 确认文案不因参数形状异常而失败
        extra = []
    detail = f"；新增关联：{'；'.join(extra)}" if extra else ""
    return (f"将起草一份实验记录（收藏/单体：{target}{detail}），以草稿状态保存"
            "（实验进展＝实验进行中，进行中的实验不记结果）；"
            "不影响正式记录与统计，可稍后在实验记录页编辑或删除。")
