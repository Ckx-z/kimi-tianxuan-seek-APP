"""Read-only access to immutable pilot evidence-review batches.

Pilot extraction remains separate from original knowledge and training data.
Only an explicit maintenance publisher changes the active pointer.
"""
from __future__ import annotations
from copy import deepcopy
import hashlib
import json
from pathlib import Path
from src import runtime_config

_CACHE = {}


def root() -> Path:
    return runtime_config.user_data_root()/'literature/review_batches'


def validate_bundle(data: dict) -> None:
    if type(data.get('schema_version')) is not int or data.get('schema_version') != 1 or not isinstance(data.get('cards'), list) or not isinstance(data.get('entries'), list):
        raise ValueError('证据审核批次格式无效')
    sources = {r['file_id']:r for r in data.get('sources', [])}
    if len(sources) != len(data.get('sources', [])):
        raise ValueError('证据来源ID重复')
    seen = set()
    events = set()
    def verify_locator(loc, pid):
        src = sources.get(loc.get('file_id'))
        if (not src or str(src['paper_id']) != str(pid) or loc.get('sha256') != src['sha256'] or
                type(loc.get('pdf_page')) is not int or not 1 <= loc['pdf_page'] <= src['pages'] or not loc.get('quote')):
            raise ValueError('来源归属、SHA或页码无效')
    for card in data['cards']:
        if card.get('review_status') != 'unreviewed' or card.get('training_eligible') is not False:
            raise ValueError('首批证据卡不能冒充人工核准或训练准入')
        for event in card.get('events', []):
            key = (str(card['paper_id']), event['experiment_event_id'])
            if key in events or event.get('review_status') != 'unreviewed' or event.get('training_eligible') is not False:
                raise ValueError('候选事件重复或含未授权审核状态')
            events.add(key)
            for field in event.get('fields', []):
                verify_locator(field['source_locator'],card['paper_id'])
            for loc in event.get('source_locators', []):verify_locator(loc,card['paper_id'])
    for entry in data['entries']:
        if entry['entry_id'] in seen:
            raise ValueError('候选条目ID重复')
        seen.add(entry['entry_id'])
        if (str(entry['paper_id']),entry.get('experiment_event_id')) not in events:
            raise ValueError('候选条目没有唯一的卡片实验归属')
        if entry.get('review_status') != 'unreviewed' or entry.get('training_eligible') is not False:
            raise ValueError('自动整理不得授予科学审核或训练资格')
        for loc in entry.get('source_locators', []):
            verify_locator(loc,entry['paper_id'])
        if not entry.get('source_locators'):
            raise ValueError('候选条目必须有原文定位')


def load_current(base: Path | None = None) -> dict | None:
    base = Path(base) if base is not None else root()
    pointer = base/'current.json'
    if not pointer.is_file():
        return None
    raw = pointer.read_bytes()
    value = json.loads(raw)
    batch = str(value.get('batch') or '')
    if not batch or Path(batch).name != batch or batch in {'.','..'}:
        raise ValueError('证据批次路径无效')
    target = base/batch/'bundle.json'
    stat = target.stat()
    key = (str(base.resolve()), hashlib.sha256(raw).hexdigest(), stat.st_mtime_ns, stat.st_size)
    if key not in _CACHE:
        blob = target.read_bytes()
        if hashlib.sha256(blob).hexdigest() != value.get('bundle_sha256'):
            raise ValueError('证据批次已变化，请核对审核快照；未回退旧数据')
        data = json.loads(blob)
        validate_bundle(data)
        if data.get('batch') != batch:
            raise ValueError('证据批次身份不一致')
        _CACHE.clear();_CACHE[key] = data
    return deepcopy(_CACHE[key])


def list_entries() -> list[dict]:
    data = load_current()
    return (data or {}).get('entries', [])


def overview() -> dict:
    data = load_current()
    if data is None:
        return {'available':False,'cards':0,'events':0,'entries':0}
    matches = True
    for name, checksum in data.get('input_snapshots', {}).items():
        path = root().parent/name
        if not path.is_file():
            matches = False;break
        with path.open('rb') as stream:
            if hashlib.file_digest(stream,'sha256').hexdigest() != checksum:
                matches = False;break
    return {'available':True,'batch':data['batch'],'cards':len(data['cards']),
            'events':sum(len(c['events']) for c in data['cards']), 'entries':len(data['entries']),
            'legacy_audit':data.get('legacy_audit', {}),
            'legacy_audit_scope':'batch_input_snapshot','legacy_audit_snapshot_matches':matches,
            'papers':[{'paper_id':c['paper_id'],'title':c['title'],'relevance':c['relevance'],
                       'events':len(c['events'])} for c in data['cards']],
            'human_verified':0,'training_eligible':False}
