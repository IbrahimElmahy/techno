import { Modal, message } from 'antd';
import { api } from '../api/client';

let sharing = false;
let downloading = false;

export function isSharing(): boolean {
  return sharing || downloading;
}

export async function shareVia(run?: () => unknown): Promise<void> {
  if (!run) return;
  sharing = true;
  try {
    await run();
  } finally {
    sharing = false;
  }
}

export async function downloadPdfVia(run: () => unknown): Promise<void> {
  downloading = true;
  try {
    await run();
  } finally {
    downloading = false;
  }
}

function saveFile(file: File): void {
  const url = URL.createObjectURL(file);
  const a = document.createElement('a');
  a.href = url;
  a.download = file.name;
  a.click();
  setTimeout(() => URL.revokeObjectURL(url), 10000);
}

function waPhone(raw?: string | null): string {
  const d = (raw || '').replace(/[^\d]/g, '');
  if (!d) return '';
  if (d.startsWith('20')) return d;
  if (d.startsWith('0')) return `2${d}`;
  if (d.length === 10 && d.startsWith('1')) return `20${d}`;
  return d;
}

const fontData = new Map<string, Promise<string>>();

function dataUrl(url: string): Promise<string> {
  if (!fontData.has(url)) {
    fontData.set(url, fetch(url).then((r) => r.blob()).then((blob) => new Promise<string>((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => resolve(String(reader.result));
      reader.onerror = reject;
      reader.readAsDataURL(blob);
    })));
  }
  return fontData.get(url)!;
}

async function inlineFonts(html: string): Promise<string> {
  const urls = [...new Set([...html.matchAll(/url\(([^)]+\.woff2)\)/g)].map((m) => m[1]))];
  let out = html;
  for (const u of urls) {
    try {
      out = out.split(`url(${u})`).join(`url(${(await dataUrl(u)).replace(/^data:[^;]*;/, 'data:font/woff2;')})`);
    } catch {
    }
  }
  return out;
}

async function pageCanvas(doc: Document, scale: number): Promise<HTMLCanvasElement> {
  const width = 794;
  const height = Math.max(doc.documentElement.scrollHeight, doc.body.scrollHeight);
  const xhtml = new XMLSerializer().serializeToString(doc.documentElement);
  const svg = `<svg xmlns="http://www.w3.org/2000/svg" width="${width * scale}" height="${height * scale}" `
    + `viewBox="0 0 ${width} ${height}"><foreignObject x="0" y="0" width="${width}" height="${height}">`
    + `${xhtml}</foreignObject></svg>`;
  const img = new Image();
  img.src = `data:image/svg+xml;charset=utf-8,${encodeURIComponent(svg)}`;
  await img.decode();
  await new Promise((r) => setTimeout(r, 200));
  const canvas = document.createElement('canvas');
  canvas.width = width * scale;
  canvas.height = height * scale;
  const ctx = canvas.getContext('2d')!;
  ctx.fillStyle = '#ffffff';
  ctx.fillRect(0, 0, canvas.width, canvas.height);
  ctx.drawImage(img, 0, 0, canvas.width, canvas.height);
  return canvas;
}

async function inlineImages(html: string): Promise<string> {
  const urls = [...new Set([...html.matchAll(/<img\b[^>]*?\ssrc="([^"]+)"/g)].map((m) => m[1]))]
    .filter((u) => !u.startsWith('data:'));
  let out = html;
  for (const u of urls) {
    try {
      out = out.split(`src="${u}"`).join(`src="${await dataUrl(new URL(u, window.location.href).href)}"`);
    } catch {
    }
  }
  return out;
}

async function serverPdf(html: string, name: string): Promise<File | null> {
  const ctl = new AbortController();
  const timer = window.setTimeout(() => ctl.abort(), 90000);
  try {
    const token = localStorage.getItem('token');
    const res = await fetch(`${api.defaults.baseURL || ''}/api/v1/print/pdf`, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        ...(token ? { Authorization: `Bearer ${token}` } : {}),
      },
      body: JSON.stringify({ html: await inlineImages(html) }),
      signal: ctl.signal,
    });
    if (!res.ok) return null;
    const blob = await res.blob();
    if (blob.size < 100 || !blob.type.includes('pdf')) return null;
    return new File([blob], `${name}.pdf`, { type: 'application/pdf' });
  } catch {
    return null;
  } finally {
    window.clearTimeout(timer);
  }
}

async function renderPdf(html: string, name: string): Promise<File> {
  const fromServer = await serverPdf(html, name);
  if (fromServer) return fromServer;
  const { jsPDF } = await import('jspdf');
  const frame = document.createElement('iframe');
  frame.style.cssText = 'position:fixed;left:-10000px;top:0;width:794px;height:1123px;border:0;';
  document.body.appendChild(frame);
  try {
    const doc = frame.contentDocument!;
    doc.open();
    doc.write(await inlineFonts(html));
    doc.close();
    await new Promise((r) => (doc.readyState === 'complete' ? r(null) : frame.addEventListener('load', r, { once: true })));
    const fonts = (doc as any).fonts;
    if (fonts) {
      const sample = 'ابيض لاكور 0123456789×';
      await Promise.all([fonts.load('400 14px Cairo', sample), fonts.load('700 14px Cairo', sample)]).catch(() => {});
      await fonts.ready;
    }
    const canvas = await pageCanvas(doc, 3);
    const pdf = new jsPDF({ unit: 'mm', format: 'a4', orientation: 'portrait' });
    const margin = 7;
    const width = 210 - margin * 2;
    const pageH = 297 - margin * 2;
    const slicePx = Math.floor((pageH * canvas.width) / width);
    for (let y = 0, page = 0; y < canvas.height; y += slicePx, page += 1) {
      const part = document.createElement('canvas');
      part.width = canvas.width;
      part.height = Math.min(slicePx, canvas.height - y);
      part.getContext('2d')!.drawImage(canvas, 0, -y);
      if (page) pdf.addPage();
      pdf.addImage(part.toDataURL('image/jpeg', 0.95), 'JPEG', margin, margin, width,
        (part.height * width) / canvas.width);
    }
    return new File([pdf.output('blob')], `${name}.pdf`, { type: 'application/pdf' });
  } finally {
    frame.remove();
  }
}

function fallback(file: File, phone: string, text: string): void {
  const url = URL.createObjectURL(file);
  const a = document.createElement('a');
  a.href = url;
  a.download = file.name;
  a.click();
  setTimeout(() => URL.revokeObjectURL(url), 10000);
  window.open(`https://wa.me/${phone}?text=${encodeURIComponent(text)}`, '_blank');
  message.info('تم تنزيل الملف، أرفقه في محادثة واتساب.', 6);
}

async function send(file: File, phone: string, text: string): Promise<void> {
  const nav = navigator as any;
  if (!nav.canShare?.({ files: [file] })) {
    fallback(file, phone, text);
    return;
  }
  try {
    await nav.share({ files: [file], title: text, text });
  } catch (err: any) {
    if (err?.name === 'AbortError') return;
    if (err?.name === 'NotAllowedError') {
      Modal.confirm({
        title: 'الملف جاهز للإرسال',
        content: file.name,
        okText: 'مشاركة',
        cancelText: 'إلغاء',
        onOk: () => nav.share({ files: [file], title: text, text }).catch((e: any) => {
          if (e?.name !== 'AbortError') fallback(file, phone, text);
        }),
      });
      return;
    }
    fallback(file, phone, text);
  }
}

export async function sharePdf(
  html: string, name: string, text: string, phone?: string | null,
): Promise<void> {
  const justDownload = downloading && !sharing;
  const hide = message.loading('جاري تجهيز الملف…', 0);
  let file: File;
  try {
    file = await renderPdf(html, name.replace(/[\\/:*?"<>|]/g, ' ').trim() || 'document');
  } catch {
    hide();
    message.error('تعذر تجهيز الملف.');
    return;
  }
  hide();
  if (justDownload) {
    saveFile(file);
    return;
  }
  await send(file, waPhone(phone), text);
}
