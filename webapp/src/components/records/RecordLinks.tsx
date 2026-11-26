/**
 * 实验记录「讨论关联」chip 组（v2.2.0.2 L1 全流程联动）
 *
 * 把助手一次讨论里带出来的关联渲染成**可点击 chip**：
 * - 文献（literature_refs）：本地文献编号定位到「文献与知识」；仅有 DOI 时打开 DOI。
 * - DFT（dft_job_ids）：跳 DFT 计算页 `/toolbox/dft?job=<job_id>`，并带上该记录
 *   的单体对预填（a/b + an/bn）—— 任务已失效时 DFT 页也会保留单体表单；
 * - 收藏（favorite_id / favorite_refs）：跳「我的 · 收藏」（/mine）；
 * - 打分（prediction_ref）：跳打分页 `/toolbox/query?a=..&b=..`（预填单体对）；
 * - 来源（source）：纯文本，不做链接。
 *
 * 兼容口径（老记录不受影响）：字段缺失 / 全空 ⇒ **整块不渲染**；
 * 单个关联项标签为空则跳过该项，绝不渲染空 chip。
 */
import type { ReactNode } from 'react';
import { useNavigate } from 'react-router';
import { Atom, BookOpen, Gauge, Link2, Star } from 'lucide-react';
import { badgeVariants } from '@/components/ui/badge';
import { knowledgeHref } from '@/components/library/knowledgeLinks';
import { cn } from '@/lib/utils';
import { doiUrl, openExternal } from '@/lib/external';
import type { LiteratureRef, RecordItem } from './api';

/** 收藏卡所在页面 */
export const MINE_ROUTE = '/mine';
/** DFT 计算页路由（页内 `?job=<job_id>` 定位某次计算） */
export const DFT_ROUTE = '/toolbox/dft';
/** 成膜打分页路由（页内 `?a=&b=` 预填单体对） */
export const QUERY_ROUTE = '/toolbox/query';

/** 单体对查询参数（打分页 / DFT 页共用的预填口径） */
function pairParams(rec: Pick<RecordItem, 'aldehyde' | 'amine'>): URLSearchParams {
  const params = new URLSearchParams();
  const ald = rec.aldehyde?.smiles ?? '';
  const amine = rec.amine?.smiles ?? '';
  if (ald) params.set('a', ald);
  if (amine) params.set('b', amine);
  if (rec.aldehyde?.name) params.set('an', rec.aldehyde.name);
  if (rec.amine?.name) params.set('bn', rec.amine.name);
  return params;
}

/** 文献关联的跳转目标：优先定位本地文献 */
export function literatureJumpTarget(
  ref: LiteratureRef,
): { kind: 'external'; url: string } | { kind: 'internal'; to: string } | null {
  const paperId = String(ref?.paper_id ?? '').trim();
  if (paperId) {
    return { kind: 'internal', to: knowledgeHref({ paperId }) };
  }
  const url = doiUrl(ref?.doi);
  if (url) return { kind: 'external', url };
  if (ref?.entry_id || ref?.label) {
    return { kind: 'internal', to: '/knowledge' };
  }
  return null;
}

/** DFT 任务跳转 URL（`?job=<job_id>` + 单体预填，与「收藏 DFT 记录」同口径） */
export function dftJumpTarget(
  jobId: string,
  rec: Pick<RecordItem, 'aldehyde' | 'amine'>,
): string {
  const params = pairParams(rec);
  if (jobId) params.set('job', jobId);
  return `${DFT_ROUTE}?${params.toString()}`;
}

/** 打分页跳转 URL（按该记录的单体对预填） */
export function queryJumpTarget(
  rec: Pick<RecordItem, 'aldehyde' | 'amine'>,
): string {
  const params = pairParams(rec);
  const qs = params.toString();
  return qs ? `${QUERY_ROUTE}?${qs}` : QUERY_ROUTE;
}

/** 关联文献（去空项；旧记录无该字段时返回空数组） */
export function literatureRefs(rec: RecordItem): LiteratureRef[] {
  return (rec.literature_refs ?? []).filter(
    (r) => !!(r?.entry_id || r?.doi || r?.paper_id || r?.label),
  );
}

/** 关联收藏卡：主关联 favorite_id + 额外 favorite_refs（去重去空） */
export function favoriteRefs(rec: RecordItem): string[] {
  const out: string[] = [];
  for (const id of [rec.favorite_id, ...(rec.favorite_refs ?? [])]) {
    const v = String(id ?? '').trim();
    if (v && !out.includes(v)) out.push(v);
  }
  return out;
}

/** 是否有任何可展示的关联（字段缺失 ⇒ false ⇒ 整块不渲染） */
export function hasRecordLinks(rec: RecordItem | null | undefined): boolean {
  if (!rec) return false;
  return (
    literatureRefs(rec).length > 0 ||
    (rec.dft_job_ids ?? []).filter(Boolean).length > 0 ||
    favoriteRefs(rec).length > 0 ||
    !!rec.prediction_ref ||
    !!String(rec.source ?? '').trim()
  );
}

/** 文献 chip 显示名：标题 > DOI > 条目 id（截断由 CSS 处理） */
function literatureLabel(ref: LiteratureRef): string {
  return String(ref.label || ref.doi || ref.entry_id || ref.paper_id || '').trim();
}

/** 单个 chip（button + badge 外观，键盘可达） */
function Chip({
  icon,
  label,
  title,
  onClick,
  tone = 'outline',
  className,
}: {
  icon?: ReactNode;
  label: string;
  title?: string;
  onClick?: () => void;
  tone?: 'outline' | 'secondary' | 'gold';
  className?: string;
}) {
  const toneCls =
    tone === 'secondary'
      ? 'border-transparent bg-secondary text-secondary-foreground'
      : tone === 'gold'
        ? 'border-gold/60 bg-gold-muted text-gold-foreground'
        : 'border-border text-foreground';
  const base = cn(
    badgeVariants({ variant: 'outline' }),
    'max-w-[220px] gap-1 truncate text-left',
    toneCls,
    onClick
      ? 'cursor-pointer hover:bg-accent hover:text-accent-foreground'
      : 'cursor-default',
    className,
  );
  if (!onClick) {
    return (
      <span className={base} title={title}>
        {icon}
        <span className="truncate">{label}</span>
      </span>
    );
  }
  return (
    <button type="button" className={base} title={title} onClick={onClick}>
      {icon}
      <span className="truncate">{label}</span>
    </button>
  );
}

export interface RecordLinksProps {
  rec: RecordItem | null | undefined;
  /** card：记录卡内联紧凑版（每类最多 2 条 + 「+N」）；detail：详情全量 */
  variant?: 'card' | 'detail';
  className?: string;
}

export default function RecordLinks({
  rec,
  variant = 'detail',
  className,
}: RecordLinksProps) {
  const navigate = useNavigate();
  if (!hasRecordLinks(rec)) return null;
  const item = rec as RecordItem;
  const isCard = variant === 'card';
  const limit = isCard ? 2 : 99;

  const lit = literatureRefs(item);
  const jobs = (item.dft_job_ids ?? []).map((j) => String(j).trim()).filter(Boolean);
  const favs = favoriteRefs(item);
  const pred = item.prediction_ref ?? null;
  const source = String(item.source ?? '').trim();

  const chips: ReactNode[] = [];

  lit.slice(0, limit).forEach((ref) => {
    const target = literatureJumpTarget(ref);
    if (!target) return;
    const detail = [
      ref.label ? `文献：${ref.label}` : '文献',
      ref.entry_id ? `条目 ${ref.entry_id}` : '',
      ref.doi ? `DOI ${ref.doi}` : '',
      ref.paper_id ? `文献编号 ${ref.paper_id}` : '',
    ]
      .filter(Boolean)
      .join('｜');
    chips.push(
      <Chip
        key={`lit-${ref.entry_id || ref.doi || ref.paper_id || ref.label}`}
        icon={<BookOpen className="h-3 w-3" />}
        label={literatureLabel(ref)}
        title={
          target.kind === 'external'
            ? `${detail}（在浏览器打开 DOI）`
            : `${detail}（打开「文献与知识」）`
        }
        onClick={() =>
          target.kind === 'external'
            ? openExternal(target.url)
            : navigate(target.to)
        }
      />,
    );
  });
  if (lit.length > limit) {
    chips.push(
      <Chip key="lit-more" label={`+${lit.length - limit} 篇文献`}
            title={`另有 ${lit.length - limit} 条文献关联，见详情`} />,
    );
  }

  // DFT：跳 DFT 计算页 ?job=<job_id>
  jobs.slice(0, limit).forEach((jobId) => {
    chips.push(
      <Chip
        key={`dft-${jobId}`}
        icon={<Atom className="h-3 w-3" />}
        label={jobId}
        title={`在 DFT 计算页打开该次计算（?job=${jobId}）`}
        onClick={() => navigate(dftJumpTarget(jobId, item))}
      />,
    );
  });
  if (jobs.length > limit) {
    chips.push(
      <Chip key="dft-more" label={`+${jobs.length - limit} 个 DFT 任务`}
            title={`另有 ${jobs.length - limit} 个 DFT 关联，见详情`} />,
    );
  }

  // 收藏卡（单体组）：跳「我的 · 收藏」
  favs.slice(0, limit).forEach((fid) => {
    chips.push(
      <Chip
        key={`fav-${fid}`}
        icon={<Star className="h-3 w-3" />}
        label={fid}
        title={`查看收藏卡 ${fid}（我的 · 收藏）`}
        onClick={() => navigate(MINE_ROUTE)}
      />,
    );
  });
  if (favs.length > limit) {
    chips.push(
      <Chip key="fav-more" label={`+${favs.length - limit} 个收藏卡`}
            title={`另有 ${favs.length - limit} 个收藏关联，见详情`} />,
    );
  }

  // 打分引用（值引用）：跳打分页并按该记录单体对预填
  if (pred) {
    const score = pred.score;
    const label = typeof score === 'number'
      ? `打分 ${score.toFixed(3)}`
      : '打分引用';
    const bits = [label];
    if (pred.ood && pred.ood !== 'none') bits.push(`OOD ${pred.ood}`);
    if (pred.history_id) bits.push(`历史 ${pred.history_id}`);
    chips.push(
      <Chip
        key="pred"
        icon={<Gauge className="h-3 w-3" />}
        label={bits.join('｜')}
        title="在成膜打分页按该记录的单体对查看打分"
        tone="gold"
        onClick={() => navigate(queryJumpTarget(item))}
      />,
    );
  }

  // 来源说明：纯文本
  if (source) {
    chips.push(
      <Chip key="source" icon={<Link2 className="h-3 w-3" />}
            label={`来源：${source}`} title={source} tone="secondary" />,
    );
  }

  return (
    <div
      className={cn(
        'flex flex-wrap items-center gap-1.5',
        isCard ? 'mt-2' : '',
        className,
      )}
      data-testid="record-links"
    >
      <span className="text-xs text-muted-foreground">关联</span>
      {chips}
    </div>
  );
}
