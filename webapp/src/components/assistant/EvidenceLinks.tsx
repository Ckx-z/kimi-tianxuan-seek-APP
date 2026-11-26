import { BookOpen } from 'lucide-react';
import { Link } from 'react-router';
import type { AssistantEvidence } from './api';

const REVIEW_LABELS: Record<string, string> = {
  human_verified: '含人工核验条目',
  agent_checked: '含助手核对条目',
  unreviewed: '待核验',
  disputed: '存在争议',
  rejected: '已驳回',
};

function evidenceHref(source: AssistantEvidence): string {
  const params = new URLSearchParams({ paper_id: source.paper_id });
  if (source.kind === 'pdf_page') {
    params.set('file_id', source.file_id);
    params.set('page', String(source.pdf_page));
    return `/reading?${params}`;
  }
  params.set('event_id', source.event_id);
  if (source.event_namespace) params.set('event_namespace', source.event_namespace);
  return `/knowledge?${params}`;
}

export function EvidenceLinks({ sources }: { sources: AssistantEvidence[] }) {
  const links = new Map(sources.map((source) => [evidenceHref(source), source]));
  if (links.size === 0) return null;
  return (
    <section aria-label="本地证据" className="space-y-1.5">
      <p className="text-xs font-medium text-muted-foreground">本地证据</p>
      <ul className="grid min-w-0 gap-1.5">
        {[...links].map(([href, source]) => (
          <li key={href} className="min-w-0">
            <Link to={href} className="flex min-w-0 items-center gap-2 rounded-md border border-border bg-card px-2.5 py-2 text-xs hover:bg-accent focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring">
              <BookOpen className="h-3.5 w-3.5 shrink-0 text-primary" />
              <span className="min-w-0 flex-1 break-words">
                文献 #{source.paper_id} · {source.kind === 'pdf_page'
                  ? `${source.role === 'si' ? '补充资料' : source.role === 'main' ? '正文' : '附件'} · PDF 第 ${source.pdf_page} 页`
                  : `实验 ${source.event_id}`}
              </span>
              <span className="shrink-0 text-muted-foreground">
                {source.kind === 'pdf_page' ? '原文待核验' : source.clue ? '待核线索' : (
                  source.review_levels.length === 1
                    ? REVIEW_LABELS[source.review_levels[0]] ?? '查看核验状态'
                    : '查看核验状态'
                )}
              </span>
            </Link>
          </li>
        ))}
      </ul>
    </section>
  );
}
