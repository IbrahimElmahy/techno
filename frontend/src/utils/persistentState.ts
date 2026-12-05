import { createContext, useContext, useEffect, useRef, useState } from 'react';
import type { Dispatch, SetStateAction } from 'react';
import dayjs from 'dayjs';

export const TabScopeContext = createContext<string | null>(null);

const PREFIX = 'techno.f:';

const plain = (v: any) => v !== null && typeof v === 'object'
  && (Object.getPrototypeOf(v) === Object.prototype || Object.getPrototypeOf(v) === null);

function encode(v: any): any {
  if (v === undefined) return { $u: 1 };
  if (dayjs.isDayjs(v)) return v.isValid() ? { $d: v.format('YYYY-MM-DDTHH:mm:ss') } : null;
  if (Array.isArray(v)) return v.map((x) => (x === undefined ? null : encode(x)));
  if (plain(v)) {
    const out: Record<string, any> = {};
    Object.entries(v).forEach(([k, x]) => { if (x !== undefined) out[k] = encode(x); });
    return out;
  }
  return v;
}

function decode(v: any): any {
  if (Array.isArray(v)) return v.map(decode);
  if (plain(v)) {
    const keys = Object.keys(v);
    if (keys.length === 1 && keys[0] === '$u') return undefined;
    if (keys.length === 1 && keys[0] === '$d') return dayjs(v.$d);
    const out: Record<string, any> = {};
    keys.forEach((k) => { out[k] = decode(v[k]); });
    return out;
  }
  return v;
}

function read(full: string): { hit: boolean; value?: any } {
  try {
    const raw = sessionStorage.getItem(full);
    if (raw === null) return { hit: false };
    return { hit: true, value: decode(JSON.parse(raw)) };
  } catch {
    return { hit: false };
  }
}

export function useTabScope(): string | null {
  return useContext(TabScopeContext);
}

export function usePersistentState<T>(
  key: string, init: T | (() => T),
): [T, Dispatch<SetStateAction<T>>] {
  const scope = useContext(TabScopeContext);
  const full = scope && key ? `${PREFIX}${scope}|${key}` : null;
  const [value, setValue] = useState<T>(() => {
    if (full) {
      const got = read(full);
      if (got.hit) return got.value as T;
    }
    return typeof init === 'function' ? (init as () => T)() : init;
  });
  useEffect(() => {
    if (!full) return;
    try { sessionStorage.setItem(full, JSON.stringify(encode(value))); } catch {}
  }, [full, value]);
  return [value, setValue];
}

export function clearTabState(scope: string): void {
  const head = `${PREFIX}${scope}|`;
  try {
    const doomed: string[] = [];
    for (let i = 0; i < sessionStorage.length; i += 1) {
      const k = sessionStorage.key(i);
      if (k && k.startsWith(head)) doomed.push(k);
    }
    doomed.forEach((k) => sessionStorage.removeItem(k));
  } catch {}
}

export function useUpdateEffect(fn: () => void | (() => void), deps: unknown[]): void {
  const seen = useRef<unknown[] | null>(null);
  useEffect(() => {
    const prev = seen.current;
    seen.current = deps;
    if (!prev || (prev.length === deps.length && prev.every((d, i) => Object.is(d, deps[i])))) {
      return undefined;
    }
    return fn();
  }, deps);
}
