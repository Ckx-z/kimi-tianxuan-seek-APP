"""Read-only publication identity and exact evidence-file selection."""
from __future__ import annotations

from collections import Counter
from fastapi import APIRouter, HTTPException, Query

router = APIRouter(prefix='/api/library/identity', tags=['library'])


def _engine():
    from src.literature import identity_policy
    return identity_policy


def _load():
    try:
        return _engine().load_ledger()
    except (ValueError, OSError) as exc:
        raise HTTPException(500, '身份与版本台账不可读，请核对登记文件；本次没有创建或修复数据。') from exc


@router.get('')
def identity_overview():
    ledger = _load()
    if ledger is None:
        return {'available': False, 'papers': 0, 'inbox': 0, 'relations': 0}
    papers = list(ledger['papers'].values())
    return {'available': True, 'schema_version': ledger['schema_version'],
            'batch': ledger.get('batch'), 'papers': len(papers),
            'work_groups': len({r['work_id'] for r in papers}),
            'inbox': len(ledger.get('inbox') or {}),
            'relations': len(ledger.get('relations') or []),
            'publication_statuses': dict(Counter(r.get('publication_status', 'unknown') for r in papers)),
            'selection_statuses': dict(Counter((r.get('preferred_evidence') or {}).get('selection_status', 'unregistered') for r in papers)),
            'identity_statuses': dict(Counter(r.get('identity_status', 'unresolved') for r in papers)),
            'scientific_claims_reviewed': False, 'training_eligible': False}


@router.get('/inbox')
def identity_inbox():
    ledger = _load()
    return {'available': ledger is not None, 'records': list((ledger or {}).get('inbox', {}).values())}


@router.get('/papers/{paper_id}')
def identity_paper(paper_id: str):
    ledger = _load()
    if ledger is None or paper_id not in ledger['papers']:
        raise HTTPException(404, '该文献尚未登记身份与版本；没有自动创建条目。')
    return _engine().paper_policy(paper_id)


@router.get('/papers/{paper_id}/selection')
def identity_selection(paper_id: str, file_ids: str | None = None,
                       purpose: str = Query('candidate', pattern='^(candidate|reviewed_evidence|training)$')):
    identity_paper(paper_id)
    from src.literature import attachments
    engine = _engine()
    try:
        material = [{**r, 'path': str(attachments._path_of(paper_id,r['file_id'],r.get('filename') or ''))}
                    for r in attachments.list_pdfs(paper_id)]
        chosen = engine.select_evidence_files(paper_id, material,
            explicit_file_ids=[s.strip() for s in file_ids.split(',') if s.strip()] if file_ids is not None else None,
            purpose=purpose)
    except engine.IdentityPolicyError as exc:
        raise HTTPException(409, str(exc)) from exc
    return {'paper_id': paper_id, 'purpose': purpose, 'count': len(chosen),
            'files': chosen, 'policy': engine.paper_policy(paper_id),
            'scientific_claims_reviewed': False, 'training_eligible': False}
