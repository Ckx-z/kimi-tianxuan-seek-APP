import { useEffect, useState } from 'react';
import { BookOpen } from 'lucide-react';
import { Button } from '@/components/ui/button';
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle, DialogTrigger } from '@/components/ui/dialog';
import { Label } from '@/components/ui/label';
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select';
import { doiUrl, openExternal } from '@/lib/external';
import { dftMethodLabel, fetchDftCitations, type DftCitation, type DftMethod } from './api';

const METHODS: DftMethod[] = ['gfn2', 'gfnff', 'wb97xd3bj_svp', 'b3lyp_631gdp', 'wb97xd3bj_svp_quick'];

interface CitationSelection {
  method: DftMethod;
  citations?: DftCitation[] | null;
}

function References({ method, result }: { method: DftMethod; result?: CitationSelection | null }) {
  const [selected, setSelected] = useState(method);
  const [registry, setRegistry] = useState<Record<string, DftCitation[]> | null>(null);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    let active = true;
    void fetchDftCitations().then(({ methods }) => {
      if (active) setRegistry(methods);
    }).catch(() => {
      if (active) setFailed(true);
    });
    return () => { active = false; };
  }, []);

  const citations = result?.method === selected && result.citations?.length
    ? result.citations
    : registry?.[selected] ?? [];

  return (
    <section className="space-y-3 border-t pt-4" aria-labelledby="dft-references-title">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h3 id="dft-references-title" className="font-semibold">方法引用</h3>
        <div className="flex min-w-0 flex-wrap items-center gap-2">
          <Label htmlFor="dft-reference-method" className="sr-only">引用对应的计算方法</Label>
          <Select value={selected} onValueChange={(value) => setSelected(value as DftMethod)}>
            <SelectTrigger id="dft-reference-method" className="max-w-full">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              {METHODS.map((value) => <SelectItem key={value} value={value}>{dftMethodLabel(undefined, value)}</SelectItem>)}
            </SelectContent>
          </Select>
        </div>
      </div>
      {citations.length > 0 ? (
        <ul className="space-y-3 text-sm leading-relaxed text-muted-foreground">
          {citations.map((citation) => (
            <li key={citation.key}>
              <p className="font-medium text-foreground">{citation.label}</p>
              <p>{citation.cite}</p>
              {citation.doi && (
                <button
                  type="button"
                  className="break-all text-left text-gold underline underline-offset-2"
                  onClick={() => {
                    const url = citation.url ?? doiUrl(citation.doi);
                    if (url) openExternal(url);
                  }}
                >
                  DOI {citation.doi}
                </button>
              )}
            </li>
          ))}
        </ul>
      ) : (
        <p role="status" className="text-sm text-muted-foreground">
          {failed ? '暂时无法加载方法引用。' : registry ? '此方法暂无引用。' : '正在加载方法引用…'}
        </p>
      )}
    </section>
  );
}

export default function DftUsageGuide({ method, result }: { method: DftMethod; result?: CitationSelection | null }) {
  return (
    <Dialog>
      <DialogTrigger asChild>
        <Button variant="outline" size="sm">
          <BookOpen aria-hidden="true" className="h-4 w-4" />
          使用说明
        </Button>
      </DialogTrigger>
      <DialogContent className="flex max-h-[calc(100dvh-2rem)] flex-col gap-0 p-0 sm:max-w-2xl">
        <DialogHeader className="shrink-0 border-b px-5 py-4 pr-12">
          <DialogTitle>DFT 使用说明</DialogTitle>
          <DialogDescription>方法选择、计算口径与参考文献</DialogDescription>
        </DialogHeader>
        <div className="min-h-0 space-y-5 overflow-y-auto px-5 py-4 text-sm">
          <section className="space-y-2">
            <h3 className="font-semibold">计算对象</h3>
            <div className="space-y-2 leading-relaxed text-muted-foreground">
              <p>二聚体模式先生成醛胺缩合片段，再与客体计算相互作用。自身堆积以另一份相同二聚体为客体，所以复合物的含氢原子数是单个二聚体的两倍。还可以选溶剂、另一组二聚体或自定义分子。</p>
              <p>任意双分子模式直接计算两个分子的团簇。周期性 COF 结构与框架内吸附需要独立的周期模型。</p>
            </div>
          </section>
          <section className="space-y-2 border-t pt-4">
            <h3 className="font-semibold">方法与初猜</h3>
            <ul className="space-y-2 leading-relaxed text-muted-foreground">
              <li><strong className="font-medium text-foreground">xTB</strong> 的 GFN-FF 力场适合粗筛，GFN2-xTB 可提供电子结构信息。自动初猜按结合位点生成构型并精修最多三个候选，也可手动摆放或检索低能构象。</li>
              <li><strong className="font-medium text-foreground">Psi4</strong> 默认在 xTB 预优化几何上做单点，可复评自动构型或继续弛豫入选构型。默认采用 ωB97X-D3BJ/def2-SVP，批量初筛可用 def2-SV(P)，对照采用相同方法的文献时可选 B3LYP/6-31G(d,p)。</li>
              <li>全弛豫、候选复评及片段性质会增加耗时，SCF 阶段的进度可能暂时保持不变。fchk 可用于后续波函数分析。</li>
            </ul>
          </section>
          <section className="space-y-2 border-t pt-4">
            <h3 className="font-semibold">读结果与导出</h3>
            <div className="space-y-2 leading-relaxed text-muted-foreground">
              <p>xTB 结合能以独立弛豫后的片段为参照。Psi4 报告 CP 校正的相互作用能，以复合物几何中的片段为参照。负值表示在该构型和计算口径下相互作用有利，比较结果时还需结合几何与方法。</p>
              <p>下载的 XYZ 可用于结构查看。Gaussian 和 ORCA 输入默认电荷为 0、自旋多重度为 1，提交复算前请核对。</p>
            </div>
          </section>
          <References method={method} result={result} />
        </div>
      </DialogContent>
    </Dialog>
  );
}
