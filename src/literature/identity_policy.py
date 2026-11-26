"""Read-only research identity, publication-version and evidence-file policy.

The identity ledger is separate from scientific claims. A reviewed file pair is
ready for subsequent D04 review, not a human-verified experimental outcome.
Neither loading policy nor selecting evidence creates or updates a store.
"""
from __future__ import annotations

from collections import defaultdict
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import re
from typing import Iterable, Mapping

try:
    from src import runtime_config
except ImportError:  # pragma: no cover
    import runtime_config  # type: ignore


class IdentityPolicyError(ValueError):
    """An absent, conflicting or changed source cannot satisfy this purpose."""


PURPOSES = {'candidate', 'reviewed_evidence', 'training'}
_HARD_IDENTITIES = {'quarantined', 'unresolved', 'disputed', 'rejected'}
_HARD_PUBLICATIONS = {'retracted', 'withdrawn', 'disputed'}
_NON_CURRENT = {'corrected', 'superseded'}
_NON_ARTICLES = {'correction', 'correction_notice', 'retraction_notice',
                 'peer_review', 'news', 'supplier_catalog', 'research_notes'}
_SHA256 = re.compile(r'^[0-9a-fA-F]{64}$')
_CACHE: dict[tuple[str, int, int], dict] = {}
_SELECTIONS = {'verified_pair', 'candidate_unique_main', 'candidate_explicit_pair',
               'blocked_version_conflict', 'missing_main', 'quarantined', 'not_selected'}
_IDENTITIES = {'verified', 'source_associated', 'not_registered', 'unknown',
               'quarantined', 'unresolved', 'disputed', 'rejected'}
_PUBLICATIONS = {'unknown', 'published', 'preprint', 'accepted_manuscript',
                 'retracted', 'withdrawn', 'corrected', 'superseded', 'disputed'}


def ledger_path() -> Path:
    return runtime_config.user_data_root() / 'literature' / 'identity_ledger.json'


def clear_ledger_cache() -> None:
    """Clear only in-memory snapshots, for maintenance/tests; never write data."""
    _CACHE.clear()


def _validate_top(data) -> dict:
    if not isinstance(data, dict) or type(data.get('schema_version')) is not int or data['schema_version'] != 1:
        raise IdentityPolicyError('身份台账格式无效：要求schema_version=1的对象')
    if not isinstance(data.get('papers'), dict):
        raise IdentityPolicyError('身份台账格式无效：papers必须是对象')
    if 'relations' in data and not isinstance(data['relations'], list):
        raise IdentityPolicyError('身份台账格式无效：relations必须是数组')
    return data


def _validate_paper(pid: str, value) -> dict:
    if not isinstance(value, dict):
        raise IdentityPolicyError(f'身份台账中文献{pid}不是对象')
    if 'paper_id' in value and str(value['paper_id']) != pid:
        raise IdentityPolicyError(f'身份台账中文献{pid}的稳定ID冲突')
    if value.get('work_id') is not None and not isinstance(value['work_id'], str):
        raise IdentityPolicyError(f'身份台账中文献{pid}的work_id格式无效')
    for key, accepted in (('identity_status', _IDENTITIES), ('publication_status', _PUBLICATIONS)):
        if key in value and (not isinstance(value[key], str) or value[key] not in accepted):
            raise IdentityPolicyError(f'文献{pid}的{key}未知，不能默认为安全状态')
    if 'allowed_uses' in value:
        uses = value['allowed_uses']
        if not isinstance(uses, dict) or any(type(v) is not bool for v in uses.values()):
            raise IdentityPolicyError(f'文献{pid}的allowed_uses必须使用布尔值')
    manifest = value.get('preferred_evidence')
    if manifest is not None and (not isinstance(manifest, dict) or
                                 not isinstance(manifest.get('files', []), list)):
        raise IdentityPolicyError(f'文献{pid}的首选证据清单格式无效')
    if manifest is not None:
        selection = manifest.get('selection_status', 'not_selected')
        if selection not in _SELECTIONS:
            raise IdentityPolicyError(f'文献{pid}的selection_status未知，不能回退到自动选取')
        if 'scientific_claims_reviewed' in manifest and type(manifest['scientific_claims_reviewed']) is not bool:
            raise IdentityPolicyError(f'文献{pid}的科学审核标记必须为布尔值')
        seen = set()
        for rec in manifest.get('files', []):
            if not isinstance(rec, dict) or not isinstance(rec.get('file_id'), str) or not rec['file_id'].strip():
                raise IdentityPolicyError(f'文献{pid}的版本清单有无效附件ID')
            if rec['file_id'] in seen or str(rec.get('paper_id')) != pid:
                raise IdentityPolicyError(f'文献{pid}的版本清单存在重复ID或文献归属冲突')
            if rec.get('role') not in {'main', 'si'} or not isinstance(rec.get('sha256'), str) or \
                    not _SHA256.fullmatch(rec['sha256']):
                raise IdentityPolicyError(f'文献{pid}的版本清单角色或SHA256无效')
            seen.add(rec['file_id'])
        if selection in {'verified_pair', 'candidate_unique_main', 'candidate_explicit_pair'} and \
                sum(rec.get('role') == 'main' for rec in manifest.get('files', [])) != 1:
            raise IdentityPolicyError(f'文献{pid}的选定版本必须恰好有一份正文')
        if selection == 'candidate_unique_main' and any(rec['role'] == 'si' for rec in manifest.get('files', [])):
            raise IdentityPolicyError(f'文献{pid}的唯一正文候选状态不能暗中加入未审SI')
    if 'relations' in value and not isinstance(value['relations'], list):
        raise IdentityPolicyError(f'文献{pid}的relations格式无效')
    return value


def load_ledger(path: str | Path | None = None) -> dict | None:
    """Return a cached read-only-by-contract JSON snapshot, or None if absent.

    Cache keys include the absolute path and nanosecond stat identity, keeping
    isolated COF_DATA_DIR roots separate. Callers must not mutate this snapshot;
    paper_policy returns a copy of the selected entry for external consumption.
    Invalid JSON is an error, never silently treated as a missing ledger.
    """
    target = Path(path) if path is not None else ledger_path()
    try:
        absolute = target.resolve()
        stat = absolute.stat()
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise IdentityPolicyError('身份台账无法读取，请检查路径与权限') from exc
    key = (str(absolute), stat.st_mtime_ns, stat.st_size)
    if key in _CACHE:
        return _CACHE[key]
    try:
        data = _validate_top(json.loads(absolute.read_text(encoding='utf-8')))
        for pid, value in data['papers'].items():
            if not isinstance(pid, str) or not pid.strip():
                raise IdentityPolicyError('身份台账包含无效稳定文献ID')
            _validate_paper(pid, value)
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise IdentityPolicyError('身份台账无法解析；本次未回退至无策略模式') from exc
    # Retain a bounded number of independent app roots, not every old revision.
    for old in list(_CACHE):
        if old[0] == key[0]:
            del _CACHE[old]
    if len(_CACHE) >= 8:
        del _CACHE[next(iter(_CACHE))]
    _CACHE[key] = data
    return data


def _ledger(ledger, path):
    return _validate_top(ledger) if ledger is not None else load_ledger(path)


def paper_policy(paper_id, *, ledger: dict | None = None,
                 path: str | Path | None = None) -> dict:
    pid = str(paper_id or '').strip()
    if not pid:
        raise IdentityPolicyError('稳定paper_id不能为空')
    data = _ledger(ledger, path)
    present = data is not None and pid in data['papers']
    entry = deepcopy(_validate_paper(pid, data['papers'][pid])) if present else {}
    # New intake records may precede ledger maintenance. They remain candidate
    # sources, not approved versions; only explicitly unresolved records block.
    identity = entry.get('identity_status', 'not_registered')
    publication = entry.get('publication_status', 'unknown')
    manifest = entry.get('preferred_evidence') or {}
    selection = manifest.get('selection_status', 'not_selected')
    restrictions = []
    if not present:
        restrictions.append('身份台账尚无此文献记录，仅供未核准线索，不能视为版本已核实')
    hard = identity in _HARD_IDENTITIES or publication in _HARD_PUBLICATIONS or selection == 'quarantined'
    if identity in _HARD_IDENTITIES:
        restrictions.append('文献身份尚未确认或已隔离，不得自动作为实验依据')
    if publication in _HARD_PUBLICATIONS:
        restrictions.append('撤稿、撤回或争议状态仅供原文追溯，不作为自动证据')
    if publication in _NON_CURRENT:
        restrictions.append('存在更正或被替代版本；未裁决前不可默认选用')
    if selection == 'blocked_version_conflict':
        restrictions.append('存在不同正文版本，必须固定一个版本后再配套SI')
    if publication in {'preprint', 'accepted_manuscript'}:
        restrictions.append('稿件阶段需随引用说明，不能据此宣称正式同行评审版本')
    if entry.get('resource_type') in _NON_ARTICLES:
        restrictions.append('该资料不是可默认采用的研究论文正文')
    uses = entry.get('allowed_uses') or {}
    candidate = uses.get('candidate', not hard) and not hard
    pair_reviewed = selection == 'verified_pair' and bool(manifest.get('files'))
    review_ready = (uses.get('reviewed_evidence', False) and pair_reviewed and not hard
                    and identity in {'verified', 'source_associated'}
                    and publication not in _NON_CURRENT
                    and entry.get('resource_type') not in _NON_ARTICLES)
    claims_reviewed = manifest.get('scientific_claims_reviewed') is True
    training = (uses.get('training', False) and review_ready and claims_reviewed
                and identity == 'verified' and publication == 'published')
    current = not hard and publication not in _NON_CURRENT and \
        selection not in {'blocked_version_conflict', 'quarantined'} and \
        entry.get('resource_type') not in _NON_ARTICLES
    relations = list(entry.get('relations', []))
    for relation in (data or {}).get('relations', []):
        if not isinstance(relation, dict):
            continue
        subject = str(relation.get('subject_paper_id', relation.get('subject', '')))
        target = str(relation.get('object_paper_id', relation.get('object', '')))
        if pid in (subject, target) and relation not in relations:
            relations.append(deepcopy(relation))
    return {
        **entry, 'paper_id': pid, 'ledger_available': data is not None,
        'record_present': present, 'work_id': entry.get('work_id') or f'paper:{pid}',
        'identity_status': identity, 'publication_status': publication,
        'version_label': entry.get('version_label', 'unknown'),
        'peer_review_status': entry.get('peer_review_status', 'not_established'),
        'allowed_uses': {'candidate': bool(candidate), 'reviewed_evidence': bool(review_ready),
                         'training': bool(training)},
        'retrieval_allowed': True, 'automatic_selection_allowed': bool(current),
        'preferred_evidence': manifest, 'relations': relations,
        'scientific_claims_reviewed': claims_reviewed, 'training_eligible': bool(training),
        'policy_summary': '；'.join(restrictions) if restrictions else
                          '按文件身份与版本清单选取；不自动升级科学标签或训练资格',
        'selection_restrictions': restrictions,
        'review_scope': 'file_identity_and_version_only',
    }


def _content_hash(record: Mapping) -> str:
    declared = record.get('sha256') or record.get('source_sha256')
    if declared is not None and (not isinstance(declared, str) or not _SHA256.fullmatch(declared)):
        raise IdentityPolicyError(f'附件{record.get("file_id")}的SHA256无效')
    if record.get('path'):
        path = Path(record['path'])
        try:
            with path.open('rb') as stream:
                actual = hashlib.file_digest(stream, 'sha256').hexdigest()
        except OSError as exc:
            raise IdentityPolicyError(f'附件{record.get("file_id")}缺失或无法读取') from exc
        if declared and actual != declared.lower():
            raise IdentityPolicyError(f'附件{record.get("file_id")}在登记后发生变化')
        return actual
    if declared:
        return declared.lower()
    raise IdentityPolicyError(f'附件{record.get("file_id")}缺少可核验的SHA256或实际路径')


def _manifest_files(pid, manifest, by_id):
    selected = []
    seen = set()
    for expected in manifest.get('files', []):
        if not isinstance(expected, dict) or not expected.get('file_id'):
            raise IdentityPolicyError('首选证据清单包含无效附件')
        fid = expected['file_id']
        if fid in seen:
            raise IdentityPolicyError('首选证据清单重复登记同一附件')
        seen.add(fid)
        actual = by_id.get(fid)
        if actual is None:
            raise IdentityPolicyError(f'首选证据附件{fid}缺失，请重新核验版本清单')
        if str(expected.get('paper_id')) != pid or str(actual.get('paper_id')) != pid:
            raise IdentityPolicyError(f'首选证据附件{fid}的稳定文献归属冲突')
        if expected.get('role') not in {'main', 'si'} or actual.get('role') != expected['role']:
            raise IdentityPolicyError(f'首选证据附件{fid}的正文/SI角色发生变化')
        checksum = expected.get('sha256')
        if not isinstance(checksum, str) or not _SHA256.fullmatch(checksum) or \
                _content_hash(actual) != checksum.lower():
            raise IdentityPolicyError(f'首选证据附件{fid}的SHA256与登记版本不符')
        selected.append(actual)
    if sum(r.get('role') == 'main' for r in selected) != 1:
        raise IdentityPolicyError('默认版本清单必须固定且只固定一份正文')
    return selected


def _one_main(records):
    mains = [r for r in records if r.get('role') == 'main']
    if not mains:
        return []
    contents = defaultdict(list)
    for rec in mains:
        contents[_content_hash(rec)].append(rec)
    if len(contents) > 1:
        raise IdentityPolicyError('存在不同正文版本；请固定单一版本或逐文件回读，不能合拼')
    return [min(mains, key=lambda r: str(r['file_id']))]


def select_evidence_files(paper_id, attachments: Iterable[Mapping],
                          explicit_file_ids=None, purpose: str = 'candidate', *,
                          ledger: dict | None = None, path: str | Path | None = None) -> list[dict]:
    """Choose one exact body and only its registered supplements, read-only.

    Explicit candidate-only reads may inspect SI alone. A main+SI combination
    always requires an exact registered pairing, even with explicit IDs. Distinct
    main versions are never collapsed into one evidence text. Archived/retracted
    material remains available via raw file retrieval, not this automatic path.
    """
    if purpose not in PURPOSES:
        raise IdentityPolicyError('purpose必须为candidate、reviewed_evidence或training')
    pid = str(paper_id or '').strip()
    policy = paper_policy(pid, ledger=ledger, path=path)
    by_id = {}
    for raw in attachments:
        if not isinstance(raw, Mapping) or not raw.get('file_id'):
            raise IdentityPolicyError('附件清单包含无效文件标识')
        rec = dict(raw)
        fid = str(rec['file_id'])
        if fid in by_id and by_id[fid] != rec:
            raise IdentityPolicyError(f'附件{fid}在清单中存在身份冲突')
        by_id[fid] = rec
    if explicit_file_ids is not None:
        if isinstance(explicit_file_ids, (str, bytes)):
            raise IdentityPolicyError('显式附件ID必须是非空数组')
        ids = list(explicit_file_ids)
        if not ids or any(not isinstance(fid, str) or not fid.strip() for fid in ids) or len(set(ids)) != len(ids):
            raise IdentityPolicyError('显式附件ID必须非空且不能重复')
        for fid in ids:
            if fid not in by_id:
                raise IdentityPolicyError(f'未知附件{fid}')
            if str(by_id[fid].get('paper_id')) != pid:
                raise IdentityPolicyError(f'附件{fid}属于另一篇文献，不能跨文献合并')
        chosen = [by_id[fid] for fid in ids]
    else:
        chosen = []
    if not policy['allowed_uses'][purpose]:
        raise IdentityPolicyError(f'文献{pid}不允许用途{purpose}：{policy["policy_summary"]}')
    if explicit_file_ids is None and not policy['automatic_selection_allowed']:
        raise IdentityPolicyError(f'文献{pid}不能自动选择版本：{policy["policy_summary"]}')
    manifest = policy['preferred_evidence']
    if explicit_file_ids is None:
        if manifest.get('files'):
            chosen = _manifest_files(pid, manifest, by_id)
        else:
            chosen = _one_main([r for r in by_id.values() if str(r.get('paper_id')) == pid])
            if not chosen:
                raise IdentityPolicyError(f'文献{pid}没有已固定的默认正文')
    # Validate selected live paths/hashes even for explicit candidate snapshots.
    for rec in chosen:
        if rec.get('role') not in {'main', 'si'}:
            raise IdentityPolicyError('所选附件不是已登记正文或SI')
        _content_hash(rec)
    mains = _one_main(chosen)
    supplements = [r for r in chosen if r.get('role') == 'si']
    if purpose != 'candidate' or (mains and supplements):
        registered = _manifest_files(pid, manifest, by_id)
        registered_ids = {r['file_id'] for r in registered}
        if any(r['file_id'] not in registered_ids for r in chosen):
            raise IdentityPolicyError('所选正文/SI配套未登记，不能混合不同或未知版本')
        if not mains:
            raise IdentityPolicyError('核对证据与训练用途不能省略配套正文')
    return [dict(r) for r in [*mains, *sorted(supplements, key=lambda r: str(r['file_id']))]]


_SAME_RESEARCH = {'same_work', 'same_as', 'is_same_work_as', 'duplicate_registration',
                  'is_identical_to', 'is_translation_of', 'has_translation',
                  'is_preprint_of', 'has_preprint', 'is_version_of', 'has_version',
                  'is_manuscript_of', 'has_manuscript', 'corrects', 'is_correction_of',
                  'retracts', 'is_retraction_of'}


def training_group_ids(paper_ids: Iterable, *, ledger: dict | None = None,
                       path: str | Path | None = None) -> dict[str, str]:
    """Return leakage-prevention groups; this grants no training permission."""
    if isinstance(paper_ids, (str, bytes)):
        raise IdentityPolicyError('研究分组要求文献ID数组，不能将一个ID拆成字符')
    ids = [str(pid) for pid in paper_ids]
    data = _ledger(ledger, path)
    papers = data['papers'] if data is not None else {}
    parents = {str(pid): str(pid) for pid in set(ids) | set(papers)}

    def find(pid):
        while parents[pid] != pid:
            parents[pid] = parents[parents[pid]]
            pid = parents[pid]
        return pid

    def union(a, b):
        if a in parents and b in parents:
            left, right = find(a), find(b)
            parents[max(left, right)] = min(left, right)

    by_work = {}
    relations = list((data or {}).get('relations', []))
    for pid, rec in papers.items():
        _validate_paper(pid, rec)
        work = rec.get('work_id')
        if work:
            if work in by_work:
                union(pid, by_work[work])
            by_work[work] = pid
        relations.extend({'subject_paper_id': pid, **rel} for rel in rec.get('relations', [])
                         if isinstance(rel, dict))
    for rel in relations:
        if not isinstance(rel, dict):
            continue
        status = rel.get('status', rel.get('review_status'))
        if status != 'confirmed' or rel.get('predicate') not in _SAME_RESEARCH:
            continue
        a = str(rel.get('subject_paper_id', rel.get('subject', '')))
        b = str(rel.get('object_paper_id', rel.get('object', '')))
        union(a, b)
    components = defaultdict(list)
    for pid in parents:
        components[find(pid)].append(pid)
    names = {}
    for root, members in components.items():
        work_ids = sorted({papers[p].get('work_id') for p in members
                           if papers.get(p, {}).get('work_id')})
        names[root] = work_ids[0] if work_ids else 'paper:' + min(members)
    return {pid: names[find(pid)] for pid in ids}


def validate_research_split(train_paper_ids: Iterable, test_paper_ids: Iterable, *,
                            ledger: dict | None = None, path: str | Path | None = None) -> dict:
    """Reject the same research (including versions) across train/test groups."""
    train, test = list(map(str, train_paper_ids)), list(map(str, test_paper_ids))
    groups = training_group_ids([*train, *test], ledger=ledger, path=path)
    overlap = sorted({groups[p] for p in train} & {groups[p] for p in test})
    if overlap:
        raise IdentityPolicyError('训练与测试含同一研究/版本组：' + ', '.join(overlap))
    return {'ok': True, 'train_groups': len({groups[p] for p in train}),
            'test_groups': len({groups[p] for p in test}),
            'notice': '分组检查不授予任何训练资格；科学标签与准入仍单独审核。'}
