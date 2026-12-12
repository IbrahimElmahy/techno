import React, { useEffect, useMemo, useRef, useState } from 'react';
import {
  Button, Checkbox, Col, DatePicker, Divider, Input, Modal, Row, Select, Space, Table, Tag,
  message,
} from 'antd';
import {
  CheckOutlined, ClearOutlined, DeleteOutlined, DollarOutlined, EditOutlined, PlusOutlined,
  PrinterOutlined, ReloadOutlined, RollbackOutlined, SaveOutlined, SearchOutlined,
  WalletOutlined,
} from '@ant-design/icons';
import type { ColumnsType } from 'antd/es/table';
import dayjs, { Dayjs } from 'dayjs';

import { api, getViewBranch } from '../api/client';
import { useAuth } from '../components/AuthProvider';
import { ownBranches } from '../utils/branchScope';
import { useTableColumns } from '../components/ColumnSettings';
import { useScreenShortcuts, useTableKeyboard } from '../components/keyboard';
import ListPage, { ListStat } from '../components/ListPage';
import { useListFilter } from '../components/ListToolbar';
import { Popconfirm } from '../components/noConfirm';
import { InputNumber } from '../components/NumberInput';
import { TabModal } from '../components/TabModal';
import { useQueryTab } from '../components/useQueryTab';
import { printPayslip, printReport, type PrintColumn } from '../print/reportSheet';
import { searchFilter, searchRank } from '../utils/arabicSort';
import { money, numeralsLocale } from '../utils/money';
import { PAGE_SIZE } from '../utils/pagination';
import { useAdjustmentsTab, useLeavesTab } from './payroll/PayrollExtras';
import { useOvertimeTab } from './payroll/OvertimeTab';
import { useCommissionTab } from './payroll/CommissionTab';
import EmployeeReceivables from './EmployeeReceivables';
import { addNew } from '../components/QuickCreate';

interface Rule {
  id?: number; basis: string; basis_label?: string; pct: string | number;
  white_pct?: string | number | null; pools?: number[]; pool_names?: string[]; split?: number;
  inspection_rate?: string | number | null; plumber_rate?: string | number | null; all_techs?: boolean;
}

interface EmpRow {
  employee_id: number; code: string; name: string; active: boolean; branch_id: number | null;
  has_card: boolean; effective_from: string | null; basic: string | null; earnings: string;
  deductions: string; insurance: string | null; rules: Rule[]; linked_user: boolean;
  items?: { component_id: number; name: string; kind: string; amount: string }[];
  [extra: string]: any;
}

interface Detail { source: string; label: string; kind: string; quantity: string | null; amount: string }

interface Line {
  line_id: number; employee_id: number; code: string; name: string;
  basic: string; allowances: string; commission: string; commission_base: string | null;
  commission_override: string | null; bonuses: string; earnings: string;
  days_absent: string; absent_override: string | null; absence: string; penalties: string;
  advances: string; insurance: string; other_deductions: string; total_deductions: string;
  net: string; extra_earning: string | null; extra_deduction: string | null;
  dues_deduction?: string | null; dues_balance?: string | null;
  notes: string | null; paid: boolean; details: Detail[];
  department_id: number | null; department: string | null; job_title: string | null;
  daily_rate: string | null; overtime_hours: string | null; overtime_amount: string;
  extra_days: string | null; extra_days_amount: string | null; transport: string | null;
  incentive: string | null; days_present: string; days_in_month: number;
  components?: Record<string, string>; component_names?: Record<string, string>;
  overtime_plus?: string; shortage_hours?: string | null; shortage_amount?: string;
  card_deductions?: string; absent_hours?: string | null;
  __group?: boolean; children?: Line[];
  [extra: string]: any;
}

const SUM_KEYS: string[] = ['basic', 'allowances', 'overtime_amount', 'overtime_plus', 'commission',
  'extra_days_amount', 'additions', 'transport', 'incentive', 'bonuses', 'earnings', 'absence', 'advances',
  'penalties', 'insurance', 'other_deductions', 'total_deductions', 'net', 'shortage_amount',
  'card_deductions', 'dues_deduction', 'extra_deduction'];

function EditCell({ value, editable, signed, onSave, width = 80 }: {
  value: string | number | null | undefined; editable: boolean; signed?: boolean;
  onSave: (v: number | null) => Promise<void>; width?: number;
}) {
  const initial = value === null || value === undefined || value === '' ? null : Number(value);
  const [v, setV] = useState<number | null>(initial);
  useEffect(() => { setV(initial); }, [initial]);
  if (!editable) return <>{initial ? initial.toLocaleString(numeralsLocale()) : ''}</>;
  const commit = () => { if ((v ?? null) !== initial) void onSave(v ?? null); };
  return (
    <InputNumber size="small" style={{ width: '100%', minWidth: Math.min(width, 64) }} value={v ?? undefined} min={signed ? undefined : 0}
      onChange={(x) => setV(x === undefined || x === null ? null : Number(x))}
      onBlur={commit} onPressEnter={commit} />
  );
}

interface MonthData {
  run: null | {
    id: number; document_number: string; year: number; month: number; status: string;
    status_label: string; net: string;
  };
  lines: Line[]; branch_id: number; year: number; month: number;
  without_card: { employee_id: number; name: string }[];
  addable: { employee_id: number; name: string }[];
}

interface Remittance {
  id: number; document_number: string; amount: string; remit_date: string;
  branch_id: number | null; treasury_id: number | null; notes: string | null; auto?: boolean;
}

interface Item { name: string; kind: 'earning' | 'deduction'; amount?: number }

const n = (v: any) => Number(v || 0);
const BASIS = [
  { value: 'sales', label: 'من المبيعات' },
  { value: 'collections', label: 'من التحصيلات' },
  { value: 'pool', label: 'من تحصيل الجهات' },
  { value: 'care', label: 'خدمة العملاء' },
];
const STATUS_COLOR: Record<string, string> = { draft: 'default', posted: 'green', reversed: 'red' };

const fail = (err: any, fallback: string) => {
  const detail = err?.response?.data?.detail;
  message.error(detail?.message || fallback, 6);
};

const ruleText = (rules: Rule[]) => rules
  .map((r) => {
    if (r.basis === 'care') {
      const parts = [];
      if (Number(r.inspection_rate)) parts.push(`${Number(r.inspection_rate)} للمعاينة${r.all_techs ? ' (كل الفنيين)' : ''}`);
      if (Number(r.plumber_rate)) parts.push(`${Number(r.plumber_rate)} للفني`);
      return parts.join(' و');
    }
    if (r.basis !== 'pool') return `${Number(r.pct)}٪ ${r.basis === 'collections' ? 'من التحصيلات' : 'من المبيعات'}`;
    const w = r.white_pct !== null && r.white_pct !== undefined ? Number(r.white_pct) : Number(r.pct);
    const rate = w === Number(r.pct) ? `${Number(r.pct)}٪` : `${Number(r.pct)}٪ بولي و${w}٪ أبيض`;
    return `${rate} من ${(r.pool_names || []).join('، ')}${(r.split || 1) > 1 ? ` ÷ ${r.split}` : ''}`;
  })
  .join(' + ');

export default function Payroll() {
  const { user } = useAuth();
  const [tab, setTab] = useQueryTab('month');
  const [branches, setBranches] = useState<{ id: number; name: string }[]>([]);
  const [treasuries, setTreasuries] = useState<any[]>([]);
  const [branchId, setBranchId] = useState<number | undefined>();
  const [period, setPeriod] = useState<Dayjs>(dayjs().subtract(dayjs().date() < 15 ? 1 : 0, 'month'));
  const [data, setData] = useState<MonthData | null>(null);
  const [emps, setEmps] = useState<EmpRow[]>([]);
  const [remits, setRemits] = useState<Remittance[]>([]);
  const [loading, setLoading] = useState(false);
  const [busy, setBusy] = useState(false);
  const [showInactive, setShowInactive] = useState(false);
  const [cardOf, setCardOf] = useState<number | null>(null);
  const [lineOf, setLineOf] = useState<number | null>(null);
  const [payOpen, setPayOpen] = useState<{ ids?: number[] } | null>(null);
  const [payForm, setPayForm] = useState<{ treasury_id?: number; pay_date: Dayjs; department?: number }>({ pay_date: dayjs() });
  const [remitOpen, setRemitOpen] = useState<number | 'new' | null>(null);
  const [addOpen, setAddOpen] = useState(false);
  const [addId, setAddId] = useState<number | undefined>();
  const [newCardOpen, setNewCardOpen] = useState(false);
  const [newCardId, setNewCardId] = useState<number | undefined>();
  const [remitForm, setRemitForm] = useState<{ amount?: number; remit_date: Dayjs; treasury_id?: number; notes: string }>(
    { remit_date: dayjs(), notes: '' });

  const year = period.year();
  const month = period.month() + 1;
  const run = data?.run || null;
  const draft = run?.status === 'draft';
  const posted = run?.status === 'posted';

  const branchName = (id: number | null | undefined) => branches.find((b) => b.id === id)?.name || '';

  const loadMonth = async (b = branchId, p = period) => {
    setLoading(true);
    try {
      const res = await api.get('/api/v1/hr/salary/month', {
        params: { year: p.year(), month: p.month() + 1, branch_id: b },
      });
      setData(res.data);
      if (b === undefined) setBranchId(res.data.branch_id);
    } catch (err: any) { fail(err, 'تعذر تحميل المرتبات'); } finally { setLoading(false); }
  };

  const loadEmps = async (inactive = showInactive) => {
    try {
      const res = await api.get('/api/v1/hr/salary/employees', { params: { include_inactive: inactive } });
      setEmps((res.data || []).map((e: EmpRow) => ({
        ...e,
        ...Object.fromEntries((e.items || []).filter((i) => i.kind === 'earning')
          .map((i) => [`alw_${i.component_id}`, i.amount])),
      })));
    } catch (err: any) { fail(err, 'تعذر تحميل الموظفين'); }
  };

  const loadRemits = async () => {
    try {
      const res = await api.get('/api/v1/hr/insurance/remittances');
      setRemits(res.data || []);
    } catch (err: any) { fail(err, 'تعذر تحميل سداد التأمينات'); }
  };

  useEffect(() => {
    loadRemits();
    Promise.all([
      api.get('/api/v1/branches'),
      api.get('/api/v1/hr/salary/employees', { params: { include_inactive: false } }).catch(() => ({ data: [] })),
    ]).then(([r, e]) => {
      const rows: EmpRow[] = e.data || [];
      setEmps(rows.map((x) => ({
        ...x,
        ...Object.fromEntries((x.items || []).filter((i) => i.kind === 'earning')
          .map((i) => [`alw_${i.component_id}`, i.amount])),
      })));
      const active = (r.data || []).filter((b: any) => b.active !== false);
      const list: { id: number; name: string }[] = user?.branch_ids?.length
        ? active.filter((b: any) => user.branch_ids!.includes(b.id))
        : ownBranches<{ id: number; name: string }>(active, user);
      setBranches(list);
      const carded = new Set(rows.filter((x) => x.has_card).map((x) => x.branch_id));
      const preferred = getViewBranch() ?? user?.branch_id;
      const pick = list.find((b) => b.id === preferred && (!carded.size || carded.has(b.id)))
        ?? list.find((b) => carded.has(b.id)) ?? list[0];
      const first = pick?.id as number | undefined;
      setBranchId(first);
      loadMonth(first);
    }).catch(() => { loadEmps(); loadMonth(); });
    api.get('/api/v1/treasuries').then((r) => setTreasuries(r.data || [])).catch(() => {});
  }, []);

  const act = async (fn: () => Promise<any>, ok: string, fallback: string) => {
    setBusy(true);
    try {
      const res = await fn();
      if (res?.data?.lines) setData(res.data); else await loadMonth();
      message.success(ok);
      loadEmps();
    } catch (err: any) { fail(err, fallback); } finally { setBusy(false); }
  };

  const deleteCard = (employeeId: number) => act(
    () => api.delete(`/api/v1/hr/salary/employees/${employeeId}`),
    'تم حذف كارت المرتب', 'تعذر حذف كارت المرتب');
  const deleteEmployee = async (r: EmpRow) => {
    setBusy(true);
    try {
      await api.delete(`/api/v1/employees/${r.employee_id}`, { params: { hard: true } });
      message.success(`تم حذف الموظف ${r.name}`);
      loadEmps();
    } catch (err: any) {
      const detail = err?.response?.data?.detail;
      if (err?.response?.status === 409) {
        Modal.confirm({
          title: `لا يمكن حذف ${r.name}`,
          content: detail?.message,
          okText: 'إيقاف الموظف', cancelText: 'رجوع',
          onOk: async () => {
            try {
              await api.delete(`/api/v1/employees/${r.employee_id}`);
              message.success(`تم إيقاف ${r.name}`);
              loadEmps();
            } catch (e: any) { fail(e, 'تعذر إيقاف الموظف'); }
          },
        });
      } else fail(err, 'تعذر حذف الموظف');
    } finally { setBusy(false); }
  };
  const calculate = () => act(
    () => api.post('/api/v1/hr/salary/month/calculate', { year, month, branch_id: branchId }),
    'تم حساب مرتبات الشهر', 'تعذر الحساب');
  const post = () => act(() => api.post(`/api/v1/hr/salary/month/${run!.id}/post`),
    'تم ترحيل المرتبات', 'تعذر الترحيل');
  const unpost = () => act(() => api.post(`/api/v1/hr/salary/month/${run!.id}/unpost`),
    'تم إلغاء الترحيل', 'تعذر إلغاء الترحيل');
  const removeRun = () => act(() => api.delete(`/api/v1/hr/salary/month/${run!.id}`),
    'تم الحذف', 'تعذر الحذف');

  const pay = async () => {
    if (!run || !payOpen) return;
    await act(() => api.post(`/api/v1/hr/salary/month/${run.id}/pay`, {
      treasury_id: payForm.treasury_id ?? null, pay_date: payForm.pay_date.format('YYYY-MM-DD'),
      employee_ids: payOpen.ids ?? (payForm.department === undefined ? null
        : payLines.map((l) => l.employee_id)),
    }), 'تم صرف المرتبات', 'تعذر الصرف');
    setPayOpen(null);
    setPayForm({ ...payForm, department: undefined });
  };

  const removeLine = (employeeId: number) => act(
    () => api.delete(`/api/v1/hr/salary/month/${run!.id}/employees/${employeeId}`),
    'تم حذف الموظف من مرتبات الشهر', 'تعذر الحذف');

  const addLine = async () => {
    if (!addId) { message.warning('اختر الموظف'); return; }
    await act(() => api.post(`/api/v1/hr/salary/month/${run!.id}/employees/${addId}`),
      'تمت إضافة الموظف', 'تعذرت الإضافة');
    setAddOpen(false);
    setAddId(undefined);
  };

  const unpay = (employeeId: number) => act(
    () => api.post(`/api/v1/hr/salary/month/${run!.id}/employees/${employeeId}/unpay`),
    'تم إلغاء الصرف', 'تعذر إلغاء الصرف');

  const printSlip = async (line: Line) => {
    try {
      const res = await api.get(`/api/v1/hr/salary/month/${run!.id}/payslip/${line.employee_id}`);
      printPayslip({
        employee_name: line.name, run: res.data.run,
        line: { net: res.data.line.net, gross: res.data.line.earnings,
                total_deductions: res.data.line.total_deductions },
        details: [
          { label: 'الأساسي', kind: 'earning', quantity: null, amount: res.data.line.basic },
          ...res.data.line.details,
        ],
      });
    } catch (err: any) { fail(err, 'تعذر طباعة القسيمة'); }
  };

  const monthComps = useMemo(() => {
    const seen = new Map<string, string>();
    (data?.lines || []).forEach((l) => Object.entries(l.component_names || {}).forEach(([id, name]) => {
      if (!seen.has(id)) seen.set(id, name);
    }));
    return [...seen.entries()].map(([id, name]) => ({ id, name }));
  }, [data]);
  const monthRows = useMemo(() => (data?.lines || []).map((l) => ({
    ...l,
    ...Object.fromEntries(Object.entries(l.components || {}).map(([id, v]) => [`cmp_${id}`, v])),
  })), [data]);
  const sumKeys = useMemo(() => [...SUM_KEYS, ...monthComps.map((c) => `cmp_${c.id}`)], [monthComps]);
  const monthFilter = useListFilter(monthRows, {
    search: (r) => [r.code, r.name],
    filters: { paid: (r, v) => (v === 'yes' ? r.paid : !r.paid) },
  });
  const multi = (user?.branch_ids?.length ?? 0) > 1;
  const branchEmps = useMemo(() => (multi && branchId ? emps.filter((e) => e.branch_id === branchId) : emps),
    [emps, multi, branchId]);
  const empFilter = useListFilter(branchEmps, {
    search: (r) => [r.code, r.name],
    filters: {
      branch_id: (r, v) => r.branch_id === v,
      card: (r, v) => (v === 'yes' ? r.has_card : !r.has_card),
    },
  });
  const searchRef = useRef<any>(null);
  useScreenShortcuts({ onSearch: () => { searchRef.current?.focus?.(); } });

  const lines = monthFilter.filtered;
  const sum = (k: keyof Line) => lines.reduce((t, l) => t + n(l[k]), 0);

  const saveField = async (employeeId: number, field: string, value: any) => {
    if (!run) return;
    try {
      const res = await api.patch(`/api/v1/hr/salary/month/${run.id}/employees/${employeeId}`,
        { [field]: value });
      setData(res.data);
    } catch (err: any) { fail(err, 'تعذر الحفظ'); }
  };
  const cell = (field: string, key: keyof Line, opts: { signed?: boolean; width?: number } = {}) =>
    (v: any, r: Line) => (r.__group ? (sumKeys.includes(key as string) ? money(r[key] as any) : '') : (
      <EditCell value={v} editable={!!draft} signed={opts.signed} width={opts.width}
        onSave={(x) => saveField(r.employee_id, field, x)} />));
  const plain = (v: any, r: Line) => (r.__group ? <b>{money(v)}</b> : money(v));
  const dash = (v: any, r: Line) => (r.__group ? <b>{money(v)}</b> : n(v) ? money(v) : '—');
  const group = (title: string, key: string, children: any[]) => ({
    title, key, filterable: false, children: children.map((c) => ({ filterable: false, ...c })),
  }) as any;
  const saveFields = async (employeeId: number, fields: Record<string, any>) => {
    if (!run) return;
    try {
      const res = await api.patch(`/api/v1/hr/salary/month/${run.id}/employees/${employeeId}`, fields);
      setData(res.data);
    } catch (err: any) { fail(err, 'تعذر الحفظ'); }
  };

  const monthColumns: ColumnsType<Line> = [
    { title: 'الموظف', dataIndex: 'name', key: 'name', fixed: 'left', width: 190,
      render: (v: string, r) => (r.__group
        ? <b>{v}</b>
        : <a onClick={() => setLineOf(r.employee_id)}><b>{v}</b></a>) },
    { title: 'الوظيفة', dataIndex: 'job_title', key: 'job_title', width: 120, total: false,
      render: (v: string | null) => v || '' } as any,
    group('الراتب', 'g_salary', [
      { title: 'الأساسي', dataIndex: 'basic', key: 'basic', align: 'left', render: plain },
      ...(monthComps.length ? monthComps.filter((c) => c.name !== 'إضافي').map((c) => ({
        title: c.name, dataIndex: `cmp_${c.id}`, key: `cmp_${c.id}`, align: 'left', render: dash,
      })) : [{ title: 'البدلات', dataIndex: 'allowances', key: 'allowances', align: 'left', render: plain }]),
      { title: 'قيمة اليوم', dataIndex: 'daily_rate', key: 'daily_rate', align: 'left', total: false,
        render: (v: string, r: Line) => (r.__group ? '' : money(v)) },
    ]),
    group('الإضافي', 'g_ot', [
      ...monthComps.filter((c) => c.name === 'إضافي').map((c) => ({
        title: 'ثابت', dataIndex: `cmp_${c.id}`, key: `cmp_${c.id}`, align: 'left', render: dash,
      })),
      { title: 'ساعات', dataIndex: 'overtime_hours', key: 'overtime_hours', align: 'left', total: false,
        render: (v: string, r: Line) => cell('overtime_hours', 'overtime_hours')(n(v) > 0 ? v : null, r) },
      { title: 'قيمة الساعات', dataIndex: 'overtime_plus', key: 'overtime_plus', align: 'left', render: dash },
      { title: 'أيام', dataIndex: 'extra_days', key: 'extra_days', align: 'left', total: false,
        render: cell('extra_days', 'extra_days') },
      { title: 'قيمة الأيام', dataIndex: 'extra_days_amount', key: 'extra_days_amount', align: 'left', render: dash },
      { title: 'مبلغ', dataIndex: 'additions', key: 'additions', align: 'left', render: dash },
    ]),
    group('إضافات', 'g_add', [
      { title: 'العمولة', dataIndex: 'commission', key: 'commission', align: 'left',
        render: (v: string, r: Line) => (r.__group ? money(v) : (
          <EditCell value={r.commission_override ?? v} editable={!!draft} width={100}
            onSave={(x) => saveField(r.employee_id, 'commission_override', x)} />)) },
      { title: 'انتقالات', dataIndex: 'transport', key: 'transport', align: 'left',
        render: cell('transport', 'transport', { width: 95 }) },
      { title: 'حافز', dataIndex: 'incentive', key: 'incentive', align: 'left',
        render: cell('extra_earning', 'incentive', { width: 95 }) },
      { title: 'مكافآت', dataIndex: 'bonuses', key: 'bonuses', align: 'left', render: dash },
    ]),
    { title: 'إجمالي المستحق', dataIndex: 'earnings', key: 'earnings', align: 'left', filterable: false,
      render: (v: string) => <b>{money(v)}</b> } as any,
    group('الغياب', 'g_abs', [
      { title: 'أيام الحضور', dataIndex: 'days_present', key: 'days_present', align: 'left', total: false,
        render: (v: string, r: Line) => (r.__group ? '' : Number(v)) },
      { title: 'أيام', dataIndex: 'days_absent', key: 'days_absent', align: 'left', total: false,
        render: (v: string, r: Line) => (r.__group ? '' : (
          <EditCell value={r.absent_override ?? v} editable={!!draft} width={70}
            onSave={(x) => saveField(r.employee_id, 'absent_override', x)} />)) },
      { title: 'قيمة الأيام', dataIndex: 'absence', key: 'absence', align: 'left', render: dash },
      { title: 'ساعات', dataIndex: 'shortage_hours', key: 'shortage_hours', align: 'left', total: false,
        render: (v: string | null, r: Line) => (r.__group ? '' : (
          <EditCell value={v} editable={!!draft} width={70}
            onSave={(x) => saveFields(r.employee_id, n(r.overtime_hours) < 0
              ? { absent_hours: x, overtime_hours: null } : { absent_hours: x })} />)) },
      { title: 'قيمة الساعات', dataIndex: 'shortage_amount', key: 'shortage_amount', align: 'left', render: dash },
    ]),
    group('الخصومات', 'g_ded', [
      { title: 'السلف', dataIndex: 'advances', key: 'advances', align: 'left', render: dash },
      { title: 'جزاءات', dataIndex: 'penalties', key: 'penalties', align: 'left', render: dash },
      { title: 'تأمينات', dataIndex: 'insurance', key: 'insurance', align: 'left', render: dash },
      { title: 'الذمة', dataIndex: 'dues_balance', key: 'dues_balance', align: 'left', total: false,
        render: (v: string | null, r: Line) => (r.__group ? '' : n(v) ? money(v) : '—') },
      { title: 'خصم من الذمة', dataIndex: 'dues_deduction', key: 'dues_deduction', align: 'left',
        render: cell('dues_deduction', 'dues_deduction', { width: 95 }) },
      { title: 'خصم', dataIndex: 'extra_deduction', key: 'extra_deduction', align: 'left',
        render: cell('extra_deduction', 'extra_deduction', { width: 95 }) },
      ...(lines.some((l) => n(l.card_deductions)) ? [{ title: 'خصومات الكارت', dataIndex: 'card_deductions',
        key: 'card_deductions', align: 'left', render: dash }] : []),
      { title: 'إجمالي الخصم', dataIndex: 'total_deductions', key: 'total_deductions', align: 'left',
        render: (v: string) => <b>{money(v)}</b> },
    ]),
    { title: 'الصافي', dataIndex: 'net', key: 'net', align: 'left',
      render: (v: string) => <b style={{ color: n(v) < 0 ? '#cf1322' : undefined }}>{money(v)}</b> },
    { title: 'ملاحظات', dataIndex: 'notes', key: 'notes', width: 200, total: false,
      render: (v: string | null, r: Line) => (r.__group ? '' : draft ? (
        <Input size="small" defaultValue={v || ''} key={`${r.employee_id}-${v}`}
          onBlur={(e) => { if ((e.target.value || null) !== (v || null)) void saveField(r.employee_id, 'notes', e.target.value || null); }} />
      ) : (v || '')) } as any,
    { title: 'الصرف', dataIndex: 'paid', key: 'paid', width: 90, total: false,
      render: (v: boolean, r: Line) => (r.__group ? '' : v ? <Tag color="green">مصروف</Tag> : '—') } as any,
    { title: '', key: 'x', width: 150, total: false,
      render: (_: any, r: Line) => (r.__group ? null : (
        <Space size={0}>
          <Button type="text" icon={<EditOutlined />} title="تفاصيل" onClick={() => setLineOf(r.employee_id)} />
          <Button type="text" icon={<PrinterOutlined />} title="القسيمة" onClick={() => printSlip(r)} />
          {posted && !r.paid ? (
            <Button type="text" icon={<WalletOutlined />} title="صرف" onClick={() => setPayOpen({ ids: [r.employee_id] })} />
          ) : null}
          {r.paid ? (
            <Popconfirm title="إلغاء صرف المرتب؟" onConfirm={() => unpay(r.employee_id)}>
              <Button type="text" icon={<RollbackOutlined />} title="إلغاء الصرف" />
            </Popconfirm>
          ) : null}
          {draft ? (
            <Popconfirm title="حذف الموظف من مرتبات هذا الشهر؟" onConfirm={() => removeLine(r.employee_id)}>
              <Button type="text" danger icon={<DeleteOutlined />} title="حذف من الشهر" />
            </Popconfirm>
          ) : null}
        </Space>
      )) } as any,
  ];

  const monthCols = useTableColumns('salary-month', monthColumns as any, {
    locked: ['name'],
    export: {
      name: `مرتبات ${year}-${String(month).padStart(2, '0')} ${branchName(branchId)}`,
      rows: lines.map((l) => ({ ...l, paid: l.paid ? 'مصروف' : '' })),
    },
  });
  const monthKb = useTableKeyboard<Line>({
    rows: lines, rowKey: (r) => r.employee_id, onOpen: (r) => setLineOf(r.employee_id),
  });

  const printMonth = () => {
    const cols: PrintColumn<Line>[] = [
      { title: 'الموظف', value: (r) => r.name },
      { title: 'الأساسي', value: (r) => money(r.basic), numeric: true },
      ...monthComps.filter((c) => c.name !== 'إضافي').map((c) => ({ title: c.name, value: (r: Line) => money(r[`cmp_${c.id}`] || 0), numeric: true })),
      { title: 'إضافي', value: (r) => money(n(r.overtime_plus) + n(r.extra_days_amount) + n(r.additions)
        + monthComps.filter((c) => c.name === 'إضافي').reduce((t, c) => t + n(r[`cmp_${c.id}`]), 0)), numeric: true },
      { title: 'العمولة', value: (r) => money(r.commission), numeric: true },
      { title: 'انتقالات', value: (r) => money(r.transport || 0), numeric: true },
      { title: 'حوافز ومكافآت', value: (r) => money(n(r.incentive) + n(r.bonuses)), numeric: true },
      { title: 'المستحق', value: (r) => money(r.earnings), numeric: true },
      { title: 'الغياب', value: (r) => money(n(r.absence) + n(r.shortage_amount)), numeric: true },
      { title: 'جزاءات', value: (r) => money(r.penalties), numeric: true },
      { title: 'سلف', value: (r) => money(r.advances), numeric: true },
      { title: 'تأمينات', value: (r) => money(r.insurance), numeric: true },
      { title: 'إجمالي الخصم', value: (r) => money(r.total_deductions), numeric: true },
      { title: 'الصافي', value: (r) => money(r.net), numeric: true },
      { title: 'التوقيع', value: () => '' },
    ];
    printReport({
      title: 'كشف المرتبات',
      number: run?.document_number,
      meta: [['الفرع', branchName(branchId)], ['الشهر', `${year}/${String(month).padStart(2, '0')}`],
             ['الحالة', run?.status_label || '']],
    }, cols, lines, [
      { label: 'إجمالي المستحق', value: money(sum('earnings')) },
      { label: 'إجمالي الخصم', value: money(sum('total_deductions')) },
      { label: 'الصافي', value: money(sum('net')) },
    ]);
  };

  const earnComps = useMemo(() => {
    const seen = new Map<number, string>();
    branchEmps.forEach((e) => (e.items || []).forEach((i) => {
      if (i.kind === 'earning' && !seen.has(i.component_id)) seen.set(i.component_id, i.name);
    }));
    return [...seen.entries()].map(([id, name]) => ({ id, name }));
  }, [branchEmps]);
  const empColumns: ColumnsType<EmpRow> = [
    { title: 'الموظف', dataIndex: 'name', key: 'name',
      render: (v: string, r) => (
        <Space size={4}>
          <a onClick={() => setCardOf(r.employee_id)}><b>{v}</b></a>
          {!r.active ? <Tag>موقوف</Tag> : null}
        </Space>
      ) },
    { title: 'الفرع', dataIndex: 'branch_id', key: 'branch_id', render: (v: number | null) => branchName(v) },
    { title: 'الأساسي', dataIndex: 'basic', key: 'basic', align: 'left',
      render: (v: string | null) => (v !== null ? <b>{money(v)}</b> : <Tag color="orange">بدون كارت</Tag>) },
    earnComps.length > 1 ? {
      title: 'البدلات', key: 'earnings_grp', filterable: false, children: [
        ...earnComps.map((c) => ({ title: c.name, dataIndex: `alw_${c.id}`, key: `alw_${c.id}`,
          filterable: false, align: 'left' as const,
          render: (v: string | undefined) => (v ? money(v) : '—') })),
        { title: 'إجمالي البدلات', dataIndex: 'earnings', key: 'earnings', align: 'left' as const,
          filterable: false, render: (v: string) => <b>{money(v)}</b> },
      ] } as any
      : { title: earnComps[0]?.name || 'البدلات', dataIndex: 'earnings', key: 'earnings', align: 'left', render: money },
    { title: 'خصومات ثابتة', dataIndex: 'deductions', key: 'deductions', align: 'left', render: money },
    { title: 'التأمينات', dataIndex: 'insurance', key: 'insurance', align: 'left',
      render: (v: string | null) => (v !== null ? money(v) : '—') },
    { title: 'العمولة', key: 'rules', total: false,
      render: (_: any, r: EmpRow) => (r.rules.length ? ruleText(r.rules) : '—') } as any,
    { title: 'ساري من', dataIndex: 'effective_from', key: 'effective_from', width: 110, total: false,
      render: (v: string | null) => v || '' } as any,
    { title: '', key: 'x', width: 90, total: false,
      render: (_: any, r: EmpRow) => (
        <Space size={0}>
          <Button type="text" icon={<EditOutlined />} title="كارت المرتب" onClick={() => setCardOf(r.employee_id)} />
          {r.has_card || r.insurance !== null || r.rules.length ? (
            <Popconfirm title={`حذف كارت مرتب ${r.name}؟ الموظف نفسه لن يُحذف.`}
              onConfirm={() => deleteCard(r.employee_id)}>
              <Button type="text" danger icon={<DeleteOutlined />} title="حذف كارت المرتب" />
            </Popconfirm>
          ) : (
            <Popconfirm title={`حذف الموظف ${r.name}؟ ليس له كارت مرتب.`}
              onConfirm={() => deleteEmployee(r)}>
              <Button type="text" danger icon={<DeleteOutlined />} title="حذف الموظف" />
            </Popconfirm>
          )}
        </Space>
      ) } as any,
  ];
  const empCols = useTableColumns('salary-employees', empColumns as any, {
    locked: ['name'],
    export: {
      name: 'كروت المرتبات',
      rows: empFilter.filtered.map((r) => ({ ...r, branch_id: branchName(r.branch_id), rules: ruleText(r.rules) })),
    },
  });
  const empKb = useTableKeyboard<EmpRow>({
    rows: empFilter.filtered, rowKey: (r) => r.employee_id, onOpen: (r) => setCardOf(r.employee_id),
  });

  const openRemit = (r?: Remittance) => {
    setRemitForm(r ? {
      amount: n(r.amount), remit_date: dayjs(r.remit_date), treasury_id: r.treasury_id ?? undefined,
      notes: r.notes || '',
    } : { remit_date: dayjs(), notes: '' });
    setRemitOpen(r ? r.id : 'new');
  };

  const deleteRemit = async (id: number) => {
    try {
      await api.delete(`/api/v1/hr/insurance/remittances/${id}`);
      message.success('تم حذف السداد');
      loadRemits();
    } catch (err: any) { fail(err, 'تعذر الحذف'); }
  };

  const saveRemit = async () => {
    if (!remitForm.amount) { message.warning('أدخل المبلغ'); return; }
    setBusy(true);
    try {
      const body = {
        amount: String(remitForm.amount), remit_date: remitForm.remit_date.format('YYYY-MM-DD'),
        treasury_id: remitForm.treasury_id ?? null, notes: remitForm.notes || null,
      };
      if (remitOpen === 'new') await api.post('/api/v1/hr/insurance/remittances', body);
      else await api.put(`/api/v1/hr/insurance/remittances/${remitOpen}`, body);
      message.success(remitOpen === 'new' ? 'تم تسجيل السداد' : 'تم تعديل السداد');
      setRemitOpen(null);
      setRemitForm({ remit_date: dayjs(), notes: '' });
      loadRemits();
    } catch (err: any) { fail(err, 'تعذر التسجيل'); } finally { setBusy(false); }
  };

  const treasuryName = (id: number | null) => treasuries.find((t) => t.id === id)?.name || '';
  const treasuryOptions = treasuries.filter((t: any) => t.active !== false)
    .map((t: any) => ({ value: t.id, label: `${t.name} — ${money(t.balance)}` }));
  const fmt = (v: number) => v.toLocaleString(numeralsLocale());
  const unpaid = (data?.lines || []).filter((l) => !l.paid);
  const unpaidNet = unpaid.reduce((t, l) => t + n(l.net), 0);
  const payLines = payOpen?.ids ? unpaid.filter((l) => payOpen.ids!.includes(l.employee_id))
    : payForm.department === undefined ? unpaid
      : unpaid.filter((l) => (l.department_id ?? 0) === payForm.department);
  const payDepartments = Array.from(new Map(unpaid.map((l) => [l.department_id ?? 0,
    l.department || 'بدون قسم'])).entries()).map(([value, label]) => ({ value, label }));
  const insuredMonthly = empFilter.filtered.reduce((t, r) => t + n(r.insurance), 0);
  const remitted = remits.reduce((t, r) => t + n(r.amount), 0);

  const pickable = emps.filter((e) => e.active && (!branchId || e.branch_id === branchId))
    .map((e) => ({ employee_id: e.employee_id, name: e.name }));

  const leavesTab = useLeavesTab({
    active: tab === 'leaves', branchId, period, employees: pickable, onChanged: () => loadMonth(),
  });
  const penaltiesTab = useAdjustmentsTab({
    mode: 'penalty', active: tab === 'penalties', branchId, period, employees: pickable,
    onChanged: () => loadMonth(),
  });
  const bonusesTab = useAdjustmentsTab({
    mode: 'bonus', active: tab === 'bonuses', branchId, period, employees: pickable,
    onChanged: () => loadMonth(),
  });
  const overtimeTab = useOvertimeTab({
    active: tab === 'overtime', data, onData: setData, onRecalc: calculate, busy,
  });
  const commissionTab = useCommissionTab({
    active: tab === 'commissions', branchId, period, data, onData: setData,
    onCard: (id) => setCardOf(id),
  });
  const extra = tab === 'overtime' ? overtimeTab : tab === 'commissions' ? commissionTab : tab === 'leaves' ? leavesTab : tab === 'penalties' ? penaltiesTab
    : tab === 'bonuses' ? bonusesTab : null;

  const branchSelect = branches.length > 1 ? (
    <Select showSearch placeholder="الفرع" style={{ minWidth: 160 }} value={branchId}
      onChange={(v) => { setBranchId(v); loadMonth(v, period); }}
      options={branches.map((b) => ({ value: b.id, label: b.name }))}
      filterOption={searchFilter} filterSort={searchRank} />
  ) : null;

  const payrollTabs = [
    { key: 'month', label: 'مرتبات الشهر', count: data?.lines.length ?? null },
    { key: 'overtime', label: 'الإضافي والغياب' },
    { key: 'commissions', label: 'العمولات' },
    { key: 'advances', label: 'السلف والذمم' },
    { key: 'leaves', label: 'الإجازات' },
    { key: 'penalties', label: 'الجزاءات' },
    { key: 'bonuses', label: 'المكافآت' },
    { key: 'employees', label: 'كروت المرتبات', count: branchEmps.length },
    { key: 'remittances', label: 'سداد التأمينات', count: remits.length },
  ];

  if (tab === 'advances') {
    return (
      <EmployeeReceivables host={{
        title: 'المرتبات', icon: <DollarOutlined />, tabs: payrollTabs, activeTab: tab,
        onTabChange: (k: string) => setTab(k),
      }} />
    );
  }

  return (
    <>
      <ListPage
        icon={<DollarOutlined />}
        title="المرتبات"
        tabs={payrollTabs}
        activeTab={tab as any}
        onTabChange={(k) => setTab(k)}
        actions={extra ? extra.actions : tab === 'month' ? (<>
          {!run || draft ? (
            <Button type="primary" icon={<ReloadOutlined />} loading={busy} onClick={calculate}>
              {run ? 'إعادة الحساب' : 'احسب الشهر'}
            </Button>
          ) : null}
          {draft ? (
            <Popconfirm title="ترحيل مرتبات الشهر إلى الحسابات؟" onConfirm={post}>
              <Button icon={<CheckOutlined />} loading={busy}>ترحيل</Button>
            </Popconfirm>
          ) : null}
          {posted && unpaid.length ? (
            <Button type="primary" icon={<WalletOutlined />} onClick={() => setPayOpen({})}>
              صرف المرتبات
            </Button>
          ) : null}
          {posted && !(data?.lines || []).some((l) => l.paid) ? (
            <Popconfirm title="إلغاء ترحيل مرتبات الشهر؟" onConfirm={unpost}>
              <Button icon={<RollbackOutlined />} loading={busy}>إلغاء الترحيل</Button>
            </Popconfirm>
          ) : null}
          {draft ? (
            <Popconfirm title="حذف مرتبات الشهر؟" onConfirm={removeRun}>
              <Button danger icon={<DeleteOutlined />} loading={busy}>حذف</Button>
            </Popconfirm>
          ) : null}
          {draft ? (
            <Button icon={<PlusOutlined />} onClick={() => setAddOpen(true)}>إضافة موظف</Button>
          ) : null}
          {run ? <Button icon={<PrinterOutlined />} onClick={printMonth}>طباعة</Button> : null}
          {monthCols.control}
        </>) : tab === 'employees' ? (<>
          <Checkbox checked={showInactive}
            onChange={(e) => { setShowInactive(e.target.checked); loadEmps(e.target.checked); }}>
            إظهار الموقوفين
          </Checkbox>
          <Button type="primary" className="sl-create" icon={<PlusOutlined />}
            onClick={() => setNewCardOpen(true)}>كارت مرتب جديد</Button>
          {empCols.control}
          <Button icon={<ReloadOutlined />} onClick={() => loadEmps()}>تحديث</Button>
        </>) : (<>
          <Button type="primary" className="sl-create" icon={<PlusOutlined />}
            onClick={() => openRemit()}>سداد جديد</Button>
          <Button icon={<ReloadOutlined />} onClick={loadRemits}>تحديث</Button>
        </>)}
        filters={extra ? (<>
          {branchSelect}
          <DatePicker picker="month" allowClear={false} value={period} format="YYYY/MM"
            onChange={(v) => { if (v) { setPeriod(v); loadMonth(branchId, v); } }} />
        </>) : tab === 'month' ? (<>
          {branchSelect}
          <DatePicker picker="month" allowClear={false} value={period} format="YYYY/MM"
            onChange={(v) => { if (v) { setPeriod(v); loadMonth(branchId, v); } }} />
          <Input className="sl-f-search" allowClear ref={searchRef} value={monthFilter.query}
            placeholder="بحث بالاسم أو الرقم" prefix={<SearchOutlined />}
            onChange={(e) => monthFilter.setQuery(e.target.value)} />
          <Select allowClear placeholder="الصرف" style={{ minWidth: 130 }} value={monthFilter.values.paid}
            onChange={(v) => monthFilter.setValue('paid', v)}
            options={[{ value: 'yes', label: 'مصروف' }, { value: 'no', label: 'غير مصروف' }]} />
        </>) : tab === 'employees' ? (<>
          <Input className="sl-f-search" allowClear ref={searchRef} value={empFilter.query}
            placeholder="بحث بالاسم أو الرقم" prefix={<SearchOutlined />}
            onChange={(e) => empFilter.setQuery(e.target.value)} />
          {branches.length > 1 ? (
            <Select allowClear showSearch placeholder="الفرع" style={{ minWidth: 150 }}
              value={empFilter.values.branch_id} onChange={(v) => empFilter.setValue('branch_id', v)}
              options={branches.map((b) => ({ value: b.id, label: b.name }))}
              filterOption={searchFilter} filterSort={searchRank} />
          ) : null}
          <Select allowClear placeholder="كارت المرتب" style={{ minWidth: 140 }} value={empFilter.values.card}
            onChange={(v) => empFilter.setValue('card', v)}
            options={[{ value: 'yes', label: 'له كارت' }, { value: 'no', label: 'بدون كارت' }]} />
          <Button className="sl-f-clear" icon={<ClearOutlined />} onClick={empFilter.reset}>مسح</Button>
        </>) : undefined}
        summary={extra ? extra.summary : tab === 'month' ? (<>
          <ListStat label="الحالة" value={run ? <Tag color={STATUS_COLOR[run.status]}>{run.status_label}</Tag> : 'لم يُحسب'} />
          <ListStat label="الموظفين" value={fmt(lines.length)} />
          <ListStat label="إجمالي المستحق" value={money(sum('earnings'))} />
          <ListStat label="إجمالي الخصم" value={money(sum('total_deductions'))} tone="neg" />
          <ListStat label="الصافي" value={money(sum('net'))} tone="strong" />
          {posted ? <ListStat label="لم يُصرف" value={money(unpaidNet)} tone="warn" /> : null}
          {data?.without_card.length ? (
            <ListStat label="بدون كارت مرتب"
              value={<a onClick={() => { empFilter.setValue('card', 'no'); setTab('employees'); }}>{fmt(data.without_card.length)}</a>}
              tone="warn" />
          ) : null}
        </>) : tab === 'employees' ? (<>
          <ListStat label="الموظفين" value={fmt(empFilter.filtered.length)} />
          <ListStat label="لهم كارت" value={fmt(empFilter.filtered.filter((r) => r.has_card).length)} tone="pos" />
          <ListStat label="إجمالي الأساسي" value={money(empFilter.filtered.reduce((t, r) => t + n(r.basic), 0))} />
          <ListStat label="التأمينات الشهرية" value={money(insuredMonthly)} tone="strong" />
        </>) : (<>
          <ListStat label="عدد مرات السداد" value={fmt(remits.length)} />
          <ListStat label="إجمالي المسدد" value={money(remitted)} tone="strong" />
        </>)}
      >
        {extra ? extra.body : tab === 'month' ? (
          <Table<Line>
            {...monthKb.tableProps}
            className="sl-table" rowKey="employee_id" size="small" loading={loading}
            dataSource={lines}
            rowClassName={(r: Line) => (r.__group ? 'ta-group-row' : '')}
            locale={{ emptyText: run ? 'لا يوجد موظفون' : 'لم تُحسب مرتبات هذا الشهر' }}
            pagination={{ defaultPageSize: 100, showSizeChanger: true }}
            scroll={{ x: 'max-content' }}
            columns={monthCols.columns}
          />
        ) : tab === 'employees' ? (
          <Table<EmpRow>
            {...empKb.tableProps}
            className="sl-table" rowKey="employee_id" size="small"
            dataSource={empFilter.filtered}
            locale={{ emptyText: 'لا يوجد موظفون' }}
            pagination={{ defaultPageSize: PAGE_SIZE, showSizeChanger: true }}
            scroll={{ x: 'max-content' }}
            columns={empCols.columns}
          />
        ) : (
          <Table<Remittance>
            className="sl-table" rowKey="id" size="small" dataSource={remits}
            locale={{ emptyText: 'لا توجد مبالغ مسددة' }}
            pagination={{ defaultPageSize: PAGE_SIZE, showSizeChanger: true }}
            scroll={{ x: 'max-content' }}
            columns={[
              { title: 'رقم المستند', dataIndex: 'document_number', key: 'document_number', width: 130 },
              { title: 'التاريخ', dataIndex: 'remit_date', key: 'remit_date', width: 120 },
              { title: 'المبلغ', dataIndex: 'amount', key: 'amount', align: 'left',
                render: (v: string) => <b>{money(v)}</b> },
              { title: 'الفرع', dataIndex: 'branch_id', key: 'branch_id', render: (v: number | null) => branchName(v) },
              { title: 'الخزنة', dataIndex: 'treasury_id', key: 'treasury_id', render: (v: number | null) => treasuryName(v) },
              { title: 'ملاحظات', dataIndex: 'notes', key: 'notes', render: (v: string | null) => v || '' },
              { title: 'المصدر', dataIndex: 'auto', key: 'auto', width: 130,
                render: (v: boolean) => (v ? <Tag color="blue">من صرف المرتبات</Tag> : <Tag>يدوي</Tag>) },
              { title: '', key: 'x', width: 90,
                render: (_: any, r: Remittance) => (r.auto ? null : (
                  <Space size={0}>
                    <Button type="text" icon={<EditOutlined />} title="تعديل" onClick={() => openRemit(r)} />
                    <Popconfirm title="حذف السداد وعكس قيده؟" onConfirm={() => deleteRemit(r.id)}>
                      <Button type="text" danger icon={<DeleteOutlined />} title="حذف" />
                    </Popconfirm>
                  </Space>
                )) },
            ]}
          />
        )}
      </ListPage>

      {cardOf !== null ? (
        <SalaryCard employeeId={cardOf} period={period}
          onClose={() => setCardOf(null)} onSaved={() => { loadEmps(); if (draft) calculate(); }} />
      ) : null}

      {lineOf !== null && data ? (
        <MonthLine
          line={data.lines.find((l) => l.employee_id === lineOf) || null}
          run={run} editable={draft}
          onClose={() => setLineOf(null)}
          onChanged={(d) => setData(d)}
          onPrint={printSlip}
          onPay={(id) => setPayOpen({ ids: [id] })}
          onUnpay={unpay}
          onCard={(id) => { setLineOf(null); setCardOf(id); }}
        />
      ) : null}

      <TabModal
        open={!!payOpen} title={payOpen?.ids ? 'صرف مرتب موظف' : 'صرف المرتبات'} destroyOnClose
        onCancel={() => setPayOpen(null)} onOk={pay} okText="صرف" cancelText="إلغاء"
        okButtonProps={{ loading: busy }}
      >
        <Row gutter={[10, 10]}>
          <Col span={24}>
            صافي المرتبات: <b>{money(payLines.reduce((t, l) => t + n(l.net), 0))}</b>
            <span style={{ marginInlineStart: 16 }}>عدد الموظفين: <b>{payLines.length}</b></span>
          </Col>
          {!payOpen?.ids ? (
            <Col span={24}>
              <div style={{ marginBottom: 4 }}>القسم</div>
              <Select allowClear style={{ width: '100%' }} placeholder="كل الأقسام"
                value={payForm.department}
                onChange={(v) => setPayForm({ ...payForm, department: v })}
                options={payDepartments} />
            </Col>
          ) : null}
          <Col span={12}>
            <div style={{ marginBottom: 4 }}>التاريخ</div>
            <DatePicker style={{ width: '100%' }} format="YYYY/MM/DD" allowClear={false}
              value={payForm.pay_date} onChange={(v) => v && setPayForm({ ...payForm, pay_date: v })} />
          </Col>
          <Col span={12}>
            <div style={{ marginBottom: 4 }}>الخزنة</div>
            <Select allowClear style={{ width: '100%' }} placeholder="خزنة الفرع"
              value={payForm.treasury_id} onChange={(v) => setPayForm({ ...payForm, treasury_id: v })}
              options={treasuryOptions} />
          </Col>
        </Row>
      </TabModal>

      <TabModal
        open={addOpen} title="إضافة موظف لمرتبات الشهر" destroyOnClose
        onCancel={() => setAddOpen(false)} onOk={addLine} okText="إضافة" cancelText="إلغاء"
        okButtonProps={{ loading: busy }}
      >
        <Select showSearch style={{ width: '100%' }} placeholder="الموظف" value={addId}
          onChange={setAddId} filterOption={searchFilter} filterSort={searchRank}
          notFoundContent="لا يوجد موظفون لهم كارت مرتب خارج هذا الشهر"
          options={(data?.addable || []).map((e) => ({ value: e.employee_id, label: e.name }))} />
      </TabModal>

      <TabModal
        open={newCardOpen} title="كارت مرتب جديد" destroyOnClose
        onCancel={() => setNewCardOpen(false)} okText="متابعة" cancelText="إلغاء"
        onOk={() => {
          if (!newCardId) { message.warning('اختر الموظف'); return; }
          setNewCardOpen(false);
          setCardOf(newCardId);
          setNewCardId(undefined);
        }}
      >
        <Select showSearch style={{ width: '100%' }} placeholder="الموظف" value={newCardId}
          onChange={setNewCardId} filterOption={searchFilter} filterSort={searchRank}
          dropdownRender={addNew('employee', (e) => { loadEmps(); setNewCardId(e.id); })}
          options={branchEmps.filter((e) => e.active).sort((a, b) => Number(a.has_card) - Number(b.has_card))
            .map((e) => ({ value: e.employee_id, label: `${e.name}${e.has_card ? ' — له كارت' : ''}${branches.length > 1 ? ` — ${branchName(e.branch_id)}` : ''}` }))} />
      </TabModal>

      <TabModal
        open={remitOpen !== null} title={remitOpen === 'new' ? 'سداد تأمينات' : 'تعديل سداد تأمينات'} destroyOnClose
        onCancel={() => setRemitOpen(null)} onOk={saveRemit} okText="حفظ" cancelText="إلغاء"
        okButtonProps={{ loading: busy }}
      >
        <Row gutter={[10, 10]}>
          <Col span={12}>
            <div style={{ marginBottom: 4 }}>المبلغ *</div>
            <InputNumber style={{ width: '100%' }} min={0} value={remitForm.amount}
              onChange={(v) => setRemitForm({ ...remitForm, amount: v ?? undefined })} />
          </Col>
          <Col span={12}>
            <div style={{ marginBottom: 4 }}>التاريخ</div>
            <DatePicker style={{ width: '100%' }} format="YYYY/MM/DD" allowClear={false}
              value={remitForm.remit_date} onChange={(v) => v && setRemitForm({ ...remitForm, remit_date: v })} />
          </Col>
          <Col span={24}>
            <div style={{ marginBottom: 4 }}>الخزنة</div>
            <Select allowClear style={{ width: '100%' }} placeholder="خزنة الفرع"
              value={remitForm.treasury_id} onChange={(v) => setRemitForm({ ...remitForm, treasury_id: v })}
              options={treasuryOptions} />
          </Col>
          <Col span={24}>
            <div style={{ marginBottom: 4 }}>ملاحظات</div>
            <Input value={remitForm.notes} onChange={(e) => setRemitForm({ ...remitForm, notes: e.target.value })} />
          </Col>
        </Row>
      </TabModal>
    </>
  );
}

function MonthLine({ line, run, editable, onClose, onChanged, onPrint, onPay, onUnpay, onCard }: {
  line: Line | null;
  run: MonthData['run'];
  editable: boolean;
  onClose: () => void;
  onChanged: (d: MonthData) => void;
  onPrint: (l: Line) => void;
  onPay: (employeeId: number) => void;
  onUnpay: (employeeId: number) => void;
  onCard: (employeeId: number) => void;
}) {
  const [form, setForm] = useState({
    absent_override: line?.absent_override !== null && line?.absent_override !== undefined ? Number(line.absent_override) : undefined as number | undefined,
    commission_override: line?.commission_override !== null && line?.commission_override !== undefined ? Number(line.commission_override) : undefined as number | undefined,
    extra_earning: line?.extra_earning ? Number(line.extra_earning) : undefined as number | undefined,
    extra_deduction: line?.extra_deduction ? Number(line.extra_deduction) : undefined as number | undefined,
    dues_deduction: line?.dues_deduction ? Number(line.dues_deduction) : undefined as number | undefined,
    overtime_hours: line?.overtime_hours ? Number(line.overtime_hours) : undefined as number | undefined,
    extra_days: line?.extra_days ? Number(line.extra_days) : undefined as number | undefined,
    transport: line?.transport ? Number(line.transport) : undefined as number | undefined,
    notes: line?.notes || '',
  });
  const [saving, setSaving] = useState(false);
  if (!line || !run) return null;

  const save = async () => {
    setSaving(true);
    try {
      const res = await api.patch(`/api/v1/hr/salary/month/${run.id}/employees/${line.employee_id}`, {
        absent_override: form.absent_override ?? null,
        commission_override: form.commission_override ?? null,
        extra_earning: form.extra_earning ?? null,
        extra_deduction: form.extra_deduction ?? null,
        dues_deduction: form.dues_deduction ?? null,
        overtime_hours: form.overtime_hours ?? null,
        extra_days: form.extra_days ?? null,
        transport: form.transport ?? null,
        notes: form.notes || null,
      });
      onChanged(res.data);
      message.success('تم الحفظ');
    } catch (err: any) { fail(err, 'تعذر الحفظ'); } finally { setSaving(false); }
  };

  const earn = line.details.filter((d) => d.kind === 'earning');
  const ded = line.details.filter((d) => d.kind === 'deduction');

  return (
    <TabModal open width={760} footer={null} destroyOnClose title={`${line.name} — ${run.year}/${String(run.month).padStart(2, '0')}`}
      onCancel={onClose}>
      <Row gutter={16}>
        <Col xs={24} md={12}>
          <Divider style={{ margin: '0 0 6px' }}>المستحق</Divider>
          <Table size="small" pagination={false} rowKey={(_, i) => `e${i}`}
            dataSource={[{ label: 'الأساسي', amount: line.basic, quantity: null } as any, ...earn]}
            columns={[
              { title: 'البند', dataIndex: 'label' },
              { title: 'المبلغ', dataIndex: 'amount', align: 'left', render: money },
            ]}
            summary={() => (
              <Table.Summary.Row>
                <Table.Summary.Cell index={0}><b>الإجمالي</b></Table.Summary.Cell>
                <Table.Summary.Cell index={1} align="left"><b>{money(line.earnings)}</b></Table.Summary.Cell>
              </Table.Summary.Row>
            )} />
        </Col>
        <Col xs={24} md={12}>
          <Divider style={{ margin: '0 0 6px' }}>الخصومات</Divider>
          <Table size="small" pagination={false} rowKey={(_, i) => `d${i}`} dataSource={ded}
            locale={{ emptyText: 'لا توجد خصومات' }}
            columns={[
              { title: 'البند', dataIndex: 'label',
                render: (v: string, d: Detail) => (d.source === 'absence' && d.quantity ? `${v} (${Number(d.quantity)} يوم)` : v) },
              { title: 'المبلغ', dataIndex: 'amount', align: 'left', render: money },
            ]}
            summary={() => (
              <Table.Summary.Row>
                <Table.Summary.Cell index={0}><b>الإجمالي</b></Table.Summary.Cell>
                <Table.Summary.Cell index={1} align="left"><b>{money(line.total_deductions)}</b></Table.Summary.Cell>
              </Table.Summary.Row>
            )} />
        </Col>
      </Row>

      <div style={{ fontSize: 16, margin: '12px 0' }}>
        الصافي: <b>{money(line.net)}</b>
        {line.paid ? <Tag color="green" style={{ marginInlineStart: 8 }}>مصروف</Tag> : null}
        {line.dues_balance !== null && line.dues_balance !== undefined && n(line.dues_balance) ? (
          <span style={{ marginInlineStart: 16, color: n(line.dues_balance) > 0 ? '#cf1322' : '#389e0d' }}>
            {n(line.dues_balance) > 0 ? 'مستحقات عليه' : 'رصيد له'}: <b>{money(Math.abs(n(line.dues_balance)))}</b>
          </span>
        ) : null}
        {line.commission_base !== null && n(line.commission_base) ? (
          <span style={{ marginInlineStart: 16, color: '#666' }}>
            أساس العمولة: {money(line.commission_base)}
          </span>
        ) : null}
      </div>

      {editable ? (<>
        <Divider style={{ margin: '6px 0' }}>تعديل هذا الشهر</Divider>
        <Row gutter={[10, 10]}>
          <Col xs={12} md={6}>
            <div style={{ marginBottom: 4 }}>أيام الغياب</div>
            <InputNumber style={{ width: '100%' }} min={0} value={form.absent_override}
              placeholder={String(Number(line.days_absent))}
              onChange={(v) => setForm({ ...form, absent_override: v ?? undefined })} />
          </Col>
          <Col xs={12} md={6}>
            <div style={{ marginBottom: 4 }}>العمولة</div>
            <InputNumber style={{ width: '100%' }} min={0} value={form.commission_override}
              placeholder={money(line.commission)}
              onChange={(v) => setForm({ ...form, commission_override: v ?? undefined })} />
          </Col>
          <Col xs={12} md={6}>
            <div style={{ marginBottom: 4 }}>حافز</div>
            <InputNumber style={{ width: '100%' }} min={0} value={form.extra_earning}
              onChange={(v) => setForm({ ...form, extra_earning: v ?? undefined })} />
          </Col>
          <Col xs={12} md={6}>
            <div style={{ marginBottom: 4 }}>ساعات الإضافي</div>
            <InputNumber style={{ width: '100%' }} value={form.overtime_hours}
              onChange={(v) => setForm({ ...form, overtime_hours: v ?? undefined })} />
          </Col>
          <Col xs={12} md={6}>
            <div style={{ marginBottom: 4 }}>أيام إضافي</div>
            <InputNumber style={{ width: '100%' }} min={0} value={form.extra_days}
              onChange={(v) => setForm({ ...form, extra_days: v ?? undefined })} />
          </Col>
          <Col xs={12} md={6}>
            <div style={{ marginBottom: 4 }}>انتقالات</div>
            <InputNumber style={{ width: '100%' }} min={0} value={form.transport}
              onChange={(v) => setForm({ ...form, transport: v ?? undefined })} />
          </Col>
          <Col xs={12} md={6}>
            <div style={{ marginBottom: 4 }}>خصم</div>
            <InputNumber style={{ width: '100%' }} min={0} value={form.extra_deduction}
              onChange={(v) => setForm({ ...form, extra_deduction: v ?? undefined })} />
          </Col>
          <Col xs={12} md={6}>
            <div style={{ marginBottom: 4 }}>خصم من المستحقات</div>
            <InputNumber style={{ width: '100%' }} min={0} value={form.dues_deduction}
              max={n(line.dues_balance) > 0 ? n(line.dues_balance) : undefined}
              placeholder={n(line.dues_balance) > 0 ? money(line.dues_balance) : undefined}
              onChange={(v) => setForm({ ...form, dues_deduction: v ?? undefined })} />
          </Col>
          <Col span={24}>
            <div style={{ marginBottom: 4 }}>ملاحظات</div>
            <Input value={form.notes} onChange={(e) => setForm({ ...form, notes: e.target.value })} />
          </Col>
        </Row>
      </>) : null}

      <Space style={{ marginTop: 14 }} wrap>
        {editable ? <Button type="primary" icon={<SaveOutlined />} loading={saving} onClick={save}>حفظ</Button> : null}
        <Button icon={<PrinterOutlined />} onClick={() => onPrint(line)}>طباعة القسيمة</Button>
        {run.status === 'posted' && !line.paid ? (
          <Button icon={<WalletOutlined />} onClick={() => onPay(line.employee_id)}>صرف مرتبه</Button>
        ) : null}
        {line.paid ? (
          <Popconfirm title="إلغاء صرف المرتب؟" onConfirm={() => onUnpay(line.employee_id)}>
            <Button icon={<RollbackOutlined />}>إلغاء الصرف</Button>
          </Popconfirm>
        ) : null}
        <Button icon={<EditOutlined />} onClick={() => onCard(line.employee_id)}>كارت المرتب</Button>
      </Space>
    </TabModal>
  );
}

function SalaryCard({ employeeId, period, onClose, onSaved }: {
  employeeId: number; period: Dayjs; onClose: () => void; onSaved: () => void;
}) {
  const [card, setCard] = useState<any>(null);
  const [from, setFrom] = useState<Dayjs>(dayjs().startOf('month'));
  const [basic, setBasic] = useState<number | undefined>();
  const [items, setItems] = useState<Item[]>([]);
  const [insurance, setInsurance] = useState<number | undefined>();
  const [salaryAccount, setSalaryAccount] = useState<number | undefined>();
  const [rules, setRules] = useState<Rule[]>([]);
  const [preview, setPreview] = useState<any[] | null>(null);
  const [saving, setSaving] = useState(false);
  const [names, setNames] = useState<{ name: string; kind: string }[]>([]);
  const [pools, setPools] = useState<{ value: number; label: string }[]>([]);

  const fill = (c: any) => {
    setCard(c);
    setBasic(c.current.basic !== null ? Number(c.current.basic) : undefined);
    setItems((c.current.items || []).map((i: any) => ({ name: i.name, kind: i.kind, amount: Number(i.amount) })));
    setInsurance(Number(c.insurance || 0) || undefined);
    setSalaryAccount((c.salary_accounts || []).some((a: any) => a.id === c.salary_account_id)
      ? c.salary_account_id : undefined);
    setRules((c.rules || []).map((r: any) => ({
      basis: r.basis, pct: Number(r.pct),
      white_pct: r.white_pct !== null && r.white_pct !== undefined ? Number(r.white_pct) : null,
      pools: r.pools || [], split: r.split || 1,
      inspection_rate: r.inspection_rate !== null && r.inspection_rate !== undefined ? Number(r.inspection_rate) : null,
      plumber_rate: r.plumber_rate !== null && r.plumber_rate !== undefined ? Number(r.plumber_rate) : null,
      all_techs: !!r.all_techs,
    })));
    api.get('/api/v1/hr/salary/pools', {
      params: { year: period.year(), month: period.month() + 1, branch_id: c.employee.branch_id },
    }).then((r) => setPools((r.data || []).map((p: any) => ({ value: p.id, label: p.name })))).catch(() => {});
  };

  const load = async () => {
    try {
      const res = await api.get(`/api/v1/hr/salary/employees/${employeeId}`);
      fill(res.data);
      const pv = await api.get(`/api/v1/hr/salary/employees/${employeeId}/commission`,
        { params: { year: period.year(), month: period.month() + 1 } });
      setPreview(pv.data);
    } catch (err: any) { fail(err, 'تعذر تحميل كارت المرتب'); }
  };

  useEffect(() => {
    load();
    api.get('/api/v1/hr/payroll/components')
      .then((r) => setNames((r.data || []).filter((c: any) => c.active !== false)
        .map((c: any) => ({ name: c.name, kind: c.kind }))))
      .catch(() => {});
  }, [employeeId]);

  const save = async () => {
    if (basic === undefined || basic === null) { message.warning('أدخل الأساسي'); return; }
    setSaving(true);
    try {
      const res = await api.put(`/api/v1/hr/salary/employees/${employeeId}`, {
        effective_from: from.format('YYYY-MM-DD'), basic: String(basic),
        items: items.filter((i) => i.name.trim()).map((i) => ({ ...i, amount: String(i.amount ?? 0) })),
        insurance: String(insurance ?? 0),
        salary_account_id: salaryAccount ?? null,
        rules: rules.filter((r) => Number(r.pct) > 0 || Number(r.white_pct) > 0
          || (r.basis === 'care' && (Number(r.inspection_rate) > 0 || Number(r.plumber_rate) > 0))).map((r) => ({
          basis: r.basis, pct: String(r.pct || 0),
          inspection_rate: r.basis === 'care' ? String(r.inspection_rate || 0) : null,
          plumber_rate: r.basis === 'care' ? String(r.plumber_rate || 0) : null,
          all_techs: r.basis === 'care' ? !!r.all_techs : false,
          white_pct: r.basis === 'pool' && r.white_pct !== null && r.white_pct !== undefined ? String(r.white_pct) : null,
          pools: r.basis === 'pool' ? r.pools || [] : [], split: r.basis === 'pool' ? r.split || 1 : 1,
        })),
      });
      fill(res.data);
      message.success('تم حفظ كارت المرتب');
      onSaved();
    } catch (err: any) { fail(err, 'تعذر الحفظ'); } finally { setSaving(false); }
  };

  const removeVersion = async (id: number) => {
    try {
      await api.delete(`/api/v1/hr/payroll/salaries/versions/${id}`);
      message.success('تم الحذف');
      await load();
      onSaved();
    } catch (err: any) { fail(err, 'تعذر الحذف'); }
  };

  const setItem = (i: number, patch: Partial<Item>) => setItems(items.map((x, k) => (k === i ? { ...x, ...patch } : x)));
  const setRule = (i: number, patch: Partial<Rule>) => setRules(rules.map((x, k) => (k === i ? { ...x, ...patch } : x)));
  const earnTotal = items.filter((i) => i.kind === 'earning').reduce((t, i) => t + n(i.amount), 0);
  const dedTotal = items.filter((i) => i.kind === 'deduction').reduce((t, i) => t + n(i.amount), 0);
  const nameOptions = useMemo(() => names.map((x) => ({ value: x.name, label: x.name })), [names]);
  const basisOptions = BASIS.map((b) => ({
    ...b, disabled: b.value !== 'pool' && b.value !== 'care' && !card?.employee.linked_user,
  }));

  return (
    <TabModal open width={860} footer={null} destroyOnClose
      title={card ? `كارت المرتب — ${card.employee.name}` : 'كارت المرتب'} onCancel={onClose}>
      {!card ? null : (<>
        <Row gutter={[10, 10]} align="bottom">
          <Col xs={12} md={6}>
            <div style={{ marginBottom: 4 }}>ساري من</div>
            <DatePicker style={{ width: '100%' }} format="YYYY/MM/DD" allowClear={false}
              value={from} onChange={(v) => v && setFrom(v)} />
          </Col>
          <Col xs={12} md={6}>
            <div style={{ marginBottom: 4 }}>الأساسي *</div>
            <InputNumber style={{ width: '100%' }} min={0} value={basic} onChange={(v) => setBasic(v ?? undefined)} />
          </Col>
          <Col xs={12} md={6}>
            <div style={{ marginBottom: 4 }}>التأمينات الشهرية</div>
            <InputNumber style={{ width: '100%' }} min={0} value={insurance} onChange={(v) => setInsurance(v ?? undefined)} />
          </Col>
          <Col xs={12} md={6}>
            <div style={{ marginBottom: 4 }}>حساب المرتب</div>
            <Select style={{ width: '100%' }} value={salaryAccount} onChange={setSalaryAccount}
              options={(card.salary_accounts || []).map((a: any) => ({ value: a.id, label: a.name }))} />
          </Col>
        </Row>

        <Divider style={{ margin: '12px 0 6px' }}>البدلات والخصومات الثابتة</Divider>
        {items.map((it, i) => (
          <Row gutter={8} key={i} style={{ marginBottom: 6 }}>
            <Col xs={6} md={5}>
              <Select style={{ width: '100%' }} value={it.kind} onChange={(v) => setItem(i, { kind: v })}
                options={[{ value: 'earning', label: 'إضافة' }, { value: 'deduction', label: 'خصم' }]} />
            </Col>
            <Col xs={10} md={11}>
              <Select showSearch allowClear style={{ width: '100%' }} placeholder="اسم البند"
                value={it.name || undefined}
                options={[...nameOptions.filter((o) => names.find((x) => x.name === o.value)?.kind === it.kind),
                  ...(it.name && !names.some((x) => x.name === it.name) ? [{ value: it.name, label: it.name }] : [])]}
                onSearch={(v) => v && setItem(i, { name: v })}
                onChange={(v) => setItem(i, { name: v || '' })}
                filterOption={searchFilter} />
            </Col>
            <Col xs={6} md={6}>
              <InputNumber style={{ width: '100%' }} min={0} value={it.amount} placeholder="المبلغ"
                onChange={(v) => setItem(i, { amount: v ?? undefined })} />
            </Col>
            <Col xs={2} md={2}>
              <Button type="text" danger icon={<DeleteOutlined />} onClick={() => setItems(items.filter((_, k) => k !== i))} />
            </Col>
          </Row>
        ))}
        <Space wrap>
          <Button icon={<PlusOutlined />} onClick={() => setItems([...items, { name: '', kind: 'earning' }])}>بند</Button>
          <span>البدلات: <b>{money(earnTotal)}</b></span>
          <span>الخصومات الثابتة: <b>{money(dedTotal)}</b></span>
          <span>إجمالي الثابت: <b>{money(n(basic) + earnTotal - dedTotal - n(insurance))}</b></span>
        </Space>

        <Divider style={{ margin: '12px 0 6px' }}>العمولة</Divider>
        <>
          {rules.map((r, i) => (r.basis === 'care' ? (
            <Row gutter={8} key={i} style={{ marginBottom: 6 }} align="middle">
              <Col xs={12} md={5}>
                <Select style={{ width: '100%' }} value={r.basis} options={basisOptions}
                  onChange={(v) => setRule(i, { basis: v })} />
              </Col>
              <Col xs={12} md={5}>
                <InputNumber style={{ width: '100%' }} min={0}
                  value={r.inspection_rate !== null && r.inspection_rate !== undefined ? Number(r.inspection_rate) : undefined}
                  placeholder="المعاينة" addonAfter="للمعاينة" onChange={(v) => setRule(i, { inspection_rate: v ?? null })} />
              </Col>
              <Col xs={12} md={5}>
                <InputNumber style={{ width: '100%' }} min={0}
                  value={r.plumber_rate !== null && r.plumber_rate !== undefined ? Number(r.plumber_rate) : undefined}
                  placeholder="الفني" addonAfter="للفني" onChange={(v) => setRule(i, { plumber_rate: v ?? null })} />
              </Col>
              <Col xs={10} md={5}>
                <Checkbox checked={!!r.all_techs} onChange={(e) => setRule(i, { all_techs: e.target.checked })}>
                  معاينات كل الفنيين
                </Checkbox>
              </Col>
              <Col xs={2} md={1}>
                <Button type="text" danger icon={<DeleteOutlined />} onClick={() => setRules(rules.filter((_, k) => k !== i))} />
              </Col>
            </Row>
          ) : r.basis === 'pool' ? (
            <Row gutter={8} key={i} style={{ marginBottom: 6 }} align="middle">
              <Col xs={12} md={5}>
                <Select style={{ width: '100%' }} value={r.basis} options={basisOptions}
                  onChange={(v) => setRule(i, { basis: v })} />
              </Col>
              <Col xs={12} md={7}>
                <Select mode="multiple" style={{ width: '100%' }} placeholder="جهات التحصيل"
                  value={r.pools || []} options={pools} onChange={(v) => setRule(i, { pools: v })}
                  notFoundContent="لا توجد جهات تحصيل" />
              </Col>
              <Col xs={8} md={4}>
                <InputNumber style={{ width: '100%' }} min={0} max={100} value={Number(r.pct) || undefined}
                  placeholder="البولي" addonAfter="٪" onChange={(v) => setRule(i, { pct: v ?? 0 })} />
              </Col>
              <Col xs={8} md={4}>
                <InputNumber style={{ width: '100%' }} min={0} max={100}
                  value={r.white_pct !== null && r.white_pct !== undefined ? Number(r.white_pct) : undefined}
                  placeholder="الأبيض" addonAfter="٪" onChange={(v) => setRule(i, { white_pct: v ?? null })} />
              </Col>
              <Col xs={6} md={3}>
                <InputNumber style={{ width: '100%' }} min={1} precision={0} value={r.split || 1}
                  addonBefore="÷" onChange={(v) => setRule(i, { split: v ?? 1 })} />
              </Col>
              <Col xs={2} md={1}>
                <Button type="text" danger icon={<DeleteOutlined />} onClick={() => setRules(rules.filter((_, k) => k !== i))} />
              </Col>
            </Row>
          ) : (
            <Row gutter={8} key={i} style={{ marginBottom: 6 }}>
              <Col xs={12} md={5}>
                <Select style={{ width: '100%' }} value={r.basis} options={basisOptions}
                  onChange={(v) => setRule(i, { basis: v })} />
              </Col>
              <Col xs={8} md={5}>
                <InputNumber style={{ width: '100%' }} min={0} max={100} value={Number(r.pct) || undefined}
                  addonAfter="٪" onChange={(v) => setRule(i, { pct: v ?? 0 })} />
              </Col>
              <Col xs={4} md={2}>
                <Button type="text" danger icon={<DeleteOutlined />} onClick={() => setRules(rules.filter((_, k) => k !== i))} />
              </Col>
            </Row>
          )))}
          <Space wrap>
            <Button icon={<PlusOutlined />}
              onClick={() => setRules([...rules, card.employee.linked_user ? { basis: 'sales', pct: 1 } : { basis: 'pool', pct: 0, pools: [], split: 1 }])}>
              نسبة عمولة
            </Button>
            {preview && preview.length ? preview.map((p) => (
              <span key={p.id}>
                {p.basis === 'care' ? p.label : <>{p.basis === 'pool' ? `تحصيل ${(p.pool_names || []).join('، ')}` : p.basis_label} {period.format('YYYY/MM')}: <b>{money(p.base)}</b></>} ← عمولة <b>{money(p.amount)}</b>
              </span>
            )) : null}
          </Space>
        </>

        <div style={{ marginTop: 14 }}>
          <Button type="primary" icon={<SaveOutlined />} loading={saving} onClick={save}>حفظ</Button>
        </div>

        <Divider style={{ margin: '14px 0 6px' }}>سجل المرتب</Divider>
        <Table size="small" rowKey="id" pagination={false} dataSource={card.versions}
          locale={{ emptyText: 'لا يوجد' }}
          columns={[
            { title: 'ساري من', dataIndex: 'effective_from', width: 110 },
            { title: 'الأساسي', dataIndex: 'basic', align: 'left', render: money },
            { title: 'البنود', dataIndex: 'items',
              render: (v: any[]) => v.map((i) => `${i.kind === 'deduction' ? '−' : '+'} ${i.name} ${money(i.amount)}`).join('، ') },
            { title: '', key: 'x', width: 90,
              render: (_: any, v: any) => (v.locked ? <Tag>🔒 مرحّل</Tag> : (
                <Popconfirm onConfirm={() => removeVersion(v.id)}>
                  <Button size="small" danger icon={<DeleteOutlined />} />
                </Popconfirm>
              )) },
          ]} />

        <Divider style={{ margin: '14px 0 6px' }}>التأمينات</Divider>
        <Table size="small" rowKey="id" pagination={false} dataSource={card.insurance_history.versions}
          locale={{ emptyText: 'لا يوجد' }}
          columns={[
            { title: 'ساري من', dataIndex: 'effective_from', width: 110 },
            { title: 'المبلغ', dataIndex: 'amount', align: 'left', render: money },
            { title: '', key: 'x', width: 90, render: (_: any, v: any) => (v.locked ? <Tag>🔒 مرحّل</Tag> : null) },
          ]} />

        <Divider style={{ margin: '14px 0 6px' }}>الشهور</Divider>
        <Table size="small" rowKey="run_id" pagination={false} dataSource={card.months}
          locale={{ emptyText: 'لا يوجد' }}
          columns={[
            { title: 'الشهر', key: 'm', width: 90, render: (_: any, m: any) => `${m.year}/${String(m.month).padStart(2, '0')}` },
            { title: 'المستحق', dataIndex: 'gross', align: 'left', render: money },
            { title: 'التأمينات', dataIndex: 'insurance', align: 'left', render: money },
            { title: 'الصافي', dataIndex: 'net', align: 'left', render: (v: string) => <b>{money(v)}</b> },
            { title: 'الحالة', dataIndex: 'status', width: 90,
              render: (v: string, m: any) => <Tag color={STATUS_COLOR[v]}>{m.status_label}</Tag> },
            { title: 'الصرف', dataIndex: 'paid', width: 90, render: (v: boolean) => (v ? <Tag color="green">مصروف</Tag> : '—') },
          ]} />
      </>)}
    </TabModal>
  );
}
