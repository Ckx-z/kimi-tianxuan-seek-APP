interface KnowledgeReference {
  paperId: string;
  eventId?: string;
  eventNamespace?: string;
}

export function knowledgeHref({ paperId, eventId, eventNamespace }: KnowledgeReference): string {
  const params = new URLSearchParams({ paper_id: paperId });
  if (eventId) {
    params.set('tab', 'experiments');
    params.set('event_id', eventId);
    if (eventNamespace) params.set('event_namespace', eventNamespace);
  }
  return `/knowledge?${params.toString()}`;
}

export function readingHref(paperId: string, fileId?: string, page?: number): string {
  const params = new URLSearchParams({ paper_id: paperId });
  if (fileId) params.set('file_id', fileId);
  if (page && Number.isInteger(page) && page > 0) params.set('page', String(page));
  return `/reading?${params.toString()}`;
}
