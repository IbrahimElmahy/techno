import { message } from 'antd';
import { api } from '../api/client';

type Prefs = Record<string, string[]>;

const LS_KEY = 'print:doc-options';
const HIDE = 'pp-h';
const COLUMN_TABLES = 'table:not(.meta):not(.totals)';

let prefs: Prefs = loadLocal();
let fetched = false;

function loadLocal(): Prefs {
  try {
    return JSON.parse(localStorage.getItem(LS_KEY) || '{}') || {};
  } catch {
    return {};
  }
}

function keepLocal(): void {
  try {
    localStorage.setItem(LS_KEY, JSON.stringify(prefs));
  } catch {
  }
}

export function refreshDocPrintPrefs(): Promise<void> {
  return api.get('/api/v1/settings/doc-print-options')
    .then((r) => {
      prefs = r.data?.options || {};
      fetched = true;
      keepLocal();
    })
    .catch(() => {});
}

if (!fetched) void refreshDocPrintPrefs();

export function hiddenFor(key: string): Set<string> {
  return new Set(prefs[key] || []);
}

function saveHidden(key: string, hidden: Set<string>): void {
  const list = [...hidden];
  if (list.length) prefs[key] = list; else delete prefs[key];
  keepLocal();
  api.put(`/api/v1/settings/doc-print-options/${encodeURIComponent(key)}`, list).catch((err: any) => {
    message.warning(err?.response?.status === 403
      ? 'التعديل اتطبق على جهازك بس — حفظه لكل الأجهزة لمدير النظام'
      : 'تعذر حفظ مفاتيح الطباعة على النظام');
  });
}

interface Part {
  id: string;
  label: string;
  group: string;
  els: Element[];
}

const clean = (t: string | null | undefined) => (t || '').replace(/\s+/g, ' ').replace(/[:：]\s*$/, '').trim();

function gridHeaders(table: HTMLTableElement): string[] | null {
  const rows = table.tHead?.rows;
  if (!rows || !rows.length) return null;
  if (table.querySelector('[rowspan]')) return null;
  const last = rows[rows.length - 1];
  const labels: string[] = [];
  for (const c of Array.from(last.cells)) {
    const span = Number(c.getAttribute('colspan') || 1);
    for (let i = 0; i < span; i += 1) labels.push(clean(c.textContent));
  }
  return labels;
}

function collect(doc: Document): Part[] {
  const parts = new Map<string, Part>();
  const add = (id: string, label: string, group: string, el: Element | null | undefined) => {
    if (!el || !label) return;
    const p = parts.get(id) || { id, label, group, els: [] };
    p.els.push(el);
    parts.set(id, p);
  };
  add('logo', 'شعار الشركة', 'رأس المستند', doc.querySelector('.c-brand img, .letterhead svg'));
  add('company', 'اسم الشركة', 'رأس المستند', doc.querySelector('.c-brand > div, .letterhead .who'));
  add('title', 'عنوان المستند', 'رأس المستند', doc.querySelector('.c-doc .t, .doc-title h1'));
  add('number', 'رقم المستند', 'رأس المستند', doc.querySelector('.c-doc .n, .doc-title .doc-no'));
  doc.querySelectorAll('.c-meta > div').forEach((d) => {
    const k = clean(d.querySelector('b')?.textContent);
    add(`meta:${k}`, k, 'البيانات', d);
  });
  doc.querySelectorAll('div.meta > div').forEach((d) => {
    const k = clean(d.querySelector('b')?.textContent || (d.textContent || '').split(':')[0]);
    add(`meta:${k}`, k, 'البيانات', d);
  });
  doc.querySelectorAll('table:not(.totals)').forEach((t) => {
    if ((t as HTMLTableElement).tHead) return;
    t.querySelectorAll('tr').forEach((tr) => {
      const th = tr.querySelector('th');
      if (!th || th !== tr.firstElementChild) return;
      const k = clean(th.textContent);
      add(`meta:${k}`, k, 'البيانات', tr);
    });
  });
  doc.querySelectorAll('table.meta tr').forEach((tr) => {
    const k = clean(tr.querySelector('td.k, td')?.textContent);
    add(`meta:${k}`, k, 'البيانات', tr);
  });
  doc.querySelectorAll(COLUMN_TABLES).forEach((t) => {
    const heads = gridHeaders(t as HTMLTableElement);
    if (!heads) return;
    heads.forEach((h) => {
      if (h) add(`col:${h}`, h, 'الأعمدة', t);
    });
  });
  doc.querySelectorAll('table.totals tr').forEach((tr) => {
    const k = clean(tr.querySelector('td')?.textContent);
    add(`tot:${k}`, k, 'الإجماليات', tr);
  });
  doc.querySelectorAll('.f-row').forEach((r) => {
    const k = clean(r.querySelector('span')?.textContent);
    add(`tot:${k}`, k, 'الإجماليات', r);
  });
  doc.querySelectorAll('.c-sigs, .signatures').forEach((s) => add('sigs', 'التوقيعات', 'أخرى', s));
  doc.querySelectorAll('.foot').forEach((s) => add('foot', 'تذييل الصفحة', 'أخرى', s));
  return [...parts.values()];
}

function applyColumns(table: HTMLTableElement, hidden: Set<string>): void {
  const heads = gridHeaders(table);
  if (!heads) return;
  const off = heads.map((h) => hidden.has(`col:${h}`));
  for (const row of Array.from(table.rows)) {
    let pos = 0;
    for (const cell of Array.from(row.cells)) {
      const orig = Number(cell.getAttribute('data-cs') || cell.getAttribute('colspan') || 1);
      if (orig > 1 && !cell.hasAttribute('data-cs')) cell.setAttribute('data-cs', String(orig));
      let visible = 0;
      for (let i = pos; i < pos + orig; i += 1) if (!off[i]) visible += 1;
      pos += orig;
      cell.classList.toggle(HIDE, visible === 0);
      if (orig > 1 && visible > 0) cell.setAttribute('colspan', String(visible));
    }
  }
}

export function applyDocPrint(doc: Document, hidden: Set<string>): Part[] {
  const parts = collect(doc);
  for (const p of parts) {
    if (p.group === 'الأعمدة') continue;
    p.els.forEach((el) => el.classList.toggle(HIDE, hidden.has(p.id)));
  }
  doc.querySelectorAll(COLUMN_TABLES).forEach((t) => applyColumns(t as HTMLTableElement, hidden));
  return parts;
}

export function applyDocPrintHtml(html: string, key: string): string {
  const hidden = hiddenFor(key);
  if (!hidden.size) return html;
  const doc = new DOMParser().parseFromString(html, 'text/html');
  applyDocPrint(doc, hidden);
  return `<!DOCTYPE html>${doc.documentElement.outerHTML}`;
}

const PANEL_CSS = `
.${HIDE} { display: none !important; }
.pp-panel { position: fixed; top: 0; left: 0; bottom: 0; width: 250px; background: #fff;
  border-right: 1px solid #ddd; box-shadow: 2px 0 12px rgba(0,0,0,.08); z-index: 99;
  display: flex; flex-direction: column; font-family: Cairo, Tahoma, sans-serif; direction: rtl; }
.pp-head { padding: 10px 12px; border-bottom: 1px solid #eee; font-weight: 800; font-size: 14px; }
.pp-body { flex: 1; overflow-y: auto; padding: 6px 12px; }
.pp-g { margin: 10px 0 4px; font-size: 12px; color: #777; font-weight: 700; }
.pp-panel label { display: flex; gap: 6px; align-items: center; font-size: 13px; padding: 3px 0; cursor: pointer; }
.pp-foot { padding: 10px 12px; border-top: 1px solid #eee; display: flex; gap: 8px; }
.pp-foot button { flex: 1; padding: 7px; border-radius: 6px; border: 1px solid #ccc; background: #fff;
  font-family: inherit; font-size: 13px; cursor: pointer; }
.pp-foot .pp-print { background: #389e0d; border-color: #389e0d; color: #fff; font-weight: 700; }
@media screen { body.pp-on { padding-left: 260px; } }
@media print { .pp-panel { display: none !important; } body.pp-on { padding-left: 0 !important; } }
`;

const GROUPS = ['رأس المستند', 'البيانات', 'الأعمدة', 'الإجماليات', 'أخرى'];

export function mountDocPrintPanel(win: Window, key: string): void {
  const doc = win.document;
  const style = doc.createElement('style');
  style.textContent = PANEL_CSS;
  doc.head.appendChild(style);
  const hidden = hiddenFor(key);
  const parts = applyDocPrint(doc, hidden);
  if (!parts.length) return;

  const panel = doc.createElement('div');
  panel.className = 'pp-panel';
  const head = doc.createElement('div');
  head.className = 'pp-head';
  head.textContent = `مفاتيح الطباعة — ${key}`;
  const body = doc.createElement('div');
  body.className = 'pp-body';
  const boxes: HTMLInputElement[] = [];
  for (const g of GROUPS) {
    const inGroup = parts.filter((p) => p.group === g);
    if (!inGroup.length) continue;
    const title = doc.createElement('div');
    title.className = 'pp-g';
    title.textContent = g;
    body.appendChild(title);
    for (const p of inGroup) {
      const label = doc.createElement('label');
      const box = doc.createElement('input');
      box.type = 'checkbox';
      box.checked = !hidden.has(p.id);
      box.dataset.id = p.id;
      box.addEventListener('change', () => {
        if (box.checked) hidden.delete(p.id); else hidden.add(p.id);
        applyDocPrint(doc, hidden);
        saveHidden(key, hidden);
      });
      boxes.push(box);
      label.appendChild(box);
      label.appendChild(doc.createTextNode(p.label));
      body.appendChild(label);
    }
  }
  const foot = doc.createElement('div');
  foot.className = 'pp-foot';
  const print = doc.createElement('button');
  print.className = 'pp-print';
  print.textContent = 'طباعة';
  print.addEventListener('click', () => win.print());
  const all = doc.createElement('button');
  all.textContent = 'إظهار الكل';
  all.addEventListener('click', () => {
    hidden.clear();
    boxes.forEach((b) => { b.checked = true; });
    applyDocPrint(doc, hidden);
    saveHidden(key, hidden);
  });
  foot.appendChild(print);
  foot.appendChild(all);
  panel.appendChild(head);
  panel.appendChild(body);
  panel.appendChild(foot);
  doc.body.appendChild(panel);
  doc.body.classList.add('pp-on');
}
