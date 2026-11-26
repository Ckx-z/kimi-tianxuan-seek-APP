import { useEffect, useState } from 'react';

interface IdentityPolicy {
  paper_id: string;
  work_id: string;
  identity_status: string;
  resource_type?: string;
  publication_status: string;
  version_label: string;
  policy_summary: string;
  source_url?: string;
  preferred_reference_paper_id?: string;
  preferred_evidence?: {
    selection_status: string;
    files?: { file_id: string; role: string; sha256: string }[];
  };
  relations?: { predicate: string; subject_paper_id: string; object_paper_id: string }[];
}
const labels: Record<string, string> = {
  verified: '身份已核对', source_associated: '已关联来源，身份待逐篇核对',
  quarantined: '身份待裁决，已隔离', unresolved: '身份待确认',
  unknown: '尚未核定', published: '已发表 / 公开', preprint: '预印本',
  research_article_unreviewed: '论文候选（待逐篇核对）', research_article: '研究论文',
  patent_application: '专利申请公开文件', review: '综述', preprint_review: '预印本综述',
  supplier_catalog: '供应商目录',
  accepted_manuscript: '接收稿', retracted: '已撤稿', withdrawn: '已撤回',
  corrected: '存在更正，待裁决', superseded: '已被后续版本替代',
  disputed: '状态存在争议', verified_pair: '正文 / SI 配套已核对，待 D04 科学审核',
  candidate_unique_main: '仅选唯一正文候选，SI 配套待核对',
  blocked_version_conflict: '正文版本冲突，已阻止默认解析',
  missing_main: '暂无可选正文', not_selected: '尚未固定文件',
};
const label = (value: string) => labels[value] || value;

export function PaperIdentityPanel({ paperId }: { paperId: string }) {
  const [policy, setPolicy] = useState<IdentityPolicy | null>(null);
  const [message, setMessage] = useState('正在读取身份与版本登记…');
  useEffect(() => {
    const controller = new AbortController();
    setPolicy(null);
    setMessage('正在读取身份与版本登记…');
    void fetch(`/api/library/identity/papers/${encodeURIComponent(paperId)}`, {
      signal: controller.signal,
    }).then(async response => {
      if (!response.ok) throw new Error(response.status === 404
        ? '当前文献或后端尚无身份台账；不可视为版本已核对。'
        : '身份台账暂不可读，请核对后端状态。');
      const data = await response.json() as IdentityPolicy;
      if (!controller.signal.aborted) setPolicy(data);
    }).catch((error: unknown) => {
      if (!controller.signal.aborted) setMessage(error instanceof Error ? error.message : '身份台账读取失败。');
    });
    return () => controller.abort();
  }, [paperId]);
  return <div className="space-y-1.5 rounded-lg border border-border bg-muted/20 p-3 text-xs">
    <p className="font-medium">资料身份与发表版本</p>
    {!policy ? <p className="text-muted-foreground">{message}</p> : <>
      <p>{label(policy.identity_status)} · {label(policy.publication_status)}</p>
      {policy.resource_type && <p className="text-muted-foreground">资料类型：{label(policy.resource_type)} · 版本：{label(policy.version_label)}</p>}
      <p className="text-muted-foreground">研究组 {policy.work_id} · 内部 ID #{policy.paper_id}</p>
      <p>{label(policy.preferred_evidence?.selection_status || 'not_selected')}</p>
      <p className="text-muted-foreground">{policy.policy_summary}</p>
      {policy.preferred_reference_paper_id && <p>相关版本见内部 ID #{policy.preferred_reference_paper_id}；未借用其文件冒充本条正文。</p>}
      {policy.source_url && /^https?:\/\//i.test(policy.source_url) && <a href={policy.source_url} target="_blank" rel="noreferrer" className="text-primary underline">核实的来源链接</a>}
      {!!policy.preferred_evidence?.files?.length && <details>
        <summary className="cursor-pointer">默认文件与 SHA256</summary>
        {policy.preferred_evidence.files.map(file => <p key={file.file_id} className="mt-1 break-all font-mono text-[10px]">
          {file.role === 'main' ? '正文' : 'SI'} · {file.file_id}<br />{file.sha256}
        </p>)}
      </details>}
      {!!policy.relations?.length && <details>
        <summary className="cursor-pointer">已登记关系（{policy.relations.length}）</summary>
        {policy.relations.map((relation, index) => <p key={index} className="break-all text-muted-foreground">
          #{relation.subject_paper_id} → {relation.predicate} → #{relation.object_paper_id}
        </p>)}
      </details>}
      <p className="text-muted-foreground">身份与文件配套核对不代表实验结论已审核；本轮未授予训练资格。</p>
    </>}
  </div>;
}
