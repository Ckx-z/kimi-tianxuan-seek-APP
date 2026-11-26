/**
 * 实验记录页本地 API 辅助（不修改共享 @/lib/api）
 * 说明：后端 GET /api/records 返回 { records: [...] }、GET /api/favorites 返回 { favorites: [...] }，
 * 与共享 api.ts 中 recordsApi.list 的裸数组假设不一致，因此本页自建 fetch 封装。
 * 错误处理约定与 @/lib/api 一致：失败弹中文 toast 并抛出 Error。
 */
import { toast } from 'sonner';

/** 后端不可用时抛出此错误，调用方据此做降级展示 */
export class BackendUnavailableError extends Error {
  constructor(message = '后端未连接，请确认 FastAPI 服务已启动（http://localhost:8000）') {
    super(message);
    this.name = 'BackendUnavailableError';
  }
}

/** 统一请求封装 */
async function request<T>(path: string, options: { method?: string; body?: unknown; silent?: boolean } = {}): Promise<T> {
  const { method = 'GET', body, silent = false } = options;
  let res: Response;
  try {
    res = await fetch(`/api${path}`, {
      method,
      headers: body !== undefined ? { 'Content-Type': 'application/json' } : undefined,
      body: body !== undefined ? JSON.stringify(body) : undefined,
    });
  } catch {
    const err = new BackendUnavailableError();
    if (!silent) toast.error(err.message);
    throw err;
  }
  if (!res.ok) {
    let message = `请求失败（${res.status}）`;
    try {
      const data = await res.json();
      if (typeof data?.detail === 'string') message = data.detail;
    } catch {
      // 非 JSON 响应，保留默认提示
    }
    if (!silent) toast.error(message);
    throw new Error(message);
  }
  if (res.status === 204) return undefined as T;
  return (await res.json()) as T;
}

/** multipart 请求封装（附件上传，不带 JSON Content-Type） */
async function requestForm<T>(path: string, form: FormData): Promise<T> {
  let res: Response;
  try {
    res = await fetch(`/api${path}`, { method: 'POST', body: form });
  } catch {
    const err = new BackendUnavailableError();
    toast.error(err.message);
    throw err;
  }
  if (!res.ok) {
    let message = `请求失败（${res.status}）`;
    try {
      const data = await res.json();
      if (typeof data?.detail === 'string') message = data.detail;
    } catch {
      // 非 JSON 响应，保留默认提示
    }
    toast.error(message);
    throw new Error(message);
  }
  return (await res.json()) as T;
}

// ---------- 本地类型（与后端 records/favorites 存储契约一致） ----------

/** 单体对象 */
export interface MonomerObj {
  smiles: string;
  cas: string;
  name: string;
}

/** 收藏条目 */
export interface FavoriteItem {
  id: string;
  /** 归属收藏夹 id（P2 收藏夹体系；旧数据由后端迁移补齐） */
  folder_id?: string;
  aldehyde: MonomerObj;
  amine: MonomerObj;
  latest_prediction?: { score?: number; std?: number; ood?: string } | null;
  /** DFT 结果快照（P3 起由 DFT 页写入；关联选择器据此标注「含DFT数据」） */
  dft_snapshot?: { e_bind_kcal?: number; method?: string; [key: string]: unknown } | null;
  notes?: string;
  experiment_record_ids?: string[];
}

/** 收藏夹（列表接口附带收藏数） */
export interface FolderItem {
  id: string;
  name: string;
  created_at?: string;
  favorite_count?: number;
}

/** 时间点条目附件元数据 */
export interface AttachmentMeta {
  attachment_id: string;
  filename: string;
  ext: string;
  is_image: boolean;
  size: number;
  uploaded_at?: string;
}

/** 时间点记录条目（实验过程时间线） */
export interface TimelineEntry {
  entry_id: string;
  /** 时间标注：日期时间或「第几天/第几小时」 */
  time_label: string;
  /** 实验过程描述 */
  description: string;
  attachments: AttachmentMeta[];
}

/** 实验进展（v2.2.0，与 status 独立维度，三选一互斥） */
export type RecordProgress = 'running' | 'finished' | 'xrd_done';

/**
 * 文献关联（v2.2.0.2「讨论关联」）：记录是由哪篇文献/哪条知识库条目支撑的。
 * 四个键后端恒给（缺失为空串），旧记录读出来是空数组。
 */
export interface LiteratureRef {
  /** 知识库条目 id（ke_…），无为空串 */
  entry_id: string;
  /** 规范化 DOI（10.xxxx/…，可拼 https://doi.org/ 打开），无为空串 */
  doi: string;
  /** 本地文献库 paper_id（DOI 命中本地库或条目所属文献），无为空串 */
  paper_id: string;
  /** 展示标签：文献标题 / 条目标签 / 纯文本标签，无为空串 */
  label: string;
}

/**
 * 打分结果引用（v2.2.0.2）：值引用（打分历史没有稳定 id，可只给概率值）。
 * 旧记录 / 无打分关联时为 null。
 */
export interface PredictionRef {
  /** 打分历史记录 id（可空） */
  history_id: string;
  /** 成膜概率（可空） */
  score: number | null;
  /** OOD 等级（可空，none 表示无） */
  ood: string;
}

/** 实验记录（后端落盘结构） */
export interface RecordItem {
  record_id: string;
  experiment_no: string;
  /** 草稿 / 正式记录（旧记录读取时默认 final） */
  status: 'draft' | 'final';
  /** 实验进展：实验进行中 / 实验结束 / XRD 已完成（旧记录读取时默认 running） */
  progress: RecordProgress;
  favorite_id: string | null;
  aldehyde: MonomerObj;
  amine: MonomerObj;
  prediction_snapshot?: { score?: number; std?: number; ood?: string } | null;
  conditions: Record<string, unknown>;
  outcome: 'film' | 'partial' | 'failed' | '';
  strength: string;
  notes: string;
  /** 完整实验流程（长文本） */
  process_notes: string;
  /** 自我总结（草稿也可填，旧记录读取时默认空串） */
  self_summary: string;
  /** 本人认为的失误（草稿也可填，旧记录读取时默认空串） */
  mistakes: string;
  /** 时间点记录条目 */
  timeline: TimelineEntry[];
  operator: string;
  /** 录入日期（创建记录当天） */
  date: string;
  /** v1.9.3 派生：实验起始时间 = 时间线首个可解析时间点（取不到时 = date） */
  experiment_date?: string;
  /** 派生来源：timeline（时间线首点）/ created（回退录入日期，旧数据/无时间线） */
  date_source?: 'timeline' | 'created';
  /** 派生所用原始标注（如 `2026-9-10 8:59`） */
  date_label?: string;
  /** 解析置信度：high（四位年）/ medium（两位年）/ low（尾置年） */
  date_confidence?: string;
  /** 仅创建响应可能携带：同收藏下编号重复警告 */
  duplicate_experiment_no?: boolean;
  /**
   * v2.2.0.2「讨论关联」（助手把一次讨论一键落成实验记录时写入；
   * 旧记录 / 手工录入的记录没有这些字段 ⇒ 前端整块不显示）：
   */
  /** 记录来源说明（如「助手讨论 2026-10-12」），旧记录为空串 */
  source?: string;
  /** 关联的文献（知识库条目 id / DOI），旧记录为空数组 */
  literature_refs?: LiteratureRef[];
  /** 关联的 DFT 任务 id（DFT 页 `?job=<id>` 跳转），旧记录为空数组 */
  dft_job_ids?: string[];
  /** 额外关联的收藏卡 id（单体组，**不含**主关联 favorite_id），旧记录为空数组 */
  favorite_refs?: string[];
  /** 打分结果引用（成膜概率 / 打分历史 id），旧记录为 null */
  prediction_ref?: PredictionRef | null;
}

/**
 * 创建实验记录请求体
 * 注意（v2.2.0.2）：后端 RecordCreate（api/schemas.py）不含「讨论关联」字段
 * （source / literature_refs / dft_job_ids / favorite_refs / prediction_ref）——
 * 这些关联目前只由助手工具 draft_experiment_record 写入记录，前端只读展示。
 */
export interface RecordCreateBody {
  favorite_id: string | null;
  aldehyde_smiles: string;
  amine_smiles: string;
  conditions: Record<string, string>;
  outcome: string;
  strength: string;
  notes: string;
  operator: string;
  experiment_no: string;
  /** draft 草稿暂存（宽松校验）；final 正式（默认，完整校验） */
  status?: 'draft' | 'final';
  /** 实验进展（不传时后端按「实验进行中」落盘） */
  progress?: RecordProgress;
  process_notes?: string;
  self_summary?: string;
  mistakes?: string;
  timeline?: Partial<TimelineEntry>[];
}

/** 更新实验记录请求体（全字段可选；status=final 时走完整校验） */
export interface RecordUpdateBody {
  status?: 'draft' | 'final';
  experiment_no?: string;
  outcome?: string;
  strength?: string;
  notes?: string;
  operator?: string;
  process_notes?: string;
  self_summary?: string;
  mistakes?: string;
  /** 实验进展（不传则不修改） */
  progress?: RecordProgress;
  conditions?: Record<string, unknown>;
  timeline?: Partial<TimelineEntry>[];
}

// ---------- 端点 ----------

/** 收藏列表 */
export async function listFavorites(): Promise<FavoriteItem[]> {
  const data = await request<{ favorites: FavoriteItem[] }>('/favorites');
  return data.favorites ?? [];
}

/** 收藏夹列表（关联选择器分组用） */
export async function listFolders(): Promise<FolderItem[]> {
  const data = await request<{ folders: FolderItem[] }>('/favorite-folders');
  return data.folders ?? [];
}

/**
 * 实验记录列表（可选按收藏 / 实验进展过滤）
 * @param favoriteId 只看该收藏下的记录（留空 = 全部）
 * @param progress 按实验进展筛选（留空 = 全部）；非法值后端返回 400 并弹中文提示
 */
export async function listRecords(favoriteId?: string, progress?: string): Promise<RecordItem[]> {
  const params = new URLSearchParams();
  if (favoriteId) params.set('favorite_id', favoriteId);
  if (progress) params.set('progress', progress);
  const qs = params.toString();
  const data = await request<{ records: RecordItem[] }>(`/records${qs ? `?${qs}` : ''}`);
  return data.records ?? [];
}

/** 创建实验记录 */
export function createRecord(body: RecordCreateBody): Promise<RecordItem> {
  return request<RecordItem>('/records', { method: 'POST', body });
}

/** 删除实验记录 */
export function deleteRecord(recordId: string): Promise<void> {
  return request<void>(`/records/${encodeURIComponent(recordId)}`, { method: 'DELETE' });
}

/** 获取单条实验记录 */
export function getRecord(recordId: string): Promise<RecordItem> {
  return request<RecordItem>(`/records/${encodeURIComponent(recordId)}`);
}

/** 更新实验记录（草稿继续编辑 / 转正式 / 更新流程与时间线） */
export function updateRecord(recordId: string, body: RecordUpdateBody): Promise<RecordItem> {
  return request<RecordItem>(`/records/${encodeURIComponent(recordId)}`, { method: 'PUT', body });
}

/** 上传时间点条目附件（multipart：entry_id + file） */
export function uploadAttachment(recordId: string, entryId: string, file: File): Promise<AttachmentMeta> {
  const form = new FormData();
  form.append('entry_id', entryId);
  form.append('file', file);
  return requestForm<AttachmentMeta>(`/records/${encodeURIComponent(recordId)}/attachments`, form);
}

/** 删除附件 */
export function deleteAttachment(recordId: string, attachmentId: string): Promise<void> {
  return request<void>(
    `/records/${encodeURIComponent(recordId)}/attachments/${encodeURIComponent(attachmentId)}`,
    { method: 'DELETE' });
}

/** 附件下载/预览 URL（图片与 pdf 内联，其余触发下载） */
export function attachmentUrl(recordId: string, attachmentId: string): string {
  return `/api/records/${encodeURIComponent(recordId)}/attachments/${encodeURIComponent(attachmentId)}`;
}

/** 导出实验记录 Word（.docx）：触发浏览器下载，失败弹中文提示并抛错 */
export async function exportRecordWord(rec: RecordItem): Promise<void> {
  let res: Response;
  try {
    res = await fetch(`/api/records/${encodeURIComponent(rec.record_id)}/export`);
  } catch {
    const err = new BackendUnavailableError();
    toast.error(err.message);
    throw err;
  }
  if (!res.ok) {
    let message = `导出失败（${res.status}）`;
    try {
      const data = await res.json();
      if (typeof data?.detail === 'string') message = data.detail;
    } catch {
      // 非 JSON 响应，保留默认提示
    }
    toast.error(message);
    throw new Error(message);
  }
  const blob = await res.blob();
  // 文件名优先取 RFC 5987 filename*（中文名），失败则本地兜底
  const cd = res.headers.get('content-disposition') ?? '';
  const m = /filename\*=UTF-8''([^;]+)/i.exec(cd);
  const filename = m ? decodeURIComponent(m[1]) : `实验记录_${rec.record_id}.docx`;
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  URL.revokeObjectURL(url);
  toast.success('Word 报告已开始下载');
}
