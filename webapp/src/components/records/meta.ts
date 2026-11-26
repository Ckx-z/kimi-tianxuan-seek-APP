/**
 * 实验记录共享展示常量（时间线 / 详情对话框 / 收藏详情内嵌列表共用）
 */
import type { RecordItem, RecordProgress } from './api';

/** conditions 九键中文名 */
export const CONDITION_LABELS: Record<string, string> = {
  solvent_1: '溶剂一',
  solvent_2: '溶剂二',
  eluent: '洗脱剂',
  modulator: '调制剂',
  catalyst: '催化剂',
  temperature_c: '温度（℃）',
  time_days: '时间（天）',
  vessel: '容器',
  addition_order: '加料顺序',
};

/** 结果徽章配置：成膜紫 / 部分金 / 失败灰 / 未定（草稿留空） */
export const OUTCOME_META: Record<string, { label: string; className: string }> = {
  film: { label: '成膜', className: 'bg-primary text-primary-foreground' },
  partial: { label: '部分成膜', className: 'bg-gold text-gold-foreground' },
  failed: { label: '失败', className: 'bg-muted text-muted-foreground' },
  '': { label: '未定', className: 'bg-muted text-muted-foreground' },
};

/**
 * 实验进展徽章配置（v2.2.0，与 status 独立的维度，三选一互斥）
 * 三色区分：进行中蓝（info）/ 已结束绿（success）/ XRD 已完成金（gold）
 */
export const PROGRESS_META: Record<string, { label: string; className: string }> = {
  running: { label: '实验进行中', className: 'bg-info text-info-foreground' },
  finished: { label: '实验结束', className: 'bg-success text-success-foreground' },
  xrd_done: { label: 'XRD 已完成', className: 'bg-gold text-gold-foreground' },
};

/** 进展徽章取值（缺字段/未知取值回落默认「实验进行中」，与后端旧数据兼容一致） */
export function progressMeta(progress?: string | null): { label: string; className: string } {
  return PROGRESS_META[String(progress ?? '')] ?? PROGRESS_META.running;
}

/** 进展下拉/单选项（筛选「全部」与表单三选一共用） */
export const PROGRESS_OPTIONS: { value: RecordProgress; label: string }[] = [
  { value: 'running', label: '实验进行中' },
  { value: 'finished', label: '实验结束' },
  { value: 'xrd_done', label: 'XRD 已完成' },
];

/** 实验结果取值（与后端 VALID_OUTCOMES 同源） */
export type RecordOutcome = 'film' | 'partial' | 'failed';

/** 实验结果三选（成膜 / 部分成膜 / 失败；进行中整组禁用不可选） */
export const OUTCOME_OPTIONS: { value: RecordOutcome; label: string }[] = [
  { value: 'film', label: '成膜' },
  { value: 'partial', label: '部分成膜' },
  { value: 'failed', label: '失败' },
];

/**
 * v2.2.0.1 表单联动「进行中不记结果」：实验进展为「实验进行中」时，
 * 实验结果不可选（选择器整组禁用、提交空串 ""）。
 * 口径与后端 store.RUNNING_PROGRESS / EMPTY_OUTCOME 一致。
 */
export function outcomeDisabled(progress?: string | null): boolean {
  return String(progress ?? '') === 'running';
}

/** 结果选择器禁用（进展=实验进行中）时的常驻中文说明 */
export const OUTCOME_RUNNING_HINT =
  '实验进行中不填实验结果；改为「实验结束」或「XRD 已完成」后即可选择。';

/** 结果取值中文名（空值显示「未定」，与 OUTCOME_META 一致） */
export function outcomeLabel(value?: string | null): string {
  const key = String(value ?? '');
  return OUTCOME_META[key]?.label ?? (key || '未定');
}

/** 编辑既有记录时：原结果会在保存后被清空（不静默丢数据，必须显式提示） */
export function outcomeClearHint(stored: string): string {
  return `该记录原有实验结果「${outcomeLabel(stored)}」；进展为「实验进行中」，保存后结果会被清空（进行中的实验不记结果）。`;
}

/** 编辑既有记录时：本次已选的结果不会被保存（切换进展后的即时提示） */
export function outcomeDiscardHint(pending: string): string {
  return `已选择的实验结果「${outcomeLabel(pending)}」不会被保存——进行中的实验不记结果。`;
}

/** 进展筛选「全部」哨兵值（shadcn Select 不接受空串 value） */
export const PROGRESS_FILTER_ALL = '__all__';

/** 单体对显示名 */
export function pairLabel(rec: Pick<RecordItem, 'aldehyde' | 'amine'>): string {
  const ald = rec.aldehyde?.name || rec.aldehyde?.smiles?.slice(0, 16) || '未知醛';
  const amine = rec.amine?.name || rec.amine?.smiles?.slice(0, 16) || '未知胺';
  return `${ald} + ${amine}`;
}

/**
 * 实验时间（v1.9.3 问题 5）：统一取 `experiment_date`（实验过程时间线第一个
 * 时间点），接口未返回该派生字段时回退 `date`（录入日期）。
 *
 * 参数用宽松结构（unknown 取值 + String 归一），以便同时适配
 * `RecordItem`（components/records/api）与 `ExperimentRecord`（@/types）。
 */
export function experimentTime(rec: {
  experiment_date?: unknown;
  date?: unknown;
  date_source?: unknown;
}): { date: string; isFallback: boolean; hint: string } {
  const exp = String(rec.experiment_date ?? '').trim();
  const created = String(rec.date ?? '').trim();
  const date = exp || created || '—';
  const isFallback = !exp || rec.date_source === 'created';
  return {
    date,
    isFallback,
    hint: isFallback
      ? '时间线无可解析时间点，显示录入日期'
      : '实验过程时间线首个时间点',
  };
}
