"""Small read-only identity projections shared by API, citations and retrieval."""
from __future__ import annotations


def policy_summary(paper_id: str, *, ledger_path=None) -> dict | None:
    from .identity_policy import paper_policy
    policy = paper_policy(str(paper_id), path=ledger_path)
    if not policy.get('ledger_available') or not policy.get('record_present'):
        return None
    preferred = policy.get('preferred_evidence') or {}
    return {
        'work_id': policy.get('work_id'),
        'identity_status': policy.get('identity_status', 'unresolved'),
        'resource_type': policy.get('resource_type', 'unknown'),
        'publication_status': policy.get('publication_status', 'unknown'),
        'version_label': policy.get('version_label', 'unknown'),
        'allowed_uses': policy.get('allowed_uses') or {},
        'selection_status': preferred.get('selection_status', 'unregistered'),
        'preferred_file_ids': [r['file_id'] for r in preferred.get('files', [])],
        'preferred_reference_paper_id': policy.get('preferred_reference_paper_id'),
        'scientific_claims_reviewed': False,
        'source_url': policy.get('source_url'),
        'notice': '资料身份与版本审核不等于实验结论已核准；检索不授予训练资格。',
    }


def file_context(paper_id: str, file_id: str, source_sha256: str | None = None, *, ledger_path=None) -> dict | None:
    from .identity_policy import load_ledger
    ledger = load_ledger(ledger_path)
    if ledger is None:
        return None
    policy = policy_summary(paper_id, ledger_path=ledger_path)
    version = (ledger.get('file_versions') or {}).get(str(file_id), {})
    manifest = (ledger.get('papers', {}).get(str(paper_id), {}).get('preferred_evidence') or {})
    expected = next((r.get('sha256') for r in manifest.get('files', [])
                     if str(r.get('file_id')) == str(file_id)), version.get('sha256'))
    snapshot_matches = None if source_sha256 is None or not expected else source_sha256 == expected
    return {'paper': policy, 'file_version': version,
            'is_preferred': bool(policy and str(file_id) in policy['preferred_file_ids']
                                 and snapshot_matches is not False),
            'snapshot_matches_ledger': snapshot_matches,
            'scientific_claims_reviewed': False, 'training_eligible': False}


def unsafe_for_automatic_evidence(summary: dict | None) -> bool:
    if not summary:
        return False
    return (summary.get('identity_status') in {'quarantined', 'unresolved', 'disputed', 'rejected'} or
            summary.get('publication_status') in {'retracted', 'withdrawn', 'disputed', 'corrected', 'superseded'} or
            summary.get('selection_status') in {'blocked_version_conflict', 'quarantined', 'blocked'})
