/**
 * 科研助手 API 层（严格按前后端契约实现，不得偏离）
 *
 * 契约：
 * - GET  /api/assistant/status           → { enabled, reason }
 * - POST /api/assistant/sessions         → { session_id, title }
 * - GET  /api/assistant/sessions         → { sessions: [...] }
 * - GET  /api/assistant/sessions/{id}    → { session_id, title, context, messages }
 * - POST /api/assistant/uploads          → 附件元信息（multipart，单文件 ≤10MB）
 * - POST /api/assistant/chat (stream)    → SSE，每行 data 为 JSON 事件
 *   （attachments 字段携带 upload_id 列表，≤3 个）
 * - GET  /api/assistant/daily-brief?date=YYYY-MM-DD → 今日科研日报（V2.2）
 * - GET  /api/assistant/nudges           → 连续失败提醒列表（V2.2）
 * - POST /api/assistant/nudges/dismiss   → 登记"知道了"（当日不再提醒）
 *
 * Mock 开关：VITE_ASSISTANT_MOCK=1（或 true）时走本地 mock（见 ./mock.ts），
 * 用于后端未就绪前的自测与日后联调，默认关闭。
 */
import { mockApi } from './mock';

const BASE_URL = '/api/assistant';

/** 是否启用本地 mock（VITE_ASSISTANT_MOCK=1/true，默认关） */
export const ASSISTANT_MOCK =
  import.meta.env.VITE_ASSISTANT_MOCK === '1' ||
  import.meta.env.VITE_ASSISTANT_MOCK === 'true';

// ---------- 契约类型 ----------
export interface AssistantStatus {
  enabled: boolean;
  reason?: string;
}

export interface AssistantSessionMeta {
  session_id: string;
  title: string;
  updated_at: string;
  message_count: number;
}

/** SSE / 历史消息中的工具事件 */
export type AssistantEvidence = {
  paper_id: string;
  review_levels: string[];
} & (
  | { kind: 'pdf_page'; file_id: string; pdf_page: number; role: string; filename: string }
  | { kind: 'experiment'; event_id: string; event_namespace: string; clue: boolean }
);

export interface ToolEvent {
  type: 'tool_call' | 'tool_result' | 'tool_confirm' | 'critic_note' | 'research_report';
  name?: string;
  args?: Record<string, unknown>;
  summary?: string;
  /** 可回读的本地文献页或独立实验坐标。 */
  evidence?: AssistantEvidence[];
  /** tool_result：工具结果完整字数（v1.9.6，用于提示「已截断」） */
  chars?: number;
  is_error?: boolean;
  /** critic_note：引用核验说明（v1.6.0） */
  text?: string;
  /** research_report：深度研究报告落盘事件（v1.6.0） */
  report_id?: string;
  title?: string;
  /** tool_confirm：二次确认令牌（一次性、5 分钟过期） */
  confirm_token?: string;
  /** tool_confirm：影响说明 */
  impact?: string;
  /** tool_confirm：参数摘要 */
  args_summary?: string;
  /** tool_confirm：有效期秒数 */
  expires_in?: number;
  /** tool_result：用户取消的写操作标记 */
  cancelled?: boolean;
  /** 前端本地状态：确认卡已处理（confirmed/cancelled）或来自历史回放（history） */
  resolved?: 'confirmed' | 'cancelled' | 'history';
}

/** 附件元信息（与后端 src/assistant/attachments.py 契约一致） */
export interface AssistantAttachmentMeta {
  upload_id: string;
  filename: string;
  ext: string;
  kind: 'image' | 'document';
  size: number;
  created_at?: string;
}

export interface AssistantMessage {
  role: 'user' | 'assistant' | string;
  content: string;
  tool_events?: ToolEvent[];
  attachments?: AssistantAttachmentMeta[];
  created_at?: string;
}

export interface AssistantSession {
  session_id: string;
  title: string;
  context?: Record<string, unknown>;
  messages: AssistantMessage[];
  /** v1.7.0：一对话一报告指针（无则 null） */
  report?: { report_id: string; version: number; updated_at?: string } | null;
}

/** 会话创建上下文（方案迭代页转入时携带） */
export interface AssistantContext {
  favorite_id?: string;
  record_id?: string;
  ald_smiles?: string;
  amine_smiles?: string;
  suggestion_ids?: string[];
  [key: string]: unknown;
}

// ---------- V2.2 主动能力：日报 / 提醒 ----------
/** 日报中的实验记录条目 */
export interface DailyBriefRecordItem {
  record_id: string;
  experiment_no: string;
  monomers: string;
  outcome: string;
  outcome_zh: string;
  status: string;
  self_summary?: string;
}

/** 日报分段明细条目（v2.2.0.1：按实验进展分段后的单条记录） */
export interface DailyBriefProgressItem {
  record_id: string;
  experiment_no?: string;
  monomers: string;
  /** 结果：**只有 finished / xrd_done 段才有**；进行中段整体缺省（进行中不记结果） */
  outcome?: string;
  outcome_zh?: string;
  self_summary?: string;
  status?: string;
  progress?: string;
  progress_zh?: string;
  /** created=当日新建 | updated=当日更新 */
  change?: 'created' | 'updated';
  /** 该条目进入本次日报的日期（新建/更新日期） */
  change_date?: string;
  experiment_date?: string;
  date?: string;
  date_source?: string;
  /** 已做步骤（时间线最后一条）；无时间线时字段缺省 */
  last_step?: { time_label?: string; description?: string; text?: string };
  attachment_count?: number;
}

/** 日报中的一段实验进展（实验进行中 / 实验结束 / XRD 已完成） */
export interface DailyBriefProgressSegment {
  progress?: string;
  label?: string;
  count?: number;
  created_count?: number;
  updated_count?: number;
  items?: DailyBriefProgressItem[];
}

/** 按实验进展分段的结果（v2.2.0.1 增量字段；老后端不返回） */
export type DailyBriefByProgress = Partial<
  Record<'running' | 'finished' | 'xrd_done', DailyBriefProgressSegment>
>;

/** GET /daily-brief 响应契约 */
export interface DailyBrief {
  date: string;
  llm_enabled: boolean;
  records_created_count: number;
  records_created: DailyBriefRecordItem[];
  records_updated_count: number;
  records_updated: DailyBriefRecordItem[];
  dft_count: number;
  dft_best_e_bind_kcal: number | null;
  favorites_count: number;
  favorites: { favorite_id: string; monomers: string }[];
  literature_count: number;
  literature: { paper_id: string | number | null; title: string }[];
  /** ming 人格点评；LLM 未配置或生成失败时为 null */
  commentary: string | null;
  /**
   * v2.2.0.1：当日实验记录按进展分三段（running / finished / xrd_done）。
   * 进行中段的明细不含任何结果字段。老后端 / 旧数据缺该字段（或三段皆空）时，
   * 卡片回退到 records_created 的既有渲染。
   */
  records_by_progress?: DailyBriefByProgress | null;
}

/** GET /nudges 的单条提醒（v1.6.0 P2 起分两类） */
export interface AssistantNudge {
  /** consecutive_failure=连续失败 | new_mistake=新失误记录 */
  kind?: 'consecutive_failure' | 'new_mistake';
  favorite_id: string;
  monomers: string;
  consecutive_failures?: number;
  latest_mistakes: string;
  suggestion: string;
  /** new_mistake：触发的记录 id */
  record_id?: string;
}

/** 按单体组记忆（v1.6.0 P2）清单条目 */
export interface PairMemoryMeta {
  key: string;
  label: string;
  updated_at: string;
  entries: number;
}

/** 技能（v1.6.0 P2）条目 */
export interface AssistantSkill {
  name: string;
  description: string;
  enabled: boolean;
  source: 'user' | 'builtin';
}

/** 深度研究报告（v1.6.0 P1）列表条目 */
export interface ResearchReportMeta {
  report_id: string;
  title: string;
  created_at: string;
  ref_count: number;
  /** v1.7.0：kind=session 为会话综合报告；question 为单问研究（可无，旧数据） */
  kind?: 'session' | 'question';
  session_id?: string | null;
  version?: number | null;
}

/** 研究报告的结构化引用（v1.9.3：正文链接兜底 —— refs 里 URL 始终干净） */
export interface ResearchReportRef {
  title: string;
  doi: string;
  url: string;
  source?: string;
}

/** 深度研究报告详情（GET /research/reports/{id}） */
export interface ResearchReportDetail {
  report_id: string;
  question: string;
  title: string;
  created_at: string;
  markdown: string;
  refs: ResearchReportRef[];
  evidence?: AssistantEvidence[];
  allow_web?: boolean;
  kind?: 'session' | 'question';
  session_id?: string | null;
  version?: number | null;
}

/** 深度研究报告 Word 导出地址（浏览器直接下载） */
export function researchDocxUrl(reportId: string): string {
  return `${BASE_URL}/research/reports/${encodeURIComponent(reportId)}/export.docx`;
}

// ---------- SSE 事件 ----------
export type AssistantSseEvent =
  | { type: 'token'; text: string }
  | { type: 'tool_call'; name: string; args?: Record<string, unknown> }
  | { type: 'tool_result'; name: string; summary?: string; chars?: number; is_error?: boolean; cancelled?: boolean; evidence?: AssistantEvidence[] }
  | {
      type: 'tool_confirm';
      confirm_token: string;
      name: string;
      args?: Record<string, unknown>;
      args_summary?: string;
      impact?: string;
      expires_in?: number;
    }
  | { type: 'done'; session_id?: string }
  | { type: 'error'; message: string }
  | { type: 'critic_note'; text: string }
  // 深度研究（v1.6.0 P1）
  | { type: 'plan'; summary?: string; steps: { title: string; note?: string }[] }
  | { type: 'step_start'; index: number; title: string }
  | { type: 'step_done'; index: number; title: string; summary?: string }
  | {
      type: 'report';
      report_id: string;
      title: string;
      /** v1.7.0：会话综合报告携带 */
      session_id?: string | null;
      version?: number;
    };

/** 后端未连接错误（网络层失败），页面据此显示重试 */
export class AssistantUnavailableError extends Error {
  constructor(message = '无法连接科研助手服务，请确认后端已启动') {
    super(message);
    this.name = 'AssistantUnavailableError';
  }
}

// ---------- 普通请求 ----------
async function request<T>(path: string, options: { method?: string; body?: unknown } = {}): Promise<T> {
  const { method = 'GET', body } = options;
  let res: Response;
  try {
    res = await fetch(`${BASE_URL}${path}`, {
      method,
      headers: body !== undefined ? { 'Content-Type': 'application/json' } : undefined,
      body: body !== undefined ? JSON.stringify(body) : undefined,
    });
  } catch {
    throw new AssistantUnavailableError();
  }
  if (!res.ok) {
    let message = `请求失败（${res.status}）`;
    try {
      const data = await res.json();
      if (typeof data?.detail === 'string') message = data.detail;
      else if (typeof data?.message === 'string') message = data.message;
    } catch {
      // 保留默认提示
    }
    throw new Error(message);
  }
  return (await res.json()) as T;
}

// ---------- SSE 解析（POST 流式不能用 EventSource，用 fetch + ReadableStream） ----------
/**
 * 从 ReadableStream 中解析 SSE：按行拆分，取 "data: " 行解析 JSON。
 * 兼容 data 行跨 chunk、同一 chunk 多行、CRLF。
 */
export async function* parseSseStream(
  stream: ReadableStream<Uint8Array>,
): AsyncGenerator<AssistantSseEvent> {
  const reader = stream.getReader();
  const decoder = new TextDecoder();
  let buffer = '';
  try {
    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      // SSE 事件以空行分隔；此处按行处理，data 行即完整 JSON（契约约定）
      let idx: number;
      while ((idx = buffer.indexOf('\n')) !== -1) {
        const line = buffer.slice(0, idx).replace(/\r$/, '');
        buffer = buffer.slice(idx + 1);
        const trimmed = line.trim();
        if (!trimmed.startsWith('data:')) continue;
        const payload = trimmed.slice(5).trim();
        if (!payload || payload === '[DONE]') continue;
        try {
          yield JSON.parse(payload) as AssistantSseEvent;
        } catch {
          // 忽略非 JSON 的 data 行（如心跳注释）
        }
      }
    }
    // 冲刷尾部残留（无换行结尾的最后一行）
    const tail = buffer.trim();
    if (tail.startsWith('data:')) {
      const payload = tail.slice(5).trim();
      if (payload && payload !== '[DONE]') {
        try {
          yield JSON.parse(payload) as AssistantSseEvent;
        } catch {
          /* ignore */
        }
      }
    }
  } finally {
    reader.releaseLock();
  }
}

// ---------- 附件上传（multipart，不在共享 request 封装内） ----------

/** 附件大小上限（与后端一致：10MB） */
export const ATTACHMENT_MAX_BYTES = 10 * 1024 * 1024;
/** 单条消息附件数上限（与后端一致） */
export const ATTACHMENT_MAX_COUNT = 3;
/** 允许的文件类型（图片 + 文档，与后端白名单一致） */
export const ATTACHMENT_ACCEPT = '.png,.jpg,.jpeg,.webp,.txt,.md,.json,.csv,.docx,.pdf';

/** 客户端预校验附件（类型/大小）；返回错误文案，合法返回 null */
export function validateAttachmentFile(file: File): string | null {
  const ext = `.${(file.name.split('.').pop() || '').toLowerCase()}`;
  if (!ATTACHMENT_ACCEPT.split(',').includes(ext)) {
    return `不支持的附件类型「${ext}」：图片仅支持 png/jpg/jpeg/webp，文档仅支持 txt/md/json/csv/docx/pdf`;
  }
  if (file.size > ATTACHMENT_MAX_BYTES) {
    return `附件「${file.name}」超过大小限制（10MB）`;
  }
  if (file.size === 0) return `附件「${file.name}」内容为空`;
  return null;
}

/** 上传附件，返回元信息（含 upload_id） */
export async function uploadAttachment(file: File): Promise<AssistantAttachmentMeta> {
  if (ASSISTANT_MOCK) return mockApi.uploadAttachment(file);
  const form = new FormData();
  form.append('file', file);
  let res: Response;
  try {
    res = await fetch(`${BASE_URL}/uploads`, { method: 'POST', body: form });
  } catch {
    throw new AssistantUnavailableError();
  }
  if (!res.ok) {
    let message = `上传失败（${res.status}）`;
    try {
      const data = await res.json();
      if (typeof data?.detail === 'string') message = data.detail;
      else if (typeof data?.message === 'string') message = data.message;
    } catch {
      /* 保留默认提示 */
    }
    throw new Error(message);
  }
  return (await res.json()) as AssistantAttachmentMeta;
}

// ---------- 契约 API ----------
export const assistantApi = {
  /** 助手开关状态（静默，不弹 toast） */
  status(): Promise<AssistantStatus> {
    if (ASSISTANT_MOCK) return mockApi.status();
    return request<AssistantStatus>('/status');
  },

  /** 会话列表（按 updated_at 排序由页面负责） */
  async listSessions(): Promise<AssistantSessionMeta[]> {
    if (ASSISTANT_MOCK) return mockApi.listSessions();
    const data = await request<{ sessions: AssistantSessionMeta[] }>('/sessions');
    return data.sessions ?? [];
  },

  /** 新建会话 */
  createSession(body: { title?: string; context?: AssistantContext }): Promise<{ session_id: string; title: string }> {
    if (ASSISTANT_MOCK) return mockApi.createSession(body);
    return request('/sessions', { method: 'POST', body });
  },

  /** 会话详情（含历史消息） */
  getSession(sessionId: string): Promise<AssistantSession> {
    if (ASSISTANT_MOCK) return mockApi.getSession(sessionId);
    return request(`/sessions/${encodeURIComponent(sessionId)}`);
  },

  /** 重命名会话标题（v1.5.4）：只改 meta.title，消息内容不动 */
  renameSession(sessionId: string, title: string): Promise<{ session_id: string; title: string }> {
    if (ASSISTANT_MOCK) return mockApi.renameSession(sessionId, title);
    return request(`/sessions/${encodeURIComponent(sessionId)}/title`, {
      method: 'PATCH',
      body: { title },
    });
  },

  /** 删除会话（v1.7.0）：物理删除 jsonl，附件文件保留 */
  deleteSession(sessionId: string): Promise<{ deleted: boolean; session_id: string }> {
    if (ASSISTANT_MOCK) return mockApi.deleteSession(sessionId);
    return request(`/sessions/${encodeURIComponent(sessionId)}`, {
      method: 'DELETE',
    });
  },

  /** 会话综合报告（v1.7.0，一对话一报告）：SSE 生成/更新流 */
  async sessionReportStream(sessionId: string): Promise<ReadableStream<Uint8Array>> {
    if (ASSISTANT_MOCK) return mockApi.sessionReportStream(sessionId);
    let res: Response;
    try {
      res = await fetch(`${BASE_URL}/sessions/${encodeURIComponent(sessionId)}/report`, {
        method: 'POST',
      });
    } catch {
      throw new AssistantUnavailableError();
    }
    if (!res.ok) {
      let message = `请求失败（${res.status}）`;
      try {
        const data = await res.json();
        if (typeof data?.detail === 'string') message = data.detail;
        else if (typeof data?.message === 'string') message = data.message;
      } catch {
        /* 保留默认 */
      }
      throw new Error(message);
    }
    if (!res.body) throw new AssistantUnavailableError('响应不含数据流');
    return res.body;
  },

  /** 深度研究（v1.6.0 P1）：SSE 研究流（plan → 检索 → 批判 → 报告） */
  async researchStream(body: {
    question: string;
    allow_web?: boolean;
    local_only?: boolean;
    /** v1.7.0：关联会话（报告计入该会话综合报告） */
    session_id?: string;
    /** v1.9.3（问题 4.2）：附件 upload_id 列表（≤3；文档文本作为研究证据） */
    attachments?: string[];
  }): Promise<ReadableStream<Uint8Array>> {
    let res: Response;
    try {
      res = await fetch(`${BASE_URL}/research`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
      });
    } catch {
      throw new AssistantUnavailableError();
    }
    if (!res.ok) {
      let message = `请求失败（${res.status}）`;
      try {
        const data = await res.json();
        if (typeof data?.detail === 'string') message = data.detail;
        else if (typeof data?.message === 'string') message = data.message;
      } catch {
        /* 保留默认 */
      }
      throw new Error(message);
    }
    if (!res.body) throw new AssistantUnavailableError('响应不含数据流');
    return res.body;
  },

  /** 研究报告列表（created_at 倒序） */
  async listResearchReports(): Promise<ResearchReportMeta[]> {
    const data = await request<{ reports: ResearchReportMeta[] }>(
      '/research/reports');
    return data.reports ?? [];
  },

  /** 研究报告详情（markdown 全文 + 结构化引用清单；v1.9.3 弹窗渲染用） */
  getResearchReport(reportId: string): Promise<ResearchReportDetail> {
    return request(`/research/reports/${encodeURIComponent(reportId)}`);
  },

  /** 删除研究报告 */
  deleteResearchReport(reportId: string): Promise<{ deleted: boolean; report_id: string }> {
    return request(`/research/reports/${encodeURIComponent(reportId)}`, {
      method: 'DELETE',
    });
  },

  /**
   * 发送消息并以 SSE 流式接收回复。
   * 返回解析后的事件流；网络层失败抛 AssistantUnavailableError。
   */
  async chatStream(body: {
    session_id?: string;
    message: string;
    context?: AssistantContext;
    attachments?: string[];
    stream: true;
  }): Promise<ReadableStream<Uint8Array>> {
    if (ASSISTANT_MOCK) return mockApi.chatStream(body);
    let res: Response;
    try {
      res = await fetch(`${BASE_URL}/chat`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
      });
    } catch {
      throw new AssistantUnavailableError();
    }
    if (!res.ok) {
      let message = `请求失败（${res.status}）`;
      try {
        const data = await res.json();
        if (typeof data?.detail === 'string') message = data.detail;
        else if (typeof data?.message === 'string') message = data.message;
      } catch {
        /* 保留默认 */
      }
      throw new Error(message);
    }
    if (!res.body) throw new AssistantUnavailableError('响应不含数据流');
    return res.body;
  },

  /**
   * 写操作二次确认：确认 / 取消后服务端执行（或注入拒绝）并 SSE 续跑对话。
   * 返回解析后的事件流；网络层失败抛 AssistantUnavailableError。
   */
  async confirmTool(body: {
    session_id: string;
    confirm_token: string;
    decision: 'confirm' | 'cancel';
    args?: Record<string, unknown>;
  }): Promise<ReadableStream<Uint8Array>> {
    if (ASSISTANT_MOCK) return mockApi.confirmTool(body);
    let res: Response;
    try {
      res = await fetch(`${BASE_URL}/chat/confirm`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
      });
    } catch {
      throw new AssistantUnavailableError();
    }
    if (!res.ok) {
      let message = `请求失败（${res.status}）`;
      try {
        const data = await res.json();
        if (typeof data?.detail === 'string') message = data.detail;
        else if (typeof data?.message === 'string') message = data.message;
      } catch {
        /* 保留默认 */
      }
      throw new Error(message);
    }
    if (!res.body) throw new AssistantUnavailableError('响应不含数据流');
    return res.body;
  },

  /** 今日科研日报（V2.2）：date 可选（YYYY-MM-DD），缺省今天 */
  dailyBrief(date?: string): Promise<DailyBrief> {
    if (ASSISTANT_MOCK) return mockApi.dailyBrief();
    const qs = date ? `?date=${encodeURIComponent(date)}` : '';
    return request<DailyBrief>(`/daily-brief${qs}`);
  },

  /** 连续失败提醒列表（V2.2，已过滤当日 dismiss） */
  async nudges(): Promise<AssistantNudge[]> {
    if (ASSISTANT_MOCK) return mockApi.nudges();
    const data = await request<{ nudges: AssistantNudge[] }>('/nudges');
    return data.nudges ?? [];
  },

  /** 登记"知道了"：该收藏当日不再提醒；返回最新提醒列表 */
  async dismissNudge(favoriteId: string): Promise<AssistantNudge[]> {
    if (ASSISTANT_MOCK) return mockApi.dismissNudge(favoriteId);
    const data = await request<{ nudges: AssistantNudge[] }>('/nudges/dismiss', {
      method: 'POST',
      body: { favorite_id: favoriteId },
    });
    return data.nudges ?? [];
  },

  /** 按单体组记忆清单（v1.6.0 P2） */
  async pairMemories(): Promise<PairMemoryMeta[]> {
    const data = await request<{ memories: PairMemoryMeta[] }>('/pair-memories');
    return data.memories ?? [];
  },

  /** 删除某组记忆（v1.6.0 P2） */
  deletePairMemory(key: string): Promise<{ deleted: boolean; key: string }> {
    return request(`/pair-memories/${encodeURIComponent(key)}`, {
      method: 'DELETE',
    });
  },

  /** 技能清单（v1.6.0 P2） */
  async skills(): Promise<AssistantSkill[]> {
    const data = await request<{ skills: AssistantSkill[] }>('/skills');
    return data.skills ?? [];
  },

  /** 切换技能开关（v1.6.0 P2） */
  setSkillEnabled(name: string, enabled: boolean): Promise<{ saved: boolean; name: string; skills: AssistantSkill[] }> {
    return request(`/skills/${encodeURIComponent(name)}`, {
      method: 'PUT',
      body: { enabled },
    });
  },
};
