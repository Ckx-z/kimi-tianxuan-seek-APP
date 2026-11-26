import { useCallback, useEffect, useState } from 'react';
import { CheckCircle2, Loader2, PlugZap, XCircle } from 'lucide-react';
import { toast } from 'sonner';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card';
import { Input } from '@/components/ui/input';
import { Label } from '@/components/ui/label';
import { Skeleton } from '@/components/ui/skeleton';
import { fetchLlmSettings, saveLlmSettings, testLlmConnection, type LlmSettings } from './api';

const SOURCE_LABELS: Record<string, string> = {
  local_settings: '本地设置',
  env: '环境变量',
  longcat_seed: '预置配置',
};

const normalizeEndpoint = (url: string) => url.trim().replace(/\/+$/, '');

export function LlmConnectionCard({ offline }: { offline: boolean }) {
  const [settings, setSettings] = useState<LlmSettings | null>(null);
  const [loading, setLoading] = useState(true);
  const [editing, setEditing] = useState(false);
  const [baseUrl, setBaseUrl] = useState('');
  const [apiKey, setApiKey] = useState('');
  const [model, setModel] = useState('');
  const [saving, setSaving] = useState(false);
  const [testing, setTesting] = useState(false);
  const [verified, setVerified] = useState(false);
  const [testResult, setTestResult] = useState<{ ok: boolean; message: string } | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      setSettings(await fetchLlmSettings());
    } catch {
      setSettings(null);
      setVerified(false);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    if (!offline) void load();
  }, [offline, load]);

  const canRetainKey = Boolean(settings?.configured &&
    normalizeEndpoint(baseUrl) === normalizeEndpoint(settings.base_url));
  const draft = {
    base_url: baseUrl.trim(),
    api_key: apiKey.trim(),
    model: model.trim(),
    retain_api_key: canRetainKey && !apiKey.trim(),
  };
  const busy = saving || testing;
  const canSubmit = Boolean(draft.base_url && (draft.api_key || draft.retain_api_key));

  function beginEditing() {
    setBaseUrl(settings?.base_url ?? '');
    setModel(settings?.model ?? '');
    setApiKey('');
    setTestResult(null);
    setEditing(true);
  }

  function closeEditor() {
    setApiKey('');
    setTestResult(null);
    setEditing(false);
  }

  async function handleSave() {
    setSaving(true);
    try {
      await saveLlmSettings(draft);
      setVerified(Boolean(testResult?.ok));
      closeEditor();
      await load();
      toast.success('连接配置已保存');
    } catch {
      // API 辅助函数显示后端错误。
    } finally {
      setSaving(false);
    }
  }

  async function handleTest() {
    setTesting(true);
    setTestResult(null);
    try {
      setTestResult(await testLlmConnection(draft));
    } catch (error) {
      setTestResult({ ok: false, message: error instanceof Error ? error.message : '连接测试失败' });
    } finally {
      setTesting(false);
    }
  }

  return (
    <Card>
      <CardHeader className="flex flex-row flex-wrap items-start justify-between gap-3 space-y-0">
        <div className="space-y-1.5">
          <CardTitle className="flex flex-wrap items-center gap-2 text-base">
            科研助手连接
            {!offline && settings && (
              <Badge variant="secondary">
                {settings.configured ? (verified ? '测试通过' : '已配置') : '未配置'}
              </Badge>
            )}
          </CardTitle>
          <CardDescription>为科研助手和方案迭代指定模型。</CardDescription>
        </div>
        {!offline && !loading && settings && !editing && (
          <Button variant={settings.configured ? 'outline' : 'default'} onClick={beginEditing}>
            {settings.configured ? '编辑连接' : '配置连接'}
          </Button>
        )}
      </CardHeader>
      <CardContent className="space-y-4">
        {offline ? (
          <p className="text-sm text-muted-foreground">服务重新连接后可配置模型。</p>
        ) : loading ? (
          <Skeleton className="h-10 w-full" />
        ) : !settings ? (
          <div className="flex flex-wrap items-center gap-3 text-sm text-muted-foreground">
            连接配置读取失败
            <Button variant="outline" size="sm" onClick={() => void load()}>重新读取</Button>
          </div>
        ) : editing ? (
          <form className="space-y-4" onSubmit={(event) => {
            event.preventDefault();
            if (canSubmit && !busy) void handleSave();
          }} onChange={() => setTestResult(null)}>
            <div className="grid gap-4 sm:grid-cols-2">
              <div className="space-y-1.5">
                <Label htmlFor="llm-base-url">服务地址</Label>
                <Input id="llm-base-url" value={baseUrl} disabled={busy}
                  placeholder="https://api.example.com/v1" onChange={(event) => setBaseUrl(event.target.value)} />
              </div>
              <div className="space-y-1.5">
                <Label htmlFor="llm-model">模型名</Label>
                <Input id="llm-model" value={model} disabled={busy}
                  placeholder="如 deepseek-chat" onChange={(event) => setModel(event.target.value)} />
              </div>
              <div className="space-y-1.5 sm:col-span-2">
                <Label htmlFor="llm-api-key">API Key</Label>
                <Input id="llm-api-key" type="password" autoComplete="off" value={apiKey} disabled={busy}
                  placeholder={canRetainKey ? '留空保留已有 Key' : '填写当前服务的 Key'}
                  onChange={(event) => setApiKey(event.target.value)} />
                {settings.configured && !canRetainKey && (
                  <p className="text-xs text-muted-foreground">服务地址已更改，请填写该地址对应的 Key。</p>
                )}
              </div>
            </div>
            <div className="flex flex-wrap items-center gap-2">
              <Button type="submit" disabled={!canSubmit || busy}>
                {saving && <Loader2 className="h-4 w-4 animate-spin" />}
                保存配置
              </Button>
              <Button type="button" variant="outline" disabled={!canSubmit || busy} onClick={() => void handleTest()}>
                {testing ? <Loader2 className="h-4 w-4 animate-spin" /> : <PlugZap className="h-4 w-4" />}
                测试当前配置
              </Button>
              <Button type="button" variant="ghost" disabled={busy} onClick={closeEditor}>取消</Button>
            </div>
            {testResult && (
              <p role="status" className={`flex items-start gap-2 break-all text-sm ${testResult.ok ? 'text-success' : 'text-destructive'}`}>
                {testResult.ok ? <CheckCircle2 className="mt-0.5 h-4 w-4 shrink-0" /> : <XCircle className="mt-0.5 h-4 w-4 shrink-0" />}
                {testResult.message}
              </p>
            )}
          </form>
        ) : settings.configured ? (
          <dl className="grid gap-3 rounded-lg bg-muted/50 px-4 py-3 text-sm sm:grid-cols-2">
            <div className="min-w-0">
              <dt className="text-xs text-muted-foreground">模型</dt>
              <dd className="break-all font-medium">{settings.model || '默认模型'}</dd>
            </div>
            <div className="min-w-0">
              <dt className="text-xs text-muted-foreground">服务地址</dt>
              <dd className="break-all">{settings.base_url}</dd>
            </div>
            <div className="min-w-0 sm:col-span-2">
              <dt className="text-xs text-muted-foreground">密钥来源</dt>
              <dd>{SOURCE_LABELS[settings.key_source ?? settings.source] ?? '已配置'}</dd>
            </div>
          </dl>
        ) : (
          <p className="text-sm text-muted-foreground">填写服务地址、模型名与 API Key 即可开始使用科研助手。</p>
        )}
      </CardContent>
    </Card>
  );
}
