import { useCallback, useEffect, useState } from 'react';
import type { Dayjs } from 'dayjs';
import { api } from '../api/client';

export type ActiveKind = 'customers' | 'suppliers' | 'reps' | 'items' | 'accounts';
type Ids = Partial<Record<ActiveKind, Set<number> | null>>;
type Range = [Dayjs | null | undefined, Dayjs | null | undefined] | null | undefined;

export function useActiveIds(range: Range, kinds?: ActiveKind[], family?: string[]) {
  const from = range?.[0]?.format('YYYY-MM-DD') ?? null;
  const to = range?.[1]?.format('YYYY-MM-DD') ?? null;
  const only = kinds?.join(',') ?? '';
  const fam = family?.length ? family.join(',') : '';
  const [ids, setIds] = useState<Ids>({});

  useEffect(() => {
    if (!from && !to) { setIds({}); return undefined; }
    let alive = true;
    api.get('/api/v1/reports/active-ids', {
      params: { date_from: from ?? undefined, date_to: to ?? undefined, kinds: only || undefined,
        family: fam || undefined },
    })
      .then(({ data }) => {
        if (!alive) return;
        const out: Ids = {};
        (Object.keys(data || {}) as ActiveKind[]).forEach((k) => {
          out[k] = Array.isArray(data[k]) ? new Set<number>(data[k].map(Number)) : null;
        });
        setIds(out);
      })
      .catch(() => { if (alive) setIds({}); });
    return () => { alive = false; };
  }, [from, to, only, fam]);

  return useCallback(<T,>(kind: ActiveKind, list: T[], idOf: (x: T) => unknown = (x: any) => x.id,
    selected: unknown = undefined): T[] => {
    const set = ids[kind];
    if (!set) return list;
    const keep = new Set((Array.isArray(selected) ? selected : selected == null ? [] : [selected]).map(Number));
    return list.filter((x) => {
      const id = Number(idOf(x));
      return set.has(id) || keep.has(id);
    });
  }, [ids]);
}

export function usePartyIdsInPeriod(url: string, from?: string | null, to?: string | null) {
  const [ids, setIds] = useState<Set<number> | null>(null);
  useEffect(() => {
    if (!from && !to) { setIds(null); return undefined; }
    let alive = true;
    api.get(url, { params: { date_from: from || undefined, date_to: to || undefined } })
      .then(({ data }) => {
        if (alive) setIds(Array.isArray(data?.ids) ? new Set<number>(data.ids.map(Number)) : null);
      })
      .catch(() => { if (alive) setIds(null); });
    return () => { alive = false; };
  }, [url, from, to]);
  return useCallback(<T,>(list: T[], idOf: (x: T) => unknown, selected?: unknown): T[] => {
    if (!ids) return list;
    const keep = new Set((Array.isArray(selected) ? selected : selected == null ? [] : [selected]).map(Number));
    return list.filter((x) => {
      const id = Number(idOf(x));
      return ids.has(id) || keep.has(id);
    });
  }, [ids]);
}
