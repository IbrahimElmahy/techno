import { allRows } from '../components/tableDefaults';
import React, { useCallback, useEffect, useMemo, useState } from 'react';
import { PAGE_SIZE_OPTIONS } from '../utils/pagination';
import { searchFilter, searchRank, sortByName } from '../utils/arabicSort';
import {
  Button, Card, Descriptions, Input, Modal, Radio, Select, Space, Table, Tag, Tooltip, message,
} from 'antd';
import { InputNumber } from '../components/NumberInput';
import { Popconfirm } from '../components/noConfirm';
import {
  ReloadOutlined,
  MobileOutlined,
  PrinterOutlined,
  FilePdfOutlined,
  CheckCircleOutlined,
  CloseCircleOutlined,
  SaveOutlined,
  CloseOutlined,
  EnvironmentOutlined,
  SafetyCertificateOutlined,
  EditOutlined,
} from '@ant-design/icons';
import InspectionEditModal from '../components/InspectionEditModal';
import dayjs, { Dayjs } from 'dayjs';
import { useNavigate } from 'react-router-dom';
import { api } from '../api/client';
import { printDocument } from '../print/brand';
import { useLookup } from '../hooks/useLookup';
import type { ColumnsType } from 'antd/es/table';
import { useTableColumns } from '../components/ColumnSettings';
import ExportExcelButton from '../components/ExportExcelButton';
import DateRangeFilter from '../components/DateRangeFilter';
import ListPage from '../components/ListPage';
import { useCanSeeStats } from '../components/StatsRow';
import { numeralsLocale } from '../utils/money';
import { useLiveRefresh } from '../utils/live';
interface InspectionLine {
  id: number;
  item_id: number | null;
  item_name: string;
  quantity: string;
  points: string;
  total: string;
}

interface InspectionRecord {
  id: number;
  document_number: string;
  certificate_number: number | null;
  status: 'accepted' | 'rejected';
  visit_type: string;
  printed: boolean;
  visit_kind: 'technician' | 'regular';
  inspection_date: string;
  customer_id: number | null;
  owner_id: number | null;
  owner_name: string;
  owner_phone: string | null;
  national_id: string | null;
  owner_address: string | null;
  floor_number: string | null;
  description: string | null;
  inspection_type: string | null;
  technician_name: string | null;
  technician_phone: string | null;
  merchant_customer_id: number | null;
  merchant_name: string | null;
  purchase_shop: string | null;
  purchase_shop_phone: string | null;
  visit_details: string | null;
  total_points: string;
  rep_user_id: number;
  items: InspectionLine[];
}

interface UserRecord {
  id: number;
  full_name: string | null;
  username: string;
}

const KIND_LABEL: Record<string, string> = {
  technician: 'معاينة فنيين',
  regular: 'زيارة عادية',
};

const fmt = (v: string) => {
  const n = Number(v);
  return Number.isNaN(n) ? v : String(n);
};

interface InspectionSummary {
  total_count: number;
  accepted_count: number;
  rejected_count: number;
  accepted_points: number;
}

function useSettled<T>(value: T, ms = 400): T {
  const [settled, setSettled] = useState(value);
  useEffect(() => {
    const t = setTimeout(() => setSettled(value), ms);
    return () => clearTimeout(t);
  }, [value, ms]);
  return settled;
}

const Inspections: React.FC<{ fixedKind?: 'technician' | 'regular' }> = ({ fixedKind }) => {
  const navigate = useNavigate();
  const [rows, setRows] = useState<InspectionRecord[]>([]);
  const [users, setUsers] = useState<UserRecord[]>([]);
  const [loading, setLoading] = useState(false);
  const [detail, setDetail] = useState<InspectionRecord | null>(null);
  const lastKey = `inspections.last.${fixedKind ?? 'all'}`;
  const [lastId, setLastId] = useState<number | null>(() => {
    try { return Number(localStorage.getItem(lastKey)) || null; } catch { return null; }
  });
  const [editing, setEditing] = useState<InspectionRecord | null>(null);
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(50);
  const [totalCount, setTotalCount] = useState(0);
  const [summary, setSummary] = useState<InspectionSummary>({
    total_count: 0,
    accepted_count: 0,
    rejected_count: 0,
    accepted_points: 0,
  });

  const [range, setRange] = useState<[Dayjs | null, Dayjs | null] | null>(null);
  const [kindFilter, setKindFilter] = useState<string | undefined>(undefined);
  const kind = fixedKind ?? kindFilter;
  const [repId, setRepId] = useState<number | undefined>(undefined);
  const [statusF, setStatusF] = useState<string | undefined>(undefined);
  const [printedF, setPrintedF] = useState<string | undefined>(undefined);
  const [visitTypeF, setVisitTypeF] = useState<string | undefined>(undefined);
  const [certNo, setCertNo] = useState<number | null>(null);
  const [ownerF, setOwnerF] = useState('');
  const [technicianF, setTechnicianF] = useState('');
  const [traderF, setTraderF] = useState('');
  const [visitTypeEdit, setVisitTypeEdit] = useState<string>('معاينة');
  const [saving, setSaving] = useState(false);
  const { options: visitTypeOptions } = useLookup('visit_type');
  const certNoQ = useSettled(certNo);
  const ownerQ = useSettled(ownerF);
  const technicianQ = useSettled(technicianF);
  const traderQ = useSettled(traderF);

  const buildParams = useCallback(() => {
    const params: Record<string, string> = {};
    if (range?.[0]) params.date_from = range[0].format('YYYY-MM-DD');
    if (range?.[1]) params.date_to = range[1].format('YYYY-MM-DD');
    if (kind) params.visit_kind = kind;
    if (repId) params.rep_id = String(repId);
    if (statusF) params.status = statusF;
    if (printedF) params.printed = printedF;
    if (visitTypeF) params.visit_type = visitTypeF;
    if (certNoQ) params.certificate_number = String(certNoQ);
    if (ownerQ.trim()) params.owner = ownerQ.trim();
    if (technicianQ.trim()) params.technician = technicianQ.trim();
    if (traderQ.trim()) params.trader = traderQ.trim();
    return params;
  }, [range, kind, repId, statusF, printedF, visitTypeF, certNoQ, ownerQ, technicianQ, traderQ]);

  const loadSummary = useCallback(async () => {
    try {
      const params = buildParams();
      const res = await api.get<InspectionSummary>('/api/v1/inspections/summary', { params });
      setSummary({
        total_count: Number(res.data.total_count || 0),
        accepted_count: Number(res.data.accepted_count || 0),
        rejected_count: Number(res.data.rejected_count || 0),
        accepted_points: Number(res.data.accepted_points || 0),
      });
    } catch {
    }
  }, [buildParams]);

  const fetchAllRows = async () => {
    const out: any[] = [];
    for (let offset = 0; ; offset += 500) {
      const res = await api.get<any>('/api/v1/inspections', { params: { ...buildParams(), limit: 500, offset } });
      const chunk = Array.isArray(res.data) ? res.data : (res.data?.rows ?? []);
      out.push(...chunk);
      if (chunk.length < 500) break;
    }
    return out;
  };

  const load = useCallback(async (
    targetPage = page, targetPageSize = pageSize, opts?: { silent?: boolean },
  ) => {
    const silent = !!opts?.silent;
    if (!silent) setLoading(true);
    try {
      const params: Record<string, any> = {
        ...buildParams(),
        limit: targetPageSize,
        offset: (targetPage - 1) * targetPageSize,
      };
      const res = await api.get<any>('/api/v1/inspections', { params });
      if (Array.isArray(res.data)) {
        setRows(res.data);
        const headerTotal = res.headers['x-total-count'];
        setTotalCount(headerTotal ? Number(headerTotal) : res.data.length);
      } else {
        setRows(res.data.rows || []);
        setTotalCount(Number(res.data.total || 0));
      }
    } catch (e: any) {
      if (!silent) message.error(e?.message || (fixedKind === 'regular' ? 'تعذر تحميل الزيارات' : 'تعذر تحميل المعاينات'));
    } finally {
      if (!silent) setLoading(false);
    }
  }, [buildParams, page, pageSize]);

  useLiveRefresh(['inspections'], () => {
    load(undefined, undefined, { silent: true });
    loadSummary();
  });

  useEffect(() => {
    setPage(1);
    load(1, pageSize);
    loadSummary();
  }, [range, kind, repId, statusF, printedF, visitTypeF, certNoQ, ownerQ, technicianQ, traderQ]);

  const handlePageChange = (newPage: number, newPageSize: number) => {
    setPage(newPage);
    setPageSize(newPageSize);
    load(newPage, newPageSize);
  };

  useEffect(() => {
    api
      .get<UserRecord[]>('/api/v1/users')
      .then((r) => setUsers(sortByName(r.data || [], (u) => u.full_name || u.username)))
      .catch(() => setUsers([]));
  }, []);

  const [repIds, setRepIds] = useState<number[] | null>(null);
  const rangeFrom = range?.[0]?.format('YYYY-MM-DD');
  const rangeTo = range?.[1]?.format('YYYY-MM-DD');
  useEffect(() => {
    const params: Record<string, string> = {};
    if (kind) params.visit_kind = kind;
    if (rangeFrom) params.date_from = rangeFrom;
    if (rangeTo) params.date_to = rangeTo;
    api.get('/api/v1/inspections/rep-ids', { params })
      .then((r) => setRepIds(r.data?.ids ?? null))
      .catch(() => setRepIds(null));
  }, [kind, rangeFrom, rangeTo]);
  const repChoices = useMemo(() => (repIds
    ? users.filter((u) => repIds.includes(u.id) || u.id === repId)
    : users), [users, repIds, repId]);

  const repName = (id: number) => {
    const u = users.find((x) => x.id === id);
    return u ? u.full_name || u.username : `#${id}`;
  };

  const openDetail = (record: InspectionRecord) => {
    setDetail(record);
    setVisitTypeEdit(record.visit_type || 'معاينة');
    setLastId(record.id);
    try { localStorage.setItem(lastKey, String(record.id)); } catch { /* empty */ }
  };

  const patchDetail = (updated: InspectionRecord) => {
    setDetail((prev) => (prev && prev.id === updated.id ? updated : prev));
    setRows((prev) => prev.map((r) => (r.id === updated.id ? updated : r)));
  };

  const markPrinted = async (rec: InspectionRecord) => {
    try {
      const { data } = await api.post<InspectionRecord>(`/api/v1/inspections/${rec.id}/mark-printed`);
      patchDetail(data);
    } catch {
    }
  };

  const saveVisitType = async () => {
    if (!detail) return;
    setSaving(true);
    try {
      const { data } = await api.patch<InspectionRecord>(`/api/v1/inspections/${detail.id}`, {
        visit_type: visitTypeEdit,
      });
      patchDetail(data);
      message.success('تم حفظ نوع الزيارة ✔');
    } catch (e: any) {
      message.error(e?.response?.data?.detail?.message || 'فشل الحفظ');
    } finally {
      setSaving(false);
    }
  };

  const rejectInspection = async (rec: InspectionRecord) => {
    try {
      const { data } = await api.post<InspectionRecord>(`/api/v1/inspections/${rec.id}/reject`);
      patchDetail(data);
      message.success('تم رفض المعاينة وإرجاع البضاعة إلى عهدة المندوب');
    } catch (e: any) {
      message.error(e?.response?.data?.detail?.message || 'فشل الرفض');
    }
  };

  const acceptInspection = async (rec: InspectionRecord) => {
    try {
      const { data } = await api.post<InspectionRecord>(`/api/v1/inspections/${rec.id}/accept`);
      patchDetail(data);
      message.success('تم قبول المعاينة');
    } catch (e: any) {
      message.error(e?.response?.data?.detail?.message || 'فشل القبول');
    }
  };

  const printInspection = async (d: InspectionRecord) => {
    const linesHtml = d.items
      .map(
        (l) =>
          `<tr><td>${l.item_name}</td><td>${fmt(l.quantity)}</td><td>${fmt(l.points)}</td><td>${fmt(l.total)}</td></tr>`
      )
      .join('');
    printDocument(
      {
        title: 'شهادة ضمان',
        number: d.certificate_number ? `رقم ${d.certificate_number}` : d.document_number,
        meta: [
          ['اسم المالك', d.owner_name],
          ['هاتف المالك', d.owner_phone ?? '—'],
          ['العنوان', d.owner_address ?? '—'],
          ['الدور', d.floor_number ?? '—'],
          ['توصيف المعاينة', d.description ?? '—'],
          ['نوع المعاينة', d.inspection_type ?? '—'],
          ['اسم الفني', d.technician_name ?? '—'],
          ['هاتف الفني', d.technician_phone ?? '—'],
          ['المندوب', repName(d.rep_user_id)],
          ['التاجر / محل الشراء', d.merchant_name || d.purchase_shop || '—'],
          ['نوع الزيارة', d.visit_type],
          ['التاريخ', d.inspection_date],
        ],
        note: 'الضمان ساري وفق شروط الشركة المعتمدة ومن تاريخ التركيب.',
      },
      `<table class="grid">
        <thead><tr><th>الصنف</th><th>الكمية</th><th>النقاط</th><th>الإجمالي</th></tr></thead>
        <tbody>${linesHtml || '<tr><td colspan="4">لا توجد أصناف</td></tr>'}</tbody>
      </table>
      <table class="totals">
        <tr><td>إجمالي النقاط</td><td style="text-align:left">${fmt(d.total_points)}</td></tr>
      </table>
      <div class="signatures">
        <div class="sig">توقيع الفني</div>
        <div class="sig">توقيع المندوب</div>
        <div class="sig">ختم الشركة</div>
      </div>`,
    );
    await markPrinted(d);
  };

  const certificateData = (d: InspectionRecord) => ({
    certificateNumber: d.certificate_number ? String(d.certificate_number) : '',
    date: d.inspection_date ? dayjs(d.inspection_date).format('YYYY/M/D') : '',
    ownerName: d.owner_name || '',
    ownerPhone: d.owner_phone || '',
    address: [d.owner_address, d.floor_number ? `الدور ${d.floor_number}` : ''].filter(Boolean).join(' - '),
    technicianName: d.technician_name || '',
    technicianPhone: d.technician_phone || '',
    trader: d.merchant_name || d.purchase_shop || '',
    rep: d.rep_user_id ? repName(d.rep_user_id) : '',
    description: d.description || '',
    products: d.inspection_type || '',
  });

  const certificateName = (d: InspectionRecord) =>
    `شهادة-ضمان-${d.certificate_number ?? d.document_number}`;

  const printWarranty = async (d: InspectionRecord) => {
    if (d.status === 'rejected') return;
    const { printWarrantyCertificate } = await import('../print/warrantyCertificate');
    await printWarrantyCertificate(certificateData(d), certificateName(d));
    await markPrinted(d);
  };

  const [selectedIds, setSelectedIds] = useState<React.Key[]>([]);
  const [printingMany, setPrintingMany] = useState(false);
  const printSelected = async () => {
    const picked = rows.filter((r) => selectedIds.includes(r.id) && r.status !== 'rejected');
    if (!picked.length) { message.warning('اختر شهادة واحدة على الأقل'); return; }
    setPrintingMany(true);
    try {
      const { printWarrantyCertificates } = await import('../print/warrantyCertificate');
      if (!(await printWarrantyCertificates(picked.map(certificateData), 'شهادات-ضمان'))) {
        message.error('تعذر فتح نافذة الطباعة');
        return;
      }
      for (const r of picked) await markPrinted(r);
      setSelectedIds([]);
    } finally {
      setPrintingMany(false);
    }
  };

  const [calOpen, setCalOpen] = useState(false);
  const [cal, setCal] = useState<{ x: number; y: number; scale: number }>({ x: 0, y: 0, scale: 100 });
  const openCalibration = async () => {
    const { loadCalibration } = await import('../print/warrantyCertificate');
    setCal(await loadCalibration());
    setCalOpen(true);
  };
  const saveCal = async () => {
    const { saveCalibration } = await import('../print/warrantyCertificate');
    await saveCalibration(cal, true);
    message.success('تم حفظ ضبط الطباعة');
    setCalOpen(false);
  };

  const exportWarranty = async (d: InspectionRecord) => {
    if (d.status === 'rejected') return;
    try {
      const { exportWarrantyCertificatePdf } = await import('../print/warrantyCertificate');
      await exportWarrantyCertificatePdf(certificateData(d), `${certificateName(d)}.pdf`);
      await markPrinted(d);
    } catch {
      message.error('تعذر تصدير شهادة الضمان');
    }
  };

  const reviewConfirm = (d: InspectionRecord, button: React.ReactNode) => (
    d.status !== 'rejected' ? (
      <Popconfirm
        title="رفض المعاينة؟"
        description={(
          <div style={{ maxWidth: 280 }}>
            ستُعاد البضاعة إلى عهدة المندوب
            {Number(d.total_points || 0) > 0 && d.merchant_customer_id ? (
              <>، وتُعاد <b>{Number(d.total_points).toLocaleString(numeralsLocale())}</b>
              {' '}نقطة إلى رصيد <b>{d.merchant_name}</b></>
            ) : null}.
          </div>
        )}
        okText="رفض"
        cancelText="إلغاء"
        okButtonProps={{ danger: true }}
        onConfirm={() => rejectInspection(d)}
      >
        {button}
      </Popconfirm>
    ) : (
      <Popconfirm
        title="قبول المعاينة؟"
        description={(
          <div style={{ maxWidth: 280 }}>
            {Number(d.total_points || 0) > 0 && d.merchant_customer_id ? (
              <>ستُخصم <b>{Number(d.total_points).toLocaleString(numeralsLocale())}</b>
              {' '}نقطة من رصيد <b>{d.merchant_name}</b>.</>
            ) : (
              <>هذه المعاينة غير مرتبطة بتاجر — لن تُخصم أي نقاط.</>
            )}
          </div>
        )}
        okText="قبول"
        cancelText="إلغاء"
        onConfirm={() => acceptInspection(d)}
      >
        {button}
      </Popconfirm>
    )
  );

  const rowActions = (r: InspectionRecord) => (
    <Space size={2} onClick={(e) => e.stopPropagation()}>
      <Tooltip title="تعديل">
        <Button type="text" icon={<EditOutlined />} onClick={() => setEditing(r)} />
      </Tooltip>
      <Tooltip title={r.status === 'rejected' ? 'المعاينة مرفوضة' : 'طباعة شهادة ضمان'}>
        <Button type="text" icon={<PrinterOutlined />} disabled={r.status === 'rejected'}
          onClick={() => printWarranty(r)} />
      </Tooltip>
      <Tooltip title={r.status === 'rejected' ? 'المعاينة مرفوضة' : 'تصدير شهادة ضمان'}>
        <Button type="text" icon={<SafetyCertificateOutlined />} disabled={r.status === 'rejected'}
          onClick={() => exportWarranty(r)} />
      </Tooltip>
      <Tooltip title="تصدير PDF">
        <Button type="text" icon={<FilePdfOutlined />} onClick={() => printInspection(r)} />
      </Tooltip>
      {reviewConfirm(r, r.status !== 'rejected' ? (
        <Tooltip title="رفض المعاينة">
          <Button type="text" danger icon={<CloseCircleOutlined />} />
        </Tooltip>
      ) : (
        <Tooltip title="قبول المعاينة">
          <Button type="text" icon={<CheckCircleOutlined style={{ color: '#6AB42D' }} />} />
        </Tooltip>
      ))}
    </Space>
  );

  const columns: ColumnsType<InspectionRecord> = [
    {
      title: 'رقم الشهادة',
      dataIndex: 'certificate_number',
      width: 110,
      render: (v: number | null) => <b>{v ?? '—'}</b>,
    },
    {
      title: 'اسم المالك',
      dataIndex: 'owner_name',
      render: (name: string, record: InspectionRecord) => {
        if (record.owner_id) {
          return (
            <a onClick={() => navigate('/owners')}>
              {name}
            </a>
          );
        }
        if (record.customer_id) {
          return (
            <a onClick={() => navigate(`/customers/${record.customer_id}`)}>
              {name}
            </a>
          );
        }
        return name;
      },
    },
    {
      title: 'هاتف المالك',
      dataIndex: 'owner_phone',
      width: 135,
      render: (v: string | null) => (v ? <a href={`tel:${v}`} dir="ltr">{v}</a> : '—'),
    },
    { title: 'تاريخ المعاينة', dataIndex: 'inspection_date', width: 115 },
    { title: 'اسم الفني', dataIndex: 'technician_name', width: 140 },
    { title: 'المندوب', dataIndex: 'rep_user_id', width: 130, render: repName },
    {
      title: 'الحالة',
      dataIndex: 'status',
      width: 90,
      render: (v: string) =>
        v === 'rejected' ? <Tag color="red">مرفوضة</Tag> : <Tag color="green">مقبولة</Tag>,
    },
    {
      title: 'الطباعة',
      dataIndex: 'printed',
      width: 90,
      align: 'center' as const,
      render: (v: boolean) => (v ? <Tag color="blue">تم</Tag> : <Tag>غير مطبوعة</Tag>),
    },
    {
      title: 'التاجر',
      dataIndex: 'purchase_shop',
      width: 140,
      render: (_v: string | null, record: InspectionRecord) => {
        const name = record.merchant_name || record.purchase_shop;
        if (!name) return '—';
        if (record.merchant_customer_id) {
          return (
            <a onClick={() => navigate(`/customers/${record.merchant_customer_id}`)}>
              {name}
            </a>
          );
        }
        return name;
      },
    },
    {
      title: 'هاتف التاجر',
      dataIndex: 'purchase_shop_phone',
      width: 135,
      render: (v: string | null) => (v ? <a href={`tel:${v}`} dir="ltr">{v}</a> : '—'),
    },
    {
      title: 'عدد النقاط',
      dataIndex: 'total_points',
      width: 100,
      align: 'center' as const,
      render: (v: string) => <b>{fmt(v)}</b>,
    },
    {
      title: 'نوع الزيارة',
      dataIndex: 'visit_type',
      width: 100,
      render: (v: string) => (
        <Tag color={v === 'مرمة' ? 'orange' : 'cyan'}>{v}</Tag>
      ),
    },
    {
      title: 'الإجراءات',
      key: 'actions',
      width: 150,
      fixed: 'left' as const,
      render: (_: unknown, r: InspectionRecord) => rowActions(r),
    },
  ];

  const visitColumns: ColumnsType<InspectionRecord> = [
    { title: 'تاريخ الزيارة', dataIndex: 'inspection_date', width: 120 },
    { title: 'المندوب', dataIndex: 'rep_user_id', width: 160, render: repName },
    { title: 'الفني', dataIndex: 'owner_name', width: 200,
      render: (v: string, r: InspectionRecord) => (r.customer_id
        ? <a onClick={(e) => { e.stopPropagation(); navigate(`/customers/${r.customer_id}`); }}>{v}</a>
        : (v || '—')) },
    {
      title: 'التقرير',
      dataIndex: 'visit_details',
      render: (v: string | null) => (v
        ? <span style={{ whiteSpace: 'pre-wrap' }}>{v}</span> : '—'),
    },
  ];

  const tableCols = useTableColumns(
    fixedKind === 'regular' ? 'regular-visits' : 'inspections',
    fixedKind === 'regular' ? visitColumns : columns,
  );

  const canSeeStats = useCanSeeStats();
  const loc = numeralsLocale();
  const isVisits = fixedKind === 'regular';
  const footer = (t: number) => (
    <span className="sl-foot">
      <span>{isVisits ? 'إجمالي الزيارات' : 'إجمالي المعاينات'}: <b>{t.toLocaleString(loc)}</b></span>
      {canSeeStats && (<>
        <span>مقبولة: <b className="is-pos">{summary.accepted_count.toLocaleString(loc)}</b></span>
        <span>مرفوضة: <b className="is-neg">{summary.rejected_count.toLocaleString(loc)}</b></span>
        <span>نقاط المقبولة: <b>{summary.accepted_points.toLocaleString(loc, { maximumFractionDigits: 3 })}</b></span>
      </>)}
    </span>
  );

  return (
    <>
      <div className={detail ? 'insp-split' : undefined}>
      <div className="insp-split-list">
      <ListPage
        icon={isVisits ? <EnvironmentOutlined /> : <MobileOutlined />}
        title={isVisits ? 'الزيارات العادية' : 'المعاينات'}

        actions={(<>
          {!isVisits && (
            <Button icon={<PrinterOutlined />} loading={printingMany}
              disabled={!selectedIds.length} onClick={printSelected}>
              {selectedIds.length
                ? `طباعة الشهادات المحددة (${selectedIds.length.toLocaleString(numeralsLocale())})`
                : 'طباعة الشهادات المحددة'}
            </Button>
          )}
          {!isVisits && (
            <Button onClick={openCalibration}>ضبط الطباعة</Button>
          )}
          {tableCols.control}
          <ExportExcelButton
            name={isVisits ? 'الزيارات العادية' : 'المعاينات'}
            rows={rows}
            fetchRows={fetchAllRows}
            tableColumns={tableCols.columns}
            style={{ marginInlineStart: 0 }}
          />
          <Button icon={<ReloadOutlined />} onClick={() => { setPage(1); load(1, pageSize); loadSummary(); }}>
            تحديث
          </Button>
        </>)}
        filters={(<>
          <DateRangeFilter
            className="sl-f-dates"
            value={range as any}
            onChange={(v) => setRange(v as any)}
          />
          {!isVisits && (<>
          <InputNumber
            placeholder="رقم الشهادة"
            value={certNo}
            onChange={(v) => setCertNo(v as number | null)}
            controls={false}
          />
          <Input
            placeholder="المالك"
            value={ownerF}
            onChange={(e) => setOwnerF(e.target.value)}
            allowClear
          />
          <Input
            placeholder="الفني"
            value={technicianF}
            onChange={(e) => setTechnicianF(e.target.value)}
            allowClear
          />
          <Input
            placeholder="التاجر"
            value={traderF}
            onChange={(e) => setTraderF(e.target.value)}
            allowClear
          />
          </>)}
          <Select
            placeholder="المندوب"
            allowClear
            showSearch
            value={repId}
            onChange={setRepId}
            options={repChoices.map((u) => ({ value: u.id, label: u.full_name || u.username }))} filterOption={searchFilter} filterSort={searchRank}/>
          {!isVisits && (<>
          <Select
            placeholder="حالة الشهادة"
            allowClear
            value={statusF}
            onChange={setStatusF}
            options={[
              { value: 'accepted', label: 'مقبولة' },
              { value: 'rejected', label: 'مرفوضة' },
            ]}
          />
          <Select
            placeholder="حالة الطباعة"
            allowClear
            value={printedF}
            onChange={setPrintedF}
            options={[
              { value: 'true', label: 'تمت الطباعة' },
              { value: 'false', label: 'غير مطبوعة' },
            ]}
          />
          <Select
            placeholder="نوع الزيارة"
            allowClear
            value={visitTypeF}
            onChange={setVisitTypeF}
            options={visitTypeOptions.map((o) => ({ value: o.value, label: o.label }))}
          />
          </>)}
          {!fixedKind && (
            <Select
              placeholder="نوع التسجيل"
              allowClear
              value={kindFilter}
              onChange={setKindFilter}
              options={[
                { value: 'technician', label: 'معاينة فنيين' },
                { value: 'regular', label: 'زيارة عادية' },
              ]}
            />
          )}
        </>)}
      >
        <Table<InspectionRecord>
          className="sl-table"
          size="small"
          rowKey="id"
          loading={loading}
          dataSource={rows}
          {...allRows(fetchAllRows)}
          rowSelection={isVisits ? undefined : {
            selectedRowKeys: selectedIds,
            onChange: (keys) => setSelectedIds(keys),
            getCheckboxProps: (r: InspectionRecord) => ({ disabled: r.status === 'rejected' }),
            preserveSelectedRowKeys: true,
          }}
          onRow={(record) => ({ onClick: () => openDetail(record), style: { cursor: 'pointer' } })}
          rowClassName={(r) => (r.id === detail?.id ? 'insp-row-open' : r.id === lastId ? 'insp-row-last' : '')}
          pagination={{
            current: page,
            pageSize: pageSize,
            total: totalCount,
            showSizeChanger: true,
            pageSizeOptions: PAGE_SIZE_OPTIONS,
            locale: { items_per_page: '' },
            onChange: handlePageChange,
            showTotal: (t) => footer(t),
          }}
          columns={tableCols.columns}
        />
      </ListPage>
      </div>

      <Modal open={calOpen} title="ضبط طباعة شهادة الضمان" okText="حفظ" cancelText="إلغاء"
        onOk={saveCal} onCancel={() => setCalOpen(false)} width={420}>
        <Space direction="vertical" style={{ width: '100%' }}>
          <Space style={{ width: '100%', justifyContent: 'space-between' }}>
            <span>إزاحة أفقية (مم)</span>
            <InputNumber value={cal.x} step={0.5} onChange={(v) => setCal((c) => ({ ...c, x: Number(v) || 0 }))} />
          </Space>
          <Space style={{ width: '100%', justifyContent: 'space-between' }}>
            <span>إزاحة رأسية (مم)</span>
            <InputNumber value={cal.y} step={0.5} onChange={(v) => setCal((c) => ({ ...c, y: Number(v) || 0 }))} />
          </Space>
          <Space style={{ width: '100%', justifyContent: 'space-between' }}>
            <span>الحجم (٪)</span>
            <InputNumber value={cal.scale} step={0.5} min={50} max={150}
              onChange={(v) => setCal((c) => ({ ...c, scale: Number(v) || 100 }))} />
          </Space>
        </Space>
      </Modal>

      {detail && (
      <div className="insp-split-panel">
      <Card
        size="small"
        title={(
          <Space>
            <Button type="text" icon={<CloseOutlined />} onClick={() => setDetail(null)} />
            <span>{`شهادة ${detail.certificate_number ?? '—'} — ${detail.owner_name}`}</span>
          </Space>
        )}
        extra={
          <Space>
            <Button icon={<EditOutlined />} onClick={() => setEditing(detail)}>تعديل</Button>
            {detail.status === 'rejected' ? (
              <Tag color="red">مرفوضة</Tag>
            ) : (
              <Tag color="green">مقبولة</Tag>
            )}
            {detail.printed && <Tag color="blue">تمت الطباعة</Tag>}
          </Space>
        }
      >
        {(
          <>
            <Card size="small" style={{ marginBottom: 12 }} title="إجراءات المراجعة">
              <Space wrap>
                <Radio.Group
                  value={visitTypeEdit}
                  onChange={(e) => setVisitTypeEdit(e.target.value)}
                  optionType="button"
                  buttonStyle="solid"
                  options={(visitTypeOptions.length
                    ? visitTypeOptions
                    : [
                        { value: 'معاينة', label: 'معاينة' },
                        { value: 'مرمة', label: 'مرمة' },
                      ]
                  ).map((o: any) => ({ value: o.value, label: o.label || o.value }))}
                />
                <Button
                  icon={<SaveOutlined />}
                  loading={saving}
                  onClick={saveVisitType}
                  disabled={visitTypeEdit === detail.visit_type}
                >
                  حفظ نوع الزيارة
                </Button>
                <Tooltip title={detail.status === 'rejected' ? 'المعاينة مرفوضة' : undefined}>
                  <Button type="primary" icon={<PrinterOutlined />} disabled={detail.status === 'rejected'}
                    onClick={() => printWarranty(detail)}>
                    طباعة شهادة ضمان
                  </Button>
                </Tooltip>
                <Tooltip title={detail.status === 'rejected' ? 'المعاينة مرفوضة' : undefined}>
                  <Button icon={<SafetyCertificateOutlined />} disabled={detail.status === 'rejected'}
                    onClick={() => exportWarranty(detail)}>
                    تصدير شهادة ضمان
                  </Button>
                </Tooltip>
                <Button icon={<FilePdfOutlined />} onClick={() => printInspection(detail)}>
                  تصدير PDF
                </Button>
                {reviewConfirm(detail, detail.status !== 'rejected' ? (
                  <Button danger icon={<CloseCircleOutlined />}>
                    رفض المعاينة
                  </Button>
                ) : (
                  <Button type="primary" icon={<CheckCircleOutlined />}>
                    قبول المعاينة
                  </Button>
                ))}
              </Space>
            </Card>
            <Descriptions column={1} bordered size="small">
              <Descriptions.Item label="رقم المستند">{detail.document_number}</Descriptions.Item>
              <Descriptions.Item label="نوع التسجيل">
                {KIND_LABEL[detail.visit_kind]}
              </Descriptions.Item>
              <Descriptions.Item label="التاريخ">{detail.inspection_date}</Descriptions.Item>
              <Descriptions.Item label="المندوب">{repName(detail.rep_user_id)}</Descriptions.Item>
              <Descriptions.Item label="اسم المالك">
                {detail.owner_id ? (
                  <a onClick={() => navigate('/owners')}>
                    {detail.owner_name}
                  </a>
                ) : detail.customer_id ? (
                  <a onClick={() => navigate(`/customers/${detail.customer_id}`)}>
                    {detail.owner_name}
                  </a>
                ) : (
                  detail.owner_name
                )}
              </Descriptions.Item>
              <Descriptions.Item label="هاتف المالك">
                {detail.owner_phone || '—'}
              </Descriptions.Item>
              <Descriptions.Item label="الرقم القومي">{detail.national_id || '—'}</Descriptions.Item>
              <Descriptions.Item label="العنوان">{detail.owner_address || '—'}</Descriptions.Item>
              <Descriptions.Item label="الدور">{detail.floor_number || '—'}</Descriptions.Item>
              <Descriptions.Item label="توصيف المعاينة">
                {detail.description || '—'}
              </Descriptions.Item>
              <Descriptions.Item label="نوع المعاينة">
                {detail.inspection_type || '—'}
              </Descriptions.Item>
              <Descriptions.Item label="اسم الفني">
                {(detail as any).technician_customer_id ? (
                  <a onClick={() => navigate(`/customers/${(detail as any).technician_customer_id}`)}>
                    {detail.technician_name}
                  </a>
                ) : (detail.technician_name || '—')}
              </Descriptions.Item>
              <Descriptions.Item label="هاتف الفني">
                {detail.technician_phone || '—'}
              </Descriptions.Item>
              <Descriptions.Item label="التاجر / محل الشراء">
                {detail.merchant_customer_id ? (
                  <a onClick={() => navigate(`/customers/${detail.merchant_customer_id}`)}>
                    {detail.merchant_name || detail.purchase_shop}
                  </a>
                ) : (
                  detail.merchant_name || detail.purchase_shop || '—'
                )}
              </Descriptions.Item>
              <Descriptions.Item label="تفاصيل الزيارة">
                <span style={{ whiteSpace: 'pre-wrap' }}>{detail.visit_details || '—'}</span>
              </Descriptions.Item>
            </Descriptions>
            <Table<InspectionLine>
              rowKey="id"
              style={{ marginTop: 16 }}
              dataSource={detail.items}
              pagination={false}
              size="small"
              columns={[
                { title: 'الصنف', dataIndex: 'item_name' },
                { title: 'الكمية', dataIndex: 'quantity', width: 90, render: fmt },
                { title: 'النقاط', dataIndex: 'points', width: 90, render: fmt },
                { title: 'الإجمالي', dataIndex: 'total', width: 90, render: fmt },
              ]}
              summary={() => (
                <Table.Summary.Row>
                  <Table.Summary.Cell index={0}>
                    <b>إجمالي النقاط</b>
                  </Table.Summary.Cell>
                  <Table.Summary.Cell index={1} colSpan={3}>
                    <b>{fmt(detail.total_points)}</b>
                  </Table.Summary.Cell>
                </Table.Summary.Row>
              )}
            />
          </>
        )}

      </Card>
      </div>
      )}
      </div>
      <InspectionEditModal
        record={editing as any}
        onClose={() => setEditing(null)}
        onSaved={(updated) => {
          setEditing(null);
          patchDetail(updated as InspectionRecord);
          loadSummary();
        }}
      />
    </>
  );
};

export default Inspections;
