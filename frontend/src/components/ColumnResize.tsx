import React, { useEffect } from 'react';
import { PREFS_EVENT, pushPref } from '../utils/userPrefs';

const STORAGE_KEY = 'techno.col-widths';
const GRIP = 8;
const MIN_WIDTH = 48;
const DRAG_THRESHOLD = 4;

type Widths = Record<string, number>;

function load(): Widths {
  try { return JSON.parse(localStorage.getItem(STORAGE_KEY) || '{}'); } catch { return {}; }
}
function save(w: Widths) {
  try {
    const text = JSON.stringify(w);
    localStorage.setItem(STORAGE_KEY, text);
    pushPref(STORAGE_KEY, text);
  } catch {}
}

export const WIDTHS_EVENT = 'techno:col-widths';
let shared: Widths = load();
window.addEventListener(PREFS_EVENT, () => { shared = load(); emit(); });
let raf = 0;
function emit() {
  if (raf) return;
  raf = requestAnimationFrame(() => {
    raf = 0;
    window.dispatchEvent(new Event(WIDTHS_EVENT));
  });
}

export function storedWidth(heading: string, scope?: string): number | undefined {
  const at = scope ? (window.location.hash ? `#${scope}` : scope) : scopeOf();
  return shared[`${at}|${heading.trim().slice(0, 40)}`];
}

function headingOf(th: HTMLElement): string {
  return (th.textContent || '').trim().slice(0, 40);
}

function scopeOf(): string {
  return window.location.hash ? window.location.hash.split('?')[0] : window.location.pathname;
}

function keyFor(th: HTMLElement): string {
  return `${scopeOf()}|${headingOf(th)}`;
}

function leafIndex(th: HTMLElement): number {
  if ((th as HTMLTableCellElement).colSpan > 1) return -1;
  const thead = th.closest('thead');
  if (!thead) return -1;
  const taken: boolean[][] = [];
  const rows = [...thead.querySelectorAll(':scope > tr')] as HTMLTableRowElement[];
  for (let r = 0; r < rows.length; r += 1) {
    taken[r] = taken[r] || [];
    let c = 0;
    for (const cell of [...rows[r].children] as HTMLTableCellElement[]) {
      while (taken[r][c]) c += 1;
      if (cell === th) return c;
      const span = cell.colSpan || 1;
      for (let dr = 0; dr < (cell.rowSpan || 1); dr += 1) {
        taken[r + dr] = taken[r + dr] || [];
        for (let dc = 0; dc < span; dc += 1) taken[r + dr][c + dc] = true;
      }
      c += span;
    }
  }
  return -1;
}

function onGrip(th: HTMLElement, clientX: number): boolean {
  if ((th as HTMLTableCellElement).colSpan > 1) return false;
  const r = th.getBoundingClientRect();
  const rtl = getComputedStyle(th).direction === 'rtl';
  return rtl ? clientX - r.left <= GRIP : r.right - clientX <= GRIP;
}

function gripTarget(e: { target: EventTarget | null; clientX: number; clientY: number }): HTMLElement | null {
  const th = (e.target as HTMLElement)?.closest?.('.ant-table-thead th') as HTMLElement | null;
  if (!th) return null;
  if (onGrip(th, e.clientX)) return th;
  const r = th.getBoundingClientRect();
  const rtl = getComputedStyle(th).direction === 'rtl';
  const near = rtl ? r.right - e.clientX <= GRIP : e.clientX - r.left <= GRIP;
  if (!near) return null;
  const probe = document.elementFromPoint(rtl ? r.right + 2 : r.left - 2, e.clientY);
  const other = (probe as HTMLElement | null)?.closest?.('.ant-table-thead th') as HTMLElement | null;
  if (!other || other === th || other.closest('thead') !== th.closest('thead')) return null;
  return (other as HTMLTableCellElement).colSpan > 1 ? null : other;
}

function leafCells(thead: Element): HTMLElement[] {
  return ([...thead.querySelectorAll(':scope > tr > th')] as HTMLElement[])
    .filter((c) => leafIndex(c) >= 0)
    .sort((a, b) => leafIndex(a) - leafIndex(b));
}

export default function ColumnResizeProvider({ children }: { children: React.ReactNode }) {
  useEffect(() => {
    let drag: { rtl: boolean; startX: number; startWidth: number; key: string } | null = null;
    let pending: { th: HTMLElement; startX: number } | null = null;
    let swallowClick = false;

    const begin = (p: NonNullable<typeof pending>) => {
      const startWidth = Math.round(p.th.getBoundingClientRect().width);
      const thead = p.th.closest('thead');
      if (thead) {
        leafCells(thead).forEach((c) => {
          if (!headingOf(c)) return;
          const k = keyFor(c);
          if (!shared[k]) shared[k] = Math.round(c.getBoundingClientRect().width);
        });
      }
      drag = { rtl: getComputedStyle(p.th).direction === 'rtl', startX: p.startX, startWidth, key: keyFor(p.th) };
      document.body.style.userSelect = 'none';
      document.body.style.cursor = 'col-resize';
      emit();
    };

    const onMove = (e: PointerEvent) => {
      if (!drag && pending) {
        if (Math.abs(e.clientX - pending.startX) < DRAG_THRESHOLD) return;
        begin(pending);
        pending = null;
      }
      if (!drag) {
        const th = (e.target as HTMLElement)?.closest?.('.ant-table-thead th') as HTMLElement | null;
        if (th) th.style.cursor = gripTarget(e) ? 'col-resize' : '';
        return;
      }
      const delta = drag.rtl ? drag.startX - e.clientX : e.clientX - drag.startX;
      const next = Math.max(MIN_WIDTH, Math.round(drag.startWidth + delta));
      if (shared[drag.key] !== next) {
        shared[drag.key] = next;
        emit();
      }
      e.preventDefault();
    };

    const onUp = () => {
      pending = null;
      if (!drag) return;
      document.body.style.userSelect = '';
      document.body.style.cursor = '';
      drag = null;
      swallowClick = true;
      setTimeout(() => { swallowClick = false; }, 0);
      save(shared);
    };

    const onClick = (e: MouseEvent) => {
      if (!swallowClick) return;
      swallowClick = false;
      e.preventDefault();
      e.stopPropagation();
    };

    const onDown = (e: PointerEvent) => {
      if (e.button !== 0) return;
      const th = gripTarget(e);
      if (!th || leafIndex(th) < 0) return;
      pending = { th, startX: e.clientX };
      e.preventDefault();
      e.stopPropagation();
    };

    const onDoubleClick = (e: MouseEvent) => {
      const th = gripTarget(e);
      if (!th || leafIndex(th) < 0) return;
      delete shared[keyFor(th)];
      save(shared);
      emit();
      e.preventDefault();
      e.stopPropagation();
    };

    document.addEventListener('pointerdown', onDown, true);
    document.addEventListener('click', onClick, true);
    document.addEventListener('dblclick', onDoubleClick, true);
    window.addEventListener('pointermove', onMove);
    window.addEventListener('pointerup', onUp);
    return () => {
      document.removeEventListener('pointerdown', onDown, true);
      document.removeEventListener('click', onClick, true);
      document.removeEventListener('dblclick', onDoubleClick, true);
      window.removeEventListener('pointermove', onMove);
      window.removeEventListener('pointerup', onUp);
    };
  }, []);

  return <>{children}</>;
}
