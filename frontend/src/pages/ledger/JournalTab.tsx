import React, { useEffect, useMemo, useRef, useState } from 'react';
import { PAGE_SIZE, PAGE_SIZE_OPTIONS } from '../../utils/pagination';
import { searchFilter, searchRank } from '../../utils/arabicSort';
import { customerAccountLabel, groupCustomerOptions } from '../../utils/customerAccounts';
import {
  Button, Card, Col, DatePicker, Descriptions, Divider, Empty, Form, Input, Modal, Row, Select, Space, Switch, Tabs, Tag, Tooltip, message, Radio,
  Table as AntTable,
} from 'antd';
import { FilterTable as Table } from '../../components/FilterTable';
import { Statistic } from '../../components/Statistic';
import { InputNumber } from '../../components/NumberInput';
import {
  PlusOutlined, RollbackOutlined, BookOutlined, FileAddOutlined, BankOutlined,
  ReloadOutlined, SearchOutlined, DownloadOutlined, PrinterOutlined,
  ProfileOutlined, CheckCircleOutlined, EditOutlined, StopOutlined, LinkOutlined,
  SafetyCertificateOutlined, EyeOutlined, DeleteOutlined, ExclamationCircleOutlined,
} from '@ant-design/icons';
import dayjs from 'dayjs';
import { useNavigate, useSearchParams } from 'react-router-dom';
import GroupedTable from '../../components/GroupedTable';
import CostCenterSplit from '../../components/CostCenterSplit';
import { api } from '../../api/client';
import DocumentHistoryButton from '../../components/DocumentHistory';
import { useAuth } from '../../components/AuthProvider';
import { useQueryTab } from '../../components/useQueryTab';
import {
  APPEARS_IN_LABEL, CostCenter, MAIN_LEVELS, NATURE_COLOR, NATURE_LABEL, egp,
} from '../../utils/accounts';
import { showReversalConfirm } from '../../components/ConfirmationDialog';
import ListToolbar, { useListFilter, normalizeAr } from '../../components/ListToolbar';
import { useTableKeyboard } from '../../components/keyboard';
import { textColumn, numberColumn, choiceColumn, dateColumn } from '../../components/gridColumns';
import { entryTypeLabel } from '../../components/labels';
import PartyField from '../../components/PartyField';
import { TabModal } from '../../components/TabModal';
import { AttachmentsButton, PendingAttachments, uploadFiles } from '../../components/DocumentAttachments';
import { useTableColumns } from '../../components/ColumnSettings';
import { exportCsv } from '../../utils/exportCsv';
import DateRangeFilter from '../../components/DateRangeFilter';
import { printReport } from '../../print/reportSheet';
import { Account, Journal, JournalEntry, JournalLine, LineDraft, flatten } from './types';

import StatsRow from '../../components/StatsRow';
const PARTNER_COLOR: Record<string, string> = {
  customer: 'green', supplier: 'orange', employee: 'blue',
};

const PARTNER_KINDS = [
  { value: 'customer', label: 'عميل' },
  { value: 'supplier', label: 'مورد' },
];

export default function JournalTab() {
  const navigate = useNavigate();
  const { can } = useAuth();
  const canPost = can('accounting.journal.post');
  const canFix = can('accounting.journal.reverse');
  const [entries, setEntries] = useState<JournalEntry[]>([]);
  const [viewing, setViewing] = useState<JournalEntry | null>(null);
  const [journals, setJournals] = useState<Journal[]>([]);
  const [editing, setEditing] = useState<JournalEntry | null>(null);
  const [leaves, setLeaves] = useState<Account[]>([]);
  const [branches, setBranches] = useState<any[]>([]);
  const [costCenters, setCostCenters] = useState<CostCenter[]>([]);
  const [loading, setLoading] = useState(false);
  const [drawer, setDrawer] = useState(false);
  const [files, setFiles] = useState<File[]>([]);
  const [partnerName, setPartnerName] = useState<string>('');
  const [openingDrawer, setOpeningDrawer] = useState(false);
  const [form] = Form.useForm();
  const [openForm] = Form.useForm();
  const [lines, setLines] = useState<LineDraft[]>([
    { key: '1', account_id: null, direction: 'debit', amount: 0, statement: '' },
    { key: '2', account_id: null, direction: 'credit', amount: 0, statement: '' },
  ]);
  const [openLines, setOpenLines] = useState<LineDraft[]>([
    { key: '1', account_id: null, direction: 'debit', amount: 0, statement: '' },
  ]);

  const PAGE = 500;
  const [full, setFull] = useState(false);
  const wantedRef = useRef<string | null>(null);

  const load = async (all = false) => {
    setLoading(true);
    try {
      const [e, a, b, cc, j] = await Promise.all([
        api.get(`/api/v1/journal-entries${all ? '' : `?limit=${PAGE}`}`),
        api.get('/api/v1/accounts?postable_only=true&active=true'),
        api.get('/api/v1/branches'),
        api.get('/api/v1/cost-centers?active=true'),
        api.get('/api/v1/journals?active=true'),
      ]);
      setEntries(e.data); setLeaves(a.data); setBranches(b.data); setCostCenters(cc.data);
      setJournals(j.data);
      setFull(all);
      const asked = Number(wantedRef.current);
      if (asked && !(e.data as JournalEntry[]).some((x) => x.id === asked)) {
        try {
          const one = await api.get(`/api/v1/journal-entries/${asked}`);
          setEntries((prev) => (prev.some((x) => x.id === asked) ? prev : [...prev, one.data]));
        } catch {}
      }
    } catch (err) { console.error(err); } finally { setLoading(false); }
  };
  useEffect(() => { load(); }, []);

  const acctLabel = (id: number) => {
    const a = leaves.find((x) => x.id === id);
    return a ? (customerAccountLabel(a as any) ?? String(a.name ?? a.id)) : `حساب #${id}`;
  };
  const leafOptions = useMemo(() => groupCustomerOptions(
    leaves.map((a) => ({ value: a.id, label: String(a.name ?? a.id), search: a.code ?? '' })),
    leaves as any), [leaves]);
  const ccLabel = (id: number | null | undefined) => {
    if (!id) return null;
    const c = costCenters.find((x) => x.id === id);
    return c ? c.name : `مركز #${id}`;
  };

  const totalDebit = lines.filter((l) => l.direction === 'debit').reduce((s, l) => s + l.amount, 0);
  const totalCredit = lines.filter((l) => l.direction === 'credit').reduce((s, l) => s + l.amount, 0);
  const balanced = Math.abs(totalDebit - totalCredit) < 0.005 && totalDebit > 0;

  const setLine = (k: string, f: keyof LineDraft, v: any) =>
    setLines(lines.map((l) => (l.key === k ? { ...l, [f]: v } : l)));
  const addLine = () =>
    setLines([...lines, { key: String(Date.now()), account_id: null, direction: 'debit', amount: 0, statement: '' }]);
  const removeLine = (k: string) => {
    if (lines.length <= 1) { message.warning('القيد يحتاج سطراً واحداً على الأقل'); return; }
    setLines(lines.filter((l) => l.key !== k));
  };

  const resetDrawer = () => {
    setDrawer(false); setEditing(null); form.resetFields(); setPartnerName(''); setFiles([]);
    setLines([
      { key: '1', account_id: null, direction: 'debit', amount: 0, statement: '' },
      { key: '2', account_id: null, direction: 'credit', amount: 0, statement: '' },
    ]);
  };

  const openNew = () => {
    setEditing(null); form.resetFields(); setPartnerName('');
    setLines([
      { key: '1', account_id: null, direction: 'debit', amount: 0, statement: '' },
      { key: '2', account_id: null, direction: 'credit', amount: 0, statement: '' },
    ]);
    setDrawer(true);
  };

  const openEdit = (e: JournalEntry) => {
    setEditing(e);
    form.setFieldsValue({
      date: e.date ? dayjs(e.date) : dayjs(),
      description: e.description,
      branch_id: e.branch_id ?? undefined,
      journal_id: e.journal_id ?? undefined,
      partner_kind: e.partner_kind ?? undefined,
      partner_id: e.partner_id ?? undefined,
      due_date: e.due_date ? dayjs(e.due_date) : undefined,
    });
    setPartnerName(e.partner_name ?? '');
    setLines((e.lines || []).map((l, i) => ({
      key: String(i + 1), account_id: l.account_id, direction: l.direction,
      amount: Number(l.amount), statement: l.statement ?? '',
      cost_center_id: l.cost_center_id ?? null,
      cost_center_distribution: l.cost_center_distribution ?? null,
    })));
    setDrawer(true);
  };

  const submit = async (asDraft: boolean) => {
    let v: any;
    try { v = await form.validateFields(); } catch { return; }
    const valid = lines.filter((l) => l.account_id && l.amount > 0);
    if (!valid.length) { message.error('أدخل سطراً واحداً صالحاً على الأقل'); return; }
    if (!asDraft && !balanced) {
      message.error('القيد غير متوازن: يجب أن يساوي مجموع المدين مجموع الدائن — أو احفظه كمسودة');
      return;
    }
    const payload = {
      date: v.date.format('YYYY-MM-DD'),
      description: v.description,
      branch_id: v.branch_id,
      journal_id: v.journal_id ?? null,
      partner_kind: v.partner_kind ?? null,
      partner_id: v.partner_id ?? null,
      due_date: v.due_date ? v.due_date.format('YYYY-MM-DD') : null,
      lines: valid.map((l) => ({
        account_id: l.account_id, direction: l.direction, amount: l.amount.toFixed(2),
        statement: l.statement || null, cost_center_id: l.cost_center_id || null,
        cost_center_distribution: l.cost_center_distribution || null,
      })),
    };
    try {
      if (editing && editing.state !== 'draft') {
        await api.put(`/api/v1/journal-entries/${editing.id}`, payload);
        if (files.length) await uploadFiles('ledger_entry', editing.id, files);
        message.success(`تم تعديل القيد ${editing.number ?? ''}`);
      } else if (editing) {
        await api.patch(`/api/v1/journal-entries/${editing.id}`, payload);
        if (!asDraft) await api.post(`/api/v1/journal-entries/${editing.id}/post`);
        if (files.length) await uploadFiles('ledger_entry', editing.id, files);
        message.success(asDraft ? 'تم حفظ المسودة' : 'تم ترحيل القيد');
      } else {
        const { data } = await api.post('/api/v1/journal-entries', {
          ...payload, state: asDraft ? 'draft' : 'posted',
        });
        if (files.length && data?.id) await uploadFiles('ledger_entry', data.id, files);
        message.success(asDraft ? 'تم حفظ المسودة' : `تم ترحيل القيد ${data.number ?? ''}`);
      }
      resetDrawer();
      load();
    } catch (err) { console.error(err); }
  };

  const onPost = () => submit(false);

  const handlePostDraft = async (r: JournalEntry) => {
    try {
      const { data } = await api.post(`/api/v1/journal-entries/${r.id}/post`);
      message.success(`تم ترحيل القيد ${data.number ?? ''}`); load();
    } catch (err) { console.error(err); }
  };

  const handleDelete = (r: JournalEntry) => {
    const reversed = entries.some((e) => e.reverses_entry_id === r.id);
    Modal.confirm({
      title: 'تأكيد حذف القيد',
      icon: <ExclamationCircleOutlined style={{ color: '#ff4d4f' }} />,
      content: `هل أنت متأكد من حذف القيد ${r.number ?? `#${r.id}`}؟ سيُحذف نهائياً من الحسابات وجميع التقارير`
        + (reversed ? ' ومعه القيد العكسي الخاص به.' : '.'),
      okText: 'نعم، احذف',
      okType: 'danger',
      cancelText: 'إلغاء',
      onOk: async () => {
        try {
          await api.delete(`/api/v1/journal-entries/${r.id}`);
          message.success('تم حذف القيد');
          setEntries((prev) => prev.filter((e) => e.id !== r.id && e.reverses_entry_id !== r.id));
          if (viewing?.id === r.id) setViewing(null);
        } catch (err) { console.error(err); }
      },
    });
  };

  const handleCancel = (r: JournalEntry) => {
    showReversalConfirm({
      title: 'إلغاء القيد',
      content: `القيد ${r.number ?? `#${r.id}`} سيخرج من الحسابات وسيظل موجوداً برقمه للمراجعة. هل تريد المتابعة؟`,
      onOk: async () => {
        try {
          await api.post(`/api/v1/journal-entries/${r.id}/cancel`);
          message.success('تم إلغاء القيد'); load();
        } catch (err) { console.error(err); }
      },
    });
  };

  const onPostOpening = async (v: any) => {
    const valid = openLines.filter((l) => l.account_id && l.amount > 0);
    if (!valid.length) { message.error('أدخل سطراً واحداً على الأقل'); return; }
    try {
      await api.post('/api/v1/opening-balances', {
        date: v.date.format('YYYY-MM-DD'),
        branch_id: v.branch_id ?? null,
        lines: valid.map((l) => ({ account_id: l.account_id, amount: l.amount.toFixed(2) })),
      });
      message.success('تم تسجيل الأرصدة الافتتاحية');
      setOpeningDrawer(false); openForm.resetFields();
      setOpenLines([{ key: '1', account_id: null, direction: 'debit', amount: 0, statement: '' }]);
      load();
    } catch (err) { console.error(err); }
  };

  const handleReverse = (r: JournalEntry) => {
    showReversalConfirm({
      title: 'عكس قيد اليومية',
      content: `هل تريد عكس القيد #${r.id}؟ سيُنشأ قيد عكسي متوازن ولن يُعدّل الأصل (لا يمكن العكس إلا مرة واحدة).`,
      onOk: async () => {
        try {
          await api.post(`/api/v1/journal-entries/${r.id}/reverse`);
          message.success('تم عكس القيد'); load();
        } catch (err) { console.error(err); }
      },
    });
  };

  const TYPE_COLOR: Record<string, string> = {
    journal: 'blue', opening_balance: 'gold', reversal: 'red',
  };
  const TYPE_LABEL = (t: string) => ({ t: entryTypeLabel(t), c: TYPE_COLOR[t] || 'default' });

  const STATE_META = (s: string | null | undefined) => (
    s === 'draft' ? { t: 'مسودة', c: 'orange' }
      : s === 'cancelled' ? { t: 'ملغي', c: 'default' }
        : { t: 'مرحّل', c: 'green' }
  );

  const branchName = (id: number | null) =>
    id ? (branches.find((b) => b.id === id)?.name ?? `فرع #${id}`) : 'عام';

  const [searchParams] = useSearchParams();
  const initialValues = React.useMemo(() => {
    const out: Record<string, any> = {};
    const journal = searchParams.get('journal');
    const state = searchParams.get('state');
    if (journal) out.journal_id = Number(journal);
    if (state) out.state = state;
    return out;
  }, [searchParams]);

  const [groupBy, setGroupBy] = useState<string | null>(null);

  const filter = useListFilter(entries, { persist: 'journal',
    initialValues,
    search: (e) => [
      e.id, e.number, e.journal_code, e.journal_name,
      e.description, entryTypeLabel(e.entry_type), e.entry_type,
      branchName(e.branch_id), ...e.lines.map((l) => acctLabel(l.account_id)),
      ...e.lines.map((l) => l.statement),
    ],
    filters: {
      entry_type: (e, v) => e.entry_type === v,
      branch_id: (e, v) => (v === 0 ? e.branch_id === null : e.branch_id === v),
      journal_id: (e, v) => e.journal_id === v,
      state: (e, v) => (e.state ?? 'posted') === v,
      entry_id: (e, v) => e.id === Number(v),
    },
    dateOf: (e) => e.date,
  });

  const wantedEntry = searchParams.get('doc') || searchParams.get('entry');
  const { setValue } = filter;
  wantedRef.current = wantedEntry;
  React.useEffect(() => {
    if (!wantedEntry) return;
    setValue('entry_id', Number(wantedEntry));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [wantedEntry]);

  const columns = [
    { title: 'رقم القيد', dataIndex: 'number', key: 'number', width: 140,
      ...textColumn(entries, (e: JournalEntry) => e.number ?? ''),
      render: (n: string | null, r: JournalEntry) =>
        (n ? <Tag color="blue">{n}</Tag>
          : <Tag>#{r.id}{(r.state ?? 'posted') === 'draft' ? ' — مسودة' : ''}</Tag>) },
    { title: 'الدفتر', dataIndex: 'journal_name', key: 'journal_name', width: 130,
      ...textColumn(entries, (e: JournalEntry) => e.journal_name ?? ''),
      render: (n: string | null) => (n ? <Tag color="purple">{n}</Tag> : '-') },
    { title: 'الحالة', dataIndex: 'state', key: 'state', width: 90,
      ...choiceColumn<JournalEntry>(
        [{ text: 'مرحّل', value: 'posted' }, { text: 'مسودة', value: 'draft' },
         { text: 'ملغي', value: 'cancelled' }],
        (e, v) => (e.state ?? 'posted') === v),
      render: (_: any, r: JournalEntry) => {
        const m = STATE_META(r.state);
        return <Tag color={m.c}>{m.t}</Tag>;
      } },
    { title: 'التاريخ', dataIndex: 'date', key: 'date', width: 120,
      ...dateColumn<JournalEntry>((e: any) => e.date), render: (d: string) => d || '-' },
    { title: 'النوع', dataIndex: 'entry_type', key: 'entry_type', width: 120,
      ...textColumn(entries, (e: JournalEntry) => (entryTypeLabel(e.entry_type))),
      render: (t: string) => { const m = TYPE_LABEL(t); return <Tag color={m.c}>{m.t}</Tag>; } },
    { title: 'الشريك', dataIndex: 'partner_name', key: 'partner_name', width: 160,
      ...textColumn(entries, (e: JournalEntry) => e.partner_name ?? ''),
      render: (n: string | null, r: JournalEntry) =>
        (n ? <Tag color={PARTNER_COLOR[r.partner_kind ?? 'customer']}>{n}</Tag> : '-') },
    { title: 'الدفع', dataIndex: 'payment_state', key: 'payment_state', width: 120,
      ...choiceColumn<JournalEntry>(
        [{ text: 'مدفوعة', value: 'paid' }, { text: 'جزئياً', value: 'partial' },
         { text: 'غير مدفوعة', value: 'not_paid' }],
        (e, v) => e.payment_state === v),
      render: (_: unknown, r: JournalEntry) => {
        if (!r.payment_state) return '-';
        const color = r.payment_state === 'paid' ? 'green'
          : r.payment_state === 'partial' ? 'orange' : 'red';
        const rest = Number(r.residual ?? 0);
        return (
          <Tooltip title={rest > 0 ? `المتبقي ${egp(rest)}` : 'مسوّاة بالكامل'}>
            <Tag color={color}>{r.payment_state_label ?? r.payment_state}</Tag>
          </Tooltip>
        );
      } },
    { title: 'البيان', dataIndex: 'description', key: 'description',
      ...textColumn(entries, (e: JournalEntry) => e.description) },
    { title: 'الحركات', dataIndex: 'lines', key: 'lines',
      ...numberColumn<JournalEntry>((e) => (e.lines || []).length),
      render: (ls: JournalLine[]) => (
        <div>
          {ls.map((l, i) => (
            <div key={i} style={{ fontSize: 15 }}>
              <span style={{ color: l.direction === 'debit' ? '#6AB42D' : '#F5A11D' }}>
                {l.direction === 'debit' ? '[مدين] ' : '[دائن] '}
              </span>
              {acctLabel(l.account_id)}: <strong>{egp(l.amount)}</strong>
              {ccLabel(l.cost_center_id) && <Tag style={{ marginInlineStart: 6 }} color="geekblue">{ccLabel(l.cost_center_id)}</Tag>}
              {l.cost_center_distribution && Object.entries(l.cost_center_distribution).map(([cc, pct]) => (
                <Tag key={cc} style={{ marginInlineStart: 6 }} color="purple">
                  {ccLabel(Number(cc))} {Number(pct)}٪
                </Tag>
              ))}
            </div>
          ))}
        </div>
      ) },
    { title: 'الإجمالي', dataIndex: 'total', key: 'total', width: 120,
      ...numberColumn<JournalEntry>((e: any) => e.total),
      render: (t: string) => <strong>{egp(t)}</strong> },
    { title: 'الإجراءات', key: 'actions', width: 230,
      render: (_: any, r: JournalEntry) => {
        const state = r.state ?? 'posted';
        const manual = r.manual !== false;
        const reversed = entries.some((e) => e.reverses_entry_id === r.id);
        const editable = manual && state !== 'cancelled' && !r.reverses_entry_id && !reversed
          && (state === 'draft' ? canPost : canFix);
        return (
          <Space size={2} onClick={(e) => e.stopPropagation()}>
            <Tooltip title="عرض">
              <Button type="text" size="small" icon={<EyeOutlined />} onClick={() => setViewing(r)} />
            </Tooltip>
            {editable && (
              <Tooltip title="تعديل">
                <Button type="text" size="small" icon={<EditOutlined />} onClick={() => openEdit(r)} />
              </Tooltip>
            )}
            {state === 'draft' && canPost && (
              <Tooltip title="ترحيل">
                <Button type="text" size="small" icon={<CheckCircleOutlined />}
                  onClick={() => handlePostDraft(r)} />
              </Tooltip>
            )}
            {state === 'posted' && !r.reverses_entry_id && !reversed && canFix && (
              <Tooltip title="عكس">
                <Button type="text" size="small" icon={<RollbackOutlined />}
                  onClick={() => handleReverse(r)} />
              </Tooltip>
            )}
            {state === 'draft' && canFix && (
              <Tooltip title="إلغاء">
                <Button type="text" size="small" icon={<StopOutlined />}
                  onClick={() => handleCancel(r)} />
              </Tooltip>
            )}
            {state === 'posted' && r.partner_id && r.partner_kind && (
              <Tooltip title="تسوية">
                <Button type="text" size="small" icon={<LinkOutlined />}
                  onClick={() => navigate(
                    `/reconciliation?kind=${r.partner_kind}&partner=${r.partner_id}`)} />
              </Tooltip>
            )}
            {manual && canFix && (
              <Tooltip title="حذف">
                <Button type="text" size="small" danger icon={<DeleteOutlined />}
                  onClick={() => handleDelete(r)} />
              </Tooltip>
            )}
            <DocumentHistoryButton iconOnly entityType="journal_entry" entityId={r.id}
              documentNumber={r.number} />
            <AttachmentsButton docType="ledger_entry" docId={r.id} />
            {reversed && <Tag color="red">معكوس</Tag>}
            {state === 'cancelled' && <Tag>ملغي</Tag>}
          </Space>
        );
      } },
  ];

  const journalTabCols = useTableColumns('gl-journal', columns, {
    export: { name: 'قيود اليومية', rows: filter.filtered },
  });

  const entryKb = useTableKeyboard<any>({
    rows: filter.filtered, rowKey: (e) => e.id,
    onOpen: (e) => { const a = e.lines?.[0]?.account_id;
      if (a) navigate(`/account-statement?account=${a}`); },
  });

  const entryReportCols = [
    { title: 'رقم القيد', value: (e: JournalEntry) => e.number ?? `#${e.id}` },
    { title: 'الدفتر', value: (e: JournalEntry) => e.journal_name ?? '' },
    { title: 'الحالة', value: (e: JournalEntry) => STATE_META(e.state).t },
    { title: 'التاريخ', value: (e: JournalEntry) => e.date ?? '' },
    { title: 'النوع', value: (e: JournalEntry) => entryTypeLabel(e.entry_type) },
    { title: 'الشريك', value: (e: JournalEntry) => e.partner_name ?? '' },
    { title: 'الدفع', value: (e: JournalEntry) => e.payment_state_label ?? '' },
    { title: 'البيان', value: (e: JournalEntry) => e.description },
    { title: 'الفرع', value: (e: JournalEntry) => branchName(e.branch_id) },
    { title: 'الحركات', value: (e: JournalEntry) => (e.lines || []).length },
    { title: 'الإجمالي', value: (e: JournalEntry) => e.total, numeric: true },
  ];
  const sideSum = (es: JournalEntry[], dir: 'debit' | 'credit') =>
    es.reduce((t, e) => t + (e.lines || []).reduce((s, l) => s + (l.direction === dir ? Number(l.amount) : 0), 0), 0);
  const exportJournal = () => {
    if (!filter.filtered.length) { message.info('لا توجد بيانات للتصدير'); return; }
    exportCsv('journal-entries', entryReportCols, filter.filtered);
  };
  const printJournal = () => {
    printReport(
      {
        title: 'قيود اليومية',
        date: dayjs().format('YYYY/MM/DD'),
        meta: [
          ['من', filter.range ? filter.range[0].format('YYYY/MM/DD') : 'من البداية'],
          ['إلى', filter.range ? filter.range[1].format('YYYY/MM/DD') : 'حتى اليوم'],
        ],
      },
      entryReportCols, filter.filtered,
      [
        { label: 'إجمالي مدين', value: egp(sideSum(filter.filtered, 'debit')) },
        { label: 'إجمالي دائن', value: egp(sideSum(filter.filtered, 'credit')) },
      ],
    );
  };

  return (
    <Card
      title="سجل القيود"
      extra={
        <Space>
          {!full && (
            <Button icon={<ReloadOutlined />} loading={loading} onClick={() => load(true)}>
              تحميل كل القيود (المعروض آخر {PAGE})
            </Button>
          )}
          <Button icon={<DownloadOutlined />} onClick={exportJournal}>تصدير CSV</Button>
          <Button icon={<PrinterOutlined />} onClick={printJournal}>طباعة</Button>
          <Button icon={<BankOutlined />} onClick={() => setOpeningDrawer(true)}>أرصدة افتتاحية</Button>
          {canPost && <Button type="primary" icon={<PlusOutlined />} onClick={openNew}>قيد جديد</Button>}
        </Space>
      }
    >
      <ListToolbar
        searchPlaceholder="بحث برقم القيد أو البيان أو الحساب"
        query={filter.query} onQueryChange={filter.setQuery}
        values={filter.values} onValueChange={filter.setValue}
        showDateRange range={filter.range} onRangeChange={filter.setRange}
        onReset={filter.reset}
        total={entries.length} shown={filter.filtered.length}
        groupBy={groupBy} onGroupByChange={setGroupBy}
        groupOptions={[
          { value: 'journal', label: 'الدفتر' },
          { value: 'state', label: 'الحالة' },
          { value: 'type', label: 'نوع القيد' },
          { value: 'partner', label: 'الشريك' },
          { value: 'month', label: 'الشهر' },
        ]}
        filters={[
          { key: 'entry_type', placeholder: 'نوع القيد', span: 4,
            options: Object.keys(TYPE_COLOR).map((v) => ({ value: v, label: entryTypeLabel(v) })) },
          { key: 'branch_id', placeholder: 'الفرع', span: 4,
            options: [{ value: 0, label: 'عام' }, ...branches.map((b) => ({ value: b.id, label: b.name }))] },
          { key: 'journal_id', placeholder: 'الدفتر', span: 4,
            options: journals.map((j) => ({ value: j.id, label: j.name })) },
          { key: 'state', placeholder: 'الحالة', span: 3,
            options: [
              { value: 'posted', label: 'مرحّل' },
              { value: 'draft', label: 'مسودة' },
              { value: 'cancelled', label: 'ملغي' },
            ] },
        ]}
      />
      <div style={{ textAlign: 'end', marginBottom: 8 }}>{journalTabCols.control}</div>
      <GroupedTable<JournalEntry>
        {...entryKb.tableProps}
        className="sl-table"
        size="small"
        rowKey="id"
        loading={loading}
        dataSource={filter.filtered}
        columns={journalTabCols.columns}
        pagination={{ defaultPageSize: PAGE_SIZE, showSizeChanger: true, pageSizeOptions: PAGE_SIZE_OPTIONS }}
        groupBy={groupBy}
        groups={[
          { value: 'journal', label: 'الدفتر',
            of: (e) => (e.journal_id
              ? { key: String(e.journal_id), label: e.journal_name || e.journal_code || '-' }
              : null),
            sum: (e) => Number(e.total) },
          { value: 'state', label: 'الحالة',
            of: (e) => ({ key: e.state ?? 'posted',
              label: { posted: 'مرحّل', draft: 'مسودة', cancelled: 'ملغي' }[e.state ?? 'posted'] }),
            sum: (e) => Number(e.total) },
          { value: 'type', label: 'نوع القيد',
            of: (e) => ({ key: e.entry_type, label: entryTypeLabel(e.entry_type) }),
            sum: (e) => Number(e.total) },
          { value: 'partner', label: 'الشريك',
            of: (e) => (e.partner_id
              ? { key: `${e.partner_kind}:${e.partner_id}`,
                  label: e.partner_name || `#${e.partner_id}` }
              : null),
            sum: (e) => Number(e.total) },
          { value: 'month', label: 'الشهر',
            of: (e) => (e.date
              ? { key: e.date.slice(0, 7), label: e.date.slice(0, 7) }
              : null),
            sum: (e) => Number(e.total) },
        ]}
      />

      <TabModal footer={null} centered
        title={editing
          ? `${editing.state === 'draft' ? 'تعديل مسودة' : 'تعديل القيد'} ${editing.number ?? `#${editing.id}`}`
          : 'قيد يومية جديد'}
        width={640} open={drawer} onCancel={resetDrawer} destroyOnHidden>
        <Form form={form} layout="vertical" onFinish={onPost} requiredMark={false}
          initialValues={{ date: dayjs() }}>
          <Row gutter={16}>
            <Col span={8}>
              <Form.Item name="date" label="التاريخ المحاسبي" rules={[{ required: true }]}>
                <DatePicker style={{ width: '100%' }} format="YYYY-MM-DD" />
              </Form.Item>
            </Col>
            <Col span={8}>
              <Form.Item name="branch_id" label="الفرع" rules={[{ required: true, message: 'اختر الفرع' }]}>
                <Select placeholder="اختر الفرع"
                  options={branches.map((b) => ({ value: b.id, label: b.name }))} />
              </Form.Item>
            </Col>
            <Col span={8}>
              <Form.Item name="journal_id" label="الدفتر">
                <Select allowClear placeholder="قيود متنوعة"
                  options={journals.map((j) => ({ value: j.id, label: j.name || j.code }))} />
              </Form.Item>
            </Col>
          </Row>
          <Form.Item name="description" label="البيان" rules={[{ required: true, message: 'أدخل البيان' }]}>
            <Input.TextArea rows={2} placeholder="وصف القيد" />
          </Form.Item>
          <Row gutter={16}>
            <Col span={8}>
              <Form.Item name="partner_kind" label="القيد على">
                <Select allowClear placeholder="بدون طرف" options={PARTNER_KINDS}
                  onChange={() => { form.setFieldValue('partner_id', undefined);
                    setPartnerName(''); }} />
              </Form.Item>
            </Col>
            <Col span={8}>
              <Form.Item noStyle shouldUpdate={(a, b) => a.partner_kind !== b.partner_kind}>
                {({ getFieldValue }) => {
                  const kind = getFieldValue('partner_kind');
                  return (
                    <Form.Item name="partner_id" label={kind === 'supplier' ? 'المورد' : 'العميل'}>
                      <PartyField
                        kind={kind === 'supplier' ? 'supplier' : 'customer'}
                        disabled={!kind}
                        style={{ width: '100%' }}
                        options={(() => {
                          const id = getFieldValue('partner_id');
                          return id && partnerName ? [{ value: id, label: partnerName }] : [];
                        })()}
                        onPicked={(party) => setPartnerName(party.name)}
                      />
                    </Form.Item>
                  );
                }}
              </Form.Item>
            </Col>
            <Col span={8}>
              <Form.Item name="due_date" label="تاريخ الاستحقاق">
                <DatePicker style={{ width: '100%' }} format="YYYY-MM-DD" />
              </Form.Item>
            </Col>
          </Row>

          <Divider orientation="right">حركات القيد المزدوج</Divider>
          {lines.map((l) => (
            <Row gutter={8} key={l.key} align="middle" style={{ marginBottom: 8 }}>
              <Col span={9}>
                <Select placeholder="الحساب" style={{ width: '100%' }} showSearch
                  value={l.account_id} onChange={(v) => setLine(l.key, 'account_id', v)}
                  options={leafOptions} filterOption={searchFilter} filterSort={searchRank}/>
              </Col>
              <Col span={5}>
                <Select value={l.direction} style={{ width: '100%' }}
                  onChange={(v) => setLine(l.key, 'direction', v)}
                  options={[{ value: 'debit', label: 'مدين' }, { value: 'credit', label: 'دائن' }]} />
              </Col>
              <Col span={6}>
                <InputNumber min={0.01} style={{ width: '100%' }} placeholder="المبلغ"
                  value={l.amount} onChange={(v) => setLine(l.key, 'amount', v || 0)} />
              </Col>
              <Col span={4}>
                <Button type="text" danger onClick={() => removeLine(l.key)}>حذف</Button>
              </Col>
              <Col span={14} style={{ marginTop: 4 }}>
                <Input size="small" placeholder="بيان السطر (اختياري)"
                  value={l.statement} onChange={(e) => setLine(l.key, 'statement', e.target.value)} />
              </Col>
              <Col span={7} style={{ marginTop: 4 }}>
                <Select size="small" allowClear placeholder="مركز التكلفة (اختياري)" style={{ width: '100%' }}
                  showSearch
                  disabled={!!l.cost_center_distribution}
                  value={l.cost_center_id ?? undefined}
                  onChange={(v) => setLine(l.key, 'cost_center_id', v ?? null)}
                  options={costCenters.map((c) => ({ value: c.id, label: c.name, search: c.code || '' }))} filterOption={searchFilter} filterSort={searchRank}/>
              </Col>
              <Col span={3} style={{ marginTop: 4 }}>
                <CostCenterSplit
                  value={l.cost_center_distribution}
                  onChange={(v) => {
                    setLine(l.key, 'cost_center_distribution', v);
                    if (v) setLine(l.key, 'cost_center_id', null);
                  }}
                />
              </Col>
            </Row>
          ))}
          <Button type="dashed" block icon={<PlusOutlined />} onClick={addLine} style={{ marginBottom: 16 }}>
            إضافة حركة
          </Button>

          <StatsRow gutter={16}>
            <Col span={8}><Statistic title="إجمالي مدين" value={totalDebit} precision={2} valueStyle={{ color: '#6AB42D' }} /></Col>
            <Col span={8}><Statistic title="إجمالي دائن" value={totalCredit} precision={2} valueStyle={{ color: '#F5A11D' }} /></Col>
            <Col span={8}><Statistic title="الفرق" value={Math.abs(totalDebit - totalCredit)} precision={2}
              valueStyle={{ color: balanced ? '#6AB42D' : '#cf1322' }} /></Col>
          </StatsRow>
          <PendingAttachments files={files} onChange={setFiles} />
          <Divider />
          {editing && editing.state !== 'draft' ? (
            <Button type="primary" htmlType="submit" block disabled={!balanced}>
              {balanced ? 'حفظ التعديل' : `غير متوازن — الفرق ${Math.abs(totalDebit - totalCredit).toFixed(2)}`}
            </Button>
          ) : (
            <Row gutter={8}>
              <Col span={12}>
                <Button block onClick={() => submit(true)}>حفظ كمسودة</Button>
              </Col>
              <Col span={12}>
                <Button type="primary" htmlType="submit" block disabled={!balanced}>
                  {balanced ? 'ترحيل القيد' : `غير متوازن — الفرق ${Math.abs(totalDebit - totalCredit).toFixed(2)}`}
                </Button>
              </Col>
            </Row>
          )}
        </Form>
      </TabModal>

      <TabModal footer={null} centered width={720} open={!!viewing}
        title={viewing ? `القيد ${viewing.number ?? `#${viewing.id}`}` : ''}
        onCancel={() => setViewing(null)} destroyOnHidden>
        {viewing && (
          <>
            <Descriptions size="small" column={2} bordered style={{ marginBottom: 12 }}>
              <Descriptions.Item label="التاريخ">{viewing.date ?? '-'}</Descriptions.Item>
              <Descriptions.Item label="الحالة">{STATE_META(viewing.state).t}</Descriptions.Item>
              <Descriptions.Item label="النوع">{entryTypeLabel(viewing.entry_type)}</Descriptions.Item>
              <Descriptions.Item label="الفرع">{branchName(viewing.branch_id)}</Descriptions.Item>
              <Descriptions.Item label="الدفتر">{viewing.journal_name ?? '-'}</Descriptions.Item>
              <Descriptions.Item label="الطرف">{viewing.partner_name ?? '-'}</Descriptions.Item>
              <Descriptions.Item label="البيان" span={2}>{viewing.description || '-'}</Descriptions.Item>
            </Descriptions>
            <AntTable<JournalLine>
              size="small" pagination={false}
              rowKey={(l) => `${l.account_id}-${l.direction}-${l.amount}-${l.statement ?? ''}`}
              dataSource={viewing.lines}
              columns={[
                { title: 'الحساب', key: 'account', render: (_: unknown, l: JournalLine) => acctLabel(l.account_id) },
                { title: 'مدين', key: 'debit', align: 'left' as const,
                  render: (_: unknown, l: JournalLine) => (l.direction === 'debit' ? egp(l.amount) : '') },
                { title: 'دائن', key: 'credit', align: 'left' as const,
                  render: (_: unknown, l: JournalLine) => (l.direction === 'credit' ? egp(l.amount) : '') },
                { title: 'بيان السطر', key: 'statement', render: (_: unknown, l: JournalLine) => l.statement || '' },
              ]}
              summary={() => (
                <AntTable.Summary.Row>
                  <AntTable.Summary.Cell index={0}><strong>الإجمالي</strong></AntTable.Summary.Cell>
                  <AntTable.Summary.Cell index={1} align="left"><strong>{egp(sideSum([viewing], 'debit'))}</strong></AntTable.Summary.Cell>
                  <AntTable.Summary.Cell index={2} align="left"><strong>{egp(sideSum([viewing], 'credit'))}</strong></AntTable.Summary.Cell>
                  <AntTable.Summary.Cell index={3} />
                </AntTable.Summary.Row>
              )}
            />
            {viewing.manual === false && (
              <div style={{ marginTop: 10, color: '#8c8c8c' }}>
                هذا القيد ناتج عن مستند في النظام، ويُعدَّل أو يُحذف من شاشة المستند نفسه.
              </div>
            )}
          </>
        )}
      </TabModal>

      <TabModal footer={null} centered title="تسجيل الأرصدة الافتتاحية" width={560} open={openingDrawer}
        onCancel={() => setOpeningDrawer(false)} destroyOnHidden>
        <Form form={openForm} layout="vertical" onFinish={onPostOpening} requiredMark={false}
          initialValues={{ date: dayjs().startOf('year') }}>
          <Row gutter={16}>
            <Col span={12}>
              <Form.Item name="date" label="تاريخ الأرصدة" rules={[{ required: true }]}>
                <DatePicker style={{ width: '100%' }} format="YYYY-MM-DD" />
              </Form.Item>
            </Col>
            <Col span={12}>
              <Form.Item name="branch_id" label="الفرع (اختياري)">
                <Select allowClear placeholder="عام" options={branches.map((b) => ({ value: b.id, label: b.name }))} />
              </Form.Item>
            </Col>
          </Row>
          {openLines.map((l) => (
            <Row gutter={8} key={l.key} align="middle" style={{ marginBottom: 8 }}>
              <Col span={14}>
                <Select placeholder="الحساب" style={{ width: '100%' }} showSearch
                  value={l.account_id}
                  onChange={(v) => setOpenLines(openLines.map((x) => x.key === l.key ? { ...x, account_id: v } : x))}
                  options={leafOptions} filterOption={searchFilter} filterSort={searchRank}/>
              </Col>
              <Col span={8}>
                <InputNumber min={0.01} style={{ width: '100%' }} placeholder="المبلغ" value={l.amount}
                  onChange={(v) => setOpenLines(openLines.map((x) => x.key === l.key ? { ...x, amount: v || 0 } : x))} />
              </Col>
              <Col span={2}>
                <Button type="text" danger
                  onClick={() => setOpenLines(openLines.length > 1 ? openLines.filter((x) => x.key !== l.key) : openLines)}>×</Button>
              </Col>
            </Row>
          ))}
          <Button type="dashed" block icon={<PlusOutlined />} style={{ marginBottom: 16 }}
            onClick={() => setOpenLines([...openLines, { key: String(Date.now()), account_id: null, direction: 'debit', amount: 0, statement: '' }])}>
            إضافة حساب
          </Button>
          <Button type="primary" htmlType="submit" block>تسجيل الأرصدة الافتتاحية</Button>
        </Form>
      </TabModal>
    </Card>
  );
}
