"""Read-only origin classification; generated samples are not experiments."""
from __future__ import annotations
from collections import Counter
import re


def classify(record: dict) -> dict:
    pid = str(record.get('paper_id') or '').strip().lower()
    db = str(record.get('source_db') or '').strip().lower()
    source = str(record.get('source') or '').strip().lower()
    inherited = re.search(r'构建自旧结构化文献库\s+([^；;）\n]+)', str(record.get('evidence') or ''))
    markers = [db, inherited.group(1).strip().lower() if inherited else '']
    augmented = pid.startswith('aug_') or any(v.startswith(('augmented', 'augmentation')) for v in markers)
    rule = pid.startswith(('cr_', 'hr_', 'hard_neg_', 'negative_')) or any(
        v.startswith(('chem_rule', 'hard_rule', 'hard_negative', 'synthetic_rule')) for v in markers)
    if augmented or rule:
        category = 'generated_augmented' if augmented else 'generated_rule'
        reason = '增强/规则来源，保留追溯，不作为论文实际实验或实验失败证据。'
    elif source in {'llm_extract', 'primary_text_review'}:
        category = 'primary_text_candidate'
        reason = '原文抽取候选，仍需核对实验归属、逐字段证据与人工审核。'
    elif source == 'manual':
        category = 'manual_candidate'
        reason = '人工录入不自动等于逐字段科学核准。'
    elif source == 'graph_import' or 'v3_db_full' in markers:
        category = 'legacy_literature_candidate'
        reason = '历史候选，旧confirmed及模糊文献关联不等于原文核准。'
    else:
        category = 'unresolved_source'
        reason = '来源待查，不自动解释为真实实验。'
    synthetic = category.startswith('generated_')
    return {'category': category, 'is_synthetic': synthetic,
            'literature_evidence_allowed': not synthetic and category != 'unresolved_source',
            'reason': reason, 'classification_scope': 'origin_only_not_scientific_review'}


def is_generated(record: dict) -> bool:
    return classify(record)['is_synthetic']


def audit(entries: list[dict], paper_ids=()) -> dict:
    known = set(map(str, paper_ids)); ids = {str(r.get('paper_id') or '') for r in entries}
    fields = ('experiment_event_id','source_locator','source_locators','field_evidence','field_review_status','conditions','metrics')
    return {'entries':len(entries), 'categories':dict(Counter(classify(r)['category'] for r in entries)),
            'kinds':dict(Counter(str(r.get('kind') or 'unknown') for r in entries)),
            'sources':dict(Counter(str(r.get('source') or 'unknown') for r in entries)),
            'distinct_record_paper_id_strings':len(ids),'registered_paper_ids_represented':len(ids & known),
            'entries_with_registered_paper_id':sum(str(r.get('paper_id') or '') in known for r in entries),
            'entries_without_registered_paper_id':sum(str(r.get('paper_id') or '') not in known for r in entries),
            'populated_fields':{k:sum(bool(r.get(k)) for r in entries) for k in fields},
            'synthetic_entries_excluded_from_literature_evidence':sum(is_generated(r) for r in entries),
            'scientific_review_granted':False,'training_granted':False,
            'notice':'条目数与样本ID字符串数不是论文数或独立实验数；来源分类不修改原标签。'}
