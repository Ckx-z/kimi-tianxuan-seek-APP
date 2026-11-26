/**
 * 科研工作台
 * - 优先展示继续会话、查文献和实验进展
 * - 最近实验记录（前 5 条）
 * - 最新批次建议预览（最新 batch 的 2 条）
 * - 后端健康状态指示（绿点在线 / 灰点未连接）
 * - 后端未启动时优雅降级，不白屏
 */
import { useEffect, useMemo, useState } from 'react';
import { Link } from 'react-router';
import { ArrowRight, BookOpen, Bot, ClipboardList, FlaskConical, Lightbulb, Star } from 'lucide-react';
import membraneIllustration from '@/assets/illustrations/cof-membrane.webp';
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card';
import { Badge } from '@/components/ui/badge';
import { Empty, EmptyDescription, EmptyHeader, EmptyMedia, EmptyTitle } from '@/components/ui/empty';
import { Skeleton } from '@/components/ui/skeleton';
import { KpiCard, type KpiCardProps } from '@/components/home/KpiCard';
import { PageHeader } from '@/components/layout/PageHeader';
import { assistantApi, type AssistantSessionMeta } from '@/components/assistant/api';
import { favoritesApi, healthApi, iterateApi, recordsApi, BackendUnavailableError } from '@/lib/api';
import type { ExperimentRecord, Favorite, Plan, Suggestion } from '@/types';
import { experimentTime, progressMeta } from '@/components/records/meta';
import { confidenceLevel } from '@/lib/format';

/**
 * 近 N 周新增计数（v1.9.4 第 3 批：首页仪表盘的真实趋势序列）。
 * 取实验时间（experiment_date 派生的 timeline 首点），跳过未来时间与无法解析的日期。
 */
function weeklyCounts(records: ExperimentRecord[], weeks = 8): number[] {
  const buckets = new Array(weeks).fill(0) as number[];
  const now = Date.now();
  records.forEach((r) => {
    const raw = experimentTime(r).date;
    if (!raw) return;
    const t = new Date(`${raw}T00:00:00`).getTime();
    if (Number.isNaN(t)) return;
    const days = Math.floor((now - t) / 86_400_000);
    if (days < 0) return;
    const idx = weeks - 1 - Math.floor(days / 7);
    if (idx >= 0 && idx < weeks) buckets[idx] += 1;
  });
  return buckets;
}

/**
 * 置信度徽章：与「方案迭代」卡同口径 —— `payload.confidence` 是
 * `{level, reason}` 对象（不是数值），旧实现按数值 `*100` 渲染出「置信度 NaN%」。
 */
function ConfidenceBadge({ confidence }: { confidence?: unknown }) {
  const level = confidenceLevel(confidence);
  const meta = level === 'high'
    ? { label: '高置信', cls: 'border-primary/40 bg-accent text-accent-foreground' }
    : level === 'medium'
      ? { label: '中置信', cls: 'border-gold/60 bg-gold-muted text-gold' }
      : level === 'low'
        ? { label: '低置信', cls: 'border-border bg-muted text-muted-foreground' }
        : { label: '置信度未知', cls: 'border-border bg-muted text-muted-foreground' };
  return (
    <Badge variant="outline" className={meta.cls}>
      {meta.label}
    </Badge>
  );
}

export default function Home() {
  const [favorites, setFavorites] = useState<Favorite[]>([]);
  const [records, setRecords] = useState<ExperimentRecord[]>([]);
  const [plans, setPlans] = useState<Plan[]>([]);
  const [suggestions, setSuggestions] = useState<Suggestion[]>([]);
  const [recentSession, setRecentSession] = useState<AssistantSessionMeta | null>(null);
  const [online, setOnline] = useState<boolean | null>(null); // null=检测中
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    let cancelled = false;
    (async () => {
      try {
        // 先探测后端健康状态（静默，不弹 toast）
        await healthApi.check();
        if (cancelled) return;
        setOnline(true);
        void assistantApi.listSessions().then((sessions) => {
          if (!cancelled) setRecentSession(sessions[0] ?? null);
        }).catch(() => { /* 主助手未配置时仍保留对话入口 */ });
        const [fav, rec, pln, sug] = await Promise.allSettled([
          favoritesApi.list(),
          recordsApi.list(),
          iterateApi.listPlans(),
          iterateApi.listSuggestions(),
        ]);
        if (cancelled) return;
        if (fav.status === 'fulfilled' && Array.isArray(fav.value)) setFavorites(fav.value);
        if (rec.status === 'fulfilled' && Array.isArray(rec.value)) setRecords(rec.value);
        if (pln.status === 'fulfilled' && Array.isArray(pln.value)) setPlans(pln.value);
        if (sug.status === 'fulfilled' && Array.isArray(sug.value)) setSuggestions(sug.value);
      } catch (e) {
        if (!cancelled && e instanceof BackendUnavailableError) setOnline(false);
      } finally {
        if (!cancelled) setLoading(false);
      }
    })();
    return () => {
      cancelled = true;
    };
  }, []);

  // 最近 5 条实验记录（按实验时间倒序；v1.9.3：用 experiment_date 派生字段）
  const recentRecords = useMemo(
    () => [...records]
      .sort((a, b) => String(experimentTime(b).date).localeCompare(String(experimentTime(a).date)))
      .slice(0, 5),
    [records],
  );
  const runningCount = records.filter((record) => (record.progress ?? 'running') === 'running').length;
  const researchActions = [
    {
      icon: Bot,
      label: recentSession ? '继续最近会话' : '打开科研助手',
      detail: recentSession?.title || '核对文献证据，讨论实验进展',
      to: recentSession ? `/assistant?session_id=${encodeURIComponent(recentSession.session_id)}` : '/assistant',
    },
    { icon: BookOpen, label: '查找科研证据', detail: '查文献、正文与 SI、实验事件', to: '/knowledge' },
    {
      icon: FlaskConical,
      label: '查看实验进展',
      detail: runningCount > 0 ? `${runningCount} 条实验进行中` : '打开实验记录与时间线',
      to: runningCount > 0 ? '/records?progress=running' : '/records',
    },
  ];

  // 最新批次的建议（取 batch 最大的 2 条，按创建时间倒序）
  const latestSuggestions = useMemo(() => {
    if (suggestions.length === 0) return [];
    const latestBatch = suggestions.reduce(
      (max, s) => (String(s.batch) > String(max) ? s.batch : max),
      suggestions[0].batch,
    );
    return suggestions
      .filter((s) => s.batch === latestBatch)
      .sort((a, b) => String(b.created_at).localeCompare(String(a.created_at)))
      .slice(0, 2);
  }, [suggestions]);

  // 统计卡配置（v1.9.4 第 3 批：仪表化——真实趋势序列 + 环比，无数据则不画图不造数）
  const weekly = useMemo(() => weeklyCounts(records, 8), [records]);
  const weeklyDelta = (weekly[weekly.length - 1] ?? 0) - (weekly[weekly.length - 2] ?? 0);
  const batchBars = useMemo(() => {
    const byBatch = new Map<string, number>();
    suggestions.forEach((s) => {
      const k = String(s.batch ?? '');
      if (k) byBatch.set(k, (byBatch.get(k) ?? 0) + 1);
    });
    return [...byBatch.entries()].slice(-6);
  }, [suggestions]);

  const stats: KpiCardProps[] = [
    {
      label: '收藏数', value: favorites.length, icon: Star, to: '/mine',
      unit: '条', hint: '点击查看收藏夹',
    },
    {
      label: '实验记录数', value: records.length, icon: FlaskConical, to: '/records',
      unit: '条', series: weekly, trend: { text: '近 8 周', delta: weeklyDelta },
    },
    {
      label: '方案数', value: plans.length, icon: ClipboardList, to: '/iterate',
      unit: '个', hint: 'GraphRAG 方案迭代',
    },
    {
      label: '建议数', value: suggestions.length, icon: Lightbulb, to: '/iterate',
      unit: '条',
      bars: batchBars.length > 0
        ? { values: batchBars.map(([, v]) => v), labels: batchBars.map(([k]) => `批次 ${k}`) }
        : undefined,
      hint: batchBars.length === 0 ? '暂无批次数据' : undefined,
    },
  ];

  return (
    <div className="space-y-7">
      {/* 页头：标题 + 后端状态 */}
      <PageHeader
        title="科研工作台"
        accent
        actions={(
          <div className="flex items-center gap-4">
            <img
              src={membraneIllustration}
              alt=""
              width={360}
              height={240}
              decoding="async"
              className="hidden h-auto w-24 shrink-0 md:block xl:w-28"
            />
            <div className="flex items-center gap-2 rounded-full border border-border/70 bg-card px-3 py-1.5 text-xs">
              <span
                className={
                  online === null
                    ? 'h-2 w-2 animate-pulse rounded-full bg-muted-foreground'
                    : online
                      ? 'h-2 w-2 rounded-full bg-success'
                      : 'h-2 w-2 rounded-full bg-muted-foreground'
                }
              />
              <span className="text-muted-foreground">
                {online === null ? '检测中…' : online ? '后端已连接' : '后端未连接'}
              </span>
            </div>
          </div>
        )}
      />

      {/* 后端未连接时的优雅降级提示 */}
      {online === false && (
        <div className="rounded-xl border border-dashed border-gold/50 bg-gold-muted/40 px-5 py-4 text-sm text-muted-foreground">
          后端暂未连接。可在 <Link to="/settings?section=system" className="font-medium text-primary underline underline-offset-2">系统与诊断</Link> 查看连接状态。
        </div>
      )}

      <section aria-label="常用科研操作" className="grid gap-3 lg:grid-cols-3">
        {researchActions.map(({ icon: Icon, label, detail, to }) => (
          <Link
            key={label}
            to={to}
            className="group flex min-h-24 items-center gap-3 rounded-xl border border-border bg-card px-4 py-4 transition-colors hover:border-primary/50 hover:bg-primary/5 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
          >
            <span className="flex h-10 w-10 shrink-0 items-center justify-center rounded-lg bg-primary/10 text-primary">
              <Icon className="h-5 w-5" aria-hidden />
            </span>
            <span className="min-w-0 flex-1">
              <span className="block text-sm font-semibold text-foreground">{label}</span>
              <span className="mt-0.5 block truncate text-sm text-muted-foreground" title={detail}>{detail}</span>
            </span>
            <ArrowRight className="h-4 w-4 shrink-0 text-muted-foreground group-hover:text-primary" aria-hidden />
          </Link>
        ))}
      </section>

      <div className="grid gap-6 lg:grid-cols-2">
        {/* 最近实验记录 */}
        <Card>
          <CardHeader className="flex flex-row items-center justify-between">
            <CardTitle className="text-base">最近实验记录</CardTitle>
            <Link to="/records" className="flex items-center gap-1 text-xs text-primary hover:underline">
              全部 <ArrowRight className="h-3 w-3" />
            </Link>
          </CardHeader>
          <CardContent>
            {loading ? (
              <div className="space-y-2 py-2">
                {[0, 1, 2].map((i) => <Skeleton key={i} className="h-6 w-full" />)}
              </div>
            ) : recentRecords.length === 0 ? (
              <Empty className="border-0 p-6">
                <EmptyHeader>
                  <EmptyMedia variant="icon"><FlaskConical /></EmptyMedia>
                  <EmptyTitle className="text-sm">暂无实验记录</EmptyTitle>
                  <Link to="/records?new=1" className="text-sm text-primary hover:underline">新建实验记录</Link>
                </EmptyHeader>
              </Empty>
            ) : (
              <ul className="stagger divide-y divide-border/70">
                {recentRecords.map((r) => (
                  <li key={r.record_id}>
                    <Link
                      to={`/records?record_id=${encodeURIComponent(r.record_id)}`}
                      className="flex flex-wrap items-center gap-x-3 gap-y-1 rounded px-1 py-2.5 text-sm hover:bg-muted/60 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
                    >
                      <span className="flex-1 font-medium text-foreground">{r.experiment_no || r.record_id}</span>
                      <span className="text-xs text-muted-foreground">{progressMeta(r.progress).label}</span>
                      <span className="num-data text-xs text-muted-foreground" title={experimentTime(r).hint}>
                        {experimentTime(r).date}
                      </span>
                    </Link>
                  </li>
                ))}
              </ul>
            )}
          </CardContent>
        </Card>

        {/* 最新批次建议预览 */}
        <Card>
          <CardHeader className="flex flex-row items-center justify-between">
            <CardTitle className="text-base">最新建议</CardTitle>
            <Link to="/iterate" className="flex items-center gap-1 text-xs text-primary hover:underline">
              全部 <ArrowRight className="h-3 w-3" />
            </Link>
          </CardHeader>
          <CardContent>
            {loading ? (
              <div className="space-y-3 py-2">
                {[0, 1].map((i) => <Skeleton key={i} className="h-14 w-full" />)}
              </div>
            ) : latestSuggestions.length === 0 ? (
              <Empty className="border-0 p-6">
                <EmptyHeader>
                  <EmptyMedia variant="icon"><Lightbulb /></EmptyMedia>
                  <EmptyTitle className="text-sm">暂无建议</EmptyTitle>
                  <EmptyDescription className="text-xs">
                    在「方案迭代」跑一次 GraphRAG，建议会自动出现在这里
                  </EmptyDescription>
                </EmptyHeader>
              </Empty>
            ) : (
              <ul className="stagger space-y-3">
                {latestSuggestions.map((s) => (
                  <li
                    key={s.suggestion_id}
                    className="flex items-center justify-between rounded-xl border border-border/70 bg-muted/30 px-4 py-3 transition-colors hover:bg-muted/50"
                  >
                    <div>
                      <div className="text-sm font-medium text-foreground">{s.payload?.title}</div>
                      <div className="mt-0.5 text-xs text-muted-foreground">
                        批次 {s.batch} · {s.status}
                      </div>
                    </div>
                    <ConfidenceBadge confidence={s.payload?.confidence} />
                  </li>
                ))}
              </ul>
            )}
          </CardContent>
        </Card>
      </div>
      <section className="space-y-3" aria-labelledby="research-stats">
        <h2 id="research-stats" className="text-base font-semibold text-foreground">科研统计</h2>
        <div className="grid grid-cols-2 gap-4 lg:grid-cols-4">
          {stats.map((s) => <KpiCard key={s.label} {...s} loading={loading} />)}
        </div>
      </section>
    </div>
  );
}
