/**
 * 科研助手页（一级页面）
 * - 左侧会话列表（新建/切换/按 updated_at 倒序），右侧对话区
 * - SSE 流式逐字输出（fetch + ReadableStream，POST 流式不能用 EventSource）
 * - 工具调用事件在消息流中显示为默认折叠的小卡片
 * - 方案迭代页可通过 location.state 传入 { assistantContext, openingMessage } 自动建会话并开场
 * - 后端未启用 LLM 时显示优雅禁用态，引导去设置页配置
 * - Mock 开关：VITE_ASSISTANT_MOCK=1（见 components/assistant/api.ts）
 */
import { useCallback, useEffect, useRef, useState } from 'react';
import { Link, useLocation, useNavigate } from 'react-router';
import { Bot, Camera, CheckCircle2, Circle, Eye, FilePlus2, FileText, Image as ImageIcon, Loader2, MessageSquarePlus, MoreHorizontal, PanelLeftClose, PanelLeftOpen, Paperclip, Pencil, RefreshCw, Send, Settings as SettingsIcon, Trash2, X } from 'lucide-react';
import { toast } from 'sonner';
import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import notebookIllustration from '@/assets/illustrations/research-notebook.webp';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { Textarea } from '@/components/ui/textarea';
import { Skeleton } from '@/components/ui/skeleton';
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger } from '@/components/ui/dropdown-menu';
import {
  Dialog,
  DialogContent,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog';
import { cn } from '@/lib/utils';
import {
  assistantApi,
  parseSseStream,
  researchDocxUrl,
  uploadAttachment,
  validateAttachmentFile,
  AssistantUnavailableError,
  ASSISTANT_MOCK,
  ATTACHMENT_ACCEPT,
  ATTACHMENT_MAX_COUNT,
  type AssistantAttachmentMeta,
  type AssistantContext,
  type AssistantEvidence,
  type AssistantSessionMeta,
  type AssistantStatus,
  type ResearchReportMeta,
  type ResearchReportRef,
  type ToolEvent,
} from '@/components/assistant/api';
import { MessageBubble, type ChatMessageView } from '@/components/assistant/MessageBubble';
import { EvidenceLinks } from '@/components/assistant/EvidenceLinks';
import { DailyBriefCard } from '@/components/assistant/DailyBriefCard';
import { NudgeBar } from '@/components/assistant/NudgeBar';
import { AssistantMemoryCard } from '@/components/settings/AssistantMemoryCard';
import { mdComponents, normalizeMarkdownLinks } from '@/lib/markdown';
import { openExternal } from '@/lib/external';
import { Resizer } from '@/components/ui/resizer';
import { useResizableWidth } from '@/hooks/useResizableWidth';
import { usePersistedCollapse } from '@/hooks/use-persisted-collapse';

/** 会话列表收起后的窄条宽度（px；与 aside 的 md:w-[var(--sb-w)] 配合） */
const SESSIONS_RAIL_WIDTH = 44;

interface LocalMessage extends ChatMessageView {
  id: string;
}

/** 方案迭代页/提醒条转入时携带的 location.state 结构 */
interface TransferState {
  assistantContext?: AssistantContext;
  openingMessage?: string;
  /** v1.6.0 P2：直接开启深度研究模式并预填问题 */
  researchMode?: boolean;
}

let msgSeq = 0;
const nextId = () => `m${++msgSeq}`;

export default function Assistant() {
  const location = useLocation();
  const navigate = useNavigate();

  // 助手状态：null=检测中
  const [status, setStatus] = useState<AssistantStatus | null>(null);
  const [statusError, setStatusError] = useState<string | null>(null);

  const [sessions, setSessions] = useState<AssistantSessionMeta[]>([]);
  const [activeId, setActiveId] = useState<string | null>(null);
  const [activeContext, setActiveContext] = useState<AssistantContext | undefined>(undefined);
  const [messages, setMessages] = useState<LocalMessage[]>([]);
  const [input, setInput] = useState('');
  const [streaming, setStreaming] = useState(false);
  const [loadingSession, setLoadingSession] = useState(false);
  /** 写操作确认请求进行中（确认卡按钮防重复点击） */
  const [confirmBusy, setConfirmBusy] = useState(false);
  /** 待发送附件（未上传；发送时先上传再带 upload_id 发消息） */
  const [pendingFiles, setPendingFiles] = useState<File[]>([]);
  const [uploading, setUploading] = useState(false);
  const fileInputRef = useRef<HTMLInputElement>(null);
  const inputRef = useRef<HTMLTextAreaElement>(null);
  /** 最近一次发送（供网络中断后重试；attachments 为已上传的元信息） */
  const lastSentRef = useRef<{ message: string; attachments?: AssistantAttachmentMeta[] } | null>(null);
  const [canRetry, setCanRetry] = useState(false);

  // ---------- 深度研究模式（v1.6.0 P1） ----------
  const [researchMode, setResearchMode] = useState(false);
  const [researchScope, setResearchScope] = useState<'local' | 'academic' | 'web'>('academic');
  /** 研究计划卡（plan 事件后渲染，步骤逐步打勾） */
  const [researchPlan, setResearchPlan] = useState<{
    summary?: string;
    steps: { title: string; note?: string }[];
  } | null>(null);
  const [researchStepDone, setResearchStepDone] = useState<Record<number, boolean>>({});
  /** 研究报告列表弹窗 */
  const [reportsOpen, setReportsOpen] = useState(false);
  const [memoryOpen, setMemoryOpen] = useState(false);
  const [reports, setReports] = useState<ResearchReportMeta[]>([]);
  const [reportsLoading, setReportsLoading] = useState(false);
  const [pendingDelete, setPendingDelete] = useState<ResearchReportMeta | null>(null);

  // ---------- v1.7.0：话题删除 + 一对话一报告 ----------
  /** 待删除会话（二次确认弹窗） */
  const [pendingSessionDelete, setPendingSessionDelete] = useState<AssistantSessionMeta | null>(null);
  const [newSessionBusy, setNewSessionBusy] = useState(false);
  /** 当前会话的报告指针（生成/更新后刷新；切会话时重载） */
  const [activeReport, setActiveReport] = useState<{ report_id: string; version: number } | null>(null);
  /** 会话综合报告：流式生成中 + 报告预览弹窗 */
  const [sessionReportStreaming, setSessionReportStreaming] = useState(false);
  const [sessionReportOpen, setSessionReportOpen] = useState(false);
  const [sessionReportMd, setSessionReportMd] = useState('');
  const [sessionReportError, setSessionReportError] = useState<string | null>(null);
  /** 报告结构化引用（v1.9.3：正文链接不可靠时用干净 refs 兜底） */
  const [sessionReportRefs, setSessionReportRefs] = useState<ResearchReportRef[]>([]);
  const [sessionReportEvidence, setSessionReportEvidence] = useState<AssistantEvidence[]>([]);
  const [reportPreviewId, setReportPreviewId] = useState<string | null>(null);
  const [reportPreviewTitle, setReportPreviewTitle] = useState('');
  const [reportPreviewLoading, setReportPreviewLoading] = useState(false);

  // v1.9.3 问题 4.3：会话列表与对话区宽度可拖拽（localStorage 持久化）
  const sidebar = useResizableWidth({
    storageKey: 'cof.assistant.sidebarWidth',
    defaultWidth: 224, min: 160, max: 480,
  });
  const chat = useResizableWidth({
    storageKey: 'cof.assistant.chatWidth',
    defaultWidth: 0, min: 520, max: 1400, allowZero: true,
  });

  // v2.20.1：会话列表栏整体收起/展开（localStorage 持久化）。
  // 与拖拽调宽互不影响：收起时只是不消费 sidebar.width（且不渲染拖拽手柄），
  // useResizableWidth 内部的宽度状态与 cof.assistant.sidebarWidth 均保持原值，
  // 展开后立即恢复用户上次拖出的宽度。
  const sessionList = usePersistedCollapse('cof.assistant.sessionsCollapsed');

  const openReports = useCallback(async () => {
    setReportsOpen(true);
    setReportsLoading(true);
    try {
      setReports(await assistantApi.listResearchReports());
    } catch {
      // api 层已 toast
    } finally {
      setReportsLoading(false);
    }
  }, []);

  const scrollRef = useRef<HTMLDivElement>(null);
  const transferConsumedRef = useRef<string | null>(null);
  const sessionRequestRef = useRef(0);
  const abortRef = useRef<AbortController | null>(null);

  // ---------- 数据加载 ----------
  const refreshSessions = useCallback(async () => {
    try {
      const list = await assistantApi.listSessions();
      setSessions(
        [...list].sort((a, b) => String(b.updated_at).localeCompare(String(a.updated_at))),
      );
    } catch {
      // 列表失败不阻塞对话
    }
  }, []);

  const checkStatus = useCallback(async () => {
    setStatusError(null);
    try {
      const s = await assistantApi.status();
      setStatus(s);
      void refreshSessions();
    } catch (e) {
      setStatus(null);
      setStatusError(
        e instanceof AssistantUnavailableError
          ? e.message
          : e instanceof Error
            ? e.message
            : '状态检测失败',
      );
    }
  }, [refreshSessions]);

  useEffect(() => {
    checkStatus();
    const abort = abortRef.current;
    return () => abort?.abort();
  }, [checkStatus]);

  // 切换会话：拉取历史消息
  const openSession = useCallback(async (sessionId: string) => {
    const request = ++sessionRequestRef.current;
    setActiveId(sessionId);
    setCanRetry(false);
    setLoadingSession(true);
    try {
      const detail = await assistantApi.getSession(sessionId);
      if (request !== sessionRequestRef.current) return;
      setActiveContext(detail.context as AssistantContext | undefined);
      // v1.7.0：同步一对话一报告指针（生成/更新按钮文案据此切换）
      setActiveReport(detail.report ?? null);
      setMessages(
        (detail.messages ?? [])
          .filter((m) => m.role === 'user' || m.role === 'assistant')
          .map((m) => ({
            id: nextId(),
            role: m.role as 'user' | 'assistant',
            content: m.content,
            // 历史回放中的确认卡只读（令牌早已过期/已用），标记为 history
            toolEvents: m.tool_events?.map((e) =>
              e.type === 'tool_confirm' && !e.resolved ? { ...e, resolved: 'history' as const } : e,
            ),
            attachments: m.attachments,
          })),
      );
    } catch {
      if (request === sessionRequestRef.current) {
        setActiveId(null);
        setActiveContext(undefined);
        setActiveReport(null);
        setMessages([]);
      }
    } finally {
      if (request === sessionRequestRef.current) setLoadingSession(false);
    }
  }, []);

  const canReadSessions = status !== null;
  useEffect(() => {
    const sessionId = new URLSearchParams(location.search).get('session_id');
    if (canReadSessions && sessionId && !location.state) void openSession(sessionId);
  }, [canReadSessions, location.search, location.state, openSession]);

  // ---------- 流式发送 ----------
  const runStream = useCallback(
    async (
      sessionId: string,
      message: string,
      context?: AssistantContext,
      attachments?: AssistantAttachmentMeta[],
    ) => {
      const asstId = nextId();
      setMessages((ms) => [
        ...ms,
        { id: asstId, role: 'assistant', content: '', toolEvents: [], streaming: true },
      ]);
      setStreaming(true);
      setCanRetry(false);
      const patch = (p: Partial<LocalMessage>) =>
        setMessages((ms) => ms.map((m) => (m.id === asstId ? { ...m, ...p } : m)));
      try {
        const stream = await assistantApi.chatStream({
          session_id: sessionId,
          message,
          context,
          attachments: attachments?.length ? attachments.map((a) => a.upload_id) : undefined,
          stream: true,
        });
        for await (const ev of parseSseStream(stream)) {
          if (ev.type === 'token') {
            setMessages((ms) =>
              ms.map((m) => (m.id === asstId ? { ...m, content: m.content + ev.text } : m)),
            );
          } else if (ev.type === 'tool_call' || ev.type === 'tool_result' || ev.type === 'tool_confirm' || ev.type === 'critic_note') {
            setMessages((ms) =>
              ms.map((m) =>
                m.id === asstId ? { ...m, toolEvents: [...(m.toolEvents ?? []), ev] } : m,
              ),
            );
          } else if (ev.type === 'done') {
            if (ev.session_id && ev.session_id !== sessionId) setActiveId(ev.session_id);
          } else if (ev.type === 'error') {
            patch({ error: `助手回复出错：${ev.message}`, streaming: false });
          }
        }
        patch({ streaming: false });
        refreshSessions();
      } catch (e) {
        patch({
          streaming: false,
          error:
            e instanceof AssistantUnavailableError
              ? '连接中断，请检查网络或后端服务后重试。'
              : e instanceof Error
                ? e.message
                : '发送失败，请重试。',
        });
        setCanRetry(true);
      } finally {
        setStreaming(false);
      }
    },
    [refreshSessions],
  );

  // ---------- 写操作二次确认 ----------
  /** 确认卡按钮：确认/取消 → POST /chat/confirm → SSE 续跑（新助手消息接续） */
  const handleConfirmDecision = useCallback(
    async (ev: ToolEvent, decision: 'confirm' | 'cancel') => {
      const token = ev.confirm_token;
      const sid = activeId;
      if (!token || !sid || confirmBusy || ev.resolved) return;
      setConfirmBusy(true);
      // 乐观标记确认卡状态（失败时回滚，允许重试）
      const markResolved = (value?: 'confirmed' | 'cancelled') =>
        setMessages((ms) =>
          ms.map((m) => ({
            ...m,
            toolEvents: m.toolEvents?.map((e) =>
              e.type === 'tool_confirm' && e.confirm_token === token
                ? { ...e, resolved: value }
                : e,
            ),
          })),
        );
      markResolved(decision === 'confirm' ? 'confirmed' : 'cancelled');

      const asstId = nextId();
      setMessages((ms) => [
        ...ms,
        { id: asstId, role: 'assistant', content: '', toolEvents: [], streaming: true },
      ]);
      setStreaming(true);
      const patch = (p: Partial<LocalMessage>) =>
        setMessages((ms) => ms.map((m) => (m.id === asstId ? { ...m, ...p } : m)));
      try {
        const stream = await assistantApi.confirmTool({
          session_id: sid,
          confirm_token: token,
          decision,
        });
        for await (const sev of parseSseStream(stream)) {
          if (sev.type === 'token') {
            setMessages((ms) =>
              ms.map((m) => (m.id === asstId ? { ...m, content: m.content + sev.text } : m)),
            );
          } else if (sev.type === 'tool_call' || sev.type === 'tool_result' || sev.type === 'tool_confirm' || sev.type === 'critic_note') {
            setMessages((ms) =>
              ms.map((m) =>
                m.id === asstId ? { ...m, toolEvents: [...(m.toolEvents ?? []), sev] } : m,
              ),
            );
          } else if (sev.type === 'error') {
            patch({ error: `操作处理失败：${sev.message}`, streaming: false });
          }
        }
        patch({ streaming: false });
        refreshSessions();
      } catch (e) {
        // 网络层失败：确认可能未送达，回滚确认卡允许重试
        markResolved(undefined);
        setMessages((ms) => ms.filter((m) => m.id !== asstId));
        toast.error(
          e instanceof AssistantUnavailableError
            ? '连接中断，确认未送达，请重试。'
            : `确认请求失败：${e instanceof Error ? e.message : '未知错误'}`,
        );
      } finally {
        setConfirmBusy(false);
        setStreaming(false);
      }
    },
    [activeId, confirmBusy, refreshSessions],
  );

  // ---------- 附件 ----------
  const addFiles = useCallback(
    (files: FileList | File[]) => {
      const incoming = [...files];
      if (incoming.length === 0) return;
      setPendingFiles((prev) => {
        const room = ATTACHMENT_MAX_COUNT - prev.length;
        if (room <= 0) {
          toast.warning(`一次最多附带 ${ATTACHMENT_MAX_COUNT} 个附件`);
          return prev;
        }
        const accepted: File[] = [];
        for (const f of incoming.slice(0, room)) {
          const err = validateAttachmentFile(f);
          if (err) toast.error(err);
          else accepted.push(f);
        }
        if (incoming.length > room) {
          toast.warning(`一次最多附带 ${ATTACHMENT_MAX_COUNT} 个附件，超出的已忽略`);
        }
        return [...prev, ...accepted];
      });
    },
    [],
  );

  const removePendingFile = useCallback((idx: number) => {
    setPendingFiles((prev) => prev.filter((_, i) => i !== idx));
  }, []);

  // ---------- 截图提问（P6，仅 Electron 桌面端） ----------
  const desktopCapture = typeof window !== 'undefined'
    && typeof (window as unknown as { cofDesktop?: { captureScreen?: unknown } })
      .cofDesktop?.captureScreen === 'function';
  const [capturing, setCapturing] = useState(false);
  /** 视觉模型是否可用：为 false 时提醒用户「图可能读不了」（不阻断发送） */
  const [visionOk, setVisionOk] = useState<boolean | null>(null);

  useEffect(() => {
    fetch('/api/literature/llm-settings')
      .then((r) => (r.ok ? r.json() : null))
      .then((d) => setVisionOk(d?.vision_status?.available === true))
      .catch(() => setVisionOk(null));
  }, []);

  const captureScreen = useCallback(async () => {
    const api = (window as unknown as {
      cofDesktop?: { captureScreen?: () => Promise<
        { ok: boolean; dataUrl?: string; mime?: string; error?: string }> };
    }).cofDesktop;
    if (!api?.captureScreen) {
      toast.error('截图仅桌面应用内可用');
      return;
    }
    setCapturing(true);
    try {
      const r = await api.captureScreen();
      if (!r?.ok || !r.dataUrl) {
        toast.error(`截图失败：${r?.error || '未知原因'}`);
        return;
      }
      const blob = await (await fetch(r.dataUrl)).blob();
      const mime = r.mime || blob.type || 'image/png';
      const stamp = new Date().toTimeString().slice(0, 8).replace(/:/g, '');
      addFiles([new File([blob], `截图_${stamp}.${mime === 'image/jpeg' ? 'jpg' : 'png'}`,
                         { type: mime })]);
      toast.success('已截取主屏画面，可在输入框里提问');
    } catch (e) {
      toast.error(`截图失败：${e instanceof Error ? e.message : String(e)}`);
    } finally {
      setCapturing(false);
    }
  }, [addFiles]);

  // ---------- 深度研究执行（v1.6.0 P1） ----------
  const runResearch = useCallback(async (
    question: string,
    sessionId?: string,
    attachments?: AssistantAttachmentMeta[],
  ) => {
    setResearchPlan(null);
    setResearchStepDone({});
    const asstId = nextId();
    setMessages((ms) => [
      ...ms,
      { id: asstId, role: 'assistant', content: '', toolEvents: [], streaming: true },
    ]);
    setStreaming(true);
    const patch = (p: Partial<LocalMessage>) =>
      setMessages((ms) => ms.map((m) => (m.id === asstId ? { ...m, ...p } : m)));
    try {
      const stream = await assistantApi.researchStream({
        question,
        allow_web: researchScope === 'web',
        local_only: researchScope === 'local',
        session_id: sessionId, // v1.7.0：报告计入该会话综合报告
        // v1.9.3（问题 4.2）：上传的文献/附件作为研究证据
        attachments: attachments?.length
          ? attachments.map((a) => a.upload_id)
          : undefined,
      });
      for await (const sev of parseSseStream(stream)) {
        if (sev.type === 'plan') {
          setResearchPlan({ summary: sev.summary, steps: sev.steps });
        } else if (sev.type === 'step_start' || sev.type === 'step_done') {
          setResearchStepDone((m) => ({
            ...m,
            [sev.index]: sev.type === 'step_done',
          }));
        } else if (sev.type === 'token') {
          setMessages((ms) =>
            ms.map((m) => (m.id === asstId ? { ...m, content: m.content + sev.text } : m)),
          );
        } else if (
          sev.type === 'tool_call' || sev.type === 'tool_result' ||
          sev.type === 'critic_note'
        ) {
          setMessages((ms) =>
            ms.map((m) =>
              m.id === asstId ? { ...m, toolEvents: [...(m.toolEvents ?? []), sev] } : m,
            ),
          );
        } else if (sev.type === 'report') {
          setMessages((ms) =>
            ms.map((m) =>
              m.id === asstId
                ? {
                    ...m,
                    toolEvents: [
                      ...(m.toolEvents ?? []),
                      {
                        type: 'research_report',
                        report_id: sev.report_id,
                        title: sev.title,
                      } as ToolEvent,
                    ],
                  }
                : m,
            ),
          );
        } else if (sev.type === 'error') {
          patch({ error: `深度研究出错：${sev.message}`, streaming: false });
        }
      }
      patch({ streaming: false });
    } catch (e) {
      patch({
        streaming: false,
        error:
          e instanceof AssistantUnavailableError
            ? '连接中断，请检查网络或后端服务后重试。'
            : e instanceof Error
              ? e.message
              : '深度研究失败，请重试。',
      });
    } finally {
      setStreaming(false);
      // v1.8.1：研究问答已落会话（后端持久化），刷新侧栏消息计数
      refreshSessions();
    }
  }, [refreshSessions, researchScope]);

  const sendMessage = useCallback(
    async (raw: string) => {
      const message = raw.trim();
      const files = pendingFiles;
      if ((!message && files.length === 0) || streaming || uploading) return;
      setInput('');

      // 深度研究模式：走研究流（v1.7.0：先确保会话存在，报告归入会话）
      // v1.9.3（问题 4.2）：先上传附件，再带 upload_id 发起研究；
      // 允许「只传附件不打字」（自动用默认研究问题）。
      if (researchMode) {
        const attMetas: AssistantAttachmentMeta[] = [];
        if (files.length > 0) {
          setUploading(true);
          try {
            for (const f of files) {
              attMetas.push(await uploadAttachment(f));
            }
            setPendingFiles([]);
          } catch (e) {
            toast.error(
              `附件上传失败：${e instanceof AssistantUnavailableError
                ? '无法连接后端服务，请确认服务已启动'
                : e instanceof Error
                  ? e.message
                  : '未知错误'}，研究未发起`,
            );
            setInput(raw); // 恢复输入，避免丢失
            return;
          } finally {
            setUploading(false);
          }
        }
        const researchQuestion = message
          || (attMetas.length ? '请基于我上传的文献做一份深度研究' : '');
        if (!researchQuestion) return;
        setMessages((ms) => [
          ...ms,
          { id: nextId(), role: 'user', content: researchQuestion,
            attachments: attMetas.length ? attMetas : undefined },
        ]);
        let sid = activeId;
        if (!sid) {
          try {
            const created = await assistantApi.createSession({
              title: researchQuestion.slice(0, 16),
            });
            sid = created.session_id;
            setActiveId(sid);
          } catch (e) {
            setMessages((ms) => [
              ...ms,
              {
                id: nextId(),
                role: 'assistant',
                content: '',
                error: e instanceof AssistantUnavailableError
                  ? '连接中断，请检查网络或后端服务后重试。'
                  : '创建会话失败，请重试。',
              },
            ]);
            return;
          }
        }
        await runResearch(researchQuestion, sid, attMetas);
        return;
      }

      // 先上传附件（失败则中止本次发送，输入与附件保留在输入区）
      const metas: AssistantAttachmentMeta[] = [];
      if (files.length > 0) {
        setUploading(true);
        try {
          for (const f of files) {
            metas.push(await uploadAttachment(f));
          }
          setPendingFiles([]);
        } catch (e) {
          toast.error(
            `附件上传失败：${e instanceof AssistantUnavailableError
              ? '无法连接后端服务，请确认服务已启动'
              : e instanceof Error
                ? e.message
                : '未知错误'}，消息未发送`,
          );
          setInput(raw); // 恢复输入，避免丢失
          return;
        } finally {
          setUploading(false);
        }
      }

      const effective = message || '请查看我上传的附件并给出分析。';
      lastSentRef.current = { message: effective, attachments: metas };
      setMessages((ms) => [
        ...ms,
        {
          id: nextId(),
          role: 'user',
          content: effective,
          attachments: metas.length ? metas : undefined,
        },
      ]);
      let sid = activeId;
      if (!sid) {
        try {
          const created = await assistantApi.createSession({
            title: effective.slice(0, 16),
            context: activeContext,
          });
          sid = created.session_id;
          setActiveId(sid);
        } catch (e) {
          setMessages((ms) => [
            ...ms,
            {
              id: nextId(),
              role: 'assistant',
              content: '',
              error:
                e instanceof AssistantUnavailableError
                  ? '连接中断，请检查网络或后端服务后重试。'
                  : '创建会话失败，请重试。',
            },
          ]);
          setCanRetry(true);
          return;
        }
      }
      await runStream(sid, effective, activeContext, metas);
      // v1.7.0：新建即建档后标题为「新会话」，首条消息自动改标题（以服务端为准）
      try {
        const detail = await assistantApi.getSession(sid);
        if (detail.title === '新会话') {
          await assistantApi.renameSession(sid, effective.slice(0, 20));
          await refreshSessions();
        }
      } catch {
        // 自动标题失败不影响对话
      }
    },
    [activeId, activeContext, pendingFiles, researchMode, refreshSessions, runResearch, runStream, streaming, uploading],
  );

  // 网络中断重试：复用上一条用户消息（含已上传附件的 upload_id），直接重发流
  const retryLast = useCallback(async () => {
    const last = lastSentRef.current;
    if (!last || streaming) return;
    // 移除上一条失败的助手占位消息
    setMessages((ms) => ms.filter((m, i) => !(i === ms.length - 1 && m.role === 'assistant' && m.error)));
    const sid = activeId;
    if (!sid) {
      setCanRetry(false);
      await sendMessage(last.message);
      return;
    }
    await runStream(sid, last.message, activeContext, last.attachments);
  }, [activeId, activeContext, runStream, sendMessage, streaming]);

  // ---------- 转入：深度研究模式（v1.6.0 P2） / 方案迭代自动建会话 ----------
  useEffect(() => {
    const state = location.state as TransferState | null;
    if (!state || !status?.enabled || transferConsumedRef.current === location.key) return;
    transferConsumedRef.current = location.key;
    // 清空 state，避免刷新/返回重复触发
    navigate({ pathname: location.pathname, search: location.search }, { replace: true, state: null });

    // P2：提醒条「深度研究」转入 → 开启研究模式 + 预填问题（不自动发送）
    if (state.researchMode) {
      setResearchMode(true);
      if (state.openingMessage?.trim()) {
        setInput(state.openingMessage.trim());
        inputRef.current?.focus();
      }
      return;
    }
    if (!state.assistantContext) {
      if (state.openingMessage?.trim()) {
        setInput(state.openingMessage.trim());
        inputRef.current?.focus();
      }
      return;
    }

    const ctx = state.assistantContext;
    const opening = state.openingMessage?.trim() || '我想深入讨论这组单体的迭代建议';
    (async () => {
      try {
        const created = await assistantApi.createSession({
          title: '方案迭代深入讨论',
          context: ctx,
        });
        setActiveId(created.session_id);
        setActiveContext(ctx);
        setMessages([]);
        lastSentRef.current = { message: opening };
        setMessages([{ id: nextId(), role: 'user', content: opening }]);
        await runStream(created.session_id, opening, ctx);
        refreshSessions();
      } catch {
        setMessages([
          {
            id: nextId(),
            role: 'assistant',
            content: '',
            error: '创建讨论会话失败，请检查后端后重试。',
          },
        ]);
        setCanRetry(true);
      }
    })();
  }, [location, navigate, refreshSessions, runStream, status?.enabled]);

  // ---------- 自动滚动到底部 ----------
  useEffect(() => {
    const el = scrollRef.current;
    if (el) el.scrollTop = el.scrollHeight;
  }, [messages]);

  // v1.7.0：新建即建档——空会话立即持久化，刷新不丢失
  const handleNewSession = useCallback(async () => {
    if (streaming || newSessionBusy) return;
    setNewSessionBusy(true);
    try {
      const created = await assistantApi.createSession({ title: '新会话' });
      setActiveId(created.session_id);
      setActiveContext(undefined);
      setMessages([]);
      setCanRetry(false);
      setResearchPlan(null);
      setResearchStepDone({});
      setActiveReport(null);
      await refreshSessions();
    } catch (e) {
      toast.error(
        e instanceof AssistantUnavailableError
          ? '连接中断，请检查网络或后端服务后重试。'
          : e instanceof Error
            ? e.message
            : '新建会话失败，请重试。',
      );
    } finally {
      setNewSessionBusy(false);
    }
  }, [newSessionBusy, refreshSessions, streaming]);

  // v1.7.0：删除会话（二次确认后）
  const handleDeleteSession = useCallback(async () => {
    const target = pendingSessionDelete;
    if (!target) return;
    try {
      await assistantApi.deleteSession(target.session_id);
      setSessions((prev) => prev.filter((s) => s.session_id !== target.session_id));
      setPendingSessionDelete(null);
      toast.success('会话已删除');
      if (activeId === target.session_id) {
        await handleNewSession();
      }
    } catch (e) {
      toast.error(e instanceof Error ? e.message : '删除会话失败');
      setPendingSessionDelete(null);
    }
  }, [activeId, handleNewSession, pendingSessionDelete]);

  // v1.7.0：一对话一报告——生成/更新会话综合报告（SSE 流式到预览弹窗）
  const generateSessionReport = useCallback(async () => {
    const sid = activeId;
    if (!sid || sessionReportStreaming || streaming) return;
    setSessionReportStreaming(true);
    setSessionReportError(null);
    setSessionReportMd('');
    setSessionReportRefs([]);
    setSessionReportEvidence([]);
    setReportPreviewId(null);
    setReportPreviewTitle('会话综合报告');
    setSessionReportOpen(true);
    let errored = false;
    try {
      const stream = await assistantApi.sessionReportStream(sid);
      for await (const sev of parseSseStream(stream)) {
        if (sev.type === 'token') {
          setSessionReportMd((md) => md + sev.text);
        } else if (sev.type === 'report') {
          setReportPreviewId(sev.report_id);
          if (sev.version) {
            setActiveReport({ report_id: sev.report_id, version: sev.version });
          }
          // v1.9.3：拉到落盘版（链接已归一化）+ 结构化引用清单做兜底
          void assistantApi
            .getResearchReport(sev.report_id)
            .then((rep) => {
              setSessionReportMd((md) => rep.markdown || md);
              setSessionReportRefs(rep.refs ?? []);
              setSessionReportEvidence(rep.evidence ?? []);
            })
            .catch(() => {
              /* 落盘版拉取失败不影响已流式渲染的正文 */
            });
        } else if (sev.type === 'error') {
          setSessionReportError(sev.message);
          errored = true;
        }
      }
      if (!errored) toast.success('会话综合报告已生成');
    } catch (e) {
      setSessionReportError(
        e instanceof AssistantUnavailableError
          ? '连接中断，请检查网络或后端服务后重试。'
          : e instanceof Error
            ? e.message
            : '报告生成失败，请重试。',
      );
    } finally {
      setSessionReportStreaming(false);
    }
  }, [activeId, sessionReportStreaming, streaming]);

  /** 查看已落盘的会话综合报告（v1.9.3：弹窗内链接一律走系统浏览器） */
  const openSavedReport = useCallback(async (reportId: string) => {
    if (sessionReportStreaming || streaming) return;
    setSessionReportError(null);
    setSessionReportMd('');
    setSessionReportRefs([]);
    setSessionReportEvidence([]);
    setReportPreviewId(reportId);
    setReportPreviewTitle('研究报告');
    setReportPreviewLoading(true);
    setSessionReportOpen(true);
    try {
      const rep = await assistantApi.getResearchReport(reportId);
      setReportPreviewTitle(rep.title || '研究报告');
      setSessionReportMd(rep.markdown || '');
      setSessionReportRefs(rep.refs ?? []);
      setSessionReportEvidence(rep.evidence ?? []);
    } catch (e) {
      setSessionReportError(e instanceof Error ? e.message : '报告加载失败');
    } finally {
      setReportPreviewLoading(false);
    }
  }, [sessionReportStreaming, streaming]);

  // ---------- 会话重命名（v1.5.4） ----------
  const [renameTarget, setRenameTarget] = useState<AssistantSessionMeta | null>(null);
  const [renameValue, setRenameValue] = useState('');
  const [renameBusy, setRenameBusy] = useState(false);

  const handleRenameSave = async () => {
    const sid = renameTarget?.session_id;
    const title = renameValue.trim();
    if (!sid || !title) {
      toast.error('标题不能为空');
      return;
    }
    setRenameBusy(true);
    try {
      await assistantApi.renameSession(sid, title);
      setSessions((prev) =>
        prev.map((s) => (s.session_id === sid ? { ...s, title } : s)),
      );
      setRenameTarget(null);
      toast.success('会话已重命名');
    } catch (e) {
      toast.error(e instanceof Error ? e.message : '重命名失败');
    } finally {
      setRenameBusy(false);
    }
  };

  /** 提醒条点击 → 话术填入输入框并聚焦（不自动发送，用户确认后发） */
  const handleNudgePrefill = useCallback((text: string) => {
    setInput(text);
    inputRef.current?.focus();
  }, []);

  // ---------- 状态页：检测中 / 禁用 / 离线 ----------
  if (statusError) {
    return (
      <CenteredState
        icon={<Bot className="h-8 w-8 text-gold" />}
        title="无法连接科研助手服务"
        desc={statusError}
        action={
          <Button onClick={checkStatus} variant="outline">
            <RefreshCw className="mr-2 h-4 w-4" />
            重新检测
          </Button>
        }
      />
    );
  }
  if (status === null) {
    return (
      <div className="space-y-4">
        <Skeleton className="h-8 w-48" />
        <Skeleton className="h-[60dvh] w-full" />
      </div>
    );
  }
  // ---------- 主界面 ----------
  return (
    <div className="flex h-[calc(100dvh-4rem)] flex-col gap-4">
      {/* 页头 */}
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2.5">
          <h1 className="text-2xl font-semibold text-foreground">科研助手</h1>
          {ASSISTANT_MOCK && (
            <span className="rounded-full border border-gold/50 bg-gold-muted px-2 py-0.5 text-[11px] text-gold-foreground">
              Mock 模式
            </span>
          )}
        </div>
        <div className="flex items-center gap-2">
          <Button size="sm" onClick={handleNewSession} disabled={!status.enabled || streaming || newSessionBusy}>
            <MessageSquarePlus className="mr-1.5 h-4 w-4" />
            {newSessionBusy ? '创建中…' : '新建会话'}
          </Button>
          <DropdownMenu>
            <DropdownMenuTrigger asChild>
              <Button size="icon" variant="outline" aria-label="更多助手操作">
                <MoreHorizontal className="h-4 w-4" />
              </Button>
            </DropdownMenuTrigger>
            <DropdownMenuContent align="end">
              <DropdownMenuItem onSelect={() => void openReports()}>研究报告</DropdownMenuItem>
              <DropdownMenuItem onSelect={() => setMemoryOpen(true)}>记忆与技能</DropdownMenuItem>
            </DropdownMenuContent>
          </DropdownMenu>
        </div>
      </div>

      {!status.enabled && (
        <div role="status" className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-border bg-muted/50 px-4 py-2 text-sm">
          <span>配置模型后可发起新对话和深度研究。历史会话与报告仍可查看。</span>
          <Button asChild size="sm" variant="outline">
            <Link to="/settings"><SettingsIcon className="h-4 w-4" />配置模型</Link>
          </Button>
        </div>
      )}

      {/* V2.2 主动能力：今日科研日报卡 + 连续失败提醒条 */}
      <DailyBriefCard />
      <NudgeBar onPrefill={handleNudgePrefill} disabled={streaming} />

      <div className="flex min-h-0 flex-1 flex-col gap-4 md:flex-row md:gap-1">
        {/* 左侧会话列表：窄屏时变为顶部横向滚动条；md 以上可拖拽调宽。
            v2.20.1：可整体收起——收起后只留一条窄条（md 竖向 / 窄屏横向各一个展开按钮），
            此时不渲染拖拽手柄；宽度由 useResizableWidth 保留，展开即恢复上次拖出的宽度 */}
        <aside
          id="assistant-session-list"
          data-sessions-collapsed={sessionList.collapsed ? '1' : '0'}
          style={{
            '--sb-w': `${sessionList.collapsed ? SESSIONS_RAIL_WIDTH : sidebar.width}px`,
          } as React.CSSProperties}
          className={cn(
            'flex shrink-0 gap-1.5 overflow-x-auto pb-1',
            'transition-[width] duration-200 ease-out motion-reduce:transition-none',
            sessionList.collapsed
              ? 'md:w-[var(--sb-w)] md:flex-col md:overflow-hidden md:rounded-xl md:border md:border-border md:bg-card md:p-1'
              : 'md:w-[var(--sb-w)] md:flex-col md:overflow-y-auto md:overflow-x-hidden md:rounded-xl md:border md:border-border md:bg-card md:p-2 md:pb-2',
          )}
        >
          {sessionList.collapsed ? (
            /* 收起态：窄条内的展开按钮（图标 + title + aria-expanded） */
            <button
              type="button"
              onClick={() => sessionList.setCollapsed(false)}
              aria-expanded={false}
              aria-controls="assistant-session-list"
              aria-label="展开会话列表"
              title="展开会话列表"
              className="flex h-8 shrink-0 items-center justify-center gap-1.5 rounded-lg px-2 text-xs text-muted-foreground transition-colors hover:bg-accent/50 hover:text-foreground focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-gold md:h-9 md:w-9 md:px-0"
            >
              <PanelLeftOpen className="h-4 w-4 shrink-0" />
              <span className="md:hidden">展开会话列表</span>
            </button>
          ) : (
            <>
              {/* 列表头：md 以上显示「会话列表」小标题 + 收起按钮；窄屏只留图标按钮 */}
              <div className="flex shrink-0 items-center gap-1 md:mb-1 md:w-full md:justify-between md:px-1">
                <span className="hidden text-[11px] font-medium text-muted-foreground md:inline">
                  会话列表
                </span>
                <button
                  type="button"
                  onClick={() => sessionList.setCollapsed(true)}
                  aria-expanded
                  aria-controls="assistant-session-list"
                  aria-label="收起会话列表"
                  title="收起会话列表"
                  className="flex h-8 w-7 shrink-0 items-center justify-center rounded-lg text-muted-foreground transition-colors hover:bg-accent hover:text-foreground focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-gold md:h-7 md:w-7"
                >
                  <PanelLeftClose className="h-3.5 w-3.5" />
                </button>
              </div>

              {sessions.length === 0 && (
                <p className="hidden px-2 py-3 text-xs text-muted-foreground md:block">
                  暂无历史会话
                </p>
              )}
              {sessions.map((s) => (
                <div
                  key={s.session_id}
                  className="group relative shrink-0"
                >
                  <button
                    type="button"
                    onClick={() => s.session_id !== activeId && !streaming && openSession(s.session_id)}
                    className={cn(
                      'w-full rounded-lg px-3 py-2 pr-14 text-left text-sm transition-colors',
                      'max-w-40 truncate md:max-w-none',
                      s.session_id === activeId
                        ? 'bg-accent font-medium text-accent-foreground shadow-[inset_2px_0_0_0_hsl(var(--gold))]'
                        : 'text-muted-foreground hover:bg-accent/50 hover:text-foreground',
                    )}
                    title={s.title}
                  >
                    <span className="block truncate">{s.title || '未命名会话'}</span>
                    <span className="mt-0.5 hidden text-[11px] text-muted-foreground/70 md:block">
                      {s.message_count} 条消息 · {(s.updated_at || '').slice(0, 10)}
                    </span>
                  </button>
                  {/* 重命名入口（v1.5.4）：铅笔图标 → 弹窗改标题 */}
                  <button
                    type="button"
                    title="重命名会话"
                    aria-label="重命名会话"
                    onClick={(e) => {
                      e.stopPropagation();
                      setRenameTarget(s);
                      setRenameValue(s.title || '');
                    }}
                    className="absolute right-1.5 top-1/2 -translate-y-1/2 rounded p-1 text-muted-foreground opacity-0 transition-opacity hover:bg-accent hover:text-foreground group-hover:opacity-100 focus:opacity-100"
                  >
                    <Pencil className="h-3.5 w-3.5" />
                  </button>
                  {/* 删除入口（v1.7.0）：✕ 图标 → 二次确认弹窗 */}
                  <button
                    type="button"
                    title="删除会话"
                    aria-label="删除会话"
                    onClick={(e) => {
                      e.stopPropagation();
                      if (!streaming) setPendingSessionDelete(s);
                    }}
                    className="absolute right-7 top-1/2 -translate-y-1/2 rounded p-1 text-muted-foreground opacity-0 transition-opacity hover:bg-destructive/10 hover:text-destructive group-hover:opacity-100 focus:opacity-100"
                  >
                    <Trash2 className="h-3.5 w-3.5" />
                  </button>
                </div>
              ))}
            </>
          )}
        </aside>

        {/* 会话列表 ↔ 对话区 分隔条（v1.9.3：拖动调宽，双击恢复默认）
            v2.20.1：列表收起时整个手柄不渲染，避免在窄条上误拖 */}
        {!sessionList.collapsed && (
          <Resizer handleProps={sidebar.handleProps} dragging={sidebar.dragging}
                   label="调整会话列表宽度" className="my-2" />
        )}

        {/* 右侧对话区：限高 + 内部滚动（同 dialog 90dvh 模式思路）
            v1.9.3：md 以上可拖右缘分隔条调整对话区宽度（双击恢复铺满） */}
        <section
          style={chat.width ? { maxWidth: `${chat.width}px` } : undefined}
          className="flex min-h-0 flex-1 flex-col overflow-hidden rounded-xl border border-border bg-card">
          {/* 上下文提示条（从方案迭代转入时显示） */}
          {activeContext && (
            <div className="border-b border-gold/30 bg-gold-muted/40 px-4 py-2 text-xs text-muted-foreground">
              已关联上下文
              {activeContext.favorite_id ? `：收藏 ${activeContext.favorite_id}` : ''}
              {activeContext.record_id && (
                <Link className="ml-2 font-medium text-primary hover:underline"
                      to={`/records?${new URLSearchParams({ record_id: activeContext.record_id })}`}>
                  实验记录 {activeContext.record_id}
                </Link>
              )}
              {Array.isArray(activeContext.suggestion_ids) &&
                ` · ${activeContext.suggestion_ids.length} 条迭代建议`}
            </div>
          )}

          {/* 一对话一报告工具栏（v1.7.0） */}
          {activeId && (activeReport || status.enabled) && (
            <div className="flex items-center justify-between gap-2 border-b border-border px-4 py-2">
              <span className="truncate text-xs text-muted-foreground">
                {activeReport
                  ? `本会话综合报告 v${activeReport.version}（更新 = 追加新进展）`
                  : '综合报告：整合本会话全部问答与深度研究产出'}
              </span>
              <div className="flex shrink-0 items-center gap-1.5">
                {activeReport && (
                  <Button
                    size="sm"
                    variant="ghost"
                    onClick={() => void openSavedReport(activeReport.report_id)}
                    disabled={sessionReportStreaming || streaming}
                    title="查看已生成的综合报告（含参考文献链接）"
                  >
                    <Eye className="mr-1.5 h-3.5 w-3.5" />
                    查看报告
                  </Button>
                )}
                {status.enabled && <Button
                  size="sm"
                  variant="outline"
                  onClick={() => void generateSessionReport()}
                  disabled={sessionReportStreaming || streaming}
                  className="shrink-0"
                >
                  <FilePlus2 className="mr-1.5 h-3.5 w-3.5" />
                  {sessionReportStreaming
                    ? '生成中…'
                    : activeReport
                      ? '更新报告'
                      : '生成综合报告'}
                </Button>}
              </div>
            </div>
          )}

          {/* 深度研究计划卡（v1.6.0：步骤逐步打勾） */}
          {researchMode && researchPlan && (
            <div className="border-b border-gold/30 bg-gold-muted/40 px-4 py-2 text-xs">
              <p className="font-medium text-gold-foreground">
                研究计划{researchPlan.summary ? `：${researchPlan.summary}` : ''}
              </p>
              <ol className="mt-1 space-y-0.5 text-muted-foreground">
                {researchPlan.steps.map((s, i) => (
                  <li key={i} className="flex items-start gap-1.5">
                    {researchStepDone[i] ? (
                      <CheckCircle2 className="mt-0.5 h-3 w-3 shrink-0 text-success" />
                    ) : (
                      <Circle className="mt-0.5 h-3 w-3 shrink-0" />
                    )}
                    <span>{s.title}{s.note ? ` — ${s.note}` : ''}</span>
                  </li>
                ))}
              </ol>
            </div>
          )}

          {/* 消息滚动区 */}
          <div ref={scrollRef} className="min-h-0 flex-1 space-y-4 overflow-y-auto px-4 py-4">
            {loadingSession ? (
              <div className="space-y-3 pt-2">
                <Skeleton className="h-12 w-2/3" />
                <Skeleton className="ml-auto h-10 w-1/2" />
                <Skeleton className="h-16 w-3/4" />
              </div>
            ) : messages.length === 0 ? (
              <div className="flex h-full flex-col items-center justify-center gap-3 text-center">
                <img
                  src={notebookIllustration}
                  alt=""
                  width={360}
                  height={240}
                  decoding="async"
                  className="h-auto w-28 max-w-full shrink-0 sm:w-36"
                />
                {status.enabled ? <p className="text-sm text-muted-foreground">
                  我是你的 COF 成膜科研助手，可以结合收藏单体、实验记录与迭代建议一起分析。
                  <br />
                  在下方输入问题开始对话，或从「方案迭代」页一键转入。
                </p> : <p className="text-sm text-muted-foreground">从会话列表选择一条历史对话。</p>}
              </div>
            ) : (
              messages.map((m) => (
                <MessageBubble
                  key={m.id}
                  message={m}
                  onConfirmDecision={handleConfirmDecision}
                  confirmBusy={confirmBusy}
                />
              ))
            )}

            {/* 网络中断重试入口 */}
            {canRetry && !streaming && (
              <div className="flex justify-start pl-9">
                <Button size="sm" variant="outline" onClick={retryLast}>
                  <RefreshCw className="mr-1.5 h-3.5 w-3.5" />
                  重试上一条
                </Button>
              </div>
            )}
          </div>

          {/* 输入区 */}
          {status.enabled && <div className="border-t border-border p-3">
            <div className="mb-2 flex flex-wrap items-center gap-2">
              <div role="group" aria-label="提问模式" className="flex rounded-lg border border-border p-0.5">
                <Button size="sm" variant={researchMode ? 'ghost' : 'secondary'} aria-pressed={!researchMode}
                        disabled={streaming} onClick={() => setResearchMode(false)}>
                  对话
                </Button>
                <Button size="sm" variant={researchMode ? 'secondary' : 'ghost'} aria-pressed={researchMode}
                        disabled={streaming} onClick={() => setResearchMode(true)}>
                  深度研究
                </Button>
              </div>
              {researchMode && (
                <label className="flex items-center gap-2 text-xs text-muted-foreground">
                  检索范围
                  <select value={researchScope} disabled={streaming}
                          onChange={(event) => setResearchScope(event.target.value as typeof researchScope)}
                          className="h-8 rounded-md border border-border bg-card px-2 text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring">
                    <option value="local">本地资料</option>
                    <option value="academic">本地与学术检索</option>
                    <option value="web">本地、学术与网页</option>
                  </select>
                </label>
              )}
            </div>
            {/* 待发送附件 chips（可删除重传） */}
            {pendingFiles.length > 0 && (
              <div className="mb-2 flex flex-wrap gap-1.5">
                {pendingFiles.map((f, i) => {
                  const isImage = /\.(png|jpe?g|webp)$/i.test(f.name);
                  return (
                    <span
                      key={`${f.name}-${i}`}
                      className="inline-flex max-w-56 items-center gap-1.5 rounded-md border border-border bg-muted/60 px-2 py-1 text-xs text-foreground"
                      title={`${f.name}（${(f.size / 1024).toFixed(0)}KB）`}
                    >
                      {isImage ? (
                        <ImageIcon className="h-3 w-3 shrink-0 text-muted-foreground" />
                      ) : (
                        <FileText className="h-3 w-3 shrink-0 text-muted-foreground" />
                      )}
                      <span className="truncate">{f.name}</span>
                      <button
                        type="button"
                        title="移除附件"
                        disabled={streaming || uploading}
                        onClick={() => removePendingFile(i)}
                        className="shrink-0 text-muted-foreground hover:text-destructive"
                      >
                        <X className="h-3 w-3" />
                      </button>
                    </span>
                  );
                })}
              </div>
            )}
            {/* P6：带了图片但没配视觉模型 → 如实提醒（不阻断发送） */}
            {visionOk === false
              && pendingFiles.some((f) => /\.(png|jpe?g|webp)$/i.test(f.name)) && (
              <p className="mb-2 text-xs text-warning">
                未配置视觉模型：图片可能无法被识别。请到「设置 → 文献解析 LLM → 视觉读图」
                开启并填写模型名（可沿用解析端点/Key）。
              </p>
            )}
            <div className="flex items-end gap-2">
              {/* 附件选择（隐藏 input） */}
              <input
                ref={fileInputRef}
                type="file"
                multiple
                accept={ATTACHMENT_ACCEPT}
                className="hidden"
                onChange={(e) => {
                  if (e.target.files) addFiles(e.target.files);
                  e.target.value = '';
                }}
              />
              <Button
                variant="outline"
                onClick={() => fileInputRef.current?.click()}
                disabled={streaming || uploading || pendingFiles.length >= ATTACHMENT_MAX_COUNT}
                className="h-9 w-9 shrink-0 p-0"
                title={`添加附件（图片/文档，单个 ≤10MB，最多 ${ATTACHMENT_MAX_COUNT} 个）`}
              >
                <Paperclip className="h-4 w-4" />
              </Button>
              {desktopCapture && (
                <Button
                  variant="outline"
                  onClick={() => void captureScreen()}
                  disabled={streaming || uploading || capturing
                            || pendingFiles.length >= ATTACHMENT_MAX_COUNT}
                  className="h-9 w-9 shrink-0 p-0"
                  title="截取主屏画面并作为附件（可让助手看谱图/结构/曲线）"
                >
                  {capturing
                    ? <Loader2 className="h-4 w-4 animate-spin" />
                    : <Camera className="h-4 w-4" />}
                </Button>
              )}
              <Textarea
                ref={inputRef}
                value={input}
                onChange={(e) => setInput(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing) {
                    e.preventDefault();
                    sendMessage(input);
                  }
                }}
                placeholder="输入问题，Enter 发送，Shift+Enter 换行；可点击左侧回形针附带图片/文档"
                rows={2}
                disabled={streaming || uploading}
                className="max-h-32 resize-none"
              />
              <Button
                onClick={() => sendMessage(input)}
                disabled={streaming || uploading || (!input.trim() && pendingFiles.length === 0)}
                className="h-9 w-9 shrink-0 bg-primary p-0 text-primary-foreground"
              >
                <Send className="h-4 w-4" />
              </Button>
            </div>
            {uploading && (
              <p className="mt-1.5 text-xs text-muted-foreground">附件上传中…</p>
            )}
          </div>}
        </section>

        {/* 对话区右缘分隔条（v1.9.3：拖动调整对话区宽度，双击恢复铺满） */}
        <Resizer handleProps={chat.handleProps} dragging={chat.dragging}
                 label="调整对话区宽度" className="my-2" />
      </div>

      {/* 会话重命名弹窗（v1.5.4） */}
      <Dialog open={renameTarget !== null} onOpenChange={(open) => !open && !renameBusy && setRenameTarget(null)}>
        <DialogContent className="max-w-sm">
          <DialogHeader>
            <DialogTitle>重命名会话</DialogTitle>
          </DialogHeader>
          <Input
            value={renameValue}
            onChange={(e) => setRenameValue(e.target.value)}
            maxLength={80}
            placeholder="如：COF 结合能讨论"
            onKeyDown={(e) => {
              if (e.key === 'Enter' && !e.nativeEvent.isComposing) {
                e.preventDefault();
                void handleRenameSave();
              }
            }}
            autoFocus
          />
          <DialogFooter>
            <Button
              variant="outline"
              onClick={() => setRenameTarget(null)}
              disabled={renameBusy}
            >
              取消
            </Button>
            <Button
              onClick={() => void handleRenameSave()}
              disabled={renameBusy || !renameValue.trim()}
            >
              {renameBusy ? '保存中…' : '保存'}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* 删除会话确认（v1.7.0：二次确认） */}
      <Dialog open={pendingSessionDelete !== null} onOpenChange={(open) => !open && setPendingSessionDelete(null)}>
        <DialogContent className="max-w-sm">
          <DialogHeader>
            <DialogTitle>确认删除该会话？</DialogTitle>
          </DialogHeader>
          <p className="text-sm text-muted-foreground">
            将删除「{pendingSessionDelete?.title ?? ''}」及其全部消息。
            删除后不可恢复。
          </p>
          <DialogFooter>
            <Button variant="outline" onClick={() => setPendingSessionDelete(null)}>
              取消
            </Button>
            <Button
              className="bg-destructive text-destructive-foreground hover:bg-destructive/90"
              onClick={() => void handleDeleteSession()}
            >
              确认删除
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      <Dialog open={memoryOpen} onOpenChange={setMemoryOpen}>
        <DialogContent className="max-h-[85vh] max-w-2xl overflow-y-auto">
          <DialogHeader><DialogTitle>记忆与技能</DialogTitle></DialogHeader>
          <AssistantMemoryCard offline={false} />
        </DialogContent>
      </Dialog>

      {/* 研究报告预览（会话综合报告可以流式生成）。 */}
      <Dialog open={sessionReportOpen} onOpenChange={(open) => !open && !sessionReportStreaming && setSessionReportOpen(false)}>
        <DialogContent className="max-w-2xl">
          <DialogHeader>
            <DialogTitle>{reportPreviewTitle}</DialogTitle>
          </DialogHeader>
          <div className="max-h-[65vh] overflow-y-auto rounded-lg border border-border bg-muted/20 p-4">
            {sessionReportError ? (
              <p className="text-sm text-destructive">{sessionReportError}</p>
            ) : reportPreviewLoading ? (
              <Skeleton className="h-16 w-full" />
            ) : sessionReportMd ? (
              <div className="prose prose-sm max-w-none dark:prose-invert">
                <ReactMarkdown remarkPlugins={[remarkGfm]} components={mdComponents}>
                  {normalizeMarkdownLinks(sessionReportMd)}
                </ReactMarkdown>
              </div>
            ) : (
              <p className="text-sm text-muted-foreground">
                {sessionReportStreaming ? '正在整合对话内容…' : '报告为空'}
              </p>
            )}
            {sessionReportEvidence.length > 0 && (
              <div className="mt-4 border-t border-border pt-3">
                <EvidenceLinks sources={sessionReportEvidence} />
              </div>
            )}
            {/* v1.9.3：结构化引用兜底（refs 里的 URL 始终干净，正文链接异常时也能点） */}
            {sessionReportRefs.length > 0 && (
              <div className="mt-4 border-t border-border pt-3">
                <p className="mb-1.5 text-xs font-medium text-muted-foreground">
                  引用文献（{sessionReportRefs.length}）
                </p>
                <ol className="space-y-1">
                  {sessionReportRefs.map((ref, i) => {
                    const href = ref.doi
                      ? `https://doi.org/${ref.doi.replace(/^https?:\/\/(dx\.)?doi\.org\//i, '')}`
                      : ref.url;
                    return (
                      <li key={`${href}-${i}`} className="flex items-start gap-1.5 text-xs">
                        <span className="w-5 shrink-0 text-right text-muted-foreground">{i + 1}.</span>
                        <span className="min-w-0 flex-1 truncate" title={ref.title || href}>
                          {ref.title || ref.doi || href}
                        </span>
                        {href && /^https?:\/\//i.test(href) && (
                          <button
                            type="button"
                            onClick={() => openExternal(href)}
                            className="shrink-0 rounded border border-gold/40 px-1.5 py-0.5 text-gold hover:bg-gold/10"
                            title={href}
                          >
                            打开
                          </button>
                        )}
                      </li>
                    );
                  })}
                </ol>
              </div>
            )}
          </div>
          {reportPreviewId && (
            <DialogFooter className="flex-row justify-between">
              <a
                href={researchDocxUrl(reportPreviewId)}
                className="inline-flex items-center gap-1 rounded border border-gold/40 px-2 py-1 text-xs text-gold hover:bg-gold/10"
                title="下载 Word 版（含参考文献与 DOI）"
              >
                <FileText className="h-3 w-3" />
                导出 Word
              </a>
              <Button
                variant="outline"
                onClick={() => setSessionReportOpen(false)}
              >
                关闭
              </Button>
            </DialogFooter>
          )}
        </DialogContent>
      </Dialog>

      {/* 研究报告列表弹窗（v1.6.0 P1） */}
      <Dialog open={reportsOpen} onOpenChange={(open) => !open && setReportsOpen(false)}>
        <DialogContent className="max-w-lg">
          <DialogHeader>
            <DialogTitle>研究报告</DialogTitle>
          </DialogHeader>
          <div className="max-h-[60vh] space-y-2 overflow-y-auto">
            {reportsLoading ? (
              <Skeleton className="h-16 w-full" />
            ) : reports.length === 0 ? (
              <p className="py-6 text-center text-sm text-muted-foreground">
                还没有研究报告。切换「深度研究」模式提问即可生成。
              </p>
            ) : (
              reports.map((r) => (
                <div
                  key={r.report_id}
                  className="flex items-center gap-2 rounded-lg border border-border bg-muted/40 px-3 py-2"
                >
                  <div className="min-w-0 flex-1">
                    <p
                      className="truncate text-sm font-medium text-foreground"
                      title={r.title}
                    >
                      {r.title}
                    </p>
                    <p className="text-xs text-muted-foreground">
                      {r.created_at.slice(0, 10)} · {r.ref_count} 条引用
                      {r.kind === 'session' ? ` · 会话报告 v${r.version ?? ''}` : ''}
                    </p>
                  </div>
                  <Button size="sm" variant="outline" onClick={() => {
                    setReportsOpen(false);
                    void openSavedReport(r.report_id);
                  }} disabled={streaming || sessionReportStreaming}>
                    查看
                  </Button>
                  <a
                    href={researchDocxUrl(r.report_id)}
                    className="inline-flex shrink-0 items-center gap-1 rounded border border-gold/40 px-2 py-1 text-xs text-gold hover:bg-gold/10"
                    title="下载 Word 版（含参考文献与 DOI）"
                  >
                    <FileText className="h-3 w-3" />
                    Word
                  </a>
                  <button
                    type="button"
                    title="删除该报告"
                    className="shrink-0 rounded p-1 text-muted-foreground hover:text-destructive"
                    onClick={() => setPendingDelete(r)}
                  >
                    <Trash2 className="h-3.5 w-3.5" />
                  </button>
                </div>
              ))
            )}
          </div>
        </DialogContent>
      </Dialog>

      {/* 删除研究报告确认（复用 Dialog 二次确认） */}
      <Dialog open={pendingDelete !== null} onOpenChange={(open) => !open && setPendingDelete(null)}>
        <DialogContent className="max-w-sm">
          <DialogHeader>
            <DialogTitle>确认删除该报告？</DialogTitle>
          </DialogHeader>
          <p className="text-sm text-muted-foreground">
            将删除「{pendingDelete?.title ?? ''}」。删除后不可恢复。
          </p>
          <DialogFooter>
            <Button variant="outline" onClick={() => setPendingDelete(null)}>
              取消
            </Button>
            <Button
              className="bg-destructive text-destructive-foreground hover:bg-destructive/90"
              onClick={async () => {
                const target = pendingDelete;
                if (!target) return;
                try {
                  await assistantApi.deleteResearchReport(target.report_id);
                  toast.success('研究报告已删除');
                  setReports((prev) =>
                    prev.filter((x) => x.report_id !== target.report_id),
                  );
                  setPendingDelete(null);
                } catch {
                  // 已 toast
                }
              }}
            >
              确认删除
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  );
}

/** 居中状态页（禁用 / 离线） */
function CenteredState({
  icon,
  title,
  desc,
  action,
}: {
  icon: React.ReactNode;
  title: string;
  desc: string;
  action: React.ReactNode;
}) {
  return (
    <div className="flex h-[calc(100dvh-4rem)] items-center justify-center">
      <div className="flex max-w-md flex-col items-center gap-4 rounded-2xl border border-dashed border-gold/50 bg-gold-muted/30 p-10 text-center">
        <div className="flex h-16 w-16 items-center justify-center rounded-full bg-card shadow-sm">
          {icon}
        </div>
        <h1 className="text-xl font-semibold text-foreground">{title}</h1>
        <p className="text-sm leading-relaxed text-muted-foreground">{desc}</p>
        {action}
      </div>
    </div>
  );
}
