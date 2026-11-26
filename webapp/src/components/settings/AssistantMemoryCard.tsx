import { useCallback, useEffect, useState } from 'react';
import { Brain, Eye, Loader2, Trash2 } from 'lucide-react';
import { toast } from 'sonner';
import { AlertDialog, AlertDialogAction, AlertDialogCancel, AlertDialogContent, AlertDialogDescription, AlertDialogFooter, AlertDialogHeader, AlertDialogTitle } from '@/components/ui/alert-dialog';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card';
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from '@/components/ui/dialog';
import { Skeleton } from '@/components/ui/skeleton';
import { Switch } from '@/components/ui/switch';
import { Textarea } from '@/components/ui/textarea';
import { clearAssistantMemory, deletePairMemory, fetchAssistantMemory, fetchPairMemories, fetchSkills, setSkillEnabled, updateAssistantMemory, type AssistantMemoryInfo, type AssistantSkill, type PairMemoryMeta } from './api';

/** 助手记忆卡：编译/注入开关 + 查看编辑 + 清空 */
export function AssistantMemoryCard({ offline }: { offline: boolean }) {
  const [info, setInfo] = useState<AssistantMemoryInfo | null>(null);
  const [loading, setLoading] = useState(true);
  const [toggling, setToggling] = useState(false);
  const [viewOpen, setViewOpen] = useState(false);
  const [draft, setDraft] = useState('');
  const [savingContent, setSavingContent] = useState(false);
  const [clearOpen, setClearOpen] = useState(false);
  const [clearing, setClearing] = useState(false);
  // v1.6.0 P2：按单体组记忆 + 技能
  const [pairMems, setPairMems] = useState<PairMemoryMeta[]>([]);
  const [skills, setSkills] = useState<AssistantSkill[]>([]);
  const [skillBusy, setSkillBusy] = useState<string | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      setInfo(await fetchAssistantMemory());
      setPairMems((await fetchPairMemories()).memories ?? []);
      setSkills((await fetchSkills()).skills ?? []);
    } catch {
      /* 离线或失败：api 层已处理 */
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    if (!offline) void load();
    else setLoading(false);
  }, [offline, load]);

  async function handleToggle(enabled: boolean) {
    setToggling(true);
    try {
      setInfo(await updateAssistantMemory({ enabled }));
      toast.success(enabled ? '助手记忆已启用' : '助手记忆已停用');
    } catch {
      /* 已 toast */
    } finally {
      setToggling(false);
    }
  }

  async function handleSaveContent() {
    setSavingContent(true);
    try {
      setInfo(await updateAssistantMemory({ content: draft }));
      toast.success('记忆已保存');
      setViewOpen(false);
    } catch {
      /* 已 toast */
    } finally {
      setSavingContent(false);
    }
  }

  async function handleClear() {
    setClearing(true);
    try {
      setInfo(await clearAssistantMemory());
      toast.success('助手记忆已清空');
      setClearOpen(false);
    } catch {
      /* 已 toast */
    } finally {
      setClearing(false);
    }
  }

  return (
    <Card>
      <CardHeader>
        <CardTitle className="flex items-center gap-2 text-base">
          <Brain className="h-4 w-4 text-gold" />
          助手记忆
          {info && (
            <Badge
              variant="outline"
              className={
                info.enabled
                  ? 'border-gold/60 bg-gold-muted text-gold-foreground'
                  : 'border-border bg-muted text-muted-foreground'
              }
            >
              {info.enabled ? '已启用' : '已停用'}
            </Badge>
          )}
        </CardTitle>
        <CardDescription>
          会话结束时整理长期记忆，供新会话参考。可查看、编辑或清空。
        </CardDescription>
      </CardHeader>
      <CardContent className="space-y-4">
        {loading ? (
          <div className="space-y-3">
            <Skeleton className="h-9 w-full" />
            <Skeleton className="h-9 w-full" />
          </div>
        ) : offline ? (
          <p className="text-sm text-muted-foreground">后端未连接，暂无法管理助手记忆。</p>
        ) : (
          <>
            <div className="flex items-center justify-between rounded-lg border border-border bg-muted/40 px-3 py-2.5">
              <div className="text-sm">
                <div className="font-medium text-foreground">记忆编译与注入</div>
                <div className="text-xs text-muted-foreground">
                  {info ? `当前共 ${info.entries} 条记忆` : '读取中…'}
                </div>
              </div>
              <Switch
                checked={info?.enabled ?? true}
                disabled={toggling || !info}
                onCheckedChange={handleToggle}
                aria-label="记忆编译与注入开关"
              />
            </div>
            <div className="flex items-center gap-3">
              <Button
                variant="outline"
                onClick={() => {
                  setDraft(info?.content ?? '');
                  setViewOpen(true);
                }}
              >
                <Eye className="mr-1.5 h-4 w-4" />
                查看记忆
              </Button>
              <Button
                variant="outline"
                className="text-destructive hover:text-destructive"
                onClick={() => setClearOpen(true)}
                disabled={!info || info.entries === 0}
              >
                <Trash2 className="mr-1.5 h-4 w-4" />
                清空记忆
              </Button>
            </div>

            {/* 按单体组记忆（v1.6.0 P2） */}
            <div className="rounded-lg border border-border bg-muted/40 px-3 py-2.5">
              <div className="text-sm font-medium text-foreground">
                按单体组记忆
                <span className="ml-1.5 text-xs text-muted-foreground">
                  （讨论该组时自动注入该组专属记忆）
                </span>
              </div>
              {pairMems.length === 0 ? (
                <p className="mt-1 text-xs text-muted-foreground">
                  暂无。在科研助手讨论具体单体组后自动生成。
                </p>
              ) : (
                <ul className="mt-1.5 space-y-1">
                  {pairMems.map((m) => (
                    <li key={m.key} className="flex items-center gap-2 text-xs">
                      <span className="min-w-0 flex-1 truncate text-foreground/90"
                            title={m.key}>
                        {m.label}
                        <span className="ml-1.5 text-muted-foreground">
                          {m.entries} 条 · {(m.updated_at || '').slice(0, 10)}
                        </span>
                      </span>
                      <button
                        type="button"
                        title="清除该组记忆"
                        className="shrink-0 rounded p-0.5 text-muted-foreground hover:text-destructive"
                        onClick={async () => {
                          try {
                            await deletePairMemory(m.key);
                            setPairMems((prev) =>
                              prev.filter((x) => x.key !== m.key));
                            toast.success('已清除该组记忆');
                          } catch {
                            /* 已 toast */
                          }
                        }}
                      >
                        <Trash2 className="h-3 w-3" />
                      </button>
                    </li>
                  ))}
                </ul>
              )}
            </div>

            {/* 技能（v1.6.0 P2 SKILLS） */}
            <div className="rounded-lg border border-border bg-muted/40 px-3 py-2.5">
              <div className="text-sm font-medium text-foreground">
                助手技能
                <span className="ml-1.5 text-xs text-muted-foreground">
                  （方法论开关；可在用户数据目录 skills/ 放同名 md 覆盖）
                </span>
              </div>
              <ul className="mt-1.5 space-y-1.5">
                {skills.map((s) => (
                  <li key={s.name} className="flex items-center gap-2 text-xs">
                    <span className="min-w-0 flex-1">
                      <span className="text-foreground/90">{s.name}</span>
                      <span className="block truncate text-muted-foreground"
                            title={s.description}>
                        {s.description}
                      </span>
                    </span>
                    <Switch
                      checked={s.enabled}
                      disabled={skillBusy === s.name}
                      onCheckedChange={async (v) => {
                        setSkillBusy(s.name);
                        try {
                          const res = await setSkillEnabled(s.name, v);
                          setSkills(res.skills ?? skills);
                        } catch {
                          /* 已 toast */
                        } finally {
                          setSkillBusy(null);
                        }
                      }}
                      aria-label={`技能 ${s.name} 开关`}
                    />
                  </li>
                ))}
              </ul>
            </div>
          </>
        )}
      </CardContent>

      {/* 查看 / 编辑记忆 */}
      <Dialog open={viewOpen} onOpenChange={setViewOpen}>
        <DialogContent className="sm:max-w-lg">
          <DialogHeader>
            <DialogTitle>助手记忆（memory.md）</DialogTitle>
            <DialogDescription>
              每行一条，格式为「- [日期] 内容」。
            </DialogDescription>
          </DialogHeader>
          <Textarea
            value={draft}
            onChange={(e) => setDraft(e.target.value)}
            rows={14}
            className="font-mono text-xs"
            placeholder="暂无记忆"
          />
          <DialogFooter>
            <Button variant="outline" onClick={() => setViewOpen(false)}>
              取消
            </Button>
            <Button onClick={handleSaveContent} disabled={savingContent}>
              {savingContent && <Loader2 className="mr-1.5 h-4 w-4 animate-spin" />}
              保存
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* 清空确认 */}
      <AlertDialog open={clearOpen} onOpenChange={setClearOpen}>
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>清空助手记忆？</AlertDialogTitle>
            <AlertDialogDescription>
              将删除本机 memory.md 中的全部 {info?.entries ?? 0} 条记忆，且不可恢复。
              助手之后的对话将无法引用这些历史偏好与教训。
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel>取消</AlertDialogCancel>
            <AlertDialogAction onClick={handleClear} disabled={clearing}>
              {clearing && <Loader2 className="mr-1.5 h-4 w-4 animate-spin" />}
              确认清空
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </Card>
  );
}
