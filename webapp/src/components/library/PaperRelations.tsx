import { useEffect, useState } from 'react';
import { useSearchParams } from 'react-router';
import { Network, Search } from 'lucide-react';

import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card';
import { Input } from '@/components/ui/input';
import { GraphInsights } from './GraphInsights';
import { getKnowledge } from './knowledgeApi';

interface PaperSummary { paper_id: string; title: string; year?: number | null }
interface Relation {
  node: string;
  title: string;
  source?: string;
  doi?: string;
  score?: number;
}
interface Neighbors { cites: Relation[]; cited_by: Relation[]; similar: Relation[] }
const RELATIONS = [
  { id: 'cites', label: '本篇引用' },
  { id: 'cited_by', label: '引用本篇' },
  { id: 'similar', label: '算法相似' },
] as const;

export function PaperRelations({ onSelectPaper }: { onSelectPaper: (paperId: string) => void }) {
  const [params, setParams] = useSearchParams();
  const query = params.get('q') || '';
  const anchor = params.get('graph_paper') || '';
  const [draft, setDraft] = useState(query);
  const [paperResults, setPaperResults] = useState<{ papers?: PaperSummary[]; error?: string } | null>(null);
  const [paperTitle, setPaperTitle] = useState<{ paperId: string; title: string } | null>(null);
  const [relationResults, setRelationResults] = useState<{ paperId: string; neighbors?: Neighbors; error?: string } | null>(null);
  const [advanced, setAdvanced] = useState(false);
  const papers = paperResults?.papers ?? [];
  const searchError = paperResults?.error;
  const searching = Boolean(query && !paperResults);
  const title = paperTitle?.paperId === anchor ? paperTitle.title : '';
  const neighbors = relationResults?.paperId === anchor ? relationResults.neighbors : null;
  const graphError = relationResults?.paperId === anchor ? relationResults.error : '';

  useEffect(() => {
    if (!query) return;
    const controller = new AbortController();
    const qs = new URLSearchParams({ q: query, limit: '8' });
    getKnowledge<{ papers: PaperSummary[] }>(`/api/library/papers?${qs}`, controller.signal)
      .then((data) => { if (!controller.signal.aborted) setPaperResults({ papers: data.papers }); })
      .catch((error: unknown) => {
        if (!controller.signal.aborted) setPaperResults({ error: error instanceof Error ? error.message : '文献检索失败' });
      });
    return () => controller.abort();
  }, [query]);

  useEffect(() => {
    if (!anchor) return;
    const controller = new AbortController();
    const id = encodeURIComponent(anchor);
    getKnowledge<Neighbors>(`/api/library/graph/neighbors/${id}`, controller.signal)
      .then((data) => { if (!controller.signal.aborted) setRelationResults({ paperId: anchor, neighbors: data }); })
      .catch((error: unknown) => {
        if (!controller.signal.aborted) setRelationResults({ paperId: anchor, error: error instanceof Error ? error.message : '读取图谱失败' });
      });
    getKnowledge<PaperSummary>(`/api/library/papers/${id}`, controller.signal)
      .then((paper) => { if (!controller.signal.aborted) setPaperTitle({ paperId: anchor, title: paper.title }); })
      .catch(() => { /* 图谱可独立展示已知的文献 ID */ });
    return () => controller.abort();
  }, [anchor]);

  function selectAnchor(paperId: string) {
    const next = new URLSearchParams(params);
    next.set('graph_paper', paperId);
    setParams(next);
  }

  return <div className="space-y-4">
    <Card>
      <CardHeader><CardTitle className="flex items-center gap-2"><Network className="h-5 w-5" />文献关系</CardTitle></CardHeader>
      <CardContent className="space-y-4">
        <form className="flex gap-2" onSubmit={(event) => {
          event.preventDefault();
          if (!draft.trim()) return;
          setParams({ tab: 'graph', q: draft.trim() });
        }}>
          <Input value={draft} onChange={(event) => setDraft(event.target.value)}
                 aria-label="图谱起点文献" placeholder="输入文献编号、标题或作者" maxLength={500} />
          <Button type="submit" disabled={!draft.trim()}><Search className="h-4 w-4" />查找起点</Button>
        </form>
        {!anchor && !query && <p className="text-sm text-muted-foreground">选定一篇文献后，查看它的引用关系和相似文献。</p>}
        {query && searching && <p role="status" className="text-sm text-muted-foreground">正在查找文献…</p>}
        {query && !searching && searchError && <p role="alert" className="text-sm text-destructive">{searchError}</p>}
        {query && !searching && !searchError && (
          <ul className="space-y-1">
            {!papers.length && <li className="text-sm text-muted-foreground">没有匹配的起点文献。</li>}
            {papers.map((paper) => (
              <li key={paper.paper_id}>
                <button type="button" aria-pressed={paper.paper_id === anchor} onClick={() => selectAnchor(paper.paper_id)}
                        className="w-full rounded-md px-3 py-2 text-left text-sm hover:bg-muted aria-pressed:bg-primary/10">
                  {paper.title || `文献 #${paper.paper_id}`}
                  <span className="ml-2 text-muted-foreground">#{paper.paper_id}{paper.year && ` · ${paper.year}`}</span>
                </button>
              </li>
            ))}
          </ul>
        )}
        {anchor && <section className="space-y-3 border-t border-border pt-4">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h3 className="break-words font-semibold">{title || `文献 #${anchor}`}</h3>
            <Button variant="outline" size="sm" onClick={() => onSelectPaper(anchor)}>查看文献</Button>
          </div>
          {graphError && <p role="alert" className="text-sm text-destructive">{graphError}</p>}
          {!graphError && !neighbors && <p role="status" className="text-sm text-muted-foreground">正在读取文献关系…</p>}
          {neighbors && RELATIONS.map(({ id, label }) => (
            <div key={id} className="space-y-2 rounded-lg border p-3">
              <h4 className="text-sm font-medium">{label} · {neighbors[id].length}</h4>
              {neighbors[id].length === 0 && <p className="text-sm text-muted-foreground">暂无已记录关系。</p>}
              <ul className="divide-y divide-border">
                {neighbors[id].map((row) => {
                  const paperId = row.node.startsWith('paper:') ? row.node.slice('paper:'.length) : '';
                  return <li key={row.node} className="flex flex-wrap items-center justify-between gap-2 py-2 text-sm">
                    <div className="min-w-0 flex-1 space-y-1">
                      <p className="break-words">{row.title || row.doi || row.node}</p>
                      <div className="flex flex-wrap items-center gap-2">
                        <Badge variant="outline">{row.source === 'embedding' ? '向量近邻' : row.source === 'crossref' ? 'Crossref' : row.source || '图谱记录'}</Badge>
                        {typeof row.score === 'number' && <span className="text-muted-foreground">相似度 {row.score.toFixed(3)}</span>}
                      </div>
                    </div>
                    {paperId ? <div className="flex gap-1">
                      <Button size="sm" variant="ghost" onClick={() => selectAnchor(paperId)}>展开关系</Button>
                      <Button size="sm" variant="outline" onClick={() => onSelectPaper(paperId)}>查看文献</Button>
                    </div> : row.doi && <Button asChild size="sm" variant="outline">
                      <a href={`https://doi.org/${encodeURI(row.doi)}`} target="_blank" rel="noreferrer">打开 DOI</a>
                    </Button>}
                  </li>;
                })}
              </ul>
            </div>
          ))}
        </section>}
      </CardContent>
    </Card>
    <details className="rounded-lg border bg-card p-3" onToggle={(event) => setAdvanced(event.currentTarget.open)}>
      <summary className="cursor-pointer text-sm font-medium">高级图查询与统计</summary>
      {advanced && <div className="mt-3"><GraphInsights /></div>}
    </details>
  </div>;
}
