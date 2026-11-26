import { useCallback, useEffect, useState, type ReactNode } from 'react';
import { CheckCircle2, ChevronDown, Globe, Loader2, Moon, Sun } from 'lucide-react';
import { useSearchParams } from 'react-router';
import { toast } from 'sonner';
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card';
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from '@/components/ui/collapsible';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { Label } from '@/components/ui/label';
import { Progress } from '@/components/ui/progress';
import { Skeleton } from '@/components/ui/skeleton';
import { Switch } from '@/components/ui/switch';
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs';
import { COLOR_SCHEMES, SCHEME_LABELS, useTheme } from '@/hooks/use-theme';
import { DENSITIES, DENSITY_HINTS, DENSITY_LABELS, useDensity } from '@/hooks/use-density';
import { FONT_HINTS, FONT_LABELS, FONT_STYLES, useFontStyle } from '@/hooks/use-font';
import { GnnEvolutionPanel } from '@/components/settings/GnnEvolutionPanel';
import { LiteratureLlmSettingsCard } from '@/components/settings/LiteratureLlmSettingsCard';
import { LlmConnectionCard } from '@/components/settings/LlmConnectionCard';
import { AssistantMemoryCard } from '@/components/settings/AssistantMemoryCard';
import { PageHeader } from '@/components/layout/PageHeader';
import {
  fetchHealth,
  fetchSearchSettings,
  saveSearchSettings,
  type HealthInfo,
  type WebSearchSettings,
} from '@/components/settings/api';

/** 可用性指示点 */
function StatusDot({ ok }: { ok: boolean | undefined }) {
  return ok === undefined ? (
    <span className="h-2 w-2 rounded-full bg-muted-foreground" />
  ) : ok ? (
    <span className="h-2 w-2 rounded-full bg-success" />
  ) : (
    <span className="h-2 w-2 rounded-full bg-destructive" />
  );
}

/** 联网搜索配置卡（v1.6.0 P0）：开关 + provider + key */
function WebSearchSettingsCard({ offline }: { offline: boolean }) {
  const [settings, setSettings] = useState<WebSearchSettings | null>(null);
  const [loading, setLoading] = useState(true);
  const [enabled, setEnabled] = useState(false);
  const [provider, setProvider] = useState('tavily');
  const [apiKey, setApiKey] = useState('');
  const [saving, setSaving] = useState(false);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const s = await fetchSearchSettings();
      setSettings(s);
      setEnabled(s.enabled);
      setProvider(s.provider);
    } catch {
      /* api 层已 toast */
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    if (!offline) void load();
    else setLoading(false);
  }, [offline, load]);

  const hasKeyForProvider = Boolean(settings?.api_key_masked && settings.provider === provider);

  async function handleSave() {
    if (enabled && !apiKey.trim() && !hasKeyForProvider) {
      toast.error('请填写该搜索供应商的 API Key');
      return;
    }
    setSaving(true);
    try {
      await saveSearchSettings({
        enabled,
        provider: enabled ? provider : settings?.provider ?? provider,
        api_key: enabled ? apiKey.trim() : '',
      });
      toast.success('联网搜索配置已保存');
      setApiKey('');
      await load();
    } catch {
      /* 已 toast */
    } finally {
      setSaving(false);
    }
  }

  return (
    <Card>
      <CardHeader className="pb-2">
        <CardTitle className="flex items-center gap-2 text-base">
          <Globe className="h-4 w-4 text-gold" />
          网页搜索
        </CardTitle>
        <CardDescription>
          为深度研究接入 Tavily 或 Serper。
        </CardDescription>
      </CardHeader>
      <CardContent className="space-y-4">
        {loading ? (
          <Skeleton className="h-24 w-full" />
        ) : offline ? (
          <p className="text-sm text-muted-foreground">服务重新连接后可配置网页搜索。</p>
        ) : !settings ? (
          <div className="flex flex-wrap items-center gap-2 text-sm text-muted-foreground">
            网页搜索配置读取失败
            <Button size="sm" variant="outline" onClick={() => void load()}>重新读取</Button>
          </div>
        ) : (
          <>
            <div className="flex items-center justify-between">
              <div className="space-y-1">
                <Label htmlFor="ws-enabled">启用联网搜索</Label>
                <p className="text-xs text-muted-foreground">
                  {settings.available ? '已配置' : settings.enabled ? '待配置凭据' : '已关闭'}
                </p>
              </div>
              <Switch
                id="ws-enabled"
                checked={enabled}
                onCheckedChange={setEnabled}
              />
            </div>

            {enabled && (
              <div className="grid gap-3 sm:grid-cols-2">
                <div className="grid gap-1.5">
                  <Label htmlFor="ws-provider">搜索供应商</Label>
                  <select id="ws-provider" value={provider} onChange={(event) => {
                    setProvider(event.target.value);
                    setApiKey('');
                  }} className="flex h-9 w-full rounded-md border border-input bg-transparent px-3 py-1 text-sm shadow-sm">
                    <option value="tavily">Tavily</option>
                    <option value="serper">Serper</option>
                  </select>
                </div>
                <div className="grid gap-1.5">
                  <Label htmlFor="ws-key">API Key</Label>
                  <Input id="ws-key" type="password" autoComplete="off" value={apiKey}
                    placeholder={hasKeyForProvider ? '留空保留已有 Key' : '填写该供应商的 Key'}
                    onChange={(event) => setApiKey(event.target.value)} />
                </div>
              </div>
            )}

            <Button onClick={handleSave} disabled={saving}>
              {saving && <Loader2 className="mr-1.5 h-4 w-4 animate-spin" />}
              保存联网搜索配置
            </Button>
          </>
        )}
      </CardContent>
    </Card>
  );
}

/** 后端状态卡 */
function BackendStatusCard({
  health,
  offline,
  loading,
}: {
  health: HealthInfo | null;
  offline: boolean;
  loading: boolean;
}) {
  const items: { label: string; ok: boolean | undefined; desc: string }[] = [
    { label: '树模型（Tree）', ok: health?.tree_available, desc: '快速打分主模型' },
    { label: 'GNN 模型', ok: health?.gnn_available, desc: '图神经网络辅助打分' },
    { label: '路由（Routing）', ok: health?.routing, desc: '打分策略路由' },
  ];
  return (
    <Card>
      <CardHeader>
        <CardTitle className="text-base">后端状态</CardTitle>
        <CardDescription>FastAPI 服务与各模型组件的可用性。</CardDescription>
      </CardHeader>
      <CardContent>
        {loading ? (
          <div className="space-y-3">
            {[0, 1, 2].map((i) => (
              <Skeleton key={i} className="h-9 w-full" />
            ))}
          </div>
        ) : offline ? (
          <p className="text-sm text-muted-foreground">
            软件暂时无法连接后台服务。
          </p>
        ) : (
          <ul className="divide-y divide-border">
            {items.map(({ label, ok, desc }) => (
              <li key={label} className="flex items-center justify-between py-2.5 text-sm">
                <div className="flex items-center gap-2.5">
                  <StatusDot ok={ok} />
                  <span className="font-medium text-foreground">{label}</span>
                  <span className="text-xs text-muted-foreground">{desc}</span>
                </div>
                <span className="text-xs text-muted-foreground">
                  {ok === undefined ? '未知' : ok ? '可用' : '不可用'}
                </span>
              </li>
            ))}
          </ul>
        )}
      </CardContent>
    </Card>
  );
}

/** ── 软件更新（Electron 桌面版）──────────────────────────── */

/** preload 暴露的更新 API 类型（浏览器 dev 模式下不存在） */
interface UpdaterStatusPayload {
  state: 'checking' | 'latest' | 'available' | 'downloading' | 'downloaded' | 'error';
  version?: string;
  percent?: number;
  message?: string;
}
interface UpdaterCheckResult {
  ok: boolean;
  state?: string;
  message?: string;
  currentVersion?: string;
  latestVersion?: string;
}
interface UpdaterApi {
  getVersion(): Promise<string>;
  check(): Promise<UpdaterCheckResult>;
  download(): Promise<void>;
  install(): Promise<void>;
  onStatus(cb: (payload: UpdaterStatusPayload) => void): () => void;
}

type UpdateUiState =
  | { kind: 'idle' }
  | { kind: 'checking' }
  | { kind: 'latest'; version?: string }
  | { kind: 'available'; version?: string }
  | { kind: 'downloading'; percent: number }
  | { kind: 'downloaded'; version?: string }
  | { kind: 'error'; message: string };

function getUpdater(): UpdaterApi | undefined {
  return (window as unknown as { updater?: UpdaterApi }).updater;
}

/** 软件更新卡 */
function SoftwareUpdateCard() {
  const updater = getUpdater();
  const [appVersion, setAppVersion] = useState<string | null>(null);
  const [ui, setUi] = useState<UpdateUiState>({ kind: 'idle' });

  useEffect(() => {
    if (!updater) return;
    let cancelled = false;
    updater.getVersion().then((v) => {
      if (!cancelled) setAppVersion(v);
    }).catch(() => {});
    const unsubscribe = updater.onStatus((p) => {
      switch (p.state) {
        case 'checking':
          setUi({ kind: 'checking' });
          break;
        case 'latest':
          setUi({ kind: 'latest', version: p.version });
          break;
        case 'available':
          setUi({ kind: 'available', version: p.version });
          break;
        case 'downloading':
          setUi({ kind: 'downloading', percent: p.percent ?? 0 });
          break;
        case 'downloaded':
          setUi({ kind: 'downloaded', version: p.version });
          break;
        case 'error':
          setUi({ kind: 'error', message: p.message || '检查更新失败，请稍后重试' });
          break;
      }
    });
    return () => {
      cancelled = true;
      unsubscribe();
    };
  }, [updater]);

  async function handleCheck() {
    if (!updater) return;
    setUi({ kind: 'checking' });
    try {
      const r = await updater.check();
      // 检查结果的细节由状态事件流驱动；这里只处理即时失败
      if (!r.ok && r.state !== 'checking') {
        setUi({ kind: 'error', message: r.message || '检查更新失败，请稍后重试' });
      }
    } catch {
      setUi({ kind: 'error', message: '检查更新失败，请稍后重试' });
    }
  }

  return (
    <Card>
      <CardHeader>
        <CardTitle className="text-base">软件更新</CardTitle>
        <CardDescription>检查并安装桌面端新版本。</CardDescription>
      </CardHeader>
      <CardContent className="space-y-4">
        {!updater ? (
          <p className="text-sm text-muted-foreground">仅桌面版可用：浏览器模式下无法检查应用更新。</p>
        ) : (
          <>
            <div className="text-sm text-muted-foreground">
              当前版本：
              <span className="font-medium text-foreground">
                {appVersion ? `v${appVersion}` : '读取中…'}
              </span>
            </div>

            {/* 状态提示 */}
            {ui.kind === 'latest' && (
              <div className="flex items-center gap-2 rounded-lg border border-success/40 bg-success/10 px-3 py-2 text-sm text-success">
                <CheckCircle2 className="h-4 w-4 shrink-0" />
                <span>已是最新版本 ✅</span>
              </div>
            )}
            {ui.kind === 'available' && (
              <div className="rounded-lg border border-gold/50 bg-gold-muted/40 px-3 py-2 text-sm text-muted-foreground">
                发现新版本
                <span className="font-medium text-foreground">{ui.version ? ` v${ui.version}` : ''}</span>
                ，点击下方按钮开始下载。
              </div>
            )}
            {ui.kind === 'downloading' && (
              <div className="space-y-1.5">
                <div className="flex items-center gap-2 text-sm text-muted-foreground">
                  <Loader2 className="h-4 w-4 animate-spin" />
                  <span>
                    正在下载更新… <span className="font-medium text-foreground">{ui.percent}%</span>
                  </span>
                </div>
                <Progress value={ui.percent} className="h-2" />
              </div>
            )}
            {ui.kind === 'downloaded' && (
              <div className="flex items-center gap-2 rounded-lg border border-success/40 bg-success/10 px-3 py-2 text-sm text-success">
                <CheckCircle2 className="h-4 w-4 shrink-0" />
                <span>
                  新版本{ui.version ? ` v${ui.version}` : ''}已下载完成，重启后生效。
                </span>
              </div>
            )}
            {ui.kind === 'error' && (
              <div className="rounded-lg border border-border bg-muted/40 px-3 py-2 text-sm text-muted-foreground">
                {ui.message}
              </div>
            )}

            {/* 操作按钮 */}
            <div className="flex items-center gap-3">
              {(ui.kind === 'idle' || ui.kind === 'latest' || ui.kind === 'error') && (
                <Button variant="outline" onClick={handleCheck}>
                  检查更新
                </Button>
              )}
              {ui.kind === 'checking' && (
                <Button variant="outline" disabled>
                  <Loader2 className="mr-1.5 h-4 w-4 animate-spin" />
                  正在检查…
                </Button>
              )}
              {ui.kind === 'available' && (
                <Button
                  onClick={() => {
                    setUi({ kind: 'downloading', percent: 0 });
                    void updater.download();
                  }}
                >
                  下载更新{ui.version ? ` v${ui.version}` : ''}
                </Button>
              )}
              {ui.kind === 'downloaded' && (
                <Button onClick={() => void updater.install()}>重启安装</Button>
              )}
            </div>
          </>
        )}
      </CardContent>
    </Card>
  );
}

/** 关于卡：版本三显（界面 / 后端 / 前端构建），截图即可确认真身 */
function AboutCard({
  health,
  offline,
  loading,
}: {
  health: HealthInfo | null;
  offline: boolean;
  loading: boolean;
}) {
  const updater = getUpdater();
  const [appVersion, setAppVersion] = useState<string | null>(null);

  useEffect(() => {
    if (!updater) return;
    let cancelled = false;
    updater.getVersion().then((v) => {
      if (!cancelled) setAppVersion(v);
    }).catch(() => {});
    return () => {
      cancelled = true;
    };
  }, [updater]);

  const rows: { label: string; value: string }[] = [
    {
      label: '界面（Electron）版本',
      value: updater ? (appVersion ? `v${appVersion}` : '读取中…') : '浏览器模式（无桌面壳）',
    },
    {
      label: '后端版本',
      value: loading
        ? '读取中…'
        : offline
          ? '后端未连接'
          : health?.version
            ? `v${health.version}`
            : '未知（旧后端无 version 字段）',
    },
    { label: '前端构建', value: __BUILD_HASH__ },
  ];

  return (
    <Card>
      <CardHeader>
        <CardTitle className="text-base">关于</CardTitle>
        <CardDescription>三项版本标识不一致时，说明更新未完全生效，请完全退出软件后重开。</CardDescription>
      </CardHeader>
      <CardContent className="space-y-1.5 text-sm text-muted-foreground">
        <div>
          项目：<span className="font-medium text-foreground">COF 科研系统</span>
        </div>
        {rows.map(({ label, value }) => (
          <div key={label}>
            {label}：<span className="font-mono font-medium text-foreground">{value}</span>
          </div>
        ))}
      </CardContent>
    </Card>
  );
}

function SettingsDisclosure({ title, description, children }: {
  title: string;
  description: string;
  children: ReactNode;
}) {
  return (
    <Collapsible className="overflow-hidden rounded-xl border border-border bg-card">
      <CollapsibleTrigger asChild>
        <button type="button" className="group flex w-full items-center justify-between gap-3 px-4 py-3 text-left hover:bg-muted/50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-ring">
          <span className="min-w-0">
            <span className="block text-sm font-medium">{title}</span>
            <span className="mt-0.5 block text-xs text-muted-foreground">{description}</span>
          </span>
          <ChevronDown className="h-4 w-4 shrink-0 text-muted-foreground transition-transform group-data-[state=open]:rotate-180" />
        </button>
      </CollapsibleTrigger>
      <CollapsibleContent className="border-t border-border bg-background p-3 sm:p-4">
        {children}
      </CollapsibleContent>
    </Collapsible>
  );
}

function AppearanceChoices<T extends string>({ label, values, labels, hints, value, onChange }: {
  label: string;
  values: readonly T[];
  labels: Record<T, string>;
  hints?: Record<T, string>;
  value: T;
  onChange: (value: T) => void;
}) {
  return (
    <fieldset className="space-y-2">
      <legend className="text-sm font-medium">{label}</legend>
      <div className="grid gap-2 sm:grid-cols-2 xl:grid-cols-3">
        {values.map((option) => (
          <button key={option} type="button" aria-pressed={value === option}
            onClick={() => onChange(option)}
            className="flex min-h-10 items-start justify-between gap-2 rounded-lg border border-border px-3 py-2 text-left text-sm hover:bg-muted aria-pressed:border-primary aria-pressed:bg-primary/10 aria-pressed:text-primary focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring">
            <span className="min-w-0">
              <span className="block">{labels[option]}</span>
              {hints && <span className="mt-0.5 block text-xs text-muted-foreground">{hints[option]}</span>}
            </span>
            {value === option && <CheckCircle2 className="mt-0.5 h-4 w-4 shrink-0" />}
          </button>
        ))}
      </div>
    </fieldset>
  );
}

function AppearanceCard() {
  const { theme, setMode, scheme, setScheme } = useTheme();
  const { density, setDensity } = useDensity();
  const { fontStyle, setFontStyle } = useFontStyle();
  return (
    <Card>
      <CardHeader>
        <CardTitle className="text-base">界面外观</CardTitle>
        <CardDescription>选择会立即生效，并保留到下次启动。</CardDescription>
      </CardHeader>
      <CardContent className="grid gap-6 lg:grid-cols-[minmax(0,1fr)_15rem]">
        <div className="space-y-5">
          <fieldset className="space-y-2">
            <legend className="text-sm font-medium">明暗</legend>
            <div className="flex flex-wrap gap-2">
              <Button type="button" variant={theme === 'light' ? 'secondary' : 'outline'}
                aria-pressed={theme === 'light'} onClick={() => setMode('light')}>
                <Sun className="h-4 w-4" />浅色
              </Button>
              <Button type="button" variant={theme === 'dark' ? 'secondary' : 'outline'}
                aria-pressed={theme === 'dark'} onClick={() => setMode('dark')}>
                <Moon className="h-4 w-4" />深色
              </Button>
            </div>
          </fieldset>
          <AppearanceChoices label="配色主题" values={COLOR_SCHEMES} labels={SCHEME_LABELS}
            value={scheme} onChange={setScheme} />
          <AppearanceChoices label="界面字体" values={FONT_STYLES} labels={FONT_LABELS}
            hints={FONT_HINTS} value={fontStyle} onChange={setFontStyle} />
          <AppearanceChoices label="界面密度" values={DENSITIES} labels={DENSITY_LABELS}
            hints={DENSITY_HINTS} value={density} onChange={setDensity} />
        </div>
        <div className="self-start rounded-lg border border-border bg-background p-4">
          <p className="mb-3 text-xs text-muted-foreground">外观预览</p>
          <div className="rounded-lg border border-border bg-card p-3 text-sm">
            <p className="font-medium">实验记录</p>
            <div className="mt-3 overflow-hidden rounded border border-border">
              <table className="w-full text-left text-xs">
                <tbody>
                  <tr><th className="px-2 py-2 font-medium">样品</th><td className="px-2 py-2 text-muted-foreground">AMCOF-5</td></tr>
                  <tr className="border-t border-border"><th className="px-2 py-2 font-medium">状态</th><td className="px-2 py-2 text-primary">待表征</td></tr>
                </tbody>
              </table>
            </div>
          </div>
        </div>
      </CardContent>
    </Card>
  );
}

export default function Settings() {
  const [query, setQuery] = useSearchParams();
  const selectedSection = query.get('section');
  const section = selectedSection === 'appearance' || selectedSection === 'system' ? selectedSection : 'connections';
  const [health, setHealth] = useState<HealthInfo | null>(null);
  const [offline, setOffline] = useState(false);
  const [healthLoading, setHealthLoading] = useState(true);
  const [probe, setProbe] = useState(0);

  useEffect(() => {
    let cancelled = false;
    void fetchHealth().then((info) => {
      if (!cancelled) {
        setHealth(info);
        setOffline(false);
      }
    }).catch(() => {
      if (!cancelled) {
        setHealth(null);
        setOffline(true);
      }
    }).finally(() => {
      if (!cancelled) setHealthLoading(false);
    });
    return () => { cancelled = true; };
  }, [probe]);

  return (
    <div className="mx-auto max-w-5xl space-y-5">
      <PageHeader title="设置" />
      {offline && (
        <div role="status" className="flex flex-wrap items-center justify-between gap-3 rounded-lg border border-border bg-muted/50 px-4 py-3 text-sm">
          <span>软件暂时无法连接后台服务。</span>
          <Button size="sm" variant="outline" disabled={healthLoading} onClick={() => {
            setHealthLoading(true);
            setProbe((count) => count + 1);
          }}>
            {healthLoading ? '连接中…' : '重新连接'}
          </Button>
        </div>
      )}
      <Tabs value={section} onValueChange={(value) => {
        setQuery((current) => {
          const next = new URLSearchParams(current);
          if (value === 'connections') next.delete('section');
          else next.set('section', value);
          return next;
        }, { replace: true });
      }} className="gap-4">
        <TabsList aria-label="设置分类" className="h-10">
          <TabsTrigger value="connections" className="px-3">连接</TabsTrigger>
          <TabsTrigger value="appearance" className="px-3">外观</TabsTrigger>
          <TabsTrigger value="system" className="px-3">系统与诊断</TabsTrigger>
        </TabsList>
        <TabsContent value="connections" className="space-y-3">
          <LlmConnectionCard offline={offline} />
          <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-border bg-card px-4 py-3 text-sm">
            <span className="font-medium">学术检索</span>
            <span className="text-xs text-muted-foreground">无需配置网页搜索 Key</span>
          </div>
          <SettingsDisclosure title="文献解析、语义检索与读图" description="按需设置文献模型、向量模型和视觉模型。">
            <LiteratureLlmSettingsCard offline={offline} />
          </SettingsDisclosure>
          <SettingsDisclosure title="网页搜索" description="按需连接搜索供应商，供深度研究使用。">
            <WebSearchSettingsCard offline={offline} />
          </SettingsDisclosure>
          <SettingsDisclosure title="助手记忆与技能" description="管理记忆保存、按单体组记录与助手技能。">
            <AssistantMemoryCard offline={offline} />
          </SettingsDisclosure>
        </TabsContent>
        <TabsContent value="appearance"><AppearanceCard /></TabsContent>
        <TabsContent value="system" className="space-y-3">
          <BackendStatusCard health={health} offline={offline} loading={healthLoading} />
          <SettingsDisclosure title="软件更新" description="查看桌面版本并检查更新。"><SoftwareUpdateCard /></SettingsDisclosure>
          <SettingsDisclosure title="模型管理" description="查看 GNN 模型版本、反馈和训练任务。"><GnnEvolutionPanel /></SettingsDisclosure>
          <SettingsDisclosure title="关于" description="版本信息与构建标识。"><AboutCard health={health} offline={offline} loading={healthLoading} /></SettingsDisclosure>
        </TabsContent>
      </Tabs>
    </div>
  );
}
