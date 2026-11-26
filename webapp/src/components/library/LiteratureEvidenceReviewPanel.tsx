import { useEffect, useState } from 'react';

interface Locator { file_id: string; pdf_page: number; quote: string; figure?: string }
interface Field { label: string; value: string; source_locator: Locator }
interface Event {
  experiment_event_id: string; sample: string; fields: Field[];
  stages: { stage: string; description: string }[];
  human_review_required: string[];
  source_locators: Locator[];
}
interface ReviewCard { paper_id: string; title: string; relevance: string; events: Event[]; limitations: string[] }
interface Overview {
  available: boolean; cards: number; events: number;
  legacy_audit_snapshot_matches?: boolean;
  legacy_audit?: { entries: number; synthetic_entries_excluded_from_literature_evidence: number; categories: Record<string, number> };
  papers?: { paper_id: string; title: string; events: number }[];
}

export function LiteratureEvidenceReviewPanel({ paperId, onSelectPaper }: {
  paperId: string; onSelectPaper: (id: string) => void;
}) {
  const [overview, setOverview] = useState<Overview | null>(null);
  const [cards, setCards] = useState<ReviewCard[]>([]);
  const [error, setError] = useState('');
  useEffect(() => {
    const controller = new AbortController();
    setCards([]); setError('');
    void Promise.all([
      fetch('/api/literature/review/overview', { signal: controller.signal }),
      fetch(`/api/literature/review/papers/${encodeURIComponent(paperId)}`, { signal: controller.signal }),
    ]).then(async ([summary, detail]) => {
      if (!summary.ok || !detail.ok) throw new Error('审核候选接口暂不可用；安装版需后续统一更新。');
      const [data, result] = await Promise.all([summary.json(), detail.json()]);
      if (!controller.signal.aborted) { setOverview(data); setCards(result.cards || []); }
    }).catch((err: unknown) => {
      if (!controller.signal.aborted) setError(err instanceof Error ? err.message : '读取审核候选失败');
    });
    return () => controller.abort();
  }, [paperId]);
  return <section className="space-y-2 rounded-lg border border-amber-300/50 bg-amber-50/30 p-3 text-xs dark:bg-amber-950/10">
    <p className="font-medium">实验信息整理与待核证据</p>
    {error ? <p className="text-muted-foreground">{error}</p> : overview?.available ? <>
      <p>本批次审计历史条目 {overview.legacy_audit?.entries ?? 0} 条；其中增强 / 规则来源 {overview.legacy_audit?.synthetic_entries_excluded_from_literature_evidence ?? 0} 条已排除出文献实验检索。原记录保留。</p>
      {overview.legacy_audit_snapshot_matches === false && <p>历史库已在审计后变化，上述数量是批次快照；新记录仍按来源分类，需另行更新审计。</p>}
      <p>首批 {overview.cards} 篇 · {overview.events} 个独立候选实验。均待人工核准，不进入训练。</p>
      <div className="flex flex-wrap gap-2">{overview.papers?.map(paper =>
        <button key={paper.paper_id} type="button" title={paper.title}
          className="rounded border border-border px-2 py-1 hover:bg-accent"
          onClick={() => onSelectPaper(paper.paper_id)}>内部 ID #{paper.paper_id} · {paper.events} 组</button>)}</div>
      {cards.length === 0 && <p className="text-muted-foreground">本篇尚无首批证据卡；可先选择上方五篇。全文可检索不等于实验已完整提取。</p>}
      {cards.map(card => <div key={card.paper_id} className="space-y-2">
        <p className="font-medium">{card.title}</p><p>{card.relevance}</p>
        {card.limitations.map((line, index) => <p key={index} className="text-muted-foreground">待核：{line}</p>)}
        {card.events.map(event => <details key={event.experiment_event_id} className="rounded border border-border bg-background p-2">
          <summary className="cursor-pointer font-medium">{event.sample} · 待人工核准</summary>
          <p className="my-1 break-all text-muted-foreground">事件 {event.experiment_event_id}</p>
          {event.fields.map((field, index) => <p key={index} className="my-1">
            <b>{field.label}：</b>{field.value}{' '}
            <a className="text-primary underline" target="_blank" rel="noreferrer"
              title={field.source_locator.quote}
              href={`/api/literature/attachments/${encodeURIComponent(field.source_locator.file_id)}/file#page=${field.source_locator.pdf_page}`}>原文第{field.source_locator.pdf_page}页</a>
          </p>)}
          <ol className="ml-4 list-decimal space-y-1">{event.stages.map((stage, index) =>
            <li key={index}><b>{stage.stage}：</b>{stage.description}</li>)}</ol>
          <p className="mt-2 font-medium">需要你确认</p>
          <ul className="ml-4 list-disc">{event.human_review_required.map((line, index) => <li key={index}>{line}</li>)}</ul>
          <details className="mt-2"><summary className="cursor-pointer">逐页依据及表图入口</summary>
            {event.source_locators.map((loc, index) => <p key={index} className="my-1 text-muted-foreground">
              <a className="text-primary underline" target="_blank" rel="noreferrer" href={`/api/literature/attachments/${encodeURIComponent(loc.file_id)}/file#page=${loc.pdf_page}`}>PDF第{loc.pdf_page}页{loc.figure ? ` · ${loc.figure}` : ''}</a>：{loc.quote}
            </p>)}
          </details>
        </details>)}
      </div>)}
    </> : <p className="text-muted-foreground">尚无已发布的审核候选批次；不会把历史 confirmed 当成人工核准。</p>}
  </section>;
}
