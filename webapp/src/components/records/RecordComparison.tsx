import { useState } from 'react';
import { Badge } from '@/components/ui/badge';
import { Label } from '@/components/ui/label';
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select';
import type { RecordItem } from './api';
import { CONDITION_LABELS, OUTCOME_META, experimentTime, pairLabel, progressMeta } from './meta';

export default function RecordComparison({ records, favoriteId }: { records: RecordItem[]; favoriteId: string }) {
  const [selectedId, setSelectedId] = useState('');
  const record = records.find((item) => item.record_id === selectedId)
    ?? records.find((item) => favoriteId && item.favorite_id === favoriteId)
    ?? records[0];

  if (!record) return null;

  const progress = progressMeta(record.progress);
  const outcome = OUTCOME_META[record.outcome];
  const notes = [
    ['实验流程', record.process_notes],
    ['备注', record.notes],
    ['自我总结', record.self_summary],
    ['我认为的失误', record.mistakes],
  ].filter(([, value]) => value?.trim());

  return (
    <section aria-labelledby="record-comparison-title" className="space-y-4 rounded-xl border bg-card p-4 text-card-foreground shadow-sm">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h2 id="record-comparison-title" className="text-base font-semibold">历史实验对照</h2>
        <div className="min-w-0 max-w-full">
          <Label htmlFor="reference-record" className="sr-only">选择对照记录</Label>
          <Select value={record.record_id} onValueChange={setSelectedId}>
            <SelectTrigger id="reference-record" className="h-8 max-w-full">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              {records.map((item) => (
                <SelectItem key={item.record_id} value={item.record_id}>
                  {item.experiment_no || item.record_id} · {experimentTime(item).date}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        </div>
      </div>
      <div className="flex flex-wrap items-center gap-2">
        <p className="min-w-0 break-words text-sm font-medium">{pairLabel(record)}</p>
        <Badge className={progress.className}>{progress.label}</Badge>
        {record.outcome && outcome && <Badge className={outcome.className}>{outcome.label}</Badge>}
      </div>
      <dl className="grid grid-cols-1 gap-x-5 gap-y-2 border-t pt-3 text-sm sm:grid-cols-2">
        {Object.entries(CONDITION_LABELS).map(([key, label]) => {
          const value = record.conditions?.[key];
          return (
            <div key={key} className="min-w-0">
              <dt className="text-xs text-muted-foreground">{label}</dt>
              <dd className="break-words">{value != null && value !== '' ? String(value) : '—'}</dd>
            </div>
          );
        })}
      </dl>
      {(notes.length > 0 || !!record.timeline?.length) && (
        <details key={record.record_id} className="border-t pt-3 text-sm">
          <summary className="cursor-pointer font-medium">过程与备注</summary>
          <div className="mt-3 space-y-3">
            {notes.map(([label, value]) => (
              <div key={label}>
                <p className="text-xs text-muted-foreground">{label}</p>
                <p className="whitespace-pre-wrap break-words">{value}</p>
              </div>
            ))}
            {!!record.timeline?.length && (
              <ol className="space-y-2 border-l pl-3">
                {record.timeline.map((entry) => (
                  <li key={entry.entry_id}>
                    <p className="text-xs text-muted-foreground">{entry.time_label}</p>
                    <p className="whitespace-pre-wrap break-words">{entry.description}</p>
                  </li>
                ))}
              </ol>
            )}
          </div>
        </details>
      )}
    </section>
  );
}
