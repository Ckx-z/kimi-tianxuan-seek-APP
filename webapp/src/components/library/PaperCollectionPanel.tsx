import { useEffect, useId, useRef, useState } from 'react';
import { Download, Upload } from 'lucide-react';

import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { Textarea } from '@/components/ui/textarea';

const statuses = {
  uncollected: '未收集',
  in_progress: '收集中',
  complete: '收集信息完成',
  out_of_scope: '暂不纳入',
} as const;
type CollectionStatus = keyof typeof statuses;
type Action = 'load' | 'save' | 'import' | 'download';
const maxNoteLength = 16_384;

interface CollectionPackage {
  collected_on?: string | null;
  coverage?: Record<string, unknown>;
  review?: Record<string, unknown>;
  files?: string[];
}

interface CollectionRecord {
  paper_id: string;
  status: CollectionStatus;
  note: string;
  revision: number;
  package: CollectionPackage | null;
}

const coverageFields = [
  ['source_pages', '原文页数'],
  ['numbered_assets', '已定位图表及合成图式'],
  ['tables', '表格'],
  ['primary_recipes', '主配方'],
  ['condition_row_records', '条件记录'],
  ['LCM_analytes', 'LCM 分析物'],
  ['supplemental_evidence_records', '补充证据'],
] as const;

const reviewFields = [
  ['questionnaire_answers', '已答复问题'],
  ['reviewed_condition_rows', '已核条件行'],
  ['pending_condition_rows', '待核条件行'],
] as const;

function isObject(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

class CollectionRequestError extends Error {
  readonly status: number;

  constructor(status: number) {
    super(`HTTP ${status}`);
    this.status = status;
  }
}

class PackageFileError extends Error {}

async function request(path: string, signal: AbortSignal, init?: RequestInit) {
  const response = await fetch(path, {
    ...init, signal, cache: 'no-store',
    headers: init?.body ? { 'Content-Type': 'application/json' } : undefined,
  });
  if (!response.ok) throw new CollectionRequestError(response.status);
  return response;
}

async function readRecord(response: Response, paperId: string): Promise<CollectionRecord> {
  const data: unknown = await response.json();
  if (!isObject(data) || String(data.paper_id) !== paperId ||
      typeof data.status !== 'string' || !Object.hasOwn(statuses, data.status) ||
      typeof data.note !== 'string' || typeof data.revision !== 'number' ||
      !Number.isInteger(data.revision) || data.revision < 0 ||
      (data.package !== null && !isObject(data.package))) {
    throw new Error('采集记录暂无法读取，请重试。');
  }
  return data as unknown as CollectionRecord;
}

function readFailure(error: unknown) {
  if (error instanceof CollectionRequestError && [404, 405, 501].includes(error.status)) {
    return '当前版本暂无法读取采集记录。';
  }
  return '采集记录读取失败，请重试。';
}

function CountList({ values, fields, empty }: {
  values?: Record<string, unknown>;
  fields: ReadonlyArray<readonly [string, string]>;
  empty: string;
}) {
  const counts = fields.flatMap(([key, label]) => {
    const value = values?.[key];
    return typeof value === 'number' && Number.isInteger(value) && value >= 0
      ? [{ key, label, value }] : [];
  });
  return counts.length ? (
    <dl className="grid grid-cols-2 gap-x-3 gap-y-1 text-muted-foreground">
      {counts.map(({ key, label, value }) => <div key={key} className="flex flex-wrap gap-x-1.5">
        <dt>{label}</dt><dd className="font-medium tabular-nums text-foreground">{value}</dd>
      </div>)}
    </dl>
  ) : <p className="text-muted-foreground">{empty}</p>;
}

export function PaperCollectionPanel({ paperId }: { paperId: string }) {
  return <CollectionEditor key={paperId} paperId={paperId} />;
}

function CollectionEditor({ paperId }: { paperId: string }) {
  const endpoint = `/api/library/papers/${encodeURIComponent(paperId)}/collection`;
  const statusId = useId();
  const noteId = useId();
  const fileInput = useRef<HTMLInputElement>(null);
  const lifecycle = useRef<AbortController | null>(null);
  const busy = useRef(false);
  const [action, setAction] = useState<Action | null>('load');
  const [record, setRecord] = useState<CollectionRecord | null>(null);
  const [status, setStatus] = useState<CollectionStatus>('uncollected');
  const [note, setNote] = useState('');
  const [file, setFile] = useState<File | null>(null);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const [conflict, setConflict] = useState(false);
  const [reviewedLatest, setReviewedLatest] = useState(false);

  useEffect(() => {
    const controller = new AbortController();
    lifecycle.current = controller;
    void request(endpoint, controller.signal)
      .then(response => readRecord(response, paperId))
      .then(next => {
        if (controller.signal.aborted) return;
        setRecord(next);
        setStatus(next.status);
        setNote(next.note);
      })
      .catch((err: unknown) => {
        if (!controller.signal.aborted) setError(readFailure(err));
      })
      .finally(() => {
        if (!controller.signal.aborted) setAction(null);
      });
    return () => controller.abort();
  }, [endpoint, paperId]);

  const perform = async (kind: Action, work: (signal: AbortSignal) => Promise<void>) => {
    const signal = lifecycle.current?.signal;
    if (!signal || signal.aborted || busy.current) return;
    busy.current = true;
    setAction(kind);
    setError('');
    setNotice('');
    try {
      await work(signal);
    } catch (err) {
      if (signal.aborted) return;
      if (err instanceof CollectionRequestError && err.status === 409 && (kind === 'save' || kind === 'import')) {
        setConflict(true);
        setError('这篇文献已有更新，请读取最新记录后核对并重试。');
      } else if (kind === 'load') {
        setError(readFailure(err));
      } else if (kind === 'import' && err instanceof CollectionRequestError) {
        setError(err.status === 413 ? '采集包文件太大。'
          : [400, 422].includes(err.status) ? '采集包内容无效，请核对文件格式和所属文献。' : '导入失败，请重试。');
      } else if (kind === 'import' && err instanceof PackageFileError) {
        setError(err.message);
      } else if (kind === 'download') {
        setError('采集包下载失败，请重试。');
      } else {
        setError(kind === 'save' ? '采集记录保存失败，修改已保留。' : '导入失败，请重试。');
      }
    } finally {
      busy.current = false;
      if (!signal.aborted) setAction(null);
    }
  };

  const reload = () => perform('load', async signal => {
    const next = await readRecord(await request(endpoint, signal), paperId);
    if (signal.aborted) return;
    setStatus(record && status !== record.status ? status : next.status);
    setNote(record && note !== record.note ? note : next.note);
    setRecord(next);
    setConflict(false);
    setReviewedLatest(conflict);
    if (conflict) setNotice('已读取最新记录。请核对保留的修改，再保存或导入。');
  });

  const save = () => {
    if (!record || conflict) return;
    if (Array.from(note).length > maxNoteLength) {
      setError(`采集备注最多 ${maxNoteLength} 字，请缩短后保存。`);
      return;
    }
    void perform('save', async signal => {
      const response = await request(endpoint, signal, {
        method: 'PATCH', body: JSON.stringify({ status, note, expected_revision: record.revision }),
      });
      const next = await readRecord(response, paperId);
      if (signal.aborted) return;
      setRecord(next);
      setStatus(next.status);
      setNote(next.note);
      setReviewedLatest(false);
      setNotice('采集记录已保存。');
    });
  };

  const importPackage = () => {
    if (!record || !file || conflict) return;
    void perform('import', async signal => {
      let raw: string;
      let content: unknown;
      try {
        raw = (await file.text()).replace(/^\uFEFF/, '').trim();
        content = JSON.parse(raw);
      } catch {
        throw new PackageFileError('无法读取此文件，请选择有效的 JSON 采集包。');
      }
      if (!isObject(content) || content.schema_version !== 1 || !isObject(content.files)) {
        throw new PackageFileError('请选择完整的 JSON 采集包。');
      }
      if (content.paper_id !== paperId) throw new PackageFileError('此采集包与当前文献不匹配。');
      // Forward the validated object as source text to preserve large integer values in the package.
      const response = await request(`${endpoint}/package`, signal, {
        method: 'POST', body: `{"package":${raw},"expected_revision":${record.revision}}`,
      });
      const next = await readRecord(response, paperId);
      if (signal.aborted) return;
      setStatus(status !== record.status ? status : next.status);
      setNote(note !== record.note ? note : next.note);
      setRecord(next);
      setFile(null);
      setReviewedLatest(false);
      setNotice('采集包已导入。');
    });
  };

  const download = () => perform('download', async signal => {
    const response = await request(`${endpoint}/package`, signal);
    if (!response.headers.get('content-type')?.startsWith('application/json')) {
      throw new Error('采集包读取失败。');
    }
    const blob = await response.blob();
    if (signal.aborted) return;
    const url = URL.createObjectURL(blob);
    const link = document.createElement('a');
    link.href = url;
    link.download = `文献${paperId.replace(/[^\w.-]/g, '_')}-采集包.json`;
    document.body.appendChild(link);
    link.click();
    link.remove();
    window.setTimeout(() => URL.revokeObjectURL(url), 1000);
  });

  const disabled = action !== null;
  const dirty = record !== null && (record.status !== status || record.note !== note);
  const pack = record?.package;

  return <section aria-label="文献采集" className="space-y-3 rounded-lg border border-border bg-muted/20 p-3 text-xs">
    <div className="flex flex-wrap items-center justify-between gap-2">
      <p className="font-medium">文献采集</p>
      {record && <Badge variant="outline">{statuses[record.status]}</Badge>}
    </div>

    {error && <p role="alert" className="text-destructive">{error}</p>}
    {notice && <p role="status" className="text-muted-foreground">{notice}</p>}
    {(!record || conflict) && <div>
      {action === 'load' ? <p role="status" className="text-muted-foreground">正在读取采集记录…</p>
        : <Button type="button" variant="outline" size="sm" onClick={() => void reload()}>
            {conflict ? '读取最新记录' : '重试'}
          </Button>}
    </div>}

    {record && <>
      {reviewedLatest && <div className="space-y-1 rounded-md border border-border bg-background p-2 text-muted-foreground">
        <p>最新已保存状态　{statuses[record.status]}</p>
        <p className="whitespace-pre-wrap break-words">最新已保存备注　{record.note || '暂无备注'}</p>
      </div>}
      <div className="space-y-2">
        <div className="flex flex-wrap items-center gap-2">
          <label htmlFor={statusId} className="font-medium">采集状态</label>
          <select id={statusId} value={status} disabled={disabled || conflict}
            onChange={event => setStatus(event.target.value as CollectionStatus)}
            className="h-8 rounded-md border border-input bg-background px-2 text-xs">
            {Object.entries(statuses).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
          </select>
        </div>
        <div className="space-y-1">
          <label htmlFor={noteId} className="font-medium">采集备注</label>
          <Textarea id={noteId} value={note} disabled={disabled || conflict} rows={2}
            className="text-xs md:text-xs" placeholder="记录已整理的内容或待补资料"
            onChange={event => setNote(event.target.value)} />
        </div>
        <div className="flex flex-wrap gap-2">
          <Button type="button" size="sm" disabled={disabled || !dirty || conflict}
            loading={action === 'save'} onClick={save}>保存采集记录</Button>
          {dirty && <Button type="button" size="sm" variant="ghost" disabled={disabled || conflict}
            onClick={() => { setStatus(record.status); setNote(record.note); }}>撤销修改</Button>}
        </div>
      </div>

      <div className="space-y-2 border-t border-border pt-2">
        <p className="font-medium">资料范围</p>
        {pack ? <>
          {(pack.collected_on || Array.isArray(pack.files)) && <p className="text-muted-foreground">
            {[pack.collected_on && `采集日期 ${pack.collected_on}`,
              Array.isArray(pack.files) && `包内资料 ${pack.files.length} 项`].filter(Boolean).join(' · ')}
          </p>}
          <CountList values={pack.coverage} fields={coverageFields} empty="此采集包未登记资料范围。" />
          <p className="pt-1 font-medium">人工审核进度</p>
          <CountList values={pack.review} fields={reviewFields} empty="此采集包未登记人工审核进度。" />
        </> : <p className="text-muted-foreground">暂无采集包。</p>}
        <div className="flex flex-wrap gap-2">
          <input ref={fileInput} type="file" accept=".json,application/json" hidden
            aria-label="选择采集包 JSON 文件" onChange={event => {
              setFile(event.currentTarget.files?.[0] ?? null);
              setError('');
              setNotice('');
              event.currentTarget.value = '';
            }} />
          <Button type="button" size="sm" variant="outline" disabled={disabled || conflict}
            onClick={() => fileInput.current?.click()}><Upload />选择采集包</Button>
          {pack && <Button type="button" size="sm" variant="outline" disabled={disabled}
            loading={action === 'download'} onClick={() => void download()}>
            {action !== 'download' && <Download />}下载当前包
          </Button>}
        </div>
        {file && <div className="space-y-1.5 rounded-md border border-border bg-background p-2">
          <p className="break-all">{file.name}</p>
          <p className="text-muted-foreground">导入后，已保存的状态将更新为「收集信息完成」。</p>
          <div className="flex flex-wrap gap-2">
            <Button type="button" size="sm" disabled={disabled || conflict} loading={action === 'import'}
              onClick={importPackage}>{pack ? '替换采集包' : '导入采集包'}</Button>
            <Button type="button" size="sm" variant="ghost" disabled={disabled}
              onClick={() => setFile(null)}>取消选择</Button>
          </div>
        </div>}
      </div>
    </>}
  </section>;
}
