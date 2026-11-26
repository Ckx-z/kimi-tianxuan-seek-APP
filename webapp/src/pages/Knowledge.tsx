import { useEffect, useState } from 'react';
import { Link, useSearchParams } from 'react-router';
import { ArrowLeft, BookOpen, FileSearch, FlaskConical, Network, Plus } from 'lucide-react';

import { PageHeader } from '@/components/layout/PageHeader';
import { Button } from '@/components/ui/button';
import { LibraryExplorer } from '@/components/library/LibraryExplorer';
import { EvidenceSearch, ExperimentEvidence } from '@/components/library/ResearchEvidenceSearch';
import { PaperRelations } from '@/components/library/PaperRelations';
import { readingHref } from '@/components/library/knowledgeLinks';
import { LiteratureIntakeSection } from '@/components/mine/LiteratureIntakeSection';
import { LiteratureKnowledgeSection } from '@/components/mine/LiteratureKnowledgeSection';

const TABS = [
  { id: 'papers', label: '文献', icon: BookOpen },
  { id: 'text', label: '正文与补充资料', icon: FileSearch },
  { id: 'experiments', label: '实验', icon: FlaskConical },
  { id: 'graph', label: '知识图谱', icon: Network },
] as const;

export default function Knowledge() {
  const [params, setParams] = useSearchParams();
  const [intakeOpen, setIntakeOpen] = useState(false);
  const [scrollBeforeDetail, setScrollBeforeDetail] = useState<number | null>(null);
  const paperId = params.get('paper_id') || '';
  const eventId = params.get('event_id') || '';
  const namespace = params.get('event_namespace') || '';
  const tab = TABS.find((item) => item.id === params.get('tab'))?.id ?? (eventId ? 'experiments' : 'papers');
  const evidenceSearchKey = JSON.stringify([tab, ...['q', 'role', 'scope_paper', 'include_unreviewed'].map((key) => params.get(key))]);

  useEffect(() => {
    if (paperId) {
      window.scrollTo(0, 0);
    } else if (scrollBeforeDetail !== null) {
      window.scrollTo(0, scrollBeforeDetail);
    }
  }, [paperId, scrollBeforeDetail]);

  function openPaper(nextPaperId: string, nextEventId?: string, nextNamespace?: string) {
    if (!paperId) setScrollBeforeDetail(window.scrollY);
    const next = new URLSearchParams(params);
    next.set('paper_id', nextPaperId);
    next.delete('event_id');
    next.delete('event_namespace');
    if (nextEventId) next.set('event_id', nextEventId);
    if (nextEventId && nextNamespace) next.set('event_namespace', nextNamespace);
    setParams(next);
  }

  function closePaper() {
    const next = new URLSearchParams(params);
    next.set('tab', tab);
    for (const key of ['paper_id', 'event_id', 'event_namespace']) next.delete(key);
    setParams(next, { replace: true });
  }

  return (
    <div className="space-y-5">
      <PageHeader
        title="文献与知识"
        subtitle="查找文献、回读原文与实验出处，探索文献之间的关系。"
        actions={<>
          <Button asChild variant="outline"><Link to="/reading"><BookOpen className="mr-2 h-4 w-4" />阅读清单</Link></Button>
          <Button onClick={() => setIntakeOpen((value) => !value)} aria-expanded={intakeOpen}>
            <Plus className="mr-2 h-4 w-4" />添加文献
          </Button>
        </>}
      />
      {intakeOpen && <LiteratureIntakeSection />}
      <nav aria-label="知识工作区" className="flex flex-wrap gap-1 border-b border-border pb-2">
        {TABS.map(({ id, label, icon: Icon }) => (
          <Button key={id} variant={tab === id ? 'secondary' : 'ghost'} aria-current={tab === id ? 'page' : undefined}
                  onClick={() => {
                    setScrollBeforeDetail(null);
                    setParams(id === 'papers' ? {} : { tab: id });
                    window.scrollTo(0, 0);
                  }}>
            <Icon className="mr-2 h-4 w-4" />{label}
          </Button>
        ))}
      </nav>

      <div hidden={Boolean(paperId)}>
        {tab === 'papers' && <LibraryExplorer compact onSelectPaper={openPaper} />}
        {(tab === 'text' || tab === 'experiments') && (
          <EvidenceSearch key={evidenceSearchKey} mode={tab} onSelectPaper={openPaper} />
        )}
        {tab === 'graph' && <PaperRelations key={params.get('q') || ''} onSelectPaper={openPaper} />}
      </div>
      {paperId && (
        <section className="space-y-4">
          <div className="flex flex-wrap gap-2">
            <Button variant="ghost" onClick={closePaper}>
              <ArrowLeft className="mr-2 h-4 w-4" />返回{TABS.find((item) => item.id === tab)?.label}
            </Button>
            <Button variant="outline" asChild><Link to={readingHref(paperId)}>打开阅读器</Link></Button>
            <Button variant="outline" onClick={() => {
              setScrollBeforeDetail(null);
              setParams({ tab: 'graph', graph_paper: paperId });
            }}>查看关联文献</Button>
            {eventId && <Button variant="outline" onClick={() => openPaper(paperId)}>返回同篇文献</Button>}
          </div>
          {eventId ? (
            <ExperimentEvidence key={`${paperId}:${namespace}:${eventId}`}
                                paperId={paperId} eventId={eventId} namespace={namespace} />
          ) : (
            <LiteratureKnowledgeSection key={paperId} focusPaperId={paperId} detailOnly />
          )}
        </section>
      )}
    </div>
  );
}
