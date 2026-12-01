/**
 * 实验记录页：以时间线为默认视图，按需打开新建表单。
 * 数据请求经 ./components/records/api 本地封装（后端 /api/records、/api/favorites）
 */
import { useCallback, useEffect, useRef, useState } from 'react';
import { Plus, X } from 'lucide-react';
import { useSearchParams } from 'react-router';
import RecordComparison from '@/components/records/RecordComparison';
import RecordForm from '@/components/records/RecordForm';
import RecordTimeline from '@/components/records/RecordTimeline';
import { PageHeader } from '@/components/layout/PageHeader';
import { Button } from '@/components/ui/button';
import {
  BackendUnavailableError,
  listFavorites,
  listFolders,
  listRecords,
  type FavoriteItem,
  type FolderItem,
  type RecordItem,
} from '@/components/records/api';
import { PROGRESS_FILTER_ALL, PROGRESS_OPTIONS } from '@/components/records/meta';

export default function Records() {
  const [favorites, setFavorites] = useState<FavoriteItem[]>([]);
  const [folders, setFolders] = useState<FolderItem[]>([]);
  const [records, setRecords] = useState<RecordItem[]>([]);
  const [favoriteId, setFavoriteId] = useState('');
  const [favoriteFilter, setFavoriteFilter] = useState('');
  const [refreshCounter, setRefreshCounter] = useState(0);
  const [params, setParams] = useSearchParams();
  const formRef = useRef<HTMLDivElement>(null);
  const [loading, setLoading] = useState(true);
  const [backendDown, setBackendDown] = useState(false);
  const createOpen = params.get('new') === '1';
  const progressFilter = PROGRESS_OPTIONS.find((option) => option.value === params.get('progress'))?.value ?? PROGRESS_FILTER_ALL;

  /** 加载收藏列表（表单下拉用）与收藏夹（下拉分组用）；失败静默降级 */
  const loadFavorites = useCallback(async () => {
    try {
      const [favs, folds] = await Promise.all([
        listFavorites(),
        listFolders().catch(() => [] as FolderItem[]),
      ]);
      setFavorites(favs);
      setFolders(folds);
      return true;
    } catch {
      return false;
    }
  }, []);

  useEffect(() => {
    let active = true;
    setLoading(true);
    void (async () => {
      try {
        const next = await listRecords(
          favoriteFilter || undefined,
          progressFilter === PROGRESS_FILTER_ALL ? undefined : progressFilter,
        );
        if (!active) return;
        setRecords(next);
        setBackendDown(false);
      } catch (err) {
        if (!active) return;
        setBackendDown(err instanceof BackendUnavailableError);
        setRecords([]);
      } finally {
        if (active) setLoading(false);
      }
    })();
    return () => { active = false; };
  }, [favoriteFilter, progressFilter, refreshCounter]);

  useEffect(() => {
    void loadFavorites();
  }, [loadFavorites]);

  useEffect(() => {
    if (createOpen) formRef.current?.focus();
  }, [createOpen]);

  /** 刷新：同时重拉收藏与记录 */
  const handleRefresh = useCallback(() => {
    void loadFavorites();
    setRefreshCounter((counter) => counter + 1);
  }, [loadFavorites]);

  const handleProgressFilterChange = (value: string) => {
    const next = new URLSearchParams(params);
    if (value === PROGRESS_FILTER_ALL) next.delete('progress');
    else next.set('progress', value);
    setParams(next, { replace: true });
  };

  const setCreateOpen = (open: boolean) => {
    const next = new URLSearchParams(params);
    if (open) next.set('new', '1');
    else next.delete('new');
    setParams(next, { replace: true });
  };

  return (
    <div className="space-y-5">
      <PageHeader
        title="实验记录"
        actions={(
          <Button
            variant={createOpen ? 'outline' : 'default'}
            aria-expanded={createOpen}
            aria-controls="new-experiment-record"
            onClick={() => setCreateOpen(!createOpen)}
          >
            {createOpen ? <X className="h-4 w-4" /> : <Plus className="h-4 w-4" />}
            {createOpen ? '收起录入表单' : '新建实验记录'}
          </Button>
        )}
      />
      <div className={createOpen ? 'grid items-start gap-5 xl:grid-cols-[minmax(0,2fr)_minmax(0,3fr)]' : undefined}>
        <div ref={formRef} id="new-experiment-record" tabIndex={-1} hidden={!createOpen} className="min-w-0">
          <RecordForm
            favorites={favorites}
            folders={folders}
            favoriteId={favoriteId}
            onFavoriteChange={setFavoriteId}
            onSaved={() => {
              setCreateOpen(false);
              handleRefresh();
            }}
          />
        </div>
        <section
          aria-label={createOpen ? '历史实验对照与时间线' : undefined}
          className={createOpen
            ? 'min-w-0 space-y-5 xl:sticky xl:top-6 xl:max-h-[calc(100dvh-3rem)] xl:overflow-y-auto xl:overscroll-contain xl:pr-2'
            : 'min-w-0'}
        >
          {createOpen && <RecordComparison records={records} favoriteId={favoriteId} />}
          <RecordTimeline
            records={records}
            loading={loading}
            backendDown={backendDown}
            favorites={favorites}
            favoriteFilter={favoriteFilter}
            onFavoriteFilterChange={setFavoriteFilter}
            progressFilter={progressFilter}
            onProgressFilterChange={handleProgressFilterChange}
            onRefresh={handleRefresh}
          />
        </section>
      </div>
    </div>
  );
}
