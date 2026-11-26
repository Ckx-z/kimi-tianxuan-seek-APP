# -*- coding: utf-8 -*-
"""
adapters/iterate_suggest.py
===========================
页⑤ 自然语言方案迭代 —— 编排器本体

流程（对应协作契约）:
  1. 读 App 侧 data/rag_export/records/ 中该 favorite 的实验记录
     （favorite_id 匹配的 + 游离记录中 CAS 匹配的也纳入）
  2. 读 data/favorites/<fav_id>.json 取醛/胺单体（SMILES/CAS/name）
  3. 模板化拼检索查询（不用 LLM 理解问题：用户问题原文 + 醛胺 CAS/name
     + 失败 outcome 直接拼进 query）
  4. 检索取证（降级链）:
       - 优先 search_local_pdfs.search() + format_results_for_prompt()
       - GraphRAG 图检索：v2（意图路由+多模态重排+同图多跳，统一走
         graph_v2.pkl 并合并用户实验侧车图）优先，失败降级 v1 直查，
         import/运行失败时静默跳过
  5. 拼 prompt，要求 LLM 输出严格 JSON 数组
     [{type: condition_adjust|new_candidate|literature, title, detail, evidence_refs}]
  6. llm_client.chat_completion(max_tokens=8000, timeout=120)
  7. 容错解析 JSON（提取第一个 [ 到最后一个 ]）
  8. 状态去重（status=rejected 的建议方向不再重复）后按 Schema 3 落盘
     data/rag_export/suggestions/sug_YYYYMMDD_NNN.json
  9. stdout 打印一行 JSON 摘要 {"written": [...], "count": N}

LLM 失败时不报错退出：写一条 type=literature 的降级建议（只含检索证据）。

锚定单条实验记录（页⑤ 迭代锚定）:
  --record-id rec_YYYYMMDD_NNN 可选，与 --favorite-id 可同传；
  传了 record-id 时它必须是存在的记录，favorite-id 缺省时从该记录的
  favorite_id 推断。锚定后：该记录作为「本次迭代基线」在 prompt 里单独突出，
  同收藏其他记录降级为「历史参考」次要段落（无收藏时只有基线段），
  检索查询以锚定记录的条件+现象为主拼，建议 payload 增加 anchor_record_id。
  不传 --record-id 时行为与之前完全一致。

用法:
  python minimax/adapters/iterate_suggest.py --favorite-id fav_20260722_001 \
      --question "这组单体上次失败了，下次怎么调条件"
  python minimax/adapters/iterate_suggest.py --record-id rec_20260722_001 \
      --question "这次失败了怎么调"
  python minimax/adapters/iterate_suggest.py --question "..."   # 省略 = 全部实验记录

退出码: 0 成功；非 0 失败（stderr 给人读的错误）。
"""
import argparse
import datetime
import json
import re
import sys
import traceback
from pathlib import Path

# ---- sys.path 引导：让 bridge/ 下的模块可按裸名 import ----
HERE = Path(__file__).parent.resolve()          # minimax/adapters
PROJ = HERE.parent                              # minimax/
BRIDGE = PROJ / 'bridge'
for p in (str(HERE), str(BRIDGE)):
    if p not in sys.path:
        sys.path.insert(0, p)

# App 侧根目录（默认钉死，可用 --app-root 覆盖以便测试）
DEFAULT_APP_ROOT = Path(r'C:\Users\ckx\Desktop\全新机器学习实验')

SCHEMA_VERSION = '1.0'
LOCAL_TZ = datetime.timezone(datetime.timedelta(hours=8))  # 契约要求 +08:00


def now_iso() -> str:
    """当前时间 ISO 8601 带 +08:00 时区"""
    return datetime.datetime.now(LOCAL_TZ).replace(microsecond=0).isoformat()


def make_batch_id() -> str:
    """生成本次运行的批次号 batch_YYYYMMDD_HHMMSS（同次运行所有建议共用）"""
    return 'batch_' + datetime.datetime.now(LOCAL_TZ).strftime('%Y%m%d_%H%M%S')


def today_str() -> str:
    return datetime.datetime.now(LOCAL_TZ).strftime('%Y%m%d')


def err_exit(msg: str, code: int = 1):
    """人读错误走 stderr，非 0 退出"""
    print(f'[iterate_suggest] 错误: {msg}', file=sys.stderr)
    sys.exit(code)


# ---------------------------------------------------------------- 数据读取

def load_json_dir(d: Path):
    """读取目录下全部 .json（跳过 example.json 与解析失败文件）"""
    items = []
    if not d.exists():
        return items
    for p in sorted(d.glob('*.json')):
        if p.name.startswith('example'):
            continue
        try:
            items.append(json.loads(p.read_text(encoding='utf-8')))
        except Exception as e:
            print(f'[iterate_suggest] 跳过无法解析的文件 {p.name}: {e}', file=sys.stderr)
    return items


def load_favorite(app_root: Path, fav_id: str):
    """读 data/favorites/<fav_id>.json；不存在则报错退出"""
    fp = app_root / 'data' / 'favorites' / f'{fav_id}.json'
    if not fp.exists():
        err_exit(f'收藏条目不存在: {fp}', code=2)
    try:
        return json.loads(fp.read_text(encoding='utf-8'))
    except Exception as e:
        err_exit(f'收藏条目解析失败: {fp}: {e}', code=2)


def select_records(records, fav_id, favorite):
    """筛选相关实验记录:

    - 指定 favorite 时: favorite_id 匹配的记录 + 游离记录（favorite_id 为空）
      中醛/胺 CAS 与该 favorite 单体匹配的记录
    - 未指定 favorite 时: 全部记录
    """
    if not fav_id:
        return records
    ald_cas = (favorite.get('aldehyde') or {}).get('cas', '').strip()
    ami_cas = (favorite.get('amine') or {}).get('cas', '').strip()
    picked = []
    for r in records:
        if r.get('record_type') != 'experiment_record':
            continue
        if r.get('favorite_id') == fav_id:
            picked.append(r)
            continue
        # 游离记录: CAS 任一匹配即纳入
        if not r.get('favorite_id'):
            r_ald = (r.get('aldehyde') or {}).get('cas', '').strip()
            r_ami = (r.get('amine') or {}).get('cas', '').strip()
            if (ald_cas and r_ald == ald_cas) or (ami_cas and r_ami == ami_cas):
                picked.append(r)
    return picked


def resolve_anchor(all_records, record_id, fav_id):
    """解析锚定记录（--record-id）。

    - 传了 record_id 时必须在 all_records 中找到对应记录，否则报错退出（非 0）
    - fav_id 缺省时从锚定记录的 favorite_id 推断
    返回 (锚定记录 dict, 最终 fav_id)
    """
    anchor = None
    if record_id:
        for r in all_records:
            if r.get('record_id') == record_id:
                anchor = r
                break
        if anchor is None:
            err_exit(f'锚定实验记录不存在: {record_id}', code=2)
        if not fav_id:
            # favorite 缺省：从锚定记录的 favorite_id 推断（可能仍为空 = 游离锚定）
            fav_id = anchor.get('favorite_id') or None
    return anchor, fav_id


# ---------------------------------------------------------------- 检索取证

def monomer_keywords(monomer: dict):
    """从单体对象提取检索关键词（name 拆词 + CAS）"""
    kws = []
    name = (monomer or {}).get('name', '') or ''
    # 名字里常带缩写代号（如 "A6 4,4''-双(三氟甲基)..."），取首个 token 作为代号
    first = name.split()[0] if name.split() else ''
    if first and re.fullmatch(r'[A-Za-z0-9\-]{2,12}', first):
        kws.append(first)
    cas = (monomer or {}).get('cas', '').strip()
    if cas:
        kws.append(cas)
    return kws


def _timeline_seg(r: dict) -> str:
    """时间线摘要：第几天/时间点 + 过程描述（附件不进入检索/提示语料）"""
    segs = []
    for e in r.get('timeline') or []:
        if not isinstance(e, dict):
            continue
        label = str(e.get('time_label') or '').strip()
        desc = str(e.get('description') or '').strip()
        if label or desc:
            segs.append(f'{label}: {desc}' if label else desc)
    return '；'.join(segs)


def _record_condition_seg(r: dict) -> str:
    """一条记录的条件+现象概要片段（拼检索查询用，含失误/总结关键语料）"""
    cond = r.get('conditions') or {}
    seg = (f"实验{r.get('experiment_no', '')} outcome={r.get('outcome')} "
           f"失败分类={r.get('failure_class') or '未知'} "
           f"溶剂={cond.get('solvent_1') or cond.get('solvent', '')} "
           f"催化={cond.get('catalyst', '')} 温度={cond.get('temperature_c', '')} "
           f"现象={r.get('strength', '')} {r.get('notes', '')}")
    if r.get('mistakes'):
        seg += f" 本人失误={r['mistakes']}"
    if r.get('self_summary'):
        seg += f" 自我总结={r['self_summary']}"
    return seg.strip()


def build_query_text(question: str, aldehyde: dict, amine: dict, records,
                     anchor=None) -> str:
    """模板化拼检索查询：用户问题原文 + 醛胺 name/CAS + 失败记录概况

    有锚定记录时：以锚定记录的条件+现象为主拼（放在问题之后最优先位置），
    其余失败记录概况仅作补充。
    """
    parts = [question]
    for label, m in (('醛', aldehyde), ('胺', amine)):
        name = (m or {}).get('name', '')
        cas = (m or {}).get('cas', '')
        if name or cas:
            parts.append(f'{label}单体 {name} CAS {cas}'.strip())
    if anchor is not None:
        # 锚定记录的条件+现象是本次检索的主线
        parts.append('本次迭代基线实验 ' + _record_condition_seg(anchor))
    failed = [r for r in records
              if r.get('outcome') in ('failed', 'partial') and r is not anchor]
    for r in failed[-3:]:  # 最近几条失败/部分成功记录的现象一并拼入
        parts.append(_record_condition_seg(r))
    return '\n'.join(p for p in parts if p)


# ---------------------------------------------------------------- failure 专家语料

def _split_md_sections(md_text: str):
    """按 markdown 二级标题（## ）切块，返回 [(标题, 整块文本), ...]"""
    sections = []
    cur_title, cur_lines = None, []
    for line in md_text.splitlines():
        if line.startswith('## '):
            if cur_title is not None:
                sections.append((cur_title, '\n'.join(cur_lines).strip()))
            cur_title = line[3:].strip()
            cur_lines = [line]
        elif cur_title is not None:
            cur_lines.append(line)
    if cur_title is not None:
        sections.append((cur_title, '\n'.join(cur_lines).strip()))
    return sections


def retrieve_failure_corpus(records, app_root: Path, favorite=None):
    """第三路取证：内部失败处置专家语料（降级链，任何失败静默跳过）

    - failure_criteria.md：按实验记录的 failure_class（A~G）抽对应 Class 段落
    - failure_playbook.md：按实验号（experiment_no，如 A1/D7）抽对应小节；
      有命中时附带「全局观察」小节
    返回 (证据文本, 命中段数)；无命中返回 ('', 0)
    """
    blocks = []
    n_hit = 0
    exp_dir = Path(app_root) / 'minimax' / 'experiment'

    # 1. failure_criteria.md：按 failure_class 抽 Class 段落
    try:
        classes = set()
        for r in (records or []):
            fc = str(r.get('failure_class') or '').strip()
            # 先剥掉 "CLASS" 前缀再取字母，避免 'Class A' 误匹配到 C
            m = re.search(r'([A-G])', re.sub(r'CLASS', '', fc.upper()))
            if m:
                classes.add(m.group(1))
        if classes:
            md = (exp_dir / 'failure_criteria.md').read_text(encoding='utf-8')
            for title, body in _split_md_sections(md):
                m = re.match(r'Class\s+([A-G])', title)
                if m and m.group(1) in classes:
                    blocks.append(body)
                    n_hit += 1
    except Exception as e:
        print(f'[iterate_suggest] failure_criteria 读取失败（降级继续）: {e}',
              file=sys.stderr)

    # 2. failure_playbook.md：按实验号 / favorite 抽对应小节
    try:
        exp_keys = set()
        for r in (records or []):
            no = str(r.get('experiment_no') or '').strip()
            if no:
                exp_keys.add(no.upper())
        # favorite 里也可能带实验号字段
        for k in ('experiment_no', 'exp_no', 'plan_no'):
            no = str((favorite or {}).get(k) or '').strip()
            if no:
                exp_keys.add(no.upper())
        if exp_keys:
            md = (exp_dir / 'failure_playbook.md').read_text(encoding='utf-8')
            sections = _split_md_sections(md)
            matched = False
            for title, body in sections:
                first = title.split()[0].upper() if title.split() else ''
                if first in exp_keys:
                    blocks.append(body)
                    n_hit += 1
                    matched = True
            if matched:
                # 有具体实验命中时附带「全局观察」共同问题小节
                for title, body in sections:
                    if title.startswith('全局观察'):
                        blocks.append(body)
                        n_hit += 1
                        break
    except Exception as e:
        print(f'[iterate_suggest] failure_playbook 读取失败（降级继续）: {e}',
              file=sys.stderr)

    if not blocks:
        return '', 0
    text = ('## 内部失败处置经验（failure_criteria / failure_playbook 专家语料）\n'
            '注意：以下是内部待验证经验，不能当作本次新COF的已证实机制或通用数值标准；'
            '固定FWHM、BET、覆盖率和升温/酸量处方必须核对适用体系与原文。\n\n') \
           + '\n\n'.join(blocks)
    return text, n_hit


def _knowledge_event_evidence(query_text, aldehyde, amine, app_root=None):
    """Read complete events from the current knowledge store, never initialize it."""
    root = str(PROJ.parent)
    if root not in sys.path:
        sys.path.insert(0, root)
    from src.literature.evidence_search import search_evidence, format_evidence_results

    # Exact structures recall literature on either side of an unreported pair.
    queries = [f"smiles:{m['smiles']}" for m in (aldehyde or {}, amine or {})
               if m.get('smiles')]
    if not queries:
        queries = [query_text]
    events, clues, warnings = {}, [], []
    entries_path = (Path(app_root) / 'data' / 'literature' / 'knowledge_entries.jsonl'
                    if app_root is not None else None)
    include_unreviewed = bool(re.search(r'未审核|未核准|\bunreviewed\b', query_text, re.I))
    for query in queries:
        result = search_evidence(query, top_k=5, include_unreviewed=include_unreviewed,
                                 entries_path=entries_path)
        for event in result.get('results') or []:
            events[event['evidence_ref']] = event
        clues.extend(result.get('clues') or [])
        warnings.extend(result.get('warnings') or [])
    result = {'results': list(events.values())[:5], 'clues': clues[:5],
              'warnings': list(dict.fromkeys(warnings))}
    if not result['results'] and not result['clues']:
        return '', []
    refs = [{'kind': 'literature', 'ref': e['evidence_ref'],
             'note': '知识库完整实验事件；原文支持程度仍需审核',
             'read_url': e['read_url'], 'entry_ids': e['entry_ids']}
            for e in result['results']]
    return format_evidence_results(result), refs


def retrieve_evidence(query_text: str, aldehyde: dict, amine: dict,
                      records=None, app_root=None, favorite=None):
    """检索取证（降级链）。返回 (证据文本, literature_refs, 图节点可引用 ID 列表)

    - 优先 search_local_pdfs.search() 五路召回 + format_results_for_prompt()
    - GraphRAG 图检索 import/运行失败（如缺 networkx）时静默跳过
    - GraphRAG 命中反应节点后接 graphrag_v2 多跳 BFS 路径（失败静默跳过）
    - failure 专家语料（failure_criteria / failure_playbook）按 Class/实验号注入
    - 全程 stderr 打印每路实际命中数，便于体检核对
    """
    evidence_blocks = []
    lit_refs = []
    graph_ref_ids = []  # 图检索命中的反应/文献节点 ID（纳入引用白名单）

    # This route is independent: legacy embedding/graph failures must not hide
    # current knowledge entries or their complete experimental protocols.
    try:
        block, event_refs = _knowledge_event_evidence(query_text, aldehyde, amine, app_root)
        if block:
            evidence_blocks.append(block)
        lit_refs.extend(event_refs)
        from src.literature.evidence_search import search_review_candidates,format_evidence_results
        review_root = Path(app_root)/'data/literature/review_batches' if app_root else None
        pilot = search_review_candidates(query_text,review_root=review_root,top_k=2)
        if pilot['results']:
            evidence_blocks.append('## 文献待核候选（仅供探索方案，不是已验证配方）\n'+format_evidence_results(pilot,max_chars=10000))
            lit_refs.extend({'kind':'literature','ref':e['evidence_ref'],'read_url':e['read_url'],
                             'note':'首批待核候选，必须标明探索假设，不是人工核准实验。'} for e in pilot['results'])
    except Exception as exc:
        print(f'[iterate_suggest] 科研知识库事件检索失败（降级继续）: {exc}',
              file=sys.stderr)

    # 1. 本地 PDF / 反馈库 / embedding 检索（五路召回）
    try:
        import search_local_pdfs
        results = search_local_pdfs.search({
            'aldehyde_cas': (aldehyde or {}).get('cas') or None,
            'amine_cas': (amine or {}).get('cas') or None,
            'keywords': monomer_keywords(aldehyde) + monomer_keywords(amine),
            'query_text': query_text,
            'max_pdf_results': 5,
            'top_k_embedding': 5,
        })
        evidence_blocks.append(
            '## 历史索引召回线索（不等于核准配方）\n'
            '旧索引/历史标签/截短摘要仅用于找来源，未核对具体实验条件及原文时，'
            '不得据此判成膜失败或引用为已核准配方。\n'
            + search_local_pdfs.format_results_for_prompt(results))
        # 五路召回各自命中数日志
        print('[iterate_suggest] 五路召回命中: '
              f'feedback={len(results.get("feedback_matches") or [])} '
              f'history_doc={len(results.get("history_doc_matches") or [])} '
              f'embedding={len(results.get("embedding_matches") or [])} '
              f'tianxuan={len(results.get("tianxuan_matches") or [])} '
              f'pdf_keyword={len(results.get("pdf_keyword_matches") or [])}',
              file=sys.stderr)
        # 收集文献引用（供 evidence_refs 使用）
        for p in (results.get('pdf_keyword_matches') or [])[:5]:
            lit_refs.append({'kind': 'literature', 'ref': p.get('name', ''),
                             'note': '本地文献文件名命中'})
        for sim, r in (results.get('embedding_matches') or [])[:3]:
            ref = r.get('path', '').split('\\')[-1].split('/')[-1]
            lit_refs.append({'kind': 'literature', 'ref': ref,
                             'note': f'核心知识库 embedding 命中 sim={sim:.3f}'})
        for sim, r in (results.get('tianxuan_matches') or [])[:3]:
            ref = r.get('path', '').split('\\')[-1].split('/')[-1]
            lit_refs.append({'kind': 'literature', 'ref': ref,
                             'note': f'tianxuan 全库命中 sim={sim:.3f}'})
    except Exception as e:
        # 检索整体失败不阻断流程（LLM 仍可基于实验记录给建议）
        print(f'[iterate_suggest] search_local_pdfs 检索失败（降级继续）: {e}',
              file=sys.stderr)

    # 2. GraphRAG 图检索（v2 优先：意图路由 + 多模态重排 + 同图多跳；
    #    v2 任何失败降级 v1 直查；图缺失/缺 networkx 时静默跳过）
    try:
        import query_graphrag
        # rerank 点亮状态：HAS_EMBED 为 True 且文献有命中时 rerank 实际生效
        print(f'[iterate_suggest] GraphRAG rerank: HAS_EMBED='
              f'{getattr(query_graphrag, "HAS_EMBED", False)}', file=sys.stderr)
        # 统一走 v2 图（graph_v2.pkl 为 v1 超集，节点 ID 已实测全类型对齐），
        # 并合并用户实验记录增量侧车图（%APPDATA%/COF-Film-Recommend 下）
        G = query_graphrag.load_graph(app_root=app_root)
        gres = None
        try:
            # --- v2 检索链：nl2graph 解析 → 意图路由 → 策略执行 → 多模态重排 ---
            from graphrag_v2.nl2graph import nl_to_query
            from graphrag_v2.router import route
            from graphrag_v2.multimodal import multimodal_rerank
            parsed = nl_to_query(query_text)
            strategy = route(parsed)
            gres = strategy.execute(
                lambda q, verbose=False: query_graphrag.query(q, G=G), G=G)
            # global/temporal 等策略不返回 reactions/literatures 时补一趟
            # local 基线，保证证据不断档（社区摘要等 v2 产物一并保留）
            if not isinstance(gres, dict) or 'reactions' not in gres:
                base = query_graphrag.query(query_text, G=G)
                if isinstance(gres, dict):
                    for k, v in gres.items():
                        base.setdefault(k, v)
                gres = base
            # 多模态 4 路融合重排文献候选（keyword+embedding+importance+community）
            if gres.get('literatures'):
                gres['literatures'] = multimodal_rerank(
                    gres['literatures'][:30], query_text, G=G)[:10]
            print(f'[iterate_suggest] GraphRAG v2 检索: '
                  f'intent={parsed.get("intent")} '
                  f'reactions={len(gres.get("reactions") or [])} '
                  f'literatures={len(gres.get("literatures") or [])} '
                  f'communities={len(gres.get("communities") or [])}',
                  file=sys.stderr)
        except Exception as e:
            # v2 链路失败 → 降级 v1 直查（同一张合并图，ID 已统一）
            print(f'[iterate_suggest] GraphRAG v2 检索失败，降级 v1: {e}',
                  file=sys.stderr)
            gres = query_graphrag.query(query_text, G=G)
            print(f'[iterate_suggest] GraphRAG 图检索(v1)命中: '
                  f'reactions={len(gres.get("reactions") or [])} '
                  f'literatures={len(gres.get("literatures") or [])}',
                  file=sys.stderr)

        from src.literature.provenance import is_generated
        # v2 strategies can bypass the basic query's reaction iterator.
        gres['reactions'] = [hit for hit in (gres.get('reactions') or [])
                             if not is_generated(hit.get('data') or {})]
        lines = ['## GraphRAG 图检索',
                 '来源等级：历史图谱标签和摘要仅作召回线索；粉末、凝胶、低晶或未尝试成膜'
                 '不能直接视为膜失败。必须回读具体实验事件与原文后判断。']
        for h in (gres.get('reactions') or [])[:5]:
            d = h['data']
            graph_ref_ids.append(str(h['id']))
            if d.get('source') == 'user_experiment':
                # 用户自己的实验记录节点（侧车图）：标注 record_id 便于引用
                rid = str(d.get('record_id') or '')
                if rid:
                    graph_ref_ids.append(rid)
                lines.append(
                    f"- [{h['score']}★] 【我的实验记录 {rid}】"
                    f"(图节点 {h['id']}, 实验编号 {d.get('experiment_no','?')}, "
                    f"{d.get('date','?')}) "
                    f"outcome={d.get('outcome','?')} "
                    f"失败分类={d.get('failure_class') or '未知'} | "
                    f"醛 {d.get('aldehyde_name','?')} + 胺 {d.get('amine_name','?')} | "
                    f"溶剂 {d.get('solvent','?')} | 温度 {d.get('temperature','?')} | "
                    f"失误 {str(d.get('mistakes',''))[:80]} | "
                    f"自我总结 {str(d.get('self_summary',''))[:80]}")
            else:
                lines.append(
                    f"- [{h['score']}★] 醛 {d.get('aldehyde_name','?')} + 胺 {d.get('amine_name','?')} | "
                    f"溶剂 {d.get('solvent','?')} | 温度 {d.get('temperature','?')} | "
                    f"产物 {d.get('outcome','?')}")
        for h in (gres.get('literatures') or [])[:5]:
            d = h['data']
            graph_ref_ids.append(str(h['id']))
            lines.append(
                f"- [{h['score']}★] {h['id']} | {d.get('journal','?')} | "
                f"{str(d.get('innovation',''))[:120]}")
            lit_refs.append({'kind': 'literature', 'ref': str(h['id']),
                             'note': f"GraphRAG 文献节点 {d.get('journal','')}"})
        if len(lines) > 2:
            evidence_blocks.append('\n'.join(lines))

        # 2a. 社区摘要（v2 global 路由产物，模板摘要非 LLM）
        comms = gres.get('communities') or []
        if comms:
            clines = ['## GraphRAG 社区摘要（分层社区, global 检索）']
            for c in comms[:5]:
                clines.append(f"- [{c['id']}] size={c.get('size', 0)} | "
                              f"{str(c.get('top_text', ''))[:150]}")
            evidence_blocks.append('\n'.join(clines))

        # 2b. 多跳推理：优先用 relational 路由已算好的路径，否则从命中反应
        # 起步在同一张合并图上 BFS（跳过 belongs_to 社区死胡同边）
        try:
            from graphrag_v2.reasoning import multi_hop_paths, format_paths
            paths = gres.get('multi_hop_paths')
            if not paths:
                start_ids = [str(h['id']) for h in (gres.get('reactions') or [])[:3]
                             if str(h['id']) in G]
                if start_ids:
                    paths = multi_hop_paths(G, start_ids, max_hops=3,
                                            max_paths=10,
                                            skip_edge_types={'belongs_to'})
            if paths:
                print(f'[iterate_suggest] 多跳推理: 路径 {len(paths)} 条',
                      file=sys.stderr)
                evidence_blocks.append(
                    '## GraphRAG 多跳推理路径（反应→溶剂/催化剂→同类反应→文献）\n'
                    + format_paths(G, paths, max_paths=5))
        except Exception as e:
            # graphrag_v2 不可 import / 图结构不符等：静默跳过
            print(f'[iterate_suggest] 多跳 BFS 跳过（降级继续）: {e}',
                  file=sys.stderr)
    except Exception:
        # 缺 networkx / graph.pkl 不存在等情况：静默跳过
        pass

    # 3. failure 专家语料（按 failure_class / 实验号注入，失败静默跳过）
    try:
        fc_text, fc_n = retrieve_failure_corpus(records, app_root, favorite)
        print(f'[iterate_suggest] failure 专家语料命中: {fc_n} 段', file=sys.stderr)
        if fc_text:
            evidence_blocks.append(fc_text)
    except Exception as e:
        print(f'[iterate_suggest] failure 语料注入失败（降级继续）: {e}',
              file=sys.stderr)

    text = '\n\n'.join(b for b in evidence_blocks if b and b != '(无匹配)')
    return text or '(本次检索无匹配证据)', lit_refs, graph_ref_ids


# ---------------------------------------------------------------- DFT 数据上下文

_DFT_METHOD_LABELS = {
    'gfn2': 'GFN2-xTB（精确）',
    'gfnff': 'GFN-FF 力场（快速）',
}


def _dft_context_text(method, e_kcal, e_kj, gap, dipole, when, source,
                      x_desc=None):
    """拼 DFT 数据注入文本（DFT 2.0 二聚体口径），返回 (文本, 引用标记)。

    数值缺失的字段跳过。x_desc 为 X 的中文描述（如「自身堆积（二聚体·二聚体）」
    「溶剂：甲苯」）；旧版快照/缓存缺省时降级标注，不臆造。
    """
    label = _DFT_METHOD_LABELS.get(method, method)
    if x_desc:
        obj_line = f'- 计算对象：该组合缩合二聚体与 X（{x_desc}）'
    else:
        obj_line = ('- 计算对象：缩合二聚体与 X'
                    '（旧版记录未保存 X 描述，可能为两单体结合能口径）')
    lines = [
        obj_line,
        f'- 方法：{label}（数据来源：{source}）',
        f'- 缩合二聚体与 X 的结合能：{e_kcal:.2f} kcal/mol'
        + (f'（{e_kj:.2f} kJ/mol）' if isinstance(e_kj, (int, float)) else ''),
    ]
    if isinstance(gap, (int, float)):
        lines.append(f'- HOMO-LUMO 能隙（复合物）：{gap:.2f} eV')
    if isinstance(dipole, (int, float)):
        lines.append(f'- 偶极矩（复合物）：{dipole:.2f} Debye')
    if when:
        lines.append(f'- 计算时间：{when}')
    ref = f'dft:{method}'
    lines.append(f'- 引用标记：evidence_refs 中 kind="dft_data"，ref="{ref}"')
    text = ('该组合的缩合二聚体与 X 已有半经验量子化学结合能数据'
            '（半经验结果仅供相对比较，精确能量需更高精度 DFT 复算）：\n'
            + '\n'.join(lines))
    return text, ref


def lookup_dft_context(aldehyde=None, amine=None, favorite=None):
    """查找当前单体组合的 DFT 计算数据（注入迭代上下文用）。

    查找顺序：收藏的 dft_snapshot 快照 → dft_cache 缓存（gfn2 优先）。
    返回 (注入文本, 引用标记)；无数据或任何失败静默降级为 (None, None)，
    绝不影响既有迭代流程。
    """
    # 1. 收藏快照（P2 起 PATCH /api/favorites 可写 dft_snapshot）
    try:
        snap = (favorite or {}).get('dft_snapshot')
        if (isinstance(snap, dict)
                and isinstance(snap.get('e_bind_kcal'), (int, float))):
            method = str(snap.get('method') or 'gfn2')
            gap = (snap.get('gap_ev') or {}).get('complex')
            dip = (snap.get('dipole_debye') or {}).get('complex')
            return _dft_context_text(
                method, snap['e_bind_kcal'], snap.get('e_bind_kj'),
                gap, dip, str(snap.get('date') or ''), '收藏 DFT 快照',
                x_desc=snap.get('x_description'))
    except Exception as e:
        print(f'[iterate_suggest] DFT 快照读取失败（降级继续）: {e}',
              file=sys.stderr)

    # 2. DFT 缓存（DFT 2.0 口径：二聚体 SMILES + 自身堆积 X + 方法）
    try:
        smiles_a = ((aldehyde or {}).get('smiles') or '').strip()
        smiles_b = ((amine or {}).get('smiles') or '').strip()
        if not smiles_a or not smiles_b:
            return None, None
        proj_root = HERE.parent.parent  # 项目根（src/ 所在）
        # 仅当项目根确有 src/dft 源码树时才追加到 sys.path（追加在
        # site-packages 之后，绝不抢占解释器自带 stdlib 目录）。
        # 打包版里 proj_root 是冻结解释器的 _internal（满是 cp313 .pyd）：
        # 若按旧做法 insert(0)，外部 3.12 编排器解释器后续 import
        # _socket/_ssl 等 stdlib 扩展时会先命中 cp313 版本，报
        # "Module use of python313.dll conflicts with this version of
        # Python"，导致迭代建议的 LLM 调用崩溃、降级为「LLM 暂不可用」。
        if (proj_root / 'src' / 'dft').is_dir() \
                and str(proj_root) not in sys.path:
            sys.path.append(str(proj_root))
        from src.dft import cache as _dft_cache
        from src.dft import dimer as _dft_dimer
        dim = _dft_dimer.make_dimer(smiles_a, smiles_b)
        for method in ('gfn2', 'gfnff'):
            key = _dft_cache.cache_key(dim['smiles'], 'self_stack', method)
            hit = _dft_cache.load_cache(key)
            if (isinstance(hit, dict)
                    and isinstance(hit.get('e_bind_kcal'), (int, float))):
                gap = (hit.get('gap_ev') or {}).get('complex')
                dip = (hit.get('dipole_debye') or {}).get('complex')
                return _dft_context_text(
                    method, hit['e_bind_kcal'], hit.get('e_bind_kj'),
                    gap, dip, '', 'DFT 计算缓存',
                    x_desc=hit.get('x_description'))
    except Exception as e:
        print(f'[iterate_suggest] DFT 缓存查找失败（降级继续）: {e}',
              file=sys.stderr)
    return None, None


# ---------------------------------------------------------------- 状态去重

def load_rejected_directions(sug_dir: Path, fav_id):
    """扫描 suggestions/ 已有文件，收集 status=rejected 的建议方向（去重用）

    返回 list[str]，每条为可读的"方向描述"（type + 标题/调整字段/候选 CAS）
    """
    rejected = []
    for s in load_json_dir(sug_dir):
        if s.get('record_type') != 'suggestion':
            continue
        if s.get('status') != 'rejected':
            continue
        if fav_id and s.get('favorite_id') not in (fav_id, None):
            continue
        t = s.get('type', '')
        payload = s.get('payload') or {}
        if t == 'condition_adjust':
            fields = '、'.join(str(a.get('field', ''))
                               for a in payload.get('adjustments', []))
            rejected.append(f'condition_adjust 调整字段: {fields}')
        elif t == 'new_candidate':
            ald = (payload.get('aldehyde') or {}).get('cas', '')
            ami = (payload.get('amine') or {}).get('cas', '')
            rejected.append(f'new_candidate 候选对: {ald} + {ami}')
        else:
            rejected.append(f"{t}: {payload.get('title', '')}")
    return rejected


def is_rejected_direction(item: dict, rejected) -> bool:
    """判断 LLM 产出的一条建议是否命中已否决方向（粗粒度去重）"""
    blob = json.dumps(item, ensure_ascii=False)
    for r in rejected:
        # 方向描述里的关键片段（字段名/CAS）若出现在新建议里则视为重复
        for token in re.split(r'[、:：\s]+', r):
            token = token.strip()
            if len(token) >= 3 and token in blob:
                return True
    return False


# ---------------------------------------------------------------- LLM

def _record_prompt_line(r: dict) -> str:
    """一条实验记录在 prompt 里的完整描述行。

    除 conditions/outcome/strength/notes/failure_class 外，纳入完整实验流程
    （process_notes）、实验过程时间线（第几天做了什么+结果）、自我总结
    （self_summary）与本人认为的失误（mistakes）——失败/失误语料对迭代
    建议最有价值，必须让 LLM 直接可见。
    """
    cond = r.get('conditions') or {}
    line = (f"- {r.get('record_id')} (实验编号 {r.get('experiment_no', '?')}, "
            f"{r.get('date', '?')}): outcome={r.get('outcome')}, "
            f"failure_class={r.get('failure_class')}, "
            f"条件={json.dumps(cond, ensure_ascii=False)}, "
            f"现象/强度={r.get('strength', '')}, 备注={r.get('notes', '')}")
    extras = []
    if str(r.get('process_notes') or '').strip():
        extras.append(f"完整实验流程={r['process_notes']}")
    tl = _timeline_seg(r)
    if tl:
        extras.append(f"实验过程时间线={tl}")
    if str(r.get('self_summary') or '').strip():
        extras.append(f"自我总结={r['self_summary']}")
    if str(r.get('mistakes') or '').strip():
        extras.append(f"本人认为的失误={r['mistakes']}")
    if extras:
        line += '，' + '，'.join(extras)
    return line


def build_messages(question, aldehyde, amine, records, evidence_text, rejected,
                   max_n=2, anchor=None, dft_context=None):
    """拼 prompt：证据文本 + 实验记录 + 严格 JSON 输出要求（最多 max_n 条）

    有锚定记录（anchor）时：锚定记录作为「本次迭代基线」单独突出
    （基于以下这次实验迭代），同收藏其他记录降级为「历史参考」次要段落；
    无锚定时保持原有单一「相关实验记录」段落，行为完全不变。
    有 DFT 计算数据（dft_context）时：注入「DFT 计算数据」段落，
    并允许 evidence_refs 以 kind=dft_data 引用该数据。
    """
    sys_prompt = (
        '你是 COF（共价有机框架）成膜实验的迭代顾问。'
        '基于用户的历史实验记录与检索到的文献证据，给出下一步可操作的实验建议。'
        '必须区分原文已报道事实、作者解释、计算值和探索假设。'
        '真实引用ID只证明出处存在，不证明出处支持该改动；请说明支持的原句和适用边界。'
        '内部失败手册是待验证经验，禁止把其中固定数值、机理猜测或处方作为新COF通用事实。'
        '无直接证据时明确标注待探索假设；agent_checked不是人工核准。'
        f'最多给 {max_n} 条最有价值的建议，宁缺毋滥。'
        '只输出一个严格 JSON 数组，不要输出任何其他文字、不要 markdown 代码块。'
        '数组元素格式: '
        '{"type": "condition_adjust|new_candidate|literature", '
        '"title": "一句话标题", '
        '"detail": "具体可操作的建议内容（条件调整需写明 字段/原值/改为/理由；'
        '新候选需写明醛胺 CAS 或名称及理由）", '
        '"evidence_refs": [{"kind": "experiment_record|literature|prediction'
        '|dft_data", '
        '"ref": "rec_xxx 或文献名或 DOI 或 dft:方法名", "note": "一句话说明"}], '
        '"confidence": {"level": "high|medium|low", '
        '"reason": "一句话自评理由（依据证据充分程度）"}}'
        '注意：kind=experiment_record 时 ref 必须原样使用下方'
        '「可引用的实验记录 ID」列表中的真实 record_id（形如 rec_YYYYMMDD_NNN），'
        '不要写 "1★"、"实验1" 之类的自然语言标记。'
        'kind=literature 时 ref 必须来自下方检索证据中真实出现的文献名/节点 ID，'
        '严禁编造引用；每条建议必须给出 confidence 自评。'
        + ('kind=dft_data 仅在下方提供「DFT 计算数据」段落时可用，'
           'ref 必须原样使用该段落给出的引用标记（形如 dft:gfn2）；'
           'DFT 数据为半经验结果，引用时须注明仅供相对比较。'
           if dft_context else '')
    )

    if anchor is not None:
        # 锚定语义：基线记录单独突出，同收藏其他记录降级为历史参考次要段落
        anchor_text = _record_prompt_line(anchor)
        history = [r for r in records
                   if r.get('record_id') != anchor.get('record_id')]
        history_text = ('\n'.join(_record_prompt_line(r) for r in history)
                        if history else '(无其他历史记录)')
        records_section = (
            '## 本次迭代基线（基于以下这次实验迭代，建议须围绕它给出）\n'
            f'{anchor_text}\n\n'
            '## 历史参考（同收藏的其他实验记录，仅作次要参考）\n'
            f'{history_text}')
    else:
        rec_lines = [_record_prompt_line(r) for r in records]
        records_text = '\n'.join(rec_lines) if rec_lines else '(无关联实验记录)'
        records_section = f'## 相关实验记录\n{records_text}'

    rejected_text = ('\n'.join(f'- {x}' for x in rejected)
                     if rejected else '(无)')
    # 可引用 record_id 白名单：显式写进 prompt，约束 LLM 引用真实 ID
    # （锚定时白名单仍包含全部纳入记录 ID，锚定记录 ID 自然是首选引用）
    rec_ids = [r.get('record_id') for r in records if r.get('record_id')]
    rec_ids_text = ('\n'.join(f'- {rid}' for rid in rec_ids)
                    if rec_ids else '(无)')
    dft_section = (
        f'## DFT 计算数据（本组合缩合二聚体与 X 的半经验计算结果，可以 kind=dft_data 引用）\n'
        f'{dft_context}\n\n' if dft_context else '')
    user_prompt = f"""## 用户问题
{question}

## 单体对
醛: {json.dumps(aldehyde or {}, ensure_ascii=False)}
胺: {json.dumps(amine or {}, ensure_ascii=False)}

{dft_section}{records_section}

## 可引用的实验记录 ID（evidence_refs 中 kind=experiment_record 的 ref 必须从中原样选择）
{rec_ids_text}

## 检索到的证据
{evidence_text}

## 已被用户否决的建议方向（不要重复）
{rejected_text}

请输出 1~{max_n} 条建议的 JSON 数组（最多 {max_n} 条最有价值的建议）。"""
    return [{'role': 'system', 'content': sys_prompt},
            {'role': 'user', 'content': user_prompt}]


def parse_llm_json(content: str):
    """容错解析 LLM 输出：提取第一个 [ 到最后一个 ] 之间的 JSON 数组"""
    i, j = content.find('['), content.rfind(']')
    if i < 0 or j <= i:
        return None
    try:
        data = json.loads(content[i:j + 1])
        return data if isinstance(data, list) else None
    except Exception:
        return None


# ---------------------------------------------------------------- 落盘

def normalize_payload(item: dict):
    """把 LLM 产出的一条建议规整为 Schema 3 的 (type, payload)"""
    t = item.get('type') or 'literature'
    if t not in ('condition_adjust', 'new_candidate', 'literature'):
        t = 'literature'
    title = str(item.get('title', '')).strip()
    detail = str(item.get('detail', '')).strip()
    if t == 'condition_adjust':
        adjs = item.get('adjustments')
        if not isinstance(adjs, list) or not adjs:
            # LLM 未给结构化 adjustments 时，退化为单条文本调整
            adjs = [{'field': '', 'from': '', 'to': detail, 'rationale': title}]
        norm = []
        for a in adjs:
            if isinstance(a, dict):
                norm.append({'field': str(a.get('field', '')),
                             'from': str(a.get('from', '')),
                             'to': str(a.get('to', '')),
                             'rationale': str(a.get('rationale', ''))})
        return t, {'title': title, 'adjustments': norm or
                   [{'field': '', 'from': '', 'to': detail, 'rationale': title}]}
    if t == 'new_candidate':
        return t, {'title': title,
                   'aldehyde': item.get('aldehyde') or {},
                   'amine': item.get('amine') or {},
                   'rationale': detail}
    return 'literature', {'title': title, 'detail': detail}


def _correct_rec_ref(ref: str, whitelist):
    """对非白名单的实验记录引用做模糊匹配纠正。

    匹配策略（依次尝试）：
      1. 忽略大小写/空白后完全相等
      2. 互为子串（如 LLM 写 "rec_20260722" 漏了序号）
      3. 数字序列相等（如 "20260722-1" 与 "rec_20260722_001"）
    返回纠正后的 record_id；匹配不上返回 None。
    """
    ref_norm = re.sub(r'\s+', '', str(ref)).lower()
    if not ref_norm:
        return None
    digits = re.findall(r'\d+', ref_norm)
    for cand in whitelist:
        cand_norm = cand.lower()
        if ref_norm == cand_norm:
            return cand
    for cand in whitelist:
        cand_norm = cand.lower()
        if len(ref_norm) >= 8 and (ref_norm in cand_norm or cand_norm in ref_norm):
            return cand
    if digits:
        for cand in whitelist:
            cand_digits = re.findall(r'\d+', cand.lower())
            if cand_digits == digits:
                return cand
    return None


def _correct_lit_ref(ref: str, whitelist):
    """对非白名单的文献/图节点引用做模糊匹配纠正。

    匹配策略（依次尝试）：
      1. 忽略大小写/空白后完全相等
      2. 互为子串（长度 ≥6 防误配）
    返回纠正后的白名单条目；匹配不上返回 None。
    """
    ref_norm = re.sub(r'\s+', '', str(ref)).lower()
    if not ref_norm:
        return None
    for cand in whitelist:
        if ref_norm == re.sub(r'\s+', '', cand).lower():
            return cand
    if ref_norm.startswith('kb:'):
        # An event ID identifies one specific protocol; a prefix must never
        # select an arbitrary event from the same paper.
        return None
    for cand in whitelist:
        if str(cand).lower().startswith('kb:'):
            continue
        cand_norm = re.sub(r'\s+', '', cand).lower()
        if len(ref_norm) >= 6 and (ref_norm in cand_norm or cand_norm in ref_norm):
            return cand
    return None


def normalize_evidence(item: dict, records, lit_refs, graph_ref_ids=None,
                       dft_ref=None):
    """规整 evidence_refs（波次 2 白名单校验）。

    白名单 = 可引用实验记录 ID + retrieve_evidence 返回的文献引用 + 图节点 ID
    + （注入了 DFT 数据时）DFT 引用标记。
    - experiment_record：按白名单模糊纠正；匹配不上整条剔除进 unverified_refs
    - literature：大小写/空白/子串模糊纠正；匹配不上整条剔除进 unverified_refs
      （绝不让编造引用静默通过）
    - dft_data：仅在注入了 DFT 数据（dft_ref 非空）时合法，ref 归一为 dft_ref
    返回 (refs, unverified_refs, n_valid)
      n_valid = 落在白名单内的有效证据条数（用于 confidence 规则校验）
    """
    rec_whitelist = [r.get('record_id') for r in records if r.get('record_id')]
    lit_whitelist = ([str(e.get('ref', '')) for e in (lit_refs or [])
                      if e.get('ref')]
                     + [str(x) for x in (graph_ref_ids or []) if x])
    refs = []
    unverified = []
    n_valid = 0
    for e in (item.get('evidence_refs') or []):
        if not isinstance(e, dict):
            continue
        kind = e.get('kind')
        if kind not in ('experiment_record', 'literature', 'prediction',
                        'dft_data'):
            continue
        ref = str(e.get('ref', ''))
        note = str(e.get('note', ''))
        if kind == 'experiment_record':
            if ref in rec_whitelist:
                n_valid += 1
            elif rec_whitelist:
                fixed = _correct_rec_ref(ref, rec_whitelist)
                if fixed:
                    # 模糊纠正为真实 record_id（LLM 常写自然语言标记）
                    note = (note + f'（原引用「{ref}」已自动纠正）').strip()
                    ref = fixed
                    n_valid += 1
                else:
                    # 匹配不上：整条剔除，记录原文，不让编造引用静默通过
                    unverified.append({'kind': kind, 'ref': ref, 'note': note})
                    continue
            else:
                unverified.append({'kind': kind, 'ref': ref, 'note': note})
                continue
        elif kind == 'literature':
            if lit_whitelist:
                if ref in lit_whitelist:
                    n_valid += 1
                else:
                    fixed = _correct_lit_ref(ref, lit_whitelist)
                    if fixed:
                        note = (note + f'（原引用「{ref}」已自动纠正）').strip()
                        ref = fixed
                        n_valid += 1
                    else:
                        unverified.append({'kind': kind, 'ref': ref, 'note': note})
                        continue
            # 无任何文献白名单（检索全失败）时文献引用一律不可信，剔除
            else:
                unverified.append({'kind': kind, 'ref': ref, 'note': note})
                continue
        elif kind == 'prediction':
            known = {str(r.get('prediction_id')) for r in records if r.get('prediction_id')}
            if ref not in known:
                unverified.append({'kind': kind, 'ref': ref, 'note': note})
                continue
            n_valid += 1
        elif kind == 'dft_data':
            if dft_ref:
                # DFT 引用合法：ref 归一为注入时给出的标记，计为有效证据
                if ref != dft_ref:
                    note = (note + f'（原引用「{ref}」已自动纠正）').strip()
                ref = dft_ref
                n_valid += 1
            else:
                # 未注入 DFT 数据时的 dft_data 引用不可信，剔除
                unverified.append({'kind': kind, 'ref': ref, 'note': note})
                continue
        refs.append({'kind': kind, 'ref': ref, 'note': note})
    # An absent citation must remain absent. Automatically attaching unrelated
    # real IDs disguises a hypothesis as evidence-supported advice.
    return refs, unverified, n_valid


def normalize_confidence(item: dict, n_valid: int):
    """规整 confidence 自评（波次 2）。

    - 接受 {"level": ..., "reason": ...} 或裸字符串；非法等级默认 medium
    - 规则校验：0 条有效证据（白名单内）的建议强制降为 low 并标注
    返回 {'level': 'high|medium|low', 'reason': str}
    """
    raw = item.get('confidence')
    if isinstance(raw, dict):
        level = str(raw.get('level', '')).strip().lower()
        reason = str(raw.get('reason', '')).strip()
    else:
        level = str(raw or '').strip().lower()
        reason = ''
    if level not in ('high', 'medium', 'low'):
        level = 'medium'
        reason = (reason + '（等级缺失/非法，默认 medium）').strip()
    if n_valid == 0:
        # 0 条有效证据：强制降为 low 并标注
        level = 'low'
        reason = (reason + '（无白名单内有效证据，置信度强制降为 low）').strip()
    elif level == 'high':
        level = 'medium'
        reason = (reason + '（仅核验引用存在，科学支持尚未审核，不标记为high）').strip()
    return {'level': level, 'reason': reason}


def evidence_support_summary(refs, n_valid):
    """Reference existence and scientific support are different assertions."""
    return {
        'reference_existence_checked': bool(n_valid),
        'reference_count': len(refs),
        'scientific_support': 'unassessed',
        'requires_human_review': True,
        'warnings': (["引用存在不等于原文支持具体改动；请逐项核对原句、条件和适用范围。"]
                     if n_valid else ["未提供可核验引用；建议只能作为待探索假设。"]),
    }


def next_sug_ids(sug_dir: Path, n: int):
    """分配 n 个连续 sug_YYYYMMDD_NNN 编号（扫描已有文件取最大序号）"""
    date = today_str()
    max_n = 0
    if sug_dir.exists():
        for p in sug_dir.glob(f'sug_{date}_*.json'):
            m = re.match(rf'sug_{date}_(\d+)\.json', p.name)
            if m:
                max_n = max(max_n, int(m.group(1)))
    return [f'sug_{date}_{max_n + k + 1:03d}' for k in range(n)]


def _monomer_ok(obj) -> bool:
    """单体对象是否可采纳（含非空 smiles）"""
    return (isinstance(obj, dict)
            and isinstance(obj.get('smiles'), str)
            and bool(obj['smiles'].strip()))


def _inject_monomers(payload: dict, aldehyde, amine):
    """游离建议兜底：payload 缺少合法醛/胺单体时，写入从最近实验记录带出的单体。

    只对缺 smiles 的字段做填充——new_candidate 型建议若 LLM 已给出带 smiles 的
    新候选单体则保留原样，不覆盖其语义。
    """
    if aldehyde and not _monomer_ok(payload.get('aldehyde')):
        payload['aldehyde'] = dict(aldehyde)
    if amine and not _monomer_ok(payload.get('amine')):
        payload['amine'] = dict(amine)
    return payload


def write_suggestions(sug_dir: Path, items, fav_id, records, lit_refs, rejected,
                      batch, max_n=2, aldehyde=None, amine=None, graph_ref_ids=None,
                      anchor_record_id=None, dft_ref=None):
    """状态去重后按 Schema 3 落盘，返回写出的 suggestion_id 列表

    batch: 本次运行批次号，写入每条建议的 "batch" 字段（Schema 3 可选字段）
    max_n: 每次运行最多写出的建议条数
    aldehyde/amine: 游离路径（fav_id 为空）时从最近实验记录带出的单体对象，
      写入每条建议 payload（所有 type），保证 adopt_suggestion 可直接采纳
    graph_ref_ids: 图检索命中的节点 ID（纳入 evidence_refs 白名单）
    anchor_record_id: 锚定记录 ID（--record-id）；有锚定时写入 payload，
      无锚定（未传该参数）则不出现该字段
    """
    sug_dir.mkdir(parents=True, exist_ok=True)
    kept = []
    for item in items:
        if len(kept) >= max_n:
            break  # 限量：最多 max_n 条
        if not isinstance(item, dict):
            continue
        if is_rejected_direction(item, rejected):
            print(f'[iterate_suggest] 跳过与已否决方向重复的建议: '
                  f'{item.get("title", "")}', file=sys.stderr)
            continue
        kept.append(item)
    ids = next_sug_ids(sug_dir, len(kept))
    written = []
    for sid, item in zip(ids, kept):
        t, payload = normalize_payload(item)
        if not fav_id:
            # 游离建议：写入单体对象，修复 adopt_suggestion 无法解析单体的问题
            payload = _inject_monomers(payload, aldehyde, amine)
        if anchor_record_id:
            # 锚定语义：建议 payload 记录本次迭代基线记录 ID
            payload['anchor_record_id'] = anchor_record_id
        refs, unverified, n_valid = normalize_evidence(
            item, records, lit_refs, graph_ref_ids, dft_ref=dft_ref)
        # 置信度自评 + 规则校验（0 条有效证据强制 low）
        payload['confidence'] = normalize_confidence(item, n_valid)
        payload['evidence_support'] = evidence_support_summary(refs, n_valid)
        payload['warnings'] = list(payload['evidence_support']['warnings'])
        if unverified:
            # 匹配不上白名单的引用：整条剔除并记录原文，便于人工复核
            payload['unverified_refs'] = unverified
            print(f'[iterate_suggest] {sid}: 剔除 {len(unverified)} 条'
                  f'未通过白名单校验的引用: '
                  f'{[u.get("ref") for u in unverified]}', file=sys.stderr)
        doc = {
            'schema_version': SCHEMA_VERSION,
            'record_type': 'suggestion',
            'suggestion_id': sid,
            'favorite_id': fav_id,
            'batch': batch,
            'type': t,
            'payload': payload,
            'evidence_refs': refs,
            'created_at': now_iso(),
            'status': 'new',
        }
        (sug_dir / f'{sid}.json').write_text(
            json.dumps(doc, ensure_ascii=False, indent=1), encoding='utf-8')
        written.append(sid)
    return written


def write_fallback_suggestion(sug_dir: Path, fav_id, question, evidence_text,
                              lit_refs, records, reason, batch,
                              aldehyde=None, amine=None, anchor_record_id=None):
    """LLM 失败/输出无法解析时的降级：写一条 type=literature 建议（只含检索证据）

    降级建议固定 1 条，同样带本次运行的 batch 批次号。
    游离路径（fav_id 为空）时同样注入单体对象，保证可采纳。
    有锚定时 payload 同样写入 anchor_record_id。
    """
    sug_dir.mkdir(parents=True, exist_ok=True)
    sid = next_sug_ids(sug_dir, 1)[0]
    refs = list(lit_refs[:5])
    refs.extend({'kind': 'experiment_record', 'ref': r.get('record_id', ''),
                 'note': '相关历史实验记录'} for r in records[:3])
    payload = {
        'title': f'LLM 暂不可用，以下为针对「{question[:30]}」检索到的原始证据',
        'detail': f'（降级建议，生成原因: {reason}）\n\n{evidence_text[:3000]}'
                  + ('\n【证据过长已截断，请按事件ID回读全文。】'
                     if len(evidence_text) > 3000 else ''),
        'confidence': {'level': 'low', 'reason': '仅返回检索线索，未生成或核准实验改动。'},
        'evidence_support': evidence_support_summary(refs, len(refs)),
        'warnings': ['仅返回检索线索，引用相关性及科学支持尚未审核。'],
    }
    if not fav_id:
        payload = _inject_monomers(payload, aldehyde, amine)
    if anchor_record_id:
        # 锚定语义：降级建议 payload 同样记录基线记录 ID
        payload['anchor_record_id'] = anchor_record_id
    doc = {
        'schema_version': SCHEMA_VERSION,
        'record_type': 'suggestion',
        'suggestion_id': sid,
        'favorite_id': fav_id,
        'batch': batch,
        'type': 'literature',
        'payload': payload,
        'evidence_refs': refs,
        'created_at': now_iso(),
        'status': 'new',
    }
    (sug_dir / f'{sid}.json').write_text(
        json.dumps(doc, ensure_ascii=False, indent=1), encoding='utf-8')
    return [sid]


# ---------------------------------------------------------------- 主流程

def main():
    ap = argparse.ArgumentParser(description='页⑤ 自然语言方案迭代编排器')
    ap.add_argument('--favorite-id', default=None,
                    help='收藏条目 id；省略表示用全部实验记录')
    ap.add_argument('--record-id', default=None,
                    help='锚定实验记录 id（rec_YYYYMMDD_NNN）；可与 --favorite-id 同传，'
                         'favorite-id 缺省时从该记录的 favorite_id 推断')
    ap.add_argument('--question', required=True, help='用户问题原文')
    ap.add_argument('--app-root', default=str(DEFAULT_APP_ROOT),
                    help='App 侧根目录（默认钉死，测试可覆盖）')
    ap.add_argument('--max', type=int, default=2, dest='max_n',
                    help='每次运行最多写出的建议条数（默认 2）')
    args = ap.parse_args()

    max_n = max(1, args.max_n)  # 至少 1 条，防误传 0/负数
    batch = make_batch_id()     # 本次运行批次号：batch_YYYYMMDD_HHMMSS

    app_root = Path(args.app_root)
    records_dir = app_root / 'data' / 'rag_export' / 'records'
    sug_dir = app_root / 'data' / 'rag_export' / 'suggestions'

    # 1. 读实验记录 + 收藏单体（含锚定记录解析与 favorite 推断）
    all_records = load_json_dir(records_dir)
    anchor, fav_id = resolve_anchor(all_records, args.record_id,
                                    args.favorite_id)
    favorite = None
    aldehyde = amine = None
    if fav_id:
        favorite = load_favorite(app_root, fav_id)
        aldehyde = favorite.get('aldehyde') or {}
        amine = favorite.get('amine') or {}
    if anchor is not None and not fav_id:
        # 游离锚定（记录无 favorite_id 且未传 --favorite-id）：只有基线段
        records = [anchor]
    else:
        records = select_records(all_records, fav_id, favorite)
        if anchor is not None:
            # 锚定记录排最前（检索主线/prompt 基线），其余为历史参考
            records = [anchor] + [r for r in records
                                  if r.get('record_id') != anchor.get('record_id')]
    if not records:
        print('[iterate_suggest] 警告: 未找到关联实验记录，将仅基于检索证据生成',
              file=sys.stderr)
    # 未指定 favorite 时，从最近一条记录带出单体信息（便于检索）
    if not fav_id and records:
        aldehyde = records[-1].get('aldehyde') or {}
        amine = records[-1].get('amine') or {}

    # 2. 模板化拼检索查询（有锚定时以锚定记录条件+现象为主拼）
    query_text = build_query_text(args.question, aldehyde, amine, records,
                                  anchor=anchor)

    # 2a. DFT 数据上下文（收藏快照/计算缓存；查找失败静默降级不注入）
    dft_context, dft_ref = lookup_dft_context(aldehyde, amine, favorite)
    if dft_context:
        print('[iterate_suggest] 注入 DFT 计算数据上下文（可 kind=dft_data 引用）',
              file=sys.stderr)

    # 3. 检索取证（降级链，含 failure 专家语料与多跳 BFS）
    evidence_text, lit_refs, graph_ref_ids = retrieve_evidence(
        query_text, aldehyde, amine,
        records=records, app_root=app_root, favorite=favorite)

    # 4. 状态去重：收集已否决方向
    rejected = load_rejected_directions(sug_dir, fav_id)

    # 5. LLM 生成建议（失败则写降级建议）
    anchor_record_id = anchor.get('record_id') if anchor else None
    try:
        from llm_client import chat_completion
        messages = build_messages(args.question, aldehyde, amine, records,
                                  evidence_text, rejected, max_n=max_n,
                                  anchor=anchor, dft_context=dft_context)
        content, provider = chat_completion(messages, max_tokens=8000, timeout=120)
        print(f'[iterate_suggest] LLM 端点: {provider}', file=sys.stderr)
        items = parse_llm_json(content)
        if items is None:
            raise ValueError('LLM 输出无法解析为 JSON 数组')
    except Exception as e:
        print(f'[iterate_suggest] LLM 失败，写降级建议: {e}', file=sys.stderr)
        written = write_fallback_suggestion(
            sug_dir, fav_id, args.question, evidence_text,
            lit_refs, records, reason=str(e)[:200], batch=batch,
            aldehyde=aldehyde, amine=amine, anchor_record_id=anchor_record_id)
        print(json.dumps({'written': written, 'count': len(written),
                          'batch': batch}, ensure_ascii=False))
        return

    # 6. 限量 + 去重 + 落盘
    items = items[:max_n]  # LLM 返回多条时只取前 max_n 条
    if not items:
        written = write_fallback_suggestion(
            sug_dir, fav_id, args.question, evidence_text,
            lit_refs, records, reason='LLM 返回空数组', batch=batch,
            aldehyde=aldehyde, amine=amine, anchor_record_id=anchor_record_id)
    else:
        written = write_suggestions(sug_dir, items, fav_id,
                                    records, lit_refs, rejected,
                                    batch=batch, max_n=max_n,
                                    aldehyde=aldehyde, amine=amine,
                                    graph_ref_ids=graph_ref_ids,
                                    anchor_record_id=anchor_record_id,
                                    dft_ref=dft_ref)
        if not written:  # 全部被去重
            written = write_fallback_suggestion(
                sug_dir, fav_id, args.question, evidence_text,
                lit_refs, records, reason='建议均与已否决方向重复', batch=batch,
                aldehyde=aldehyde, amine=amine, anchor_record_id=anchor_record_id)

    # 7. stdout 打印一行 JSON 摘要
    print(json.dumps({'written': written, 'count': len(written),
                      'batch': batch}, ensure_ascii=False))


if __name__ == '__main__':
    try:
        main()
    except SystemExit:
        raise
    except Exception:
        # 兜底：任何未预期异常都走 stderr + 非 0 退出
        traceback.print_exc()
        sys.exit(1)
