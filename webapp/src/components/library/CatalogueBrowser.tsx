import { useEffect, useRef, useState } from 'react';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';

interface CatalogueRecord {
  catalogue_number: number;
  old_number: number;
  new_path: string;
  paper_ids: string[];
  papers: { paper_id: string; title: string }[];
}
interface CatalogueResponse {
  available: boolean;
  total: number;
  count: number;
  records: CatalogueRecord[];
}

/** Folder numbers include research notes and unresolved resources as well as
 * articles. Keeping this view separate avoids inventing a paper for every file.
 */
export function CatalogueBrowser({ onSelectPaper }: { onSelectPaper: (id: string) => void }) {
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState('');
  const [offset, setOffset] = useState(0);
  const [result, setResult] = useState<CatalogueResponse | null>(null);
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(false);
  const sequence = useRef(0);
  const limit = 25;

  useEffect(() => {
    if (!open) return;
    const current = ++sequence.current;
    const control = new AbortController();
    const value = query.trim().replace(/^#/, '');
    if (value && !/^\d+$/.test(value)) {
      setResult(null);
      setLoading(false);
      setError('请输入数字目录号');
      return;
    }
    setLoading(true);
    setError('');
    const timer = window.setTimeout(() => {
      const params = new URLSearchParams({ q: value, limit: String(limit), offset: String(offset) });
      void fetch(`/api/library/catalogue?${params}`, { signal: control.signal })
        .then(async (response) => {
          const body = await response.json();
          if (!response.ok) throw new Error(typeof body.detail === 'string' ? body.detail : '目录读取失败');
          if (current === sequence.current) setResult(body as CatalogueResponse);
        })
        .catch((cause: unknown) => {
          if (!control.signal.aborted && current === sequence.current) {
            setResult(null);
            setError(cause instanceof Error ? cause.message : '目录读取失败');
          }
        })
        .finally(() => { if (current === sequence.current) setLoading(false); });
    }, 180);
    return () => { window.clearTimeout(timer); control.abort(); };
  }, [open, query, offset]);

  return (
    <div className="border-t border-border px-4 py-2">
      <Button type="button" variant="outline" size="sm" className="h-7 text-xs"
        onClick={() => setOpen(!open)} aria-expanded={open}>
        {open ? '收起连续目录' : '按连续目录浏览'}
      </Button>
      {open && (
        <div className="mt-2 space-y-2 text-xs">
          <p className="text-muted-foreground">目录号与文件夹一致；原文献ID保留。资料汇编和身份待核文件也保留目录位置。</p>
          <Input value={query} onChange={(event) => { setQuery(event.target.value); setOffset(0); }}
            placeholder="输入目录号，例如 1032" className="h-8 max-w-xs text-xs" aria-label="查询连续目录号" />
          {error && <p role="alert" className="text-destructive">{error}</p>}
          {loading && <p className="text-muted-foreground">正在读取目录…</p>}
          {!loading && result && !result.available && <p>尚未建立连续目录，请先完成文献整理。</p>}
          {!loading && result?.available && (
            <>
              <div className="max-h-64 overflow-y-auto rounded border border-border">
                {result.records.map((row) => (
                  <div key={row.catalogue_number} className="flex gap-3 border-b border-border p-2 last:border-0">
                    <div className="w-24 shrink-0">
                      <strong>目录 #{row.catalogue_number}</strong>
                      {row.old_number !== row.catalogue_number && <p className="text-muted-foreground">原目录 {row.old_number}</p>}
                    </div>
                    <div className="min-w-0 flex-1 space-y-1">
                      {row.papers.length ? row.papers.map((paper) => (
                        <button type="button" key={paper.paper_id} onClick={() => onSelectPaper(paper.paper_id)}
                          className="block text-left text-primary hover:underline">
                          {paper.title || `原文献ID ${paper.paper_id}`}
                        </button>
                      )) : <p>资料或身份待核；可在阅读收件箱查看。</p>}
                      <p className="break-all text-[11px] text-muted-foreground">{row.new_path}</p>
                    </div>
                  </div>
                ))}
                {!result.records.length && <p className="p-3 text-muted-foreground">未找到该目录号。</p>}
              </div>
              <div className="flex items-center gap-2">
                <span>共 {result.total} 项</span>
                <Button type="button" size="sm" variant="outline" className="h-7 text-xs"
                  disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - limit))}>上一页</Button>
                <Button type="button" size="sm" variant="outline" className="h-7 text-xs"
                  disabled={offset + result.count >= result.total} onClick={() => setOffset(offset + limit)}>下一页</Button>
              </div>
            </>
          )}
        </div>
      )}
    </div>
  );
}
