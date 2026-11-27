/**
 * DFT 结果展示面板（2.0）：缩合二聚体 D 与第三物质 X 的结合能；
 * pair 模式（任意双分子）文案适配为分子 A···B 直接结合。
 * 结合能大数字卡 + X 描述 + 二聚体 SMILES 可复制 + 组分描述符表
 * + 结构图（二聚体 / X）+ 3D 结合构象（3Dmol.js，懒加载折叠区块）
 * + 复合物 xyz 下载 + 量化软件输入文件导出（Gaussian .gjf / ORCA .inp）。
 * 固定红线提示（学术诚信底线）常驻底部；多位点单体常驻「示意单点缩合」标注。
 */
import { useState } from 'react';
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card';
import { Button } from '@/components/ui/button';
import { Badge } from '@/components/ui/badge';
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu';
import { ChevronDown, Copy, FileDown, FileOutput } from 'lucide-react';
import { toast } from 'sonner';
import { exportDftInput, type DftBackend, type DftExportFormat, type DftResult } from './api';
import { doiUrl, openExternal } from '@/lib/external';
import DftViewer3D from './DftViewer3D';

interface Props {
  result: DftResult;
  /** 当前任务 id，历史回显时也可直接下载已保存坐标。 */
  jobId?: string | null;
  onUseCandidate?: (xyz: string) => void;
  /** 同组合另一后端的最近一次结果（精度档/快速档互相对比；无则 null） */
  compare?: {
    backend: DftBackend;
    method_label: string;
    e_bind_kcal: number;
    e_bind_kj: number;
  } | null;
}

function fmt(v: number | null | undefined, digits = 2, unit = ''): string {
  return v == null ? '—' : `${v.toFixed(digits)}${unit}`;
}

const POSE_LABELS: Record<string, string> = {
  template_double_hbond: '环形双氢键', template_hbond: '氢键',
  template_pi_stack: 'π–π 错位堆叠', template_t_shape: 'T 型芳环接触',
  template_halogen: '卤键', surface: '表面接触', mc: 'Monte Carlo 取向',
  internal_conformer: '不同内部构象',
};

const GEOMETRY_LEVELS = { gfn2: 'GFN2-xTB', gfnff: 'GFN-FF', psi4: 'Psi4' };

/** 下载复合物优化后几何（xyz）；有任务 id 时走 geometry 端点，否则本地 blob */
function downloadXyz(result: DftResult, jobId?: string | null) {
  if (jobId) {
    const a = document.createElement('a');
    a.href = `/api/dft/jobs/${encodeURIComponent(jobId)}/geometry`;
    a.download = `dft_complex_${result.method}.xyz`;
    a.click();
    return;
  }
  downloadLocalXyz(result.complex_xyz, `dft_complex_${result.method}.xyz`);
}

function downloadLocalXyz(xyz: string, filename: string) {
  const blob = new Blob([xyz], { type: 'chemical/x-xyz' });
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = filename;
  a.click();
  URL.revokeObjectURL(url);
}

export default function DftResultPanel({ result, jobId, compare, onUseCandidate }: Props) {
  const geometry = result.geometry;
  const separated = geometry?.contact === 'separated';
  const bound = result.e_bind_kcal < 0 && !separated;
  const isPair = result.mode === 'pair';
  const isPsi4 = result.backend === 'psi4';
  /** 导出进行中（按格式记，防重复点击） */
  const [exporting, setExporting] = useState<DftExportFormat | null>(null);
  const [geometryView, setGeometryView] = useState('final');
  const geometryStages = [
    { id: 'initial', label: '初始几何', xyz: geometry?.initial_xyz },
    { id: 'preoptimized', label: 'xTB 预优化', xyz: geometry?.preoptimized_xyz },
    { id: 'final', label: '结果几何', xyz: result.complex_xyz },
  ].filter((stage) => stage.xyz?.trim());
  const relaxations = result.sampling?.relaxations ?? [];
  const review = result.sampling?.psi4_review;
  const candidate = relaxations.find((pose) => pose.id === geometryView && pose.xyz);
  const activeGeometry = candidate
    ? { id: candidate.id, label: `xTB 候选 ${relaxations.indexOf(candidate) + 1}`, xyz: candidate.xyz }
    : geometryStages.find((stage) => stage.id === geometryView) ?? geometryStages.at(-1);

  /** 复制文本（二聚体 / 分子 SMILES） */
  const copyText = async (text: string, label: string) => {
    try {
      await navigator.clipboard.writeText(text);
      toast.success(`${label}已复制`);
    } catch {
      toast.warning('复制失败，请手动选择文本复制');
    }
  };

  /** 导出量化软件输入文件（无可用 xyz 时拦截） */
  const handleExport = async (format: DftExportFormat) => {
    if (!result.complex_xyz?.trim()) {
      toast.warning('该结果不含复合物几何，无法导出输入文件');
      return;
    }
    setExporting(format);
    try {
      await exportDftInput(result, format);
      toast.success(format === 'gaussian'
        ? '已导出 Gaussian 输入（.gjf），提交前请检查电荷与自旋多重度'
        : '已导出 ORCA 输入（.inp），提交前请检查电荷与自旋多重度');
    } catch {
      // 错误提示已由 api 层弹出
    } finally {
      setExporting(null);
    }
  };
  const rows: { label: string; d: string; x: string; c: string }[] = [
    {
      label: '总能量 (Eh)',
      d: fmt(result.energies_hartree.dimer, 6),
      x: fmt(result.energies_hartree.x, 6),
      c: fmt(result.energies_hartree.complex, 6),
    },
    {
      label: 'HOMO-LUMO 能隙 (eV)',
      d: fmt(result.gap_ev.dimer),
      x: fmt(result.gap_ev.x),
      c: fmt(result.gap_ev.complex),
    },
    {
      label: '偶极矩 (Debye)',
      d: fmt(result.dipole_debye.dimer),
      x: fmt(result.dipole_debye.x),
      c: fmt(result.dipole_debye.complex),
    },
  ];

  return (
    <div className="space-y-4">
      {/* 结合能大数字卡 */}
      <Card>
        <CardHeader className="pb-2">
          <CardTitle className="flex flex-wrap items-center gap-2 text-base">
            {isPair ? '双分子结合能' : '二聚体结合能'}
            <Badge variant="outline">{result.method_label}</Badge>
            {isPsi4 ? (
              <Badge className="border-gold bg-gold-muted/60 text-gold">
                Psi4 精度档
              </Badge>
            ) : (
              <Badge variant="secondary">xTB 快速档</Badge>
            )}
            {isPsi4 && result.psi4_detail?.bsse_type === 'cp' && (
              <Badge variant="outline" title="counterpoise 基组重叠误差（BSSE）校正">
                BSSE 校正
              </Badge>
            )}
            {isPair && <Badge variant="secondary">任意双分子模式</Badge>}
            {result.cached && <Badge variant="secondary">缓存结果</Badge>}
            {!isPair && result.dimer_multi_site && (
              <Badge variant="outline" className="border-warning/30 text-warning">
                示意单点缩合
              </Badge>
            )}
          </CardTitle>
        </CardHeader>
        <CardContent>
          <div className="flex flex-wrap items-end gap-x-8 gap-y-2">
            <div>
              {/* kJ/mol 主显示，kcal/mol 次要显示 */}
              <span className={`text-4xl font-bold tabular-nums font-mono ${bound ? 'text-success' : 'text-destructive'}`}>
                {result.e_bind_kj.toFixed(2)}
              </span>
              <span className="ml-1 text-sm text-muted-foreground">kJ/mol</span>
            </div>
            <div className="text-lg tabular-nums text-muted-foreground">
              （{result.e_bind_kcal.toFixed(2)}
              <span className="ml-1 text-sm">kcal/mol）</span>
            </div>
          </div>
          <p className="mt-2 text-sm text-muted-foreground">
            {isPsi4 ? 'CP 相互作用能以复合物几何中的片段为参照。'
              : '结合能为复合物能量减去两个独立弛豫后的片段能量。'}
            {isPsi4 && (
              <span className="block mt-1">
                方法/基组：{result.psi4_detail?.method ?? 'wb97x-d3bj'} /{' '}
                {result.psi4_detail?.basis ?? 'def2-svp'}，结合能经 counterpoise（BSSE）校正
                {result.psi4_detail?.psi4_version ? `；Psi4 ${result.psi4_detail.psi4_version}` : ''}。
                {result.psi4_detail?.e_bind_raw_kcal != null && (
                  <>未校正参考值：{result.psi4_detail.e_bind_raw_kcal.toFixed(2)} kcal/mol。</>
                )}
                {result.psi4_detail?.fchk_available && (
                  <>fchk 检查点文件已生成（可对接 Gaussian 工作流）。</>
                )}
              </span>
            )}
            {compare && (
              <span className="block mt-1">
                对比｜同组合{compare.backend === 'psi4' ? ' Psi4 精度档' : ' xTB 快速档'}（{compare.method_label}）：
                {compare.e_bind_kj.toFixed(2)} kJ/mol（{compare.e_bind_kcal.toFixed(2)} kcal/mol）。两档的能量参照不同。
              </span>
            )}
            {separated ? '结果几何中两片段已分离。' : bound
              ? '负值：形成复合物在能量上有利，数值越负结合越强。'
              : '正值：该初猜取向下复合物能量高于组分之和，结合不利（或构象未找到有利取向）。'}
            耗时 {result.elapsed_sec.toFixed(1)} s。
            {result.atom_budget && (
              <span className="block mt-1">
                原子计数（含氢口径）：{isPair ? '分子 A' : '二聚体'} {result.atom_budget.dimer}
                {' · '}X {result.atom_budget.x}
                {' · '}复合物 {result.atom_budget.complex}。
              </span>
            )}
          </p>
        </CardContent>
      </Card>

      {/* 二聚体 SMILES（可复制）；pair 模式展示分子 A/B */}
      {isPair ? (
        <Card>
          <CardHeader className="pb-2">
            <CardTitle className="text-base">双分子（A···B 直接结合）</CardTitle>
          </CardHeader>
          <CardContent className="space-y-2">
            {[
              { label: '分子 A', smiles: result.smiles_a },
              { label: '分子 B', smiles: result.smiles_b },
            ].map((m) => (
              <div key={m.label} className="flex items-center gap-2">
                <span className="w-14 shrink-0 text-xs text-muted-foreground">{m.label}</span>
                <code className="flex-1 break-all rounded border bg-muted/50 px-2 py-1.5 font-mono text-xs">
                  {m.smiles}
                </code>
                <Button variant="outline" size="sm" onClick={() => void copyText(m.smiles, `${m.label} SMILES `)}>
                  <Copy className="mr-1 h-4 w-4" />
                  复制
                </Button>
              </div>
            ))}
          </CardContent>
        </Card>
      ) : (
        <Card>
          <CardHeader className="pb-2">
            <CardTitle className="text-base">缩合二聚体（亚胺键 C=N）</CardTitle>
          </CardHeader>
          <CardContent className="space-y-2">
            <div className="flex items-center gap-2">
              <code className="flex-1 break-all rounded border bg-muted/50 px-2 py-1.5 font-mono text-xs">
                {result.dimer_smiles}
              </code>
              <Button
                variant="outline"
                size="sm"
                onClick={() => result.dimer_smiles && void copyText(result.dimer_smiles, '二聚体 SMILES ')}
              >
                <Copy className="mr-1 h-4 w-4" />
                复制
              </Button>
            </div>
            {result.dimer_multi_site && result.dimer_note && (
              <p className="text-xs text-warning">
                ⚠️ {result.dimer_note}：多位点单体的真实产物可能多位点缩合或形成寡聚体，
                本结果为示意性单点缩合二聚体。
              </p>
            )}
          </CardContent>
        </Card>
      )}

      {/* 组分描述符表 */}
      <Card>
        <CardHeader className="pb-2">
          <CardTitle className="text-base">量化描述符</CardTitle>
        </CardHeader>
        <CardContent>
          <table className="w-full text-sm">
            <thead>
              <tr className="border-b text-left text-muted-foreground">
                <th className="py-1.5 pr-2 font-medium">指标</th>
                <th className="py-1.5 pr-2 font-medium">{isPair ? '分子 A' : '二聚体'}</th>
                <th className="py-1.5 pr-2 font-medium">{isPair ? '分子 B' : 'X'}</th>
                <th className="py-1.5 font-medium">复合物</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((r) => (
                <tr key={r.label} className="border-b last:border-0">
                  <td className="py-1.5 pr-2">{r.label}</td>
                  <td className="py-1.5 pr-2 tabular-nums">{r.d}</td>
                  <td className="py-1.5 pr-2 tabular-nums">{r.x}</td>
                  <td className="py-1.5 tabular-nums">{r.c}</td>
                </tr>
              ))}
            </tbody>
          </table>
          {result.method === 'gfnff' && (
            <p className="mt-2 text-xs text-muted-foreground">
              GFN-FF 为力场方法，无轨道信息，能隙不可用（—）。
            </p>
          )}
        </CardContent>
      </Card>

      {/* 结构图：2D 结构 + 3D 结合构象 + 复合物 xyz 下载 */}
      <Card>
        <CardHeader className="pb-2">
          <CardTitle className="text-base">化学结构</CardTitle>
        </CardHeader>
        <CardContent className="space-y-3">
          <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
            {(isPair
              ? [
                { src: `/api/monomers/structure.svg?smiles=${encodeURIComponent(result.smiles_a)}`, label: '分子 A' },
                { src: `/api/monomers/structure.svg?smiles=${encodeURIComponent(result.smiles_b)}`, label: '分子 B' },
              ]
              : [
                { src: `/api/monomers/structure.svg?smiles=${encodeURIComponent(result.dimer_smiles ?? '')}`, label: '缩合二聚体' },
                { src: `/api/monomers/structure.svg?smiles=${encodeURIComponent(result.x_smiles)}`, label: `X（${result.x_description}）` },
              ]
            ).map((im) => (
              <figure key={im.label} className="text-center">
                <img
                  src={im.src}
                  alt={im.label}
                  className="mx-auto max-h-44 rounded border bg-white object-contain p-1"
                  onError={(e) => { (e.target as HTMLImageElement).style.display = 'none'; }}
                />
                <figcaption className="mt-1 text-xs text-muted-foreground">{im.label}</figcaption>
              </figure>
            ))}
          </div>

          {/* 3D 结合构象（懒加载折叠区块，按片段区间双色渲染） */}
          {geometry && (
            <div className="space-y-2 rounded-lg border p-3 text-sm">
              <p>
                {geometry.source === 'external' ? '选定初猜'
                  : geometry.source === 'sampled' ? `自动初猜 · ${POSE_LABELS[result.sampling?.best_kind ?? ''] ?? '多取向筛选'}`
                  : '自动初猜'}
                {' · '}
                {geometry.status === 'single_point'
                  ? `Psi4 单点${geometry.level ? `（${GEOMETRY_LEVELS[geometry.level]} 几何）` : '（初猜几何）'}`
                  : `${geometry.level ? GEOMETRY_LEVELS[geometry.level] : '几何'}弛豫已收敛`}
              </p>
              <p className={separated ? 'text-warning' : 'text-muted-foreground'}>
                {separated ? '两片段已分离 · ' : ''}最近片段间距离 {fmt(geometry.min_contact_angstrom, 2, ' Å')}
              </p>
              {relaxations.length > 0 && (
                <details>
                  <summary className="cursor-pointer text-muted-foreground">
                    候选弛豫（{relaxations.filter((pose) => pose.status === 'converged').length}/{relaxations.length} 收敛）
                  </summary>
                  {review && (
                    <p className={review.complete ? 'mt-2 text-xs text-muted-foreground' : 'mt-2 text-xs text-warning'}>
                      {review.complete ? '候选能量为 xTB 几何上的 Psi4 CP 单点。' : '部分 Psi4 候选评分失败，入选构型来自其余成功候选。'}
                    </p>
                  )}
                  <ul className="mt-2 space-y-1 border-l pl-3 text-xs">
                    {relaxations.map((pose, index) => {
                      const score = review?.entries.find((entry) => entry.id === pose.id);
                      const title = `候选 ${index + 1}`;
                      const xyz = pose.xyz;
                      return (
                        <li key={pose.id} className="flex flex-wrap items-center gap-x-3 gap-y-1">
                          <span>
                            {title} · {POSE_LABELS[pose.kind] ?? pose.kind} · {pose.error ?? (pose.contact === 'separated' ? '收敛，片段分离' : '收敛')}
                            {pose.id === geometry.selected_pose ? ' · 已选用' : ''}
                            {score?.e_cp_kj != null ? ` · CP ${fmt(score.e_cp_kj, 2, ' kJ/mol')}` : ''}
                            {score?.error ? ` · Psi4 失败（${score.error}）` : ''}
                          </span>
                          {xyz && (
                            <div className="flex gap-1">
                              <Button variant="ghost" size="sm" aria-pressed={candidate?.id === pose.id}
                                aria-label={`查看${title}`} onClick={() => setGeometryView(pose.id)}>查看</Button>
                              <Button variant="ghost" size="sm" aria-label={`下载${title} XYZ`}
                                onClick={() => downloadLocalXyz(xyz, `dft_candidate_${index + 1}.xyz`)}>下载 XYZ</Button>
                              {onUseCandidate && (
                                <Button variant="ghost" size="sm" aria-label={`将${title}设为初猜`}
                                  onClick={() => onUseCandidate(xyz)}>设为初猜</Button>
                              )}
                            </div>
                          )}
                        </li>
                      );
                    })}
                  </ul>
                </details>
              )}
            </div>
          )}
          {geometryStages.length > 1 && (
            <div className="flex flex-wrap gap-2" role="group" aria-label="结构查看阶段">
              {geometryStages.map(({ id, label }) => (
                <Button key={id} variant={activeGeometry?.id === id ? 'secondary' : 'ghost'} size="sm"
                  aria-pressed={activeGeometry?.id === id} onClick={() => setGeometryView(id)}>{label}</Button>
              ))}
            </div>
          )}
          {activeGeometry?.xyz && (
            <DftViewer3D
              xyz={activeGeometry.xyz}
              title={`查看 3D · ${activeGeometry.label}`}
              fragmentRanges={result.fragment_ranges}
              labelA={isPair ? '分子 A' : '二聚体'}
              labelB={isPair ? '分子 B' : 'X'}
            />
          )}

          <div className="flex flex-wrap items-center gap-2">
            <Button variant="outline" size="sm" onClick={() => downloadXyz(result, jobId)}>
              <FileDown className="mr-1 h-4 w-4" />
              下载结果几何（.xyz）
            </Button>
            {/* 导出量化软件输入文件（Gaussian / ORCA，后端生成） */}
            <DropdownMenu>
              <DropdownMenuTrigger asChild>
                <Button variant="outline" size="sm" disabled={exporting !== null}>
                  <FileOutput className="mr-1 h-4 w-4" />
                  {exporting ? '导出中…' : '导出量化输入文件'}
                  <ChevronDown className="ml-1 h-3.5 w-3.5" />
                </Button>
              </DropdownMenuTrigger>
              <DropdownMenuContent align="start">
                <DropdownMenuItem onClick={() => void handleExport('gaussian')}>
                  Gaussian 输入（.gjf，b3lyp/6-31g(d) scrf=smd）
                </DropdownMenuItem>
                <DropdownMenuItem onClick={() => void handleExport('orca')}>
                  ORCA 输入（.inp，B3LYP def2-SVP OPT）
                </DropdownMenuItem>
              </DropdownMenuContent>
            </DropdownMenu>
            <span className="text-xs text-muted-foreground">
              可用 Avogadro / VMD / GaussView 打开查看，或导出后作为高精度 DFT 复算的输入；
              导出的输入文件默认电荷 0、自旋多重度 1，提交前请自行检查。
            </span>
          </div>
        </CardContent>
      </Card>

      {/* 方法引用（v1.5.4：作者/期刊 + DOI 可点击直达原文献） */}
      {!!result.citations?.length && (
        <Card>
          <CardHeader className="pb-2">
            <CardTitle className="text-base">方法引用</CardTitle>
          </CardHeader>
          <CardContent>
            <ul className="space-y-1.5 text-xs text-muted-foreground">
              {result.citations.map((c) => (
                <li key={c.key}>
                  <span className="text-foreground/90">{c.label}：</span>
                  {c.cite}{' '}
                  {c.doi ? (
                    <button
                      type="button"
                      className="text-gold underline decoration-gold/50 underline-offset-2 hover:decoration-gold"
                      title={`在浏览器打开 https://doi.org/${c.doi}`}
                      onClick={() => {
                        const url = c.url ?? doiUrl(c.doi);
                        if (url) openExternal(url);
                      }}
                    >
                      DOI: {c.doi}
                    </button>
                  ) : (
                    <span className="text-muted-foreground/70">（暂无 DOI）</span>
                  )}
                </li>
              ))}
            </ul>
          </CardContent>
        </Card>
      )}

      {/* 固定红线提示（学术诚信底线，常驻） */}
      <p className="rounded-lg border border-dashed border-gold/50 bg-gold-muted/40 px-4 py-2 text-xs text-muted-foreground">
        {isPsi4
          ? (result.mode === 'pair'
            // v2.20：pair 模式没有二聚体/客体之分，措辞按实际模型描述
            ? '学术诚信提示：Psi4 精度档为双分子团簇真 DFT 结果，已做 BSSE 校正；周期性框架级吸附请导出几何/输入文件到超算复算。'
            : '学术诚信提示：Psi4 精度档为团簇模型（二聚体·客体）真 DFT 结果，已做 BSSE 校正；周期性框架级吸附请导出几何/输入文件到超算复算。')
          : '学术诚信提示：半经验方法（xTB）结果仅供相对比较，精确能量请切换到 Psi4 精度档或导出输入文件用 DFT 复算。'}
      </p>
    </div>
  );
}
