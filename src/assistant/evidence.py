"""Small, typed navigation coordinates from local evidence tool results."""

from __future__ import annotations


def _pdf_page(source: dict, page: dict) -> dict | None:
    paper_id = str(source.get('paper_id') or '').strip()
    file_id = str(source.get('file_id') or '').strip()
    pdf_page = page.get('pdf_page')
    if not (paper_id and file_id and type(pdf_page) is int and pdf_page > 0):
        return None
    return {
        'kind': 'pdf_page', 'paper_id': paper_id, 'file_id': file_id,
        'pdf_page': pdf_page, 'role': str(source.get('role') or ''),
        'filename': str(source.get('filename') or ''),
        'review_levels': ['unreviewed'],
    }


def _experiment(source: dict, clue: bool = False) -> dict | None:
    paper_id = str(source.get('paper_id') or '').strip()
    event_id = str(source.get('experiment_event_id') or '').strip()
    if not paper_id or not event_id:
        return None
    namespace = source.get('event_namespace') or ''
    levels = source.get('review_levels')
    return {
        'kind': 'experiment', 'paper_id': paper_id, 'event_id': event_id,
        'event_namespace': namespace if namespace in ('event', 'legacy') else '',
        'clue': clue,
        'review_levels': [str(level) for level in levels[:8]] if isinstance(levels, list) else [],
    }


def unique_evidence(sources, limit: int = 20) -> list[dict]:
    found: dict[tuple, dict] = {}
    for source in sources:
        if not isinstance(source, dict):
            continue
        key = tuple(source.get(field) for field in (
            'kind', 'paper_id', 'file_id', 'pdf_page', 'event_id', 'event_namespace',
        ))
        if key not in found or (found[key].get('clue') and not source.get('clue')):
            found[key] = source
    return list(found.values())[:limit]


def from_tool_result(name: str, result: dict) -> list[dict]:
    """Keep only route coordinates and review labels, without raw paths or excerpts."""
    details = result.get('details')
    if result.get('is_error') or not isinstance(details, dict):
        return []
    if name == 'search_literature_fulltext':
        sources = (_pdf_page(row, row) for row in details.get('results') or [])
    elif name == 'read_literature_pdf_pages':
        source = details.get('source') or {}
        sources = (_pdf_page(source, row) for row in details.get('pages') or [])
    elif name == 'search_literature_experiments':
        sources = [*(_experiment(row) for row in details.get('results') or []),
                   *(_experiment(row, clue=True) for row in details.get('clues') or [])]
    elif name == 'read_literature_experiment':
        sources = [_experiment(details)]
    elif name == 'query_graphrag':
        sources = (_experiment(row) for row in details.get('evidence_events') or [])
    else:
        return []
    return unique_evidence(sources, limit=8)
