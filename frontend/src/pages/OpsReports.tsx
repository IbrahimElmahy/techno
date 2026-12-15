import React, { useEffect, useMemo, useState } from 'react';
import { PAGE_SIZE } from '../utils/pagination';
import { useActiveIds } from '../utils/activeIds';
import { compareArabic, searchFilter, searchRank } from '../utils/arabicSort';
import { customerFitsRep, customersOfRep } from '../utils/repScope';
import { Alert, Button, Select, Tag, message } from 'antd';
import { FilterTable as Table } from '../components/FilterTable';
import {
  DownloadOutlined, FileSearchOutlined, PrinterOutlined, ReloadOutlined,
} from '@ant-design/icons';
import dayjs, { Dayjs } from 'dayjs';
import { api } from '../api/client';
import { useTableColumns } from '../components/ColumnSettings';
import DateRangeFilter from '../components/DateRangeFilter';
import StatementFilter, { statementColumn } from '../components/StatementFilter';
import { useQueryTab } from '../components/useQueryTab';
import { useTableKeyboard } from '../components/keyboard';
import { textColumn, numberColumn, dateColumn } from '../components/gridColumns';
import { columnsFromTable, exportCsv as writeCsv } from '../utils/exportCsv';
import { printReport, type PrintColumn, type PrintTotal } from '../print/reportSheet';

import ListPage from '../components/ListPage';
import { useCanSeeStats } from '../components/StatsRow';
import { money, numeralsLocale, qty as num } from '../utils/money';
import { REPORT_TOPICS, useLiveRefresh } from '../utils/live';
import { usePersistentState, useUpdateEffect } from '../utils/persistentState';

type Subject = 'points' | 'coupons' | 'coupon_receipts' | 'inspections' | 'cheques'
  | 'orders' | 'reservations';
type Level = 'detail' | 'summary';
type GroupBy = 'none' | 'customer' | 'supplier' | 'rep' | 'kind' | 'status' | 'month'
  | 'branch' | 'shop';

const SUBJECT_LABELS: Record<Subject, string> = {
  points: 'النقاط',
  coupons: 'الكوبونات',
  coupon_receipts: 'استلام الكوبونات',
  inspections: 'المعاينات',
  cheques: 'الشيكات',
  orders: 'الطلبات',
  reservations: 'الحجوزات',
};

const POINT_SUBJECTS: Subject[] = ['points', 'inspections'];

interface Totals {
  rows: number; counted: number; excluded: number; quantity: string; amount: string;
  gold?: number; silver?: number;
}
interface Page { limit: number | null; offset: number; total_rows: number; truncated: boolean }

export interface OpsReportView {
  label: string;
  subject: Subject;
  level: Level;
  groupBy: GroupBy;
  dueWithinDays?: number;
  onlyOpen?: boolean;
}

export const REPORT_VIEWS: Record<string, OpsReportView> = {
  'points-movement': { label: 'حركة النقاط', subject: 'points', level: 'detail', groupBy: 'none' },
  'points-by-customer': { label: 'النقاط بالعميل', subject: 'points', level: 'summary', groupBy: 'customer' },
  'points-by-kind': { label: 'النقاط بنوع الحركة', subject: 'points', level: 'summary', groupBy: 'kind' },
  'coupons-list': { label: 'كشف الكوبونات', subject: 'coupons', level: 'detail', groupBy: 'none' },
  'coupons-by-status': { label: 'الكوبونات بالحالة', subject: 'coupons', level: 'summary', groupBy: 'status' },
  'coupons-by-customer': { label: 'الكوبونات بالعميل', subject: 'coupons', level: 'summary', groupBy: 'customer' },
  'coupon-receipts': { label: 'تقرير استلام الكوبونات', subject: 'coupon_receipts', level: 'detail', groupBy: 'none' },
  'coupon-receipts-by-rep': { label: 'استلام الكوبونات بالمندوب', subject: 'coupon_receipts', level: 'summary', groupBy: 'rep' },
  'inspections-list': { label: 'كشف المعاينات', subject: 'inspections', level: 'detail', groupBy: 'none' },
  'inspections-by-rep': { label: 'المعاينات بالمندوب', subject: 'inspections', level: 'summary', groupBy: 'rep' },
  'inspections-by-kind': { label: 'المعاينات بالنوع', subject: 'inspections', level: 'summary', groupBy: 'kind' },
  'inspections-by-shop': { label: 'المعاينات بمحل الشراء', subject: 'inspections', level: 'summary', groupBy: 'shop' },
  'inspections-by-month': { label: 'المعاينات شهرياً', subject: 'inspections', level: 'summary', groupBy: 'month' },
  'orders-list': { label: 'كشف الطلبات', subject: 'orders', level: 'detail', groupBy: 'none' },
  'orders-open': { label: 'الطلبات المعلقة', subject: 'orders', level: 'detail', groupBy: 'none', onlyOpen: true },
  'reservations-open': { label: 'الحجوزات المفتوحة', subject: 'reservations', level: 'detail', groupBy: 'none', onlyOpen: true },
};

export default function OpsReports() {
  const [viewKey] = useQueryTab('', 'view');
  const view: OpsReportView | undefined = REPORT_VIEWS[viewKey];

  const [subject, setSubject] = usePersistentState<Subject>('ops:subject', view?.subject ?? 'inspections');
  const [level, setLevel] = usePersistentState<Level>('ops:level', view?.level ?? 'detail');
  const [groupBy, setGroupBy] = usePersistentState<GroupBy>('ops:groupBy', view?.groupBy ?? 'none');
  const [range, setRange] = usePersistentState<[Dayjs, Dayjs] | null>('ops:range', null);
  const [customerId, setCustomerId] = usePersistentState<number | undefined>('ops:customerId', undefined);
  const [repId, setRepId] = usePersistentState<number | undefined>('ops:repId', undefined);
  const [dueWithin, setDueWithin] = usePersistentState<number | undefined>('ops:dueWithin', view?.dueWithinDays);
  const [onlyOpen, setOnlyOpen] = usePersistentState('ops:onlyOpen', !!view?.onlyOpen);
  const [statement, setStatement] = usePersistentState('ops:statement', '');
  const [statementOn, setStatementOn] = usePersistentState('ops:statementOn', false);

  const [rows, setRows] = useState<any[]>([]);
  const [totals, setTotals] = useState<Totals | null>(null);
  const [page, setPage] = useState<Page | null>(null);
  const [loading, setLoading] = useState(false);
  const [denied, setDenied] = useState(false);

  const [customers, setCustomers] = useState<any[]>([]);
  const [users, setUsers] = useState<any[]>([]);

  useEffect(() => {
    Promise.all([api.get('/api/v1/customers/options', { params: { limit: 20000 } }), api.get('/api/v1/users')])
      .then(([c, u]) => { setCustomers(c.data || []); setUsers(u.data || []); })
      .catch(console.error);
  }, []);

  const activeOf = useActiveIds(range);
  const repOptions = useMemo(() => activeOf('reps', users, (u: any) => u.id, repId)
    .filter((u: any) => u.role === 'sales_rep' && (u.active !== false || u.id === repId))
    .map((u) => ({ value: u.id, label: String(u.full_name || u.username || `#${u.id}`) }))
    .sort((a, b) => compareArabic(a.label, b.label)), [users, repId, activeOf]);
  const customerOptions = useMemo(() => activeOf('customers', customersOfRep(customers, repId), (c: any) => c.id, customerId)
    .map((c) => ({ value: c.id, label: String(c.name ?? '') }))
    .sort((a, b) => compareArabic(a.label, b.label)), [customers, repId, activeOf, customerId]);

  useUpdateEffect(() => {
    if (!view) return;
    setSubject(view.subject); setLevel(view.level); setGroupBy(view.groupBy);
    setDueWithin(view.dueWithinDays); setOnlyOpen(!!view.onlyOpen);
    setStatement('');
  }, [viewKey]);

  useUpdateEffect(() => { setStatement(''); }, [subject]);

  const offPreset = !!view && (subject !== view.subject || level !== view.level
    || groupBy !== view.groupBy);

  const grouped = groupBy !== 'none';
  const isCheque = subject === 'cheques';
  const points = POINT_SUBJECTS.includes(subject);

  const params = useMemo(() => {
    const p: any = { subject, level, group_by: groupBy };
    if (dueWithin) p.due_within_days = dueWithin;
    else if (range) {
      p.date_from = range[0].format('YYYY-MM-DD');
      p.date_to = range[1].format('YYYY-MM-DD');
    }
    if (customerId) p.customer_id = customerId;
    if (repId) p.rep_id = repId;
    if (onlyOpen) p.only_open = true;
    if (statement) p.statement = statement;
    p.limit = 5000;
    return p;
  }, [subject, level, groupBy, range, customerId, repId, dueWithin, onlyOpen, statement]);

  useLiveRefresh(REPORT_TOPICS, () => { load(); });
  const load = async () => {
    setLoading(true); setDenied(false);
    try {
      const res = await api.get('/api/v1/reports/ops', { params });
      setRows(res.data.rows || []);
      setTotals(res.data.totals || null);
      setPage(res.data.page || null);
      setStatementOn(!!res.data.statement_supported);
    } catch (err: any) {
      if (err?.response?.status === 403) {
        setDenied(true); setRows([]); setTotals(null); setPage(null);
      } else {
        message.error(err?.response?.data?.detail?.message || 'تعذر تحميل التقرير');
      }
    } finally { setLoading(false); }
  };

  useEffect(() => { load(); }, [params]);

  const groupHeading = groupBy === 'customer' ? 'العميل'
    : groupBy === 'supplier' ? 'المورد'
      : groupBy === 'rep' ? 'المندوب'
        : groupBy === 'kind' ? 'النوع'
          : groupBy === 'month' ? 'الشهر'
            : groupBy === 'branch' ? 'الفرع'
              : groupBy === 'shop' ? 'محل الشراء' : 'الحالة';

  const couponSubject = subject === 'coupons' || subject === 'coupon_receipts';
  const sideColumns: any[] = (['gold', 'silver'] as const).map((side) => ({
    title: side === 'gold' ? 'ذهبي' : 'فضي', dataIndex: side, key: side, align: 'left' as const,
    ...numberColumn<any>((r) => r[side]), render: (v: number) => (v ? <b>{num(v)}</b> : '-'),
  }));
  const detailColumns: any[] = isCheque ? [
    { title: 'رقم الشيك', dataIndex: 'cheque_number',
      ...textColumn(rows, (r: any) => r.cheque_number), render: (v: string) => <Tag>{v}</Tag> },
    { title: 'النوع', dataIndex: 'kind', ...textColumn(rows, (r: any) => r.kind) },
    { title: 'البنك', dataIndex: 'bank_name', ...textColumn(rows, (r: any) => r.bank_name) },
    { title: 'التحرير', dataIndex: 'issue_date', ...dateColumn<any>((r) => r.issue_date) },
    { title: 'الاستحقاق', dataIndex: 'due_date', ...dateColumn<any>((r) => r.due_date),
      render: (v: string, r: any) => (
        <span style={{ color: r.overdue ? '#cf1322' : undefined, fontWeight: r.overdue ? 600 : 400 }}>
          {v}
        </span>) },
    { title: 'باقي (يوم)', dataIndex: 'days_to_due', align: 'left' as const,
      ...numberColumn<any>((r) => r.days_to_due),
      render: (v: number, r: any) => (r.overdue
        ? <Tag color="red">متأخر {Math.abs(v)}</Tag>
        : <span>{v}</span>) },
    { title: 'المبلغ', dataIndex: 'amount', align: 'left' as const,
      ...numberColumn<any>((r) => r.amount), render: (v: string) => <b>{money(v)}</b> },
    { title: 'الحالة', dataIndex: 'label', ...textColumn(rows, (r: any) => r.label),
      render: (v: string, r: any) => (
        <Tag color={r.status === 'settled' ? 'green' : r.status === 'bounced' ? 'red'
          : r.status === 'cancelled' ? 'default' : 'blue'}>{v}</Tag>) },
  ] : subject === 'inspections' ? [
    { title: 'المستند', dataIndex: 'document_number',
      ...textColumn(rows, (r: any) => r.document_number), render: (v: string) => <Tag>{v}</Tag> },
    { title: 'التاريخ', dataIndex: 'date', ...dateColumn<any>((r) => r.date) },
    { title: 'المندوب', dataIndex: 'rep', ...textColumn(rows, (r: any) => r.rep) },
    { title: 'الفني', dataIndex: 'technician_name',
      ...textColumn(rows, (r: any) => r.technician_name) },
    { title: 'محل الشراء', dataIndex: 'shop', ...textColumn(rows, (r: any) => r.shop) },
    { title: 'النوع', dataIndex: 'kind', ...textColumn(rows, (r: any) => r.kind) },
    { title: 'أصناف', dataIndex: 'items', align: 'left' as const,
      ...numberColumn<any>((r) => r.items) },
    { title: 'النقاط', dataIndex: 'quantity', align: 'left' as const,
      ...numberColumn<any>((r) => r.quantity), render: (v: string) => <b>{num(v)}</b> },
  ] : subject === 'points' ? [
    { title: 'التاريخ', dataIndex: 'date', ...dateColumn<any>((r) => r.date) },
    { title: 'الحركة', dataIndex: 'label', ...textColumn(rows, (r: any) => r.label),
      render: (v: string) => <Tag>{v}</Tag> },
    { title: 'النقاط', dataIndex: 'quantity', align: 'left' as const,
      ...numberColumn<any>((r) => r.quantity),
      render: (v: string) => (
        <b style={{ color: Number(v) < 0 ? '#cf1322' : '#6AB42D' }}>{num(v)}</b>) },
    { title: 'بواسطة', dataIndex: 'rep', ...textColumn(rows, (r: any) => r.rep) },
  ] : subject === 'coupons' ? [
    { title: 'المسلسل', dataIndex: 'serial', ...textColumn(rows, (r: any) => r.serial),
      render: (v: string) => <Tag>{v}</Tag> },
    { title: 'التاريخ', dataIndex: 'date', ...dateColumn<any>((r) => r.date) },
    { title: 'النوع', dataIndex: 'kind', ...textColumn(rows, (r: any) => r.kind) },
    ...sideColumns,
    { title: 'النقاط', dataIndex: 'points_consumed', align: 'left' as const,
      ...numberColumn<any>((r) => r.points_consumed) },
    { title: 'القيمة', dataIndex: 'amount', align: 'left' as const,
      ...numberColumn<any>((r) => r.amount), render: (v: string) => <b>{money(v)}</b> },
    { title: 'الحالة', dataIndex: 'label', ...textColumn(rows, (r: any) => r.label),
      render: (v: string, r: any) => (
        <Tag color={r.status === 'redeemed' ? 'green' : r.status === 'voided' ? 'default' : 'blue'}>
          {v}
        </Tag>) },
  ] : subject === 'coupon_receipts' ? [
    { title: 'المستند', dataIndex: 'document_number',
      ...textColumn(rows, (r: any) => r.document_number), render: (v: string) => <Tag>{v}</Tag> },
    { title: 'التاريخ', dataIndex: 'date', ...dateColumn<any>((r) => r.date) },
    { title: 'المندوب', dataIndex: 'rep', ...textColumn(rows, (r: any) => r.rep) },
    { title: 'النوع', dataIndex: 'kind', ...textColumn(rows, (r: any) => r.kind) },
    ...sideColumns,
    { title: 'القيمة', dataIndex: 'amount', align: 'left' as const,
      ...numberColumn<any>((r) => r.amount), render: (v: string) => money(v) },
  ] : subject === 'orders' ? [
    { title: 'المستند', dataIndex: 'document_number',
      ...textColumn(rows, (r: any) => r.document_number), render: (v: string) => <Tag>{v}</Tag> },
    { title: 'التاريخ', dataIndex: 'date', ...dateColumn<any>((r) => r.date) },
    { title: 'النوع', dataIndex: 'kind', ...textColumn(rows, (r: any) => r.kind) },
    { title: 'الاستحقاق', dataIndex: 'due_date', ...dateColumn<any>((r) => r.due_date),
      render: (v: string, r: any) => (r.late
        ? <Tag color="red">{v} — تجاوز موعده</Tag> : (v || '-')) },
    { title: 'سطور', dataIndex: 'quantity', align: 'left' as const,
      ...numberColumn<any>((r) => r.quantity), render: (v: string) => num(v) },
    { title: 'الإجمالي', dataIndex: 'amount', align: 'left' as const,
      ...numberColumn<any>((r) => r.amount), render: (v: string) => <b>{money(v)}</b> },
    { title: 'الحالة', dataIndex: 'label', ...textColumn(rows, (r: any) => r.label),
      render: (v: string, r: any) => (
        <Tag color={r.status === 'converted' ? 'green' : r.status === 'cancelled' ? 'default' : 'blue'}>
          {v}
        </Tag>) },
  ] : [
    { title: 'المستند', dataIndex: 'document_number',
      ...textColumn(rows, (r: any) => r.document_number), render: (v: string) => <Tag>{v}</Tag> },
    { title: 'ينتهي في', dataIndex: 'expires_on', ...dateColumn<any>((r) => r.expires_on),
      render: (v: string, r: any) => (r.expired
        ? <Tag color="red">{v} — انتهى</Tag> : v) },
    { title: 'الكمية', dataIndex: 'quantity', align: 'left' as const,
      ...numberColumn<any>((r) => r.quantity), render: (v: string) => <b>{num(v)}</b> },
    { title: 'الحالة', dataIndex: 'label', ...textColumn(rows, (r: any) => r.label),
      render: (v: string, r: any) => (
        <Tag color={r.status === 'active' ? 'blue' : r.status === 'converted' ? 'green' : 'default'}>
          {v}
        </Tag>) },
  ];

  const columns: any[] = grouped
    ? [
      { title: groupHeading, dataIndex: 'label', ...textColumn(rows, (r: any) => r.label),
        render: (v: string) => <b>{v}</b> },
      { title: 'عدد السطور', dataIndex: 'rows', align: 'left' as const,
        ...numberColumn<any>((r) => r.rows),
        render: (v: number, r: any) => (r.counted === v
          ? v
          : <span>{v} <Tag color="orange">{v - r.counted} ملغي</Tag></span>) },
      ...(couponSubject ? sideColumns : [
        { title: points ? 'النقاط' : 'العدد', dataIndex: 'quantity', align: 'left' as const,
          ...numberColumn<any>((r) => r.quantity), render: (v: string) => num(v) }]),
      { title: 'المبلغ', dataIndex: 'amount', align: 'left' as const,
        ...numberColumn<any>((r) => r.amount),
        render: (v: string) => <b style={{ color: '#0B5CA8' }}>{money(v)}</b> },
    ]
    : [
      { title: subject === 'coupon_receipts' ? 'التاجر' : 'العميل', dataIndex: 'party',
        ...textColumn(rows, (r: any) => r.party), render: (v: string) => <b>{v || '-'}</b> },
      ...detailColumns,
      ...(statementOn ? [statementColumn(rows)] : []),
    ];

  const rowKeyOf = (r: any, i?: number) => (grouped
    ? `g-${r.key}`
    : `${r.document_number ?? r.serial ?? r.cheque_number ?? ''}-${r.date ?? ''}-${i}`);

  const drillInto = (r: any) => {
    if (grouped) {
      if (groupBy === 'customer' || groupBy === 'supplier') setCustomerId(r.key ?? undefined);
      else if (groupBy === 'rep') setRepId(r.key ?? undefined);
      else if (groupBy === 'month' && r.key) {
        const month = dayjs(String(r.key).slice(0, 7), 'YYYY-MM');
        if (!month.isValid()) return;
        setDueWithin(undefined);
        setRange([month.startOf('month'), month.endOf('month')]);
      } else return;
      setGroupBy('none'); setLevel('detail');
      return;
    }
    if (r.party_id && r.party_id !== customerId) setCustomerId(r.party_id);
  };

  const kb = useTableKeyboard<any>({ rows, rowKey: rowKeyOf, onOpen: drillInto });

  const printMeta = (): [string, string][] => {
    const pairs: [string, string][] = dueWithin
      ? [['المدى', `يستحق خلال ${dueWithin} يوم`]]
      : [
        ['من', range ? range[0].format('YYYY/MM/DD') : 'كل التواريخ'],
        ['إلى', range ? range[1].format('YYYY/MM/DD') : 'كل التواريخ'],
      ];
    if (customerId) {
      pairs.push(['العميل', customers.find((c: any) => c.id === customerId)?.name ?? '']);
    }
    if (repId) pairs.push(['المندوب', users.find((u: any) => u.id === repId)?.full_name ?? '']);
    if (statement) pairs.push(['البيان', statement]);
    if (totals?.excluded) pairs.push(['مستبعد من الإجمالي', `${totals.excluded} سطر ملغي`]);
    if (page?.truncated) {
      pairs.push(['ملاحظة', `المعروض ${rows.length} من ${page.total_rows} سطر`]);
    }
    return pairs;
  };

  const printIt = () => {
    const printable: PrintColumn<any>[] = columns
      .filter((c) => (c as any).dataIndex)
      .map((c) => ({ title: String(c.title ?? ''), value: (c as any).dataIndex }));
    const lines: PrintTotal[] = totals
      ? [
        { label: 'عدد السطور', value: totals.rows },
        ...(couponSubject
          ? [{ label: 'ذهبي', value: num(totals.gold || 0) }, { label: 'فضي', value: num(totals.silver || 0) }]
          : [{ label: points ? 'إجمالي النقاط' : 'الإجمالي (عدد)', value: num(totals.quantity) }]),
        { label: 'الإجمالي (مبلغ)', value: money(totals.amount) },
      ]
      : [];
    printReport(
      { title: view?.label ?? SUBJECT_LABELS[subject], date: dayjs().format('YYYY/MM/DD'),
        meta: printMeta() },
      printable, rows, lines,
    );
  };

  const exportCsv = () => {
    if (!rows.length) { message.info('لا توجد بيانات للتصدير'); return; }
    writeCsv(`ops-${subject}-${level}-${groupBy}`, columnsFromTable(columns as any[]), rows);
  };

  const tableCols = useTableColumns(`ops-reports-${grouped ? 'grouped' : subject}`, columns, {
    export: { name: view?.label ?? SUBJECT_LABELS[subject], rows },
  });

  const canSeeStats = useCanSeeStats();
  const [shown, setShown] = useState<any[] | null>(null);
  const shownTotals = shown ? (() => {
    const counted = shown.filter((r) => r.counts !== false);
    return {
      ...(totals || {}),
      rows: shown.length,
      excluded: shown.length - counted.length,
      quantity: String(counted.reduce((s2, r) => s2 + Number(r.quantity || 0), 0)),
      amount: String(counted.reduce((s2, r) => s2 + Number(r.amount || 0), 0)),
      gold: counted.reduce((s2, r) => s2 + Number(r.gold || 0), 0),
      silver: counted.reduce((s2, r) => s2 + Number(r.silver || 0), 0),
    } as Totals;
  })() : totals;
  const footer = shownTotals && canSeeStats ? (
    <span className="sl-foot">
      <span>
        عدد السطور: <b>{shownTotals.rows.toLocaleString(numeralsLocale())}</b>
        {shownTotals.excluded ? <span style={{ color: '#d48806' }}> ({shownTotals.excluded} ملغي)</span> : null}
      </span>
      {couponSubject ? (<>
        <span>ذهبي: <b>{num(shownTotals.gold || 0)}</b></span>
        <span>فضي: <b>{num(shownTotals.silver || 0)}</b></span>
      </>) : <span>{points ? 'إجمالي النقاط' : 'العدد'}: <b>{num(shownTotals.quantity)}</b></span>}
      <span>إجمالي المبلغ: <b>{money(shownTotals.amount)}</b></span>
    </span>
  ) : null;

  return (
    <ListPage<Subject>
      icon={<FileSearchOutlined />}
      title={view ? view.label : 'تقارير التشغيل'}
      muted={offPreset ? <Tag color="orange" style={{ fontWeight: 400 }}>معدّل</Tag> : undefined}

      tabs={(Object.keys(SUBJECT_LABELS) as Subject[])
        .map((k) => ({ key: k, label: SUBJECT_LABELS[k] }))}
      activeTab={subject}
      onTabChange={setSubject}
      actions={(<>
        <Button icon={<PrinterOutlined />} onClick={printIt}>طباعة</Button>
        <Button icon={<DownloadOutlined />} onClick={exportCsv}>تصدير CSV</Button>
        {tableCols.control}
        <Button icon={<ReloadOutlined />} onClick={load}>تحديث</Button>
      </>)}
      filters={(<>
        <Select
          value={groupBy}
          onChange={(v) => {
            setGroupBy(v);
            setLevel(v === 'none' ? 'detail' : 'summary');
          }}
          options={[
            { value: 'none', label: 'تفصيلي' },
            { value: 'customer', label: 'مجمّع بالعميل' },
            { value: 'rep', label: 'مجمّع بالمندوب' },
            { value: 'kind', label: 'مجمّع بالنوع' },
            { value: 'status', label: 'مجمّع بالحالة' },
            { value: 'month', label: 'مجمّع بالشهر' },
            { value: 'branch', label: 'مجمّع بالفرع' },
            { value: 'shop', label: 'مجمّع بمحل الشراء', disabled: subject !== 'inspections' },
          ]}
        />
        <DateRangeFilter
          className="sl-f-dates"
          value={range as any}
          onChange={(v) => setRange(v as any)}
        />
        {isCheque && (
          <Select
            allowClear placeholder="يستحق خلال…"
            value={dueWithin} onChange={setDueWithin}
            options={[
              { value: 7, label: 'أسبوع' },
              { value: 30, label: 'شهر' },
              { value: 90, label: 'ثلاثة أشهر' },
            ]}
          />
        )}
        <Select
          allowClear showSearch
          placeholder="كل المندوبين" value={repId}
          onChange={(v) => {
            setRepId(v);
            if (!customerFitsRep(customers, customerId, v)) setCustomerId(undefined);
          }}
          options={repOptions} filterOption={searchFilter} filterSort={searchRank}/>
        <Select
          className="sl-f-customer"
          allowClear showSearch
          placeholder={repId ? 'كل عملاء المندوب' : 'كل العملاء'}
          value={customerId} onChange={setCustomerId}
          options={customerOptions} filterOption={searchFilter} filterSort={searchRank}/>
        <Select
          value={onlyOpen ? 'open' : 'all'}
          onChange={(v) => setOnlyOpen(v === 'open')}
          options={[
            { value: 'all', label: 'الكل' },
            { value: 'open', label: 'المفتوح فقط' },
          ]}
        />
        {(statementOn || statement) && (
          <StatementFilter value={statement} onChange={setStatement} />
        )}
      </>)}
    >
      {denied && (
        <Alert
          type="warning" showIcon style={{ margin: '6px 0 8px' }}
          message="ليس لديك صلاحية على هذا التقرير"
        />
      )}

      {!!totals?.excluded && (
        <Alert
          type="info" showIcon style={{ margin: '6px 0 8px' }}
          message={`${totals.excluded} سطر ملغي معروض وغير محسوب في الإجماليات`}
        />
      )}

      {page?.truncated && (
        <Alert
          type="info" showIcon style={{ margin: '6px 0 8px' }}
          message={`المعروض ${rows.length} سطر من ${page.total_rows}`}
        />
      )}

      <Table
        {...kb.tableProps}
        className="sl-table"
        rowKey={rowKeyOf}
        size="small" loading={loading} dataSource={rows} columns={tableCols.columns}
        {...({ onShownRows: setShown } as {})}
        rowClassName={(r: any) => [
          r.counts === false ? 'row-muted' : '', kb.rowClassName(r),
        ].filter(Boolean).join(' ')}
        locale={{ emptyText: denied ? 'ليس لديك صلاحية على هذا التقرير' : 'لا توجد بيانات في هذه الفترة' }}
        pagination={{
          defaultPageSize: PAGE_SIZE, showSizeChanger: true,
          locale: { items_per_page: '' },
          showTotal: () => footer,
        }}
        scroll={{ x: 'max-content' }}
      />
    </ListPage>
  );
}
