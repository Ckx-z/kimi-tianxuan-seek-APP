import { useEffect, useState } from 'react';
import { Link, useLocation, useSearchParams } from 'react-router';
import { FileText, Search } from 'lucide-react';

import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card';
import { Input } from '@/components/ui/input';
import { getKnowledge } from './knowledgeApi';
import { readingHref } from './knowledgeLinks';

type EvidenceMode = 'text' | 'experiments';

interface TextHit {
  paper_id: string;
  file_id: string;
  filename: string;
  role: 'main' | 'si';
  pdf_page: number;
  snippet: string;
  identity_context?: { is_preferred: boolean };
}

interface Locator {
  file_id?: string;
  pdf_page?: number;
  table?: string;
  figure?: string;
  quote?: string;
}

interface EvidenceEntry {
  entry_id?: string;
  experiment?: string;
  monomer_pair_names?: string;
  observation?: string;
  evidence?: string;
  conclusion?: string;
  review_status?: string;
}

interface ExperimentRef {
  paper_id: string;
  experiment_event_id: string;
  event_namespace?: string;
  evidence_ref: string;
  review_levels?: string[];
  warning?: string;
}

interface Experiment extends ExperimentRef {
  entries: EvidenceEntry[];
  conditions: { entry_id?: string; values: Record<string, unknown>; review_status?: string }[];
  condition_conflicts: Record<string, { value: unknown; entry_id?: string; review_status?: string }[]>;
  claims: {
    reported_facts: EvidenceEntry[];
    author_interpretations: EvidenceEntry[];
    exploration_hypotheses: EvidenceEntry[];
    pending_or_calculated: EvidenceEntry[];
  };
  source_locators: {
    entry_id?: string;
    locator?: Locator;
    source_locators?: Locator[];
    field_evidence?: Record<string, Locator[]>;
  }[];
  warnings: string[];
}

interface TextResponse {
  results: TextHit[];
  available: boolean;
  warning?: string;
  has_more: boolean;
}

interface ExperimentResponse {
  results: Experiment[];
  clues: ExperimentRef[];
  matched_count: number;
  warnings: string[];
}

type RequestOutcome<T> = { attempt: number } & ({ data: T; error?: never } | { error: string; data?: never });

const REVIEW_LABEL: Record<string, string> = {
  human_verified: '人工已核验', agent_checked: '助手已核对', unreviewed: '待核验',
  disputed: '有争议', rejected: '已拒绝',
};

const FIELD_LABEL: Record<string, string> = {
  solvent: '溶剂', temperature_c: '温度（°C）', time_h: '反应时间（小时）',
  catalyst: '催化剂', vessel: '容器', modulator: '调节剂',
};

function reviewLabel(value?: string): string {
  return (value && REVIEW_LABEL[value]) || '待核验';
}

function conditionValue(value: unknown): string {
  if (value === null || value === undefined || value === '') return '未报告';
  return typeof value === 'object' ? JSON.stringify(value) : String(value);
}

function experimentTitle(experiment: Experiment): string {
  return experiment.entries.find((entry) => entry.experiment)?.experiment
    || experiment.entries.find((entry) => entry.monomer_pair_names)?.monomer_pair_names
    || experiment.experiment_event_id;
}

export function EvidenceSearch({ mode, onSelectPaper }: {
  mode: EvidenceMode;
  onSelectPaper: (paperId: string, eventId?: string, namespace?: string) => void;
}) {
  const [params, setParams] = useSearchParams();
  const location = useLocation();
  const query = params.get('q') || '';
  const role = params.get('role') || '';
  const scope = params.get('scope_paper') || '';
  const includeUnreviewed = params.get('include_unreviewed') === '1';
  const [draft, setDraft] = useState(query);
  const [draftRole, setDraftRole] = useState(role);
  const [draftScope, setDraftScope] = useState(scope);
  const [draftUnreviewed, setDraftUnreviewed] = useState(includeUnreviewed);
  const [retry, setRetry] = useState(0);
  const [outcome, setOutcome] = useState<RequestOutcome<TextResponse | ExperimentResponse> | null>(null);
  const response = outcome?.attempt === retry ? outcome : null;
  const result = response?.data;
  const error = response?.error;
  const loading = Boolean(query && !response);

  useEffect(() => {
    if (!query) return;
    const controller = new AbortController();
    const queryParams = new URLSearchParams({ q: query, top_k: '10' });
    if (scope) queryParams.set('paper_id', scope);
    if (mode === 'text' && role) queryParams.set('role', role);
    if (mode === 'experiments' && includeUnreviewed) queryParams.set('include_unreviewed', 'true');
    const endpoint = mode === 'text' ? '/api/library/search/fulltext' : '/api/literature/evidence/search';
    getKnowledge<TextResponse | ExperimentResponse>(`${endpoint}?${queryParams}`, controller.signal)
      .then((data) => { if (!controller.signal.aborted) setOutcome({ attempt: retry, data }); })
      .catch((reason: unknown) => {
        if (!controller.signal.aborted) setOutcome({ attempt: retry, error: reason instanceof Error ? reason.message : '检索失败' });
      });
    return () => controller.abort();
  }, [query, mode, role, scope, includeUnreviewed, retry]);

  function submit(event: React.FormEvent) {
    event.preventDefault();
    const keyword = draft.trim();
    if (!keyword) return;
    const next = new URLSearchParams({ tab: mode, q: keyword });
    if (draftScope.trim()) next.set('scope_paper', draftScope.trim());
    if (mode === 'text' && draftRole) next.set('role', draftRole);
    if (mode === 'experiments' && draftUnreviewed) next.set('include_unreviewed', '1');
    if (next.toString() === params.toString()) setRetry((value) => value + 1);
    else setParams(next);
  }

  const textResult = result && 'available' in result ? result : null;
  const experimentResult = result && 'clues' in result ? result : null;
  return (
    <Card>
      <CardHeader><CardTitle>{mode === 'text' ? '查找 PDF 原文' : '查找实验事件'}</CardTitle></CardHeader>
      <CardContent className="space-y-5">
        <form onSubmit={submit} className="space-y-3">
          <div className="flex gap-2">
            <Input value={draft} onChange={(event) => setDraft(event.target.value)} aria-label="检索关键词"
                   maxLength={mode === 'text' ? 512 : 2000}
                   placeholder={mode === 'text' ? '例如 TFPT、interfacial polymerization' : '例如 AMCOF-5、TFBT、PXRD'} />
            <Button type="submit" disabled={!draft.trim() || loading}><Search className="h-4 w-4" />检索</Button>
          </div>
          <div className="flex flex-wrap items-end gap-3">
            <label className="space-y-1 text-sm text-muted-foreground">
              <span className="block">限定文献编号</span>
              <Input value={draftScope} onChange={(event) => setDraftScope(event.target.value)}
                     placeholder="例如 884" className="w-36" maxLength={100} />
            </label>
            {mode === 'text' ? (
              <label className="space-y-1 text-sm text-muted-foreground">
                文件类型
                <select value={draftRole} onChange={(event) => setDraftRole(event.target.value)}
                        className="block h-9 rounded-md border border-input bg-background px-2 text-foreground">
                  <option value="">全部文件</option><option value="main">正文</option><option value="si">补充资料</option>
                </select>
              </label>
            ) : (
              <label className="flex h-9 items-center gap-2 text-sm">
                <input type="checkbox" checked={draftUnreviewed} onChange={(event) => setDraftUnreviewed(event.target.checked)} />
                纳入未核验线索
              </label>
            )}
          </div>
        </form>

        {query && loading && <p role="status" className="text-sm text-muted-foreground">正在检索…</p>}
        {query && !loading && error && (
          <div role="alert" className="flex items-center gap-3 text-sm text-destructive">
            <p>{error}</p><Button variant="outline" size="sm" onClick={() => setRetry((value) => value + 1)}>重试</Button>
          </div>
        )}
        {query && !loading && !error && textResult && <div className="space-y-3">
          {textResult.warning && <p className="text-sm text-muted-foreground">{textResult.warning}</p>}
          {textResult.available && !textResult.warning && (
            <p className="text-sm text-muted-foreground">
              {textResult.results.length ? `显示 ${textResult.results.length} 个页级命中${textResult.has_more ? '，可缩小条件查看更多' : ''}` : '未找到原文命中。'}
            </p>
          )}
          {textResult.results.map((hit) => (
            <article key={`${hit.file_id}:${hit.pdf_page}`} className="space-y-2 rounded-lg border p-3">
              <div className="flex flex-wrap items-center gap-2 text-sm">
                <span className="font-medium">{hit.filename}</span>
                <Badge variant="outline">{hit.role === 'si' ? '补充资料' : '正文'}</Badge>
                <Badge variant="outline">原文线索</Badge>
                {hit.identity_context && <Badge variant="outline">{hit.identity_context.is_preferred ? '首选文件' : '非首选或待核版本'}</Badge>}
              </div>
              <p className="whitespace-pre-wrap break-words text-sm text-muted-foreground">{hit.snippet}</p>
              <div className="flex flex-wrap gap-2">
                <Button asChild size="sm" variant="outline">
                  <Link to={readingHref(hit.paper_id, hit.file_id, hit.pdf_page)}
                        state={{ fromKnowledge: `${location.pathname}${location.search}` }}>
                    <FileText className="h-4 w-4" />打开 PDF 第 {hit.pdf_page} 页
                  </Link>
                </Button>
                <Button size="sm" variant="ghost" onClick={() => onSelectPaper(hit.paper_id)}>查看文献 #{hit.paper_id}</Button>
              </div>
            </article>
          ))}
        </div>}
        {query && !loading && !error && experimentResult && <div className="space-y-3">
          <p className="text-sm text-muted-foreground">
            {experimentResult.matched_count ? `匹配 ${experimentResult.matched_count} 个实验事件` : '没有匹配的已核对事件。'}
          </p>
          {experimentResult.results.map((event) => (
            <article key={event.evidence_ref} className="space-y-2 rounded-lg border p-3">
              <div className="flex flex-wrap items-center gap-2">
                <h3 className="font-medium">{experimentTitle(event)}</h3>
                {event.review_levels?.map((level) => <Badge key={level} variant="outline">{reviewLabel(level)}</Badge>)}
              </div>
              {event.claims.reported_facts[0]?.evidence && <p className="line-clamp-3 text-sm text-muted-foreground">{event.claims.reported_facts[0].evidence}</p>}
              <Button size="sm" variant="outline" onClick={() => onSelectPaper(event.paper_id, event.experiment_event_id, event.event_namespace)}>
                查看实验 · 文献 #{event.paper_id}
              </Button>
            </article>
          ))}
          {experimentResult.clues.map((event) => (
            <article key={event.evidence_ref} className="space-y-2 rounded-lg border border-dashed p-3">
              <p className="text-sm"><strong>{event.experiment_event_id}</strong> · 文献 #{event.paper_id}</p>
              <p className="text-sm text-muted-foreground">{event.warning || '待核验线索'}</p>
              <Button size="sm" variant="outline" onClick={() => onSelectPaper(event.paper_id, event.experiment_event_id, event.event_namespace)}>查看线索</Button>
            </article>
          ))}
        </div>}
      </CardContent>
    </Card>
  );
}

export function ExperimentEvidence({ paperId, eventId, namespace }: {
  paperId: string; eventId: string; namespace: string;
}) {
  const [retry, setRetry] = useState(0);
  const [outcome, setOutcome] = useState<RequestOutcome<Experiment> | null>(null);
  const response = outcome?.attempt === retry ? outcome : null;
  const data = response?.data;
  const error = response?.error;
  const location = useLocation();

  useEffect(() => {
    const controller = new AbortController();
    const endpoint = `/api/literature/evidence/experiment/${encodeURIComponent(paperId)}/${encodeURIComponent(eventId)}`;
    const query = namespace ? `?${new URLSearchParams({ event_namespace: namespace })}` : '';
    getKnowledge<Experiment>(endpoint + query, controller.signal)
      .then((data) => { if (!controller.signal.aborted) setOutcome({ attempt: retry, data }); })
      .catch((reason: unknown) => {
        if (!controller.signal.aborted) setOutcome({ attempt: retry, error: reason instanceof Error ? reason.message : '读取实验失败' });
      });
    return () => controller.abort();
  }, [paperId, eventId, namespace, retry]);

  if (error) return <div role="alert" className="flex items-center gap-3 rounded-lg border p-4">
    <p className="text-sm text-destructive">{error}</p>
    <Button size="sm" variant="outline" onClick={() => setRetry((value) => value + 1)}>重试</Button>
  </div>;
  if (!data) return <p role="status" className="text-sm text-muted-foreground">正在读取实验事件…</p>;

  const claims = [
    ['已核对的原文事实', data.claims.reported_facts],
    ['作者解释', data.claims.author_interpretations],
    ['待核或计算结果', data.claims.pending_or_calculated],
    ['待验证假设', data.claims.exploration_hypotheses],
  ] as const;
  const sourceLocations = data.source_locators.flatMap((source) => [
    ...[source.locator, ...(source.source_locators ?? [])].map((locator) => ({ locator, field: '', entry: source.entry_id })),
    ...Object.entries(source.field_evidence ?? {}).flatMap(([field, locations]) => (
      locations.map((locator) => ({ locator, field, entry: source.entry_id }))
    )),
  ]).filter(({ locator }) => locator && Object.keys(locator).length);

  return <Card>
    <CardHeader className="flex flex-wrap items-start justify-between gap-3 sm:flex-row">
      <div className="space-y-1">
        <CardTitle>{experimentTitle(data)}</CardTitle>
        <p className="text-sm text-muted-foreground">文献 #{paperId} · {eventId}</p>
      </div>
      <Button asChild variant="outline">
        <Link to="/assistant" state={{ openingMessage: `请核对文献 #${paperId} 的实验 ${eventId}${namespace ? `（命名空间 ${namespace}）` : ''}。列出已核对事实、待核条件，并给出对应原文页。` }}>用这个实验问助手</Link>
      </Button>
    </CardHeader>
    <CardContent className="space-y-5">
      {data.warnings.length > 0 && <ul className="list-inside list-disc rounded-md bg-muted/50 p-3 text-sm text-muted-foreground">
        {[...new Set(data.warnings)].map((warning) => <li key={warning}>{warning}</li>)}
      </ul>}
      {claims.map(([label, entries]) => entries.length > 0 && (
        <section key={label} className="space-y-2">
          <h3 className="font-medium">{label}</h3>
          {entries.map((entry, index) => {
            const contents = [...new Set([entry.observation, entry.evidence, entry.conclusion].filter(Boolean))];
            return <div key={entry.entry_id || index} className="space-y-1 rounded-md border p-3 text-sm">
              <div className="flex flex-wrap items-center gap-2"><Badge variant="outline">{reviewLabel(entry.review_status)}</Badge>{entry.entry_id && <span className="text-muted-foreground">{entry.entry_id}</span>}</div>
              {contents.map((value) => <p className="whitespace-pre-wrap break-words" key={value}>{value}</p>)}
            </div>;
          })}
        </section>
      ))}
      {data.conditions.length > 0 && <section className="space-y-2">
        <h3 className="font-medium">实验条件记录</h3>
        {data.conditions.map((item, index) => (
          <div key={item.entry_id || index} className="rounded-md border p-3 text-sm">
            <p className="mb-2 text-muted-foreground">{reviewLabel(item.review_status)}{item.entry_id && ` · ${item.entry_id}`}</p>
            <dl className="grid gap-x-4 gap-y-1 sm:grid-cols-[max-content_1fr]">
              {Object.entries(item.values).map(([key, value]) => <div key={key} className="contents">
                <dt className="text-muted-foreground">{FIELD_LABEL[key] || key}</dt><dd className="break-words">{conditionValue(value)}</dd>
              </div>)}
            </dl>
          </div>
        ))}
      </section>}
      {Object.keys(data.condition_conflicts).length > 0 && <section className="space-y-2">
        <h3 className="font-medium">待核实的条件冲突</h3>
        {Object.entries(data.condition_conflicts).map(([field, candidates]) => (
          <p className="text-sm" key={field}>{FIELD_LABEL[field] || field} · {candidates.map((candidate) => (
            `${conditionValue(candidate.value)}（${[reviewLabel(candidate.review_status), candidate.entry_id].filter(Boolean).join(' · ')}）`
          )).join(' / ')}</p>
        ))}
      </section>}
      <section className="space-y-2">
        <h3 className="font-medium">原文位置</h3>
        {sourceLocations.length === 0 && <p className="text-sm text-muted-foreground">该事件尚无可用的附件定位。</p>}
        {sourceLocations.map(({ locator, field, entry }, index) => locator && (
          <div key={index} className="flex flex-wrap items-center gap-x-3 gap-y-1 rounded-md border p-2 text-sm">
            {locator.file_id ? (
              <Link className="font-medium text-primary underline-offset-4 hover:underline"
                    to={readingHref(paperId, locator.file_id, locator.pdf_page)}
                    state={{ fromKnowledge: `${location.pathname}${location.search}` }}>
                {locator.pdf_page ? `打开 PDF 第 ${locator.pdf_page} 页` : '打开附件（待核页码）'}
              </Link>
            ) : <span className="text-muted-foreground">{locator.pdf_page ? `记录页码 ${locator.pdf_page}，附件待关联` : '附件和页码待核'}</span>}
            <span className="text-muted-foreground">{[field && (FIELD_LABEL[field] || field), locator.table && `表 ${locator.table}`, locator.figure && `图 ${locator.figure}`, entry].filter(Boolean).join(' · ')}</span>
            {locator.quote && <p className="basis-full whitespace-pre-wrap break-words">{locator.quote}</p>}
          </div>
        ))}
      </section>
    </CardContent>
  </Card>;
}
