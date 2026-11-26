/**
 * 实验记录时间线
 * - 记录卡列表：日期/单体对/结果徽章（成膜紫/部分金/失败灰）/实验进展徽章/
 *   编号/条件摘要
 * - 预测快照 vs 实际结果对比（有 prediction_snapshot 时）
 * - 每卡操作：草稿「继续编辑」；正式记录「编辑」（全字段整体修改）；
 *   「放大」共享详情 Dialog（内含编辑入口）；「删除」AlertDialog 确认后 DELETE
 * - 顶部：刷新、记录数、收藏和实验进展筛选
 *   （全部/实验进行中/实验结束/XRD 已完成，经后端 progress 参数筛选）
 */
import { useEffect, useState } from 'react';
import { useSearchParams } from 'react-router';
import { toast } from 'sonner';
import { Loader2, Maximize2, FileDown, Pencil, RefreshCw, Trash2 } from 'lucide-react';
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from '@/components/ui/alert-dialog';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { Label } from '@/components/ui/label';
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select';
import RecordDetailDialog from './RecordDetailDialog';
import RecordEditDialog from './RecordEditDialog';
import RecordLinks from './RecordLinks';
import {
  CONDITION_LABELS,
  OUTCOME_META,
  PROGRESS_FILTER_ALL,
  PROGRESS_OPTIONS,
  experimentTime,
  pairLabel,
  progressMeta,
} from './meta';
import { oodInfo } from '@/lib/format';

/** 时间轴节点配色（与 OUTCOME_META 同语义：成膜实心主色 / 部分成膜金色 / 失败中性） */
const OUTCOME_DOT: Record<string, string> = {
  film: 'border-primary bg-primary',
  partial: 'border-gold bg-gold',
  failed: 'border-muted-foreground/70 bg-muted-foreground/70',
  '': 'border-muted-foreground/40 bg-background',
};
import { deleteRecord, exportRecordWord, getRecord, type FavoriteItem, type RecordItem } from './api';

const ALL_FAVORITES = '__all_favorites__';

/** 条件摘要：拼接非空条件键值 */
function conditionsSummary(rec: RecordItem): string {
  const parts = Object.entries(rec.conditions || {})
    .filter(([, v]) => v !== '' && v != null)
    .map(([k, v]) => `${CONDITION_LABELS[k] ?? k}：${String(v)}`);
  return parts.length > 0 ? parts.join('；') : '未填写条件';
}

/** 预测快照 vs 实际结果 对比块 */
function PredictionCompare({ rec }: { rec: RecordItem }) {
  const snap = rec.prediction_snapshot;
  if (!snap || snap.score == null) return null;
  const outcomeLabel = OUTCOME_META[rec.outcome]?.label ?? rec.outcome;
  // 简单一致性判断：高分+成膜 / 低分+失败 视为一致
  const score = Number(snap.score);
  const consistent =
    (score >= 0.5 && rec.outcome === 'film') || (score < 0.5 && rec.outcome === 'failed');
  const oodLabel = oodInfo(rec.prediction_snapshot?.ood).label;
  return (
    <div className="mt-2 rounded-lg border border-gold/50 bg-gold-muted px-3 py-2 text-xs">
      <span className="font-medium">预测快照：</span>
      评分 {score.toFixed(3)}
      {snap.std != null && `（±${Number(snap.std).toFixed(3)}）`}
      {oodLabel ? `｜OOD：${oodLabel}` : ''}
      <span className="mx-1.5">→</span>
      <span className="font-medium">实际：</span>
      {outcomeLabel}
      <span className={consistent ? 'ml-1.5 text-primary' : 'ml-1.5 text-muted-foreground'}>
        {consistent ? '✓ 与预测一致' : '· 与预测存在偏差'}
      </span>
    </div>
  );
}

export interface RecordTimelineProps {
  records: RecordItem[];
  loading: boolean;
  /** 后端不可用（降级提示） */
  backendDown: boolean;
  favorites: FavoriteItem[];
  favoriteFilter: string;
  onFavoriteFilterChange: (id: string) => void;
  /** 实验进展筛选（受控）：全部 / 实验进行中 / 实验结束 / XRD 已完成 */
  progressFilter: string;
  onProgressFilterChange: (value: string) => void;
  /** 刷新列表 */
  onRefresh: () => void;
}

export default function RecordTimeline({
  records,
  loading,
  backendDown,
  favorites,
  favoriteFilter,
  onFavoriteFilterChange,
  progressFilter,
  onProgressFilterChange,
  onRefresh,
}: RecordTimelineProps) {
  /** 放大详情的记录 */
  const [detailRec, setDetailRec] = useState<RecordItem | null>(null);
  const [params, setParams] = useSearchParams();
  const targetRecordId = params.get('record_id')?.trim();
  /** 编辑中的记录（草稿继续编辑 / 正式记录整体修改共用 RecordEditDialog） */
  const [editingRec, setEditingRec] = useState<RecordItem | null>(null);
  /** 待删除确认的记录 */
  const [deletingRec, setDeletingRec] = useState<RecordItem | null>(null);
  const [deleting, setDeleting] = useState(false);
  /** Word 导出中的记录 id（下载中态） */
  const [exportingId, setExportingId] = useState<string | null>(null);

  useEffect(() => {
    setDetailRec(null);
    if (!targetRecordId) return;
    let active = true;
    void getRecord(targetRecordId).then((record) => {
      if (active) setDetailRec(record);
    }).catch(() => { /* 请求层显示错误 */ });
    return () => { active = false; };
  }, [targetRecordId]);

  const closeDetail = () => {
    setDetailRec(null);
    if (!targetRecordId) return;
    const next = new URLSearchParams(params);
    next.delete('record_id');
    setParams(next, { replace: true });
  };

  /** 导出 Word（失败提示由 api 封装弹出） */
  const handleExport = async (rec: RecordItem) => {
    setExportingId(rec.record_id);
    try {
      await exportRecordWord(rec);
    } catch {
      // 错误提示已由 api 封装弹出
    } finally {
      setExportingId(null);
    }
  };

  /** 确认删除 */
  const handleDelete = async () => {
    if (!deletingRec) return;
    setDeleting(true);
    try {
      await deleteRecord(deletingRec.record_id);
      toast.success(`记录 ${deletingRec.experiment_no} 已删除`);
      setDeletingRec(null);
      onRefresh();
    } catch {
      // 错误提示已由 api 封装弹出
    } finally {
      setDeleting(false);
    }
  };

  /** 从详情对话框进入编辑：先关详情，编辑保存后统一刷新 */
  const handleEditFromDetail = (rec: RecordItem) => {
    closeDetail();
    setEditingRec(rec);
  };

  return (
    <div className="space-y-4">
      {/* 顶部工具栏：标题 / 记录数 / 过滤开关 / 刷新 */}
      <div className="flex flex-wrap items-center gap-3">
        <h2 className="text-lg font-semibold text-foreground">记录时间线</h2>
        <Badge variant="secondary">{records.length} 条记录</Badge>
        <div className="ml-auto flex flex-wrap items-center gap-3">
          {/* 实验进展筛选（服务端筛选：/api/records?progress=...） */}
          <div className="flex items-center gap-2">
            <Label htmlFor="progress-filter" className="text-sm text-muted-foreground">
              实验进展
            </Label>
            <Select value={progressFilter} onValueChange={onProgressFilterChange}>
              <SelectTrigger id="progress-filter" className="h-8 w-[136px] text-sm">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value={PROGRESS_FILTER_ALL}>全部</SelectItem>
                {PROGRESS_OPTIONS.map((opt) => (
                  <SelectItem key={opt.value} value={opt.value}>
                    {opt.label}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>
          <div className="flex items-center gap-2">
            <Label htmlFor="favorite-filter" className="text-sm text-muted-foreground">收藏</Label>
            <Select value={favoriteFilter || ALL_FAVORITES} onValueChange={(id) => onFavoriteFilterChange(id === ALL_FAVORITES ? '' : id)}>
              <SelectTrigger id="favorite-filter" className="h-8 w-40 max-w-full text-sm">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value={ALL_FAVORITES}>全部收藏</SelectItem>
                {favorites.map((favorite) => (
                  <SelectItem key={favorite.id} value={favorite.id}>{pairLabel(favorite)}</SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>
          <Button variant="outline" size="sm" onClick={onRefresh} disabled={loading}>
            {loading ? <Loader2 className="mr-1.5 h-4 w-4 animate-spin" /> : <RefreshCw className="mr-1.5 h-4 w-4" />}
            刷新
          </Button>
        </div>
      </div>

      {/* 后端未连接降级提示（不白屏） */}
      {backendDown && (
        <div className="rounded-xl border border-dashed border-gold/50 bg-gold-muted p-8 text-center text-sm text-muted-foreground">
          后端暂未连接。请点击「刷新」重试。
        </div>
      )}

      {/* 加载态 */}
      {!backendDown && loading && (
        <div className="flex items-center justify-center rounded-xl border border-border bg-card p-12 text-muted-foreground">
          <Loader2 className="mr-2 h-5 w-5 animate-spin" /> 加载中……
        </div>
      )}

      {/* 空态 */}
      {!backendDown && !loading && records.length === 0 && (
        <div className="rounded-xl border border-dashed border-border bg-card p-12 text-center text-muted-foreground">
          {favoriteFilter || progressFilter !== PROGRESS_FILTER_ALL ? '没有符合筛选条件的实验记录' : '还没有实验记录。可在上方新建。'}
        </div>
      )}

      {/* 记录时间轴（竖向：结果色节点 + 连接线 + 时间前置；内容与操作不变） */}
      {!backendDown && !loading && records.length > 0 && (
        <ol className="relative ml-2 space-y-3 border-l border-border pl-6">
          {[...records].reverse().map((rec) => {
            const meta = OUTCOME_META[rec.outcome] ?? OUTCOME_META.failed;
            const isDraft = rec.status === 'draft';
            const dotCls = isDraft
              ? 'border-gold bg-card'
              : OUTCOME_DOT[rec.outcome] ?? OUTCOME_DOT.failed;
            return (
              <li key={rec.record_id} className="relative">
                {/* 时间轴节点（结果色 + 页面底描边，避免与连接线糊在一起） */}
                <span
                  aria-hidden
                  className={`absolute -left-[32px] top-3.5 h-3.5 w-3.5 rounded-full border-2 ring-2 ring-background ${dotCls}`}
                />
                <div
                  className={
                    isDraft
                      ? 'rounded-xl border border-dashed border-gold/60 bg-card p-[var(--density-card-p)]'
                      : 'rounded-xl border border-border bg-card p-[var(--density-card-p)] transition-colors hover:border-border/80'
                  }
                >
                  {/* 第一行：时间 + 操作 */}
                  <div className="flex flex-wrap items-center gap-2">
                    <span
                      className="font-mono text-sm font-medium tabular-nums text-foreground"
                      title={experimentTime(rec).hint}
                    >
                      {experimentTime(rec).date}
                    </span>
                    {experimentTime(rec).isFallback && (
                      <span className="rounded border border-border px-1 text-[10px] text-muted-foreground">
                        录入日期
                      </span>
                    )}
                    <div className="ml-auto flex gap-1">
                      {isDraft ? (
                        <Button variant="ghost" size="sm" onClick={() => setEditingRec(rec)}>
                          <Pencil className="mr-1 h-3.5 w-3.5" /> 继续编辑
                        </Button>
                      ) : (
                        <Button variant="ghost" size="sm" onClick={() => setEditingRec(rec)}>
                          <Pencil className="mr-1 h-3.5 w-3.5" /> 编辑
                        </Button>
                      )}
                      <Button variant="ghost" size="sm" onClick={() => setDetailRec(rec)}>
                        <Maximize2 className="mr-1 h-3.5 w-3.5" /> 放大
                      </Button>
                      <Button
                        variant="ghost"
                        size="sm"
                        title="导出 Word"
                        disabled={exportingId === rec.record_id}
                        onClick={() => void handleExport(rec)}
                      >
                        {exportingId === rec.record_id ? (
                          <Loader2 className="h-3.5 w-3.5 animate-spin" />
                        ) : (
                          <FileDown className="h-3.5 w-3.5" />
                        )}
                      </Button>
                      <Button
                        variant="ghost"
                        size="sm"
                        className="text-destructive hover:text-destructive"
                        onClick={() => setDeletingRec(rec)}
                      >
                        <Trash2 className="mr-1 h-3.5 w-3.5" /> 删除
                      </Button>
                    </div>
                  </div>
                  {/* 第二行：单体对 + 结果徽章 + 实验进展徽章 + 编号 */}
                  <div className="mt-1 flex flex-wrap items-center gap-2">
                    <span className="font-medium text-foreground">{pairLabel(rec)}</span>
                    <Badge className={meta.className}>{meta.label}</Badge>
                    <Badge
                      className={progressMeta(rec.progress).className}
                      title="实验进展"
                    >
                      {progressMeta(rec.progress).label}
                    </Badge>
                    {isDraft && (
                      <Badge variant="outline" className="border-gold/60 text-gold-foreground">
                        草稿
                      </Badge>
                    )}
                    <span className="text-xs text-muted-foreground">
                      编号 {rec.experiment_no || '（未填写）'}
                    </span>
                  </div>
                  <p className="mt-2 line-clamp-2 text-sm text-muted-foreground">{conditionsSummary(rec)}</p>
                  {/* 讨论关联 chip（v2.2.0.2）：老记录无这些字段 ⇒ 整块不渲染 */}
                  <RecordLinks rec={rec} variant="card" />
                  <PredictionCompare rec={rec} />
                </div>
              </li>
            );
          })}
        </ol>
      )}

      {/* 放大详情 Dialog（共享组件，内含「编辑」入口） */}
      <RecordDetailDialog
        rec={detailRec}
        onClose={closeDetail}
        onChanged={(updated) => {
          setDetailRec(updated);
          onRefresh();
        }}
        onEdit={handleEditFromDetail}
      />

      {/* 编辑 Dialog：草稿继续编辑 / 正式记录整体修改（按 rec.status 自动选模式） */}
      {editingRec && (
        <RecordEditDialog
          rec={editingRec}
          onClose={() => setEditingRec(null)}
          onSaved={onRefresh}
        />
      )}

      {/* 删除确认 AlertDialog */}
      <AlertDialog open={deletingRec !== null} onOpenChange={(open) => !open && setDeletingRec(null)}>
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>确认删除该实验记录？</AlertDialogTitle>
            <AlertDialogDescription>
              将删除编号「{deletingRec?.experiment_no}」（{deletingRec?.record_id}）的记录，此操作不可恢复。
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel disabled={deleting}>取消</AlertDialogCancel>
            <AlertDialogAction onClick={handleDelete} disabled={deleting}>
              {deleting ? <Loader2 className="mr-1.5 h-4 w-4 animate-spin" /> : null}
              确认删除
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </div>
  );
}
