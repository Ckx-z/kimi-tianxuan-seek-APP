/**
 * 今日科研日报卡（V2.2 主动能力一）
 * - 进入助手页自动拉取 GET /api/assistant/daily-brief（缺省今天），可手动刷新
 * - 结构化展示：新建/更新实验记录、DFT 任务与最佳结合能、新收藏、新录入文献
 * - LLM 已配置且点评生成成功时附 ming 点评段落；未配置时只展示结构化数据
 * - v2.2.0.1：实验记录明细按**实验进展分三段**渲染（实验进行中 / 实验结束 /
 *   XRD 已完成，数据来自 records_by_progress）。进行中的实验不记结果，该段只展示
 *   单体组、实验编号、已做步骤（时间线最后一条）、附件数与新建/更新日期，
 *   **永不渲染结果徽标**；实验结束 / XRD 已完成段照常显示结果。字段缺失
 *   （老后端 / 旧数据 / 三段皆空）时整段回退到 records_created 旧渲染。
 * - v2.20.1：卡片可收起——收起后只剩一行标题（+ 日期 + 展开箭头），
 *   状态持久化在 `cof.assistant.dailyBriefCollapsed`；收起时内容区由 Radix
 *   Collapsible 卸载（数据仍留在本组件 state，展开后不会重新拉取）。
 *   复用现有 `@/components/ui/collapsible`（Radix）；展开/收起高度动画关键帧见
 *   tailwind.config.js 的 collapsible-down / collapsible-up。
 */
import { useCallback, useEffect, useState } from 'react';
import {
  Atom,
  BookOpen,
  CalendarDays,
  ChevronDown,
  FlaskConical,
  Paperclip,
  RefreshCw,
  Sparkles,
  Star,
} from 'lucide-react';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { Skeleton } from '@/components/ui/skeleton';
import {
  Collapsible,
  CollapsibleContent,
  CollapsibleTrigger,
} from '@/components/ui/collapsible';
import { cn } from '@/lib/utils';
import { usePersistedCollapse } from '@/hooks/use-persisted-collapse';
import {
  assistantApi,
  AssistantUnavailableError,
  type DailyBrief,
  type DailyBriefByProgress,
  type DailyBriefProgressItem,
} from './api';

/** 结果徽标配色（与契约 outcome 取值一致） */
function outcomeBadge(r: { outcome: string; outcome_zh: string }) {
  const cls =
    r.outcome === 'film'
      ? 'border-success/40 bg-success/10 text-success'
      : r.outcome === 'failed'
        ? 'border-destructive/40 bg-destructive/10 text-destructive'
        : 'border-warning/40 bg-warning/10 text-warning';
  return (
    <Badge variant="outline" className={cn('shrink-0 text-[10px] font-normal', cls)}>
      {r.outcome_zh}
    </Badge>
  );
}

/** 三段进展的展示元数据（顺序与后端 PROGRESS_ORDER 一致） */
const PROGRESS_SEGMENTS = [
  {
    key: 'running',
    label: '实验进行中',
    tone: 'border-info/40 bg-info/10 text-info',
  },
  {
    key: 'finished',
    label: '实验结束',
    tone: 'border-gold/40 bg-gold-muted/60 text-foreground',
  },
  {
    key: 'xrd_done',
    label: 'XRD 已完成',
    tone: 'border-success/40 bg-success/10 text-success',
  },
] as const;

/** records_by_progress → 可渲染的段列表（空段不渲染；缺字段返回空数组 → 走回退） */
function progressRows(byProgress?: DailyBriefByProgress | null) {
  if (!byProgress) return [];
  return PROGRESS_SEGMENTS.map((meta) => {
    const seg = byProgress[meta.key];
    const items = seg?.items ?? [];
    const count = typeof seg?.count === 'number' ? seg.count : items.length;
    return { ...meta, label: seg?.label || meta.label, count, items };
  }).filter((row) => row.count > 0 || row.items.length > 0);
}

/**
 * 进行中记录的一行：只展示进展信息（单体组 / 编号 / 已做步骤 / 附件数 / 日期）。
 * 刻意**不读取** outcome / outcome_zh / self_summary —— 进行中不记结果，
 * 库里「running + 有结果」的老数据在这里也不会显示结果。
 */
function RunningRecordRow({ r }: { r: DailyBriefProgressItem }) {
  return (
    <li className="flex flex-wrap items-center gap-x-2 gap-y-0.5 text-xs">
      <span className="font-medium text-foreground">{r.monomers}</span>
      {r.experiment_no && (
        <span className="text-muted-foreground">#{r.experiment_no}</span>
      )}
      {r.change && (
        <span className="text-muted-foreground">
          {r.change === 'updated' ? '更新' : '新建'}
          {r.change_date ? ` ${r.change_date}` : ''}
        </span>
      )}
      {!!r.attachment_count && (
        <span className="inline-flex items-center gap-0.5 text-muted-foreground">
          <Paperclip className="h-3 w-3" />
          {r.attachment_count}
        </span>
      )}
      {r.last_step?.text && (
        <span className="w-full pl-1 text-muted-foreground">
          已做到：{r.last_step.text}
        </span>
      )}
    </li>
  );
}

/** 实验结束 / XRD 已完成记录的一行：正常显示结果徽标（成膜 / 部分成膜 / 失败） */
function ResultRecordRow({ r }: { r: DailyBriefProgressItem }) {
  return (
    <li className="flex flex-wrap items-center gap-x-2 gap-y-0.5 text-xs">
      {r.outcome_zh
        ? outcomeBadge({ outcome: r.outcome ?? '', outcome_zh: r.outcome_zh })
        : null}
      <span className="font-medium text-foreground">{r.monomers}</span>
      {r.experiment_no && (
        <span className="text-muted-foreground">#{r.experiment_no}</span>
      )}
      {r.change === 'updated' && (
        <span className="text-muted-foreground">更新</span>
      )}
      {r.self_summary && (
        <span className="w-full pl-1 text-muted-foreground">{r.self_summary}</span>
      )}
    </li>
  );
}

export function DailyBriefCard() {
  const [brief, setBrief] = useState<DailyBrief | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  // v2.20.1：日报卡收起态（localStorage 持久化；收起不触发重新拉取）
  const { collapsed, setCollapsed } = usePersistedCollapse('cof.assistant.dailyBriefCollapsed', true);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      setBrief(await assistantApi.dailyBrief());
    } catch (e) {
      setBrief(null);
      setError(
        e instanceof AssistantUnavailableError
          ? '无法连接后端服务'
          : e instanceof Error
            ? e.message
            : '日报加载失败',
      );
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    load();
  }, [load]);

  const hasAny =
    !!brief &&
    (brief.records_created_count > 0 ||
      brief.records_updated_count > 0 ||
      brief.dft_count > 0 ||
      brief.favorites_count > 0 ||
      brief.literature_count > 0);

  // v2.2.0.1：三段进展明细（无分段数据 / 三段皆空 → 回退到 records_created 旧渲染）
  const rows = brief ? progressRows(brief.records_by_progress) : [];
  const hasSegments = rows.length > 0;

  return (
    <Collapsible
      asChild
      open={!collapsed}
      onOpenChange={(open) => setCollapsed(!open)}
    >
      <section
        data-daily-brief-collapsed={collapsed ? '1' : '0'}
        className="rounded-xl border border-gold/30 bg-card shadow-sm"
      >
        {/* 卡头：整行标题即收起/展开触发器（收起后全卡只剩这一行） */}
        <header
          className={cn(
            'flex items-center justify-between gap-2 px-4 py-2.5',
            !collapsed && 'border-b border-border/60',
          )}
        >
          <CollapsibleTrigger asChild>
            <button
              type="button"
              aria-expanded={!collapsed}
              aria-label={collapsed ? '展开今日科研日报' : '收起今日科研日报'}
              title={collapsed ? '展开今日科研日报' : '收起今日科研日报'}
              className="flex min-w-0 flex-1 items-center gap-2 rounded-md px-1 py-0.5 text-left transition-colors hover:bg-accent/40 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-gold"
            >
              <span className="flex h-6 w-6 shrink-0 items-center justify-center rounded-md gradient-royal">
                <CalendarDays className="h-3.5 w-3.5 text-white" />
              </span>
              <h2 className="truncate text-sm font-semibold text-foreground">
                今日科研日报
              </h2>
              {brief && (
                <span className="shrink-0 text-xs text-muted-foreground">{brief.date}</span>
              )}
              <ChevronDown
                className={cn(
                  'ml-auto h-4 w-4 shrink-0 text-muted-foreground transition-transform duration-200 motion-reduce:transition-none',
                  collapsed && '-rotate-90',
                )}
              />
            </button>
          </CollapsibleTrigger>
          {/* 刷新按钮只在展开态显示（收起态保持「只剩一行标题」） */}
          {!collapsed && (
            <Button
              size="sm"
              variant="ghost"
              onClick={load}
              disabled={loading}
              className="h-7 shrink-0 px-2 text-xs text-muted-foreground"
              title="刷新日报"
            >
              <RefreshCw className={cn('mr-1 h-3.5 w-3.5', loading && 'animate-spin')} />
              刷新
            </Button>
          )}
        </header>

        <CollapsibleContent className="overflow-hidden data-[state=closed]:animate-collapsible-up data-[state=open]:animate-collapsible-down">
          <div className="space-y-3 px-4 py-3">
            {loading && !brief ? (
              <div className="space-y-2">
                <Skeleton className="h-4 w-2/3" />
                <Skeleton className="h-4 w-1/2" />
              </div>
            ) : error ? (
              <p className="text-xs text-muted-foreground">
                日报加载失败：{error}（可点右上角刷新重试）
              </p>
            ) : brief ? (
              <>
                {/* 指标行 */}
                <div className="flex flex-wrap gap-x-4 gap-y-1 text-xs text-muted-foreground">
                  <span className="inline-flex items-center gap-1">
                    <FlaskConical className="h-3.5 w-3.5 text-gold" />
                    新建记录 <b className="text-foreground">{brief.records_created_count}</b>
                  </span>
                  <span className="inline-flex items-center gap-1">
                    更新记录 <b className="text-foreground">{brief.records_updated_count}</b>
                  </span>
                  <span className="inline-flex items-center gap-1">
                    <Atom className="h-3.5 w-3.5 text-gold" />
                    DFT 任务 <b className="text-foreground">{brief.dft_count}</b>
                  </span>
                  <span className="inline-flex items-center gap-1">
                    <Star className="h-3.5 w-3.5 text-gold" />
                    新收藏 <b className="text-foreground">{brief.favorites_count}</b>
                  </span>
                  <span className="inline-flex items-center gap-1">
                    <BookOpen className="h-3.5 w-3.5 text-gold" />
                    新文献 <b className="text-foreground">{brief.literature_count}</b>
                  </span>
                  {brief.dft_best_e_bind_kcal !== null && (
                    <span className="inline-flex items-center gap-1">
                      最佳结合能
                      <b className="text-foreground">{(brief.dft_best_e_bind_kcal * 4.184).toFixed(1)} kJ/mol</b>
                      （{brief.dft_best_e_bind_kcal.toFixed(2)} kcal/mol，半经验）
                    </span>
                  )}
                </div>

                {!hasAny && (
                  <p className="text-xs text-muted-foreground">
                    今天还没有新的科研活动记录，开工后这里会自动汇总。
                  </p>
                )}

                {/* 实验记录明细：v2.2.0.1 按进展分三段；缺分段数据时回退旧渲染 */}
                {hasSegments ? (
                  <div className="space-y-2.5">
                    {rows.map((row) => (
                      <div key={row.key} className="space-y-1">
                        <div className="flex items-center gap-2">
                          <Badge
                            variant="outline"
                            className={cn('shrink-0 text-[10px] font-normal', row.tone)}
                          >
                            {row.label} {row.count} 条
                          </Badge>
                          {row.key === 'running' && (
                            <span className="text-[10px] text-muted-foreground">
                              实验尚未结束，不记结果
                            </span>
                          )}
                        </div>
                        <ul className="space-y-1">
                          {row.items.map((r) =>
                            row.key === 'running' ? (
                              <RunningRecordRow key={`${row.key}-${r.record_id}`} r={r} />
                            ) : (
                              <ResultRecordRow key={`${row.key}-${r.record_id}`} r={r} />
                            ),
                          )}
                        </ul>
                      </div>
                    ))}
                  </div>
                ) : (
                  /* 回退：老后端 / 旧数据没有 records_by_progress → 沿用既有渲染 */
                  brief.records_created.length > 0 && (
                    <ul className="space-y-1">
                      {brief.records_created.map((r) => (
                        <li
                          key={r.record_id}
                          className="flex flex-wrap items-center gap-x-2 gap-y-0.5 text-xs"
                        >
                          {outcomeBadge(r)}
                          <span className="font-medium text-foreground">{r.monomers}</span>
                          {r.experiment_no && (
                            <span className="text-muted-foreground">#{r.experiment_no}</span>
                          )}
                          {r.self_summary && (
                            <span className="w-full pl-1 text-muted-foreground">
                              {r.self_summary}
                            </span>
                          )}
                        </li>
                      ))}
                    </ul>
                  )
                )}

                {/* ming 点评（LLM 配置且生成成功时） */}
                {brief.commentary && (
                  <p className="rounded-lg border border-gold/25 bg-gold-muted/40 px-3 py-2 text-xs leading-relaxed text-foreground">
                    <Sparkles className="mr-1 inline h-3.5 w-3.5 text-gold" />
                    {brief.commentary}
                  </p>
                )}
              </>
            ) : null}
          </div>
        </CollapsibleContent>
      </section>
    </Collapsible>
  );
}
