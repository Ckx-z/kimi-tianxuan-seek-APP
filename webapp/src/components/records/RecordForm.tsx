/**
 * 实验记录录入表单（左栏 2/5）
 * - 关联收藏下拉 / 游离记录开关（开后显示醛/胺 SMILES 输入）
 * - 实验编号必填拦截；conditions 九键；结果三选；机械强度/操作人/备注
 * - 保存成功提示含「重复编号警告」（响应带 duplicate_experiment_no 时金色警示）
 */
import { useState } from 'react';
import { toast } from 'sonner';
import { Loader2, Save } from 'lucide-react';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { Label } from '@/components/ui/label';
import { RadioGroup, RadioGroupItem } from '@/components/ui/radio-group';
import {
  Select,
  SelectContent,
  SelectGroup,
  SelectItem,
  SelectLabel,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select';
import { Switch } from '@/components/ui/switch';
import { Textarea } from '@/components/ui/textarea';
import { createRecord, type FavoriteItem, type FolderItem, type RecordProgress } from './api';
import { OUTCOME_OPTIONS, OUTCOME_RUNNING_HINT, outcomeDisabled, PROGRESS_OPTIONS } from './meta';

/** conditions 九键（与后端契约一致） */
const CONDITION_FIELDS: { key: string; label: string; placeholder: string }[] = [
  { key: 'solvent_1', label: '溶剂一', placeholder: '如 均三甲苯' },
  { key: 'solvent_2', label: '溶剂二', placeholder: '如 二氧六环' },
  { key: 'eluent', label: '洗脱剂', placeholder: '如 丙酮' },
  { key: 'modulator', label: '调制剂', placeholder: '如 苯胺' },
  { key: 'catalyst', label: '催化剂', placeholder: '如 6M 醋酸' },
  { key: 'temperature_c', label: '温度（℃）', placeholder: '如 120' },
  { key: 'time_days', label: '时间（天）', placeholder: '如 3' },
  { key: 'vessel', label: '容器', placeholder: '如 Pyrex 管' },
  { key: 'addition_order', label: '加料顺序', placeholder: '如 先醛后胺' },
];

/** 空表单初始值 */
const EMPTY_CONDITIONS: Record<string, string> = Object.fromEntries(
  CONDITION_FIELDS.map((f) => [f.key, '']),
);

export interface RecordFormProps {
  favorites: FavoriteItem[];
  /** 收藏夹列表（关联选择器按夹分组展示；空数组则不分组） */
  folders?: FolderItem[];
  /** 当前选中的收藏 id（受控，切换收藏需清空表单） */
  favoriteId: string;
  onFavoriteChange: (id: string) => void;
  /** 保存成功后的回调（用于刷新时间线） */
  onSaved: () => void;
}

/** 收藏下拉标签：醛名 + 胺名（缺名回退 SMILES 截断）；带 DFT 快照的标注「含DFT数据」 */
function favoriteLabel(fav: FavoriteItem): string {
  const ald = fav.aldehyde?.name || fav.aldehyde?.smiles?.slice(0, 18) || '未知醛';
  const amine = fav.amine?.name || fav.amine?.smiles?.slice(0, 18) || '未知胺';
  const base = `${ald} + ${amine}`;
  return fav.dft_snapshot ? `${base}（含DFT数据）` : base;
}

export default function RecordForm({ favorites, folders = [], favoriteId, onFavoriteChange, onSaved }: RecordFormProps) {
  // 游离记录开关：开后不关联收藏，需手填醛/胺 SMILES
  const [freeMode, setFreeMode] = useState(false);
  const [aldehydeSmiles, setAldehydeSmiles] = useState('');
  const [amineSmiles, setAmineSmiles] = useState('');
  const [experimentNo, setExperimentNo] = useState('');
  const [conditions, setConditions] = useState<Record<string, string>>(EMPTY_CONDITIONS);
  const [outcome, setOutcome] = useState<'film' | 'partial' | 'failed'>('film');
  /** 实验进展（v2.2.0，三选一互斥，默认「实验进行中」） */
  const [progress, setProgress] = useState<RecordProgress>('running');
  /**
   * v2.2.0.1 联动：进展为「实验进行中」时不填结果 —— 选择器整组禁用，
   * 提交时 outcome 为空串；切换回「实验结束 / XRD 已完成」后恢复可选
   * （已选的取值保留在 state 里，切回来即恢复，不用重选）。
   */
  const outcomeLocked = outcomeDisabled(progress);
  const [strength, setStrength] = useState('');
  const [operator, setOperator] = useState('');
  const [notes, setNotes] = useState('');
  const [selfSummary, setSelfSummary] = useState('');
  const [mistakes, setMistakes] = useState('');
  const [saving, setSaving] = useState<'draft' | 'final' | null>(null);
  /** 编号为空的前端拦截提示 */
  const [noError, setNoError] = useState(false);

  /** 清空表单（切换收藏或保存成功后调用） */
  const resetForm = () => {
    setExperimentNo('');
    setConditions(EMPTY_CONDITIONS);
    setOutcome('film');
    setProgress('running');
    setStrength('');
    setOperator('');
    setNotes('');
    setSelfSummary('');
    setMistakes('');
    setNoError(false);
  };

  /** 切换收藏：清空表单 */
  const handleFavoriteChange = (id: string) => {
    onFavoriteChange(id);
    resetForm();
  };

  /** 切换游离模式：清空关联与 SMILES */
  const handleFreeModeChange = (on: boolean) => {
    setFreeMode(on);
    setAldehydeSmiles('');
    setAmineSmiles('');
    if (on) onFavoriteChange('');
    resetForm();
  };

  const setCond = (key: string, value: string) =>
    setConditions((prev) => ({ ...prev, [key]: value }));

  /** 提交保存；draft=true 走草稿暂存（宽松校验，编号可留空） */
  const handleSubmit = async (draft: boolean) => {
    // 实验编号必填拦截（仅正式保存）
    if (!draft && !experimentNo.trim()) {
      setNoError(true);
      toast.error('请填写实验编号（必填）');
      return;
    }
    if (!freeMode && !favoriteId) {
      toast.error('请选择关联收藏，或开启「游离记录」并填写醛/胺 SMILES');
      return;
    }
    if (!draft && freeMode && (!aldehydeSmiles.trim() || !amineSmiles.trim())) {
      toast.error('游离记录需填写醛单体与胺单体 SMILES');
      return;
    }
    setSaving(draft ? 'draft' : 'final');
    try {
      const rec = await createRecord({
        favorite_id: freeMode ? null : favoriteId,
        aldehyde_smiles: freeMode ? aldehydeSmiles.trim() : '',
        amine_smiles: freeMode ? amineSmiles.trim() : '',
        conditions,
        // v2.2.0.1：进行中的实验不记结果 → 提交空串（后端也按 running 归一兜底）
        outcome: outcomeLocked ? '' : draft && !outcome ? '' : outcome,
        strength: strength.trim(),
        notes: notes.trim(),
        operator: operator.trim(),
        experiment_no: experimentNo.trim(),
        status: draft ? 'draft' : 'final',
        progress,
        self_summary: selfSummary.trim(),
        mistakes: mistakes.trim(),
      });
      if (draft) {
        toast.success('草稿已暂存，可在右侧时间线继续编辑');
      } else if (rec.duplicate_experiment_no) {
        // 重复编号警告：金色警示（后端不落盘拦截，仅提示）
        toast.warning(`已保存，但注意：该收藏下实验编号「${rec.experiment_no}」已存在（重复编号警告）`, {
          duration: 8000,
        });
      } else {
        toast.success(`实验记录已保存（编号 ${rec.experiment_no}）`);
      }
      resetForm();
      onSaved();
    } catch {
      // 错误提示已由 api 封装弹出
    } finally {
      setSaving(null);
    }
  };

  return (
    <div className="space-y-4 rounded-xl border border-border bg-card p-5">
      <h2 className="text-lg font-semibold text-foreground">录入实验记录</h2>

      {/* 游离记录开关 */}
      <div className="flex items-center justify-between rounded-lg border border-border bg-background px-3 py-2">
        <Label htmlFor="free-mode" className="text-sm text-muted-foreground">
          游离记录（不关联收藏）
        </Label>
        <Switch id="free-mode" checked={freeMode} onCheckedChange={handleFreeModeChange} />
      </div>

      {/* 关联收藏下拉 / 游离 SMILES 输入 */}
      {!freeMode ? (
        <div className="space-y-1.5">
          <Label>关联收藏</Label>
          <Select value={favoriteId} onValueChange={handleFavoriteChange}>
            <SelectTrigger>
              <SelectValue placeholder="选择收藏的醛/胺单体对" />
            </SelectTrigger>
            <SelectContent>
              {favorites.length === 0 && (
                <div className="px-3 py-2 text-sm text-muted-foreground">暂无收藏，可开启游离记录</div>
              )}
              {(() => {
                // 按收藏夹分组展示（folder_id 无效/缺失的归入「未分组」兜底）
                const knownIds = new Set(folders.map((f) => f.id));
                const grouped = new Map<string, FavoriteItem[]>();
                for (const fav of favorites) {
                  const key = fav.folder_id && knownIds.has(fav.folder_id) ? fav.folder_id : '__other__';
                  grouped.set(key, [...(grouped.get(key) ?? []), fav]);
                }
                const renderItems = (items: FavoriteItem[]) =>
                  items.map((fav) => (
                    <SelectItem key={fav.id} value={fav.id}>
                      {favoriteLabel(fav)}
                    </SelectItem>
                  ));
                return (
                  <>
                    {folders.map((folder) => {
                      const items = grouped.get(folder.id) ?? [];
                      if (items.length === 0) return null;
                      return (
                        <SelectGroup key={folder.id}>
                          <SelectLabel>{folder.name}</SelectLabel>
                          {renderItems(items)}
                        </SelectGroup>
                      );
                    })}
                    {(grouped.get('__other__') ?? []).length > 0 && (
                      <SelectGroup>
                        <SelectLabel>未分组</SelectLabel>
                        {renderItems(grouped.get('__other__') ?? [])}
                      </SelectGroup>
                    )}
                  </>
                );
              })()}
            </SelectContent>
          </Select>
        </div>
      ) : (
        <div className="grid grid-cols-1 gap-3">
          <div className="space-y-1.5">
            <Label>醛单体 SMILES</Label>
            <Input
              value={aldehydeSmiles}
              onChange={(e) => setAldehydeSmiles(e.target.value)}
              placeholder="如 O=CC=O"
            />
          </div>
          <div className="space-y-1.5">
            <Label>胺单体 SMILES</Label>
            <Input
              value={amineSmiles}
              onChange={(e) => setAmineSmiles(e.target.value)}
              placeholder="如 Nc1ccccc1"
            />
          </div>
        </div>
      )}

      {/* 实验编号（必填） */}
      <div className="space-y-1.5">
        <Label>
          实验编号 <span className="text-destructive">*</span>
        </Label>
        <Input
          value={experimentNo}
          onChange={(e) => {
            setExperimentNo(e.target.value);
            if (e.target.value.trim()) setNoError(false);
          }}
          placeholder="如 A5、G2-3"
          className={noError ? 'border-destructive' : ''}
        />
        {noError && <p className="text-xs text-destructive">实验编号为必填项</p>}
      </div>

      {/* 反应条件九键 */}
      <div className="space-y-2">
        <Label className="text-muted-foreground">反应条件</Label>
        <div className="grid grid-cols-2 gap-3">
          {CONDITION_FIELDS.map((f) => (
            <div key={f.key} className="space-y-1">
              <Label className="text-xs text-muted-foreground">{f.label}</Label>
              <Input
                value={conditions[f.key]}
                onChange={(e) => setCond(f.key, e.target.value)}
                placeholder={f.placeholder}
              />
            </div>
          ))}
        </div>
      </div>

      {/* 结果三选（v2.2.0.1：进展为「实验进行中」时整组禁用、不提交结果） */}
      <div className="space-y-1.5">
        <Label>实验结果{outcomeLocked ? '（实验进行中，不可填）' : ''}</Label>
        <RadioGroup
          value={outcomeLocked ? '' : outcome}
          onValueChange={(v) => setOutcome(v as 'film' | 'partial' | 'failed')}
          disabled={outcomeLocked}
          className={outcomeLocked ? 'flex flex-wrap gap-4 opacity-60' : 'flex flex-wrap gap-4'}
        >
          {OUTCOME_OPTIONS.map((opt) => (
            <div key={opt.value} className="flex items-center gap-1.5">
              <RadioGroupItem
                value={opt.value}
                id={`outcome-${opt.value}`}
                disabled={outcomeLocked}
              />
              <Label htmlFor={`outcome-${opt.value}`} className="font-normal">
                {opt.label}
              </Label>
            </div>
          ))}
        </RadioGroup>
        {outcomeLocked ? (
          <p className="text-xs text-muted-foreground">— {OUTCOME_RUNNING_HINT}</p>
        ) : null}
      </div>

      {/* 实验进展三选一（与实验结果独立维度，默认「实验进行中」） */}
      <div className="space-y-1.5">
        <Label>实验进展</Label>
        <RadioGroup
          value={progress}
          onValueChange={(v) => setProgress(v as RecordProgress)}
          className="flex flex-wrap gap-4"
        >
          {PROGRESS_OPTIONS.map((opt) => (
            <div key={opt.value} className="flex items-center gap-1.5">
              <RadioGroupItem value={opt.value} id={`progress-${opt.value}`} />
              <Label htmlFor={`progress-${opt.value}`} className="font-normal">
                {opt.label}
              </Label>
            </div>
          ))}
        </RadioGroup>
      </div>

      {/* 机械强度 / 操作人 */}
      <div className="grid grid-cols-2 gap-3">
        <div className="space-y-1.5">
          <Label>机械强度</Label>
          <Input value={strength} onChange={(e) => setStrength(e.target.value)} placeholder="如 柔韧可弯折" />
        </div>
        <div className="space-y-1.5">
          <Label>操作人</Label>
          <Input value={operator} onChange={(e) => setOperator(e.target.value)} placeholder="如 张三" />
        </div>
      </div>

      {/* 备注 */}
      <div className="space-y-1.5">
        <Label>备注</Label>
        <Textarea
          value={notes}
          onChange={(e) => setNotes(e.target.value)}
          placeholder="其他观察、异常情况……"
          rows={3}
        />
      </div>

      {/* 自我总结（草稿也可填） */}
      <div className="space-y-1.5">
        <Label>自我总结</Label>
        <Textarea
          value={selfSummary}
          onChange={(e) => setSelfSummary(e.target.value)}
          placeholder="本次实验的收获、结论与体会……"
          rows={3}
        />
      </div>

      {/* 我认为的失误（草稿也可填） */}
      <div className="space-y-1.5">
        <Label>我认为的失误</Label>
        <Textarea
          value={mistakes}
          onChange={(e) => setMistakes(e.target.value)}
          placeholder="本次操作中认为存在的失误、可能的根因……"
          rows={3}
        />
      </div>

      {/* 保存按钮：正式保存（完整校验）+ 草稿暂存（宽松校验） */}
      <div className="flex gap-3">
        <Button onClick={() => void handleSubmit(false)} disabled={saving !== null} className="flex-1">
          {saving === 'final' ? <Loader2 className="mr-2 h-4 w-4 animate-spin" /> : <Save className="mr-2 h-4 w-4" />}
          保存记录
        </Button>
        <Button
          variant="outline"
          onClick={() => void handleSubmit(true)}
          disabled={saving !== null}
          className="flex-1"
        >
          {saving === 'draft' ? <Loader2 className="mr-2 h-4 w-4 animate-spin" /> : <Save className="mr-2 h-4 w-4" />}
          暂时保存为草稿
        </Button>
      </div>
    </div>
  );
}
