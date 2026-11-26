/**
 * 「文献解析 LLM」设置卡（v1.9.0）：科研知识库文献结构化提取的独立 LLM 配置
 * - 与助手 LLM / 联网搜索 key 完全隔离（独立 base_url/api_key/model）
 * - embedding 提供方三态：off（默认，图检索兜底）/ local（dphuanjing +
 *   bge-m3，安装见 scripts/install_lit_embedding.bat）/ online
 */
import { useCallback, useEffect, useState } from 'react';
import { Brain, CheckCircle2, Loader2, XCircle } from 'lucide-react';
import { toast } from 'sonner';
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { Label } from '@/components/ui/label';
import { Switch } from '@/components/ui/switch';
import {
  Select, SelectContent, SelectItem, SelectTrigger, SelectValue,
} from '@/components/ui/select';

const BASE = '/api/literature';

/** v2.20：本机视觉模型（Ollama）默认参数 —— 本地为主力，云端为补充 */
const LOCAL_VISION = {
  model: 'qwen3-vl:4b',
  base_url: 'http://127.0.0.1:11434/v1',
};

interface Settings {
  enabled: boolean;
  base_url: string;
  api_key: string;
  model: string;
  embedding_provider: string;
  embedding_model: string;
  embedding_api_key: string;
  /** v1.9.4 方案 B：视觉读图（可选，关闭时方案 A 保底） */
  vision_enabled: boolean;
  vision_base_url: string;
  vision_api_key: string;
  vision_model: string;
  vision_status?: {
    enabled: boolean;
    available: boolean;
    model: string;
    base_url: string;
    inherits_main: boolean;
  };
}

interface EmbedStatus {
  provider: string;
  available: boolean;
  reason: string;
  model?: string;
}

const DEFAULT_SETTINGS: Settings = {
  enabled: false,
  base_url: '',
  api_key: '',
  model: '',
  embedding_provider: 'off',
  embedding_model: '',
  embedding_api_key: '',
  vision_enabled: false,
  vision_base_url: '',
  vision_api_key: '',
  vision_model: '',
};

async function req<T>(path: string, init?: RequestInit): Promise<T> {
  let res: Response;
  try {
    res = await fetch(`${BASE}${path}`, {
      headers: init?.body ? { 'Content-Type': 'application/json' } : undefined,
      ...init,
    });
  } catch {
    throw new Error('无法连接后端服务');
  }
  if (!res.ok) {
    let message = `请求失败（${res.status}）`;
    try {
      const data = await res.json();
      if (typeof data?.detail === 'string') message = data.detail;
    } catch {
      /* keep */
    }
    throw new Error(message);
  }
  return (await res.json()) as T;
}

export function LiteratureLlmSettingsCard({ offline }: { offline: boolean }) {
  const [settings, setSettings] = useState<Settings | null>(null);
  const [saved, setSaved] = useState<Settings | null>(null);
  const [loadError, setLoadError] = useState(false);
  const [embed, setEmbed] = useState<EmbedStatus | null>(null);
  const [embedError, setEmbedError] = useState(false);
  const [embedLoading, setEmbedLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [testing, setTesting] = useState(false);
  const [testResult, setTestResult] = useState<{ ok: boolean; message: string } | null>(null);
  const [newKey, setNewKey] = useState('');       // 新 key 输入（保存后清空）
  const [newEmbedKey, setNewEmbedKey] = useState('');
  const [newVisionKey, setNewVisionKey] = useState('');   // 视觉模型 key（可选）

  const load = useCallback(async () => {
    setLoadError(false);
    try {
      const s = { ...DEFAULT_SETTINGS, ...await req<Partial<Settings>>('/llm-settings') };
      setSettings(s);
      setSaved(s);
    } catch {
      setLoadError(true);
    }
  }, []);

  const loadEmbeddingStatus = useCallback(async () => {
    setEmbedLoading(true);
    setEmbedError(false);
    setEmbed(null);
    try {
      setEmbed(await req<EmbedStatus>('/embedding-status'));
    } catch {
      setEmbedError(true);
    } finally {
      setEmbedLoading(false);
    }
  }, []);

  useEffect(() => {
    if (!offline) {
      void load();
      void loadEmbeddingStatus();
    }
  }, [load, loadEmbeddingStatus, offline]);

  const connectionChanged = Boolean(newKey.trim() || settings?.enabled !== saved?.enabled ||
    settings?.base_url !== saved?.base_url || settings?.model !== saved?.model);

  const save = async () => {
    if (!settings) return;
    setBusy(true);
    try {
      const body: Record<string, unknown> = {
        enabled: settings.enabled,
        base_url: settings.base_url,
        model: settings.model,
        embedding_provider: settings.embedding_provider,
        embedding_model: settings.embedding_model,
        vision_enabled: settings.vision_enabled,
        vision_base_url: settings.vision_base_url,
        vision_model: settings.vision_model,
      };
      if (newKey.trim()) body.api_key = newKey.trim();
      if (newEmbedKey.trim()) body.embedding_api_key = newEmbedKey.trim();
      if (newVisionKey.trim()) body.vision_api_key = newVisionKey.trim();
      await req('/llm-settings', { method: 'PUT', body: JSON.stringify(body) });
      toast.success('文献解析设置已保存');
      setNewKey('');
      setNewEmbedKey('');
      setNewVisionKey('');
      setTestResult(null);
      await load();
      void loadEmbeddingStatus();
    } catch (e) {
      toast.error(e instanceof Error ? e.message : '保存失败');
    } finally {
      setBusy(false);
    }
  };

  const test = async () => {
    setTesting(true);
    setTestResult(null);
    try {
      const r = await req<{ ok: boolean; message: string }>(
        '/llm-settings/test', { method: 'POST' });
      setTestResult(r);
    } catch (e) {
      setTestResult({ ok: false, message: e instanceof Error ? e.message : '测试失败' });
    } finally {
      setTesting(false);
    }
  };

  if (!settings) {
    return (
      <Card>
        <CardContent className="p-4 text-sm text-muted-foreground">
          {offline ? '服务重新连接后可配置文献解析。' : loadError ? (
            <div className="flex flex-wrap items-center gap-2">
              文献解析设置读取失败
              <Button variant="outline" size="sm" onClick={() => void load()}>重新读取</Button>
            </div>
          ) : '加载文献解析设置中…'}
        </CardContent>
      </Card>
    );
  }

  return (
    <Card>
      <CardHeader>
        <CardTitle className="flex items-center gap-2 text-base">
          <Brain className="h-4 w-4 text-gold" />
          文献解析
        </CardTitle>
        <CardDescription>
          从文献全文提取单体、实验条件和表征。关闭时保留基础化学文本识别。
        </CardDescription>
      </CardHeader>
      <CardContent className="space-y-4">
        <div className="flex items-center justify-between">
          <Label htmlFor="lit-llm-enabled">启用解析</Label>
          <Switch
            id="lit-llm-enabled"
            checked={settings.enabled}
            onCheckedChange={(v) => setSettings((s) => (s ? { ...s, enabled: v } : s))}
            disabled={offline}
          />
        </div>
        <div className="space-y-1.5">
          <Label htmlFor="lit-llm-url">API 地址（OpenAI 兼容）</Label>
          <Input
            id="lit-llm-url"
            value={settings.base_url}
            onChange={(e) => setSettings((s) => (s ? { ...s, base_url: e.target.value } : s))}
            placeholder="https://api.example.com/v1"
            disabled={offline}
          />
        </div>
        <div className="grid gap-3 sm:grid-cols-2">
          <div className="space-y-1.5">
            <Label htmlFor="lit-llm-key">API Key</Label>
            <Input
              id="lit-llm-key"
              type="password"
              value={newKey}
              onChange={(e) => setNewKey(e.target.value)}
              placeholder={settings.api_key ? `已配置（${settings.api_key}），留空不改` : '未配置'}
              disabled={offline}
            />
          </div>
          <div className="space-y-1.5">
            <Label htmlFor="lit-llm-model">模型</Label>
            <Input
              id="lit-llm-model"
              value={settings.model}
              onChange={(e) => setSettings((s) => (s ? { ...s, model: e.target.value } : s))}
              placeholder="如 deepseek-chat"
              disabled={offline}
            />
          </div>
        </div>

        <div className="space-y-1.5">
          <Label>语义检索</Label>
          <Select
            value={settings.embedding_provider}
            onValueChange={(v) => setSettings((s) => (s ? { ...s, embedding_provider: v } : s))}
            disabled={offline}
          >
            <SelectTrigger aria-label="语义检索提供方">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="off">关闭向量检索（保留关键词与图检索）</SelectItem>
              <SelectItem value="local">本地离线（bge-m3）</SelectItem>
              <SelectItem value="online">在线（DashScope text-embedding-v4）</SelectItem>
            </SelectContent>
          </Select>
          {embedLoading && <p className="text-xs text-muted-foreground">正在检测已保存的语义检索配置…</p>}
          {embedError && (
            <div className="flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
              暂时无法读取语义检索状态
              <Button size="sm" variant="ghost" onClick={() => void loadEmbeddingStatus()}>重试</Button>
            </div>
          )}
          {embed && embed.provider === settings.embedding_provider && (
            <p className={`flex items-center gap-1 text-xs ${embed.available ? 'text-success' : 'text-muted-foreground'}`}>
              {embed.available ? <CheckCircle2 className="h-3 w-3" /> : <XCircle className="h-3 w-3" />}
              {embed.available
                ? (embed.provider === 'local' ? `已检测到本地依赖（${embed.model || 'bge-m3'}）` : '在线凭据已配置')
                : embed.reason}
            </p>
          )}
        </div>
        {settings.embedding_provider === 'local' && (
          <div className="space-y-1.5">
            <Label htmlFor="lit-emb-model">本地模型（名称或路径）</Label>
            <Input
              id="lit-emb-model"
              value={settings.embedding_model}
              onChange={(e) => setSettings((s) => (s ? { ...s, embedding_model: e.target.value } : s))}
              placeholder="BAAI/bge-m3"
              disabled={offline}
            />
          </div>
        )}
        {settings.embedding_provider === 'online' && (
          <div className="space-y-1.5">
            <Label htmlFor="lit-emb-key">在线语义检索 Key</Label>
            <Input
              id="lit-emb-key"
              type="password"
              value={newEmbedKey}
              onChange={(e) => setNewEmbedKey(e.target.value)}
              placeholder={settings.embedding_api_key
                ? `已配置（${settings.embedding_api_key}），留空不改` : '未配置'}
              disabled={offline}
            />
          </div>
        )}

        {/* v1.9.4 方案 B：视觉读图（可选）。关闭时方案 A（本地抽图入库）保底 */}
        <div className="space-y-2 rounded-lg border border-border p-3">
          <div className="flex items-center justify-between gap-2">
            <div className="min-w-0">
              <Label htmlFor="lit-vision-enabled" className="text-sm">
                视觉读图（可选）
              </Label>
              <p className="text-xs text-muted-foreground">
                开启后可在补解析弹窗对抽取到的文献图「读图提取数值」（PXRD 峰位/比表面/截留率等）
                并转为可勾选入库的条目；需要**支持图片输入**的模型。
                <span className="font-medium text-foreground">关闭时不影响文献图抽取与入库（方案 A 保底）。</span>
              </p>
            </div>
            <Switch
              id="lit-vision-enabled"
              checked={settings.vision_enabled}
              onCheckedChange={(v) => setSettings((s) => (s ? { ...s, vision_enabled: v } : s))}
              disabled={offline}
            />
          </div>
          {settings.vision_enabled && (
            <>
              <div className="space-y-1.5">
                <Label htmlFor="lit-vision-model">视觉模型名</Label>
                <div className="flex items-center gap-2">
                  <Input
                    id="lit-vision-model"
                    value={settings.vision_model}
                    onChange={(e) => setSettings((s) => (s ? { ...s, vision_model: e.target.value } : s))}
                    placeholder="如 qwen3-vl:4b / qwen-vl-max / gpt-4o"
                    disabled={offline}
                  />
                  {/* v2.20：本机视觉模型（Ollama）一键预置 —— 本地为主力、云端为补充 */}
                  <Button
                    type="button"
                    variant="outline"
                    size="sm"
                    className="shrink-0 whitespace-nowrap"
                    disabled={offline}
                    title="填入本机 Ollama 视觉模型（需先安装 Ollama 并 ollama pull qwen3-vl:4b）"
                    onClick={() => {
                      setNewVisionKey('ollama');   // Ollama 本地服务忽略 key，但留空会回退解析 LLM 的 key
                      setSettings((s) => (s ? {
                        ...s,
                        vision_enabled: true,
                        vision_model: LOCAL_VISION.model,
                        vision_base_url: LOCAL_VISION.base_url,
                      } : s));
                    }}
                  >
                    用本机模型
                  </Button>
                </div>
                <p className="text-xs text-muted-foreground">
                  本机模型 = Ollama（默认 {LOCAL_VISION.model}，端点 {LOCAL_VISION.base_url}，Key 任意）：
                  数据不出本机、免费；首次调用需加载模型（约 10-60 秒），之后每张约 6-20 秒。
                </p>
              </div>
              <div className="space-y-1.5">
                <Label htmlFor="lit-vision-base">视觉模型端点（留空用上面的解析端点）</Label>
                <Input
                  id="lit-vision-base"
                  value={settings.vision_base_url}
                  onChange={(e) => setSettings((s) => (s ? { ...s, vision_base_url: e.target.value } : s))}
                  placeholder={settings.base_url || 'https://.../v1'}
                  disabled={offline}
                />
              </div>
              <div className="space-y-1.5">
                <Label htmlFor="lit-vision-key">视觉模型 Key（留空用上面的解析 Key）</Label>
                <Input
                  id="lit-vision-key"
                  type="password"
                  value={newVisionKey}
                  onChange={(e) => setNewVisionKey(e.target.value)}
                  placeholder={settings.vision_api_key
                    ? `已配置（${settings.vision_api_key}），留空不改` : '未配置则回退解析 Key'}
                  disabled={offline}
                />
              </div>
              <p className={`text-xs ${settings.vision_status?.available ? 'text-success' : 'text-muted-foreground'}`}>
                {settings.vision_status?.available && settings.vision_model === saved?.vision_model &&
                  settings.vision_base_url === saved?.vision_base_url && !newVisionKey
                  ? `视觉配置已填写（${settings.vision_status.model}${settings.vision_status.inherits_main ? '，沿用解析模型端点' : ''}）`
                  : '填写视觉模型名并保存后生效'}
              </p>
            </>
          )}
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <Button onClick={() => void save()} disabled={busy || offline}>
            {busy && <Loader2 className="mr-1.5 h-4 w-4 animate-spin" />}
            保存设置
          </Button>
          <Button variant="outline" onClick={() => void test()} disabled={testing || offline || busy || connectionChanged}>
            {testing && <Loader2 className="mr-1.5 h-4 w-4 animate-spin" />}
            测试已保存连接
          </Button>
          {connectionChanged && <span className="text-xs text-muted-foreground">保存后可测试连接。</span>}
          {testResult && !connectionChanged && (
            <span role="status" className={`text-xs ${testResult.ok ? 'text-success' : 'text-destructive'}`}>
              {testResult.message}
            </span>
          )}
        </div>
      </CardContent>
    </Card>
  );
}
