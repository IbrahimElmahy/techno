import React, { useCallback, useEffect, useMemo, useState } from 'react';
import {
  Button, DatePicker, Descriptions, Drawer, Form, Input, InputNumber, Modal, Popconfirm, Select, Space,
  Switch, Table, Tag, message,
} from 'antd';
import type { ColumnsType } from 'antd/es/table';
import {
  DeleteOutlined, EditOutlined, GiftOutlined, PlusOutlined, PrinterOutlined, ReloadOutlined, WalletOutlined,
} from '@ant-design/icons';
import dayjs, { Dayjs } from 'dayjs';
import ListPage from '../components/ListPage';
import PartyField from '../components/PartyField';
import ExportExcelButton from '../components/ExportExcelButton';
import { DocRef } from '../components/DocumentLink';
import { api } from '../api/client';
import { useAuth } from '../components/AuthProvider';
import { money } from '../utils/money';
import { PAGE_SIZE } from '../utils/pagination';
import { searchFilter, searchRank } from '../utils/arabicSort';
import { printReport } from '../print/reportSheet';
import { REPORT_TOPICS, useLiveRefresh } from '../utils/live';
import { TreasuryField, defaultTreasuryId, type Treasury } from '../components/VoucherFields';

type Family = 'بولي' | 'أبيض';

interface Plan {
  customer_id: number;
  customer_code: string;
  customer_name: string;
  rep_name: string | null;
  start_date: string;
  active: boolean;
  notes: string | null;
  poly_pct: string;
  white_pct: string;
  opening_poly_paid: string;
  opening_white_paid: string;
  poly_sales: string;
  poly_bonus: string;
  poly_paid: string;
  poly_due: string;
  white_sales: string;
  white_bonus: string;
  white_paid: string;
  white_due: string;
  total_sales: string;
  total_due: string;
}

interface Line {
  date: string;
  kind: 'opening' | 'sale' | 'return' | 'payout';
  doc_id: number | null;
  number: string | null;
  family: Family;
  sales: string;
  bonus: string;
  paid: string;
  due: string;
  notes: string | null;
}

const KIND_LABEL: Record<Line['kind'], string> = {
  opening: 'مدفوع سابق', sale: 'فاتورة بيع', return: 'مردود مبيعات', payout: 'صرف بونص',
};
const DOC_KIND = { sale: 'invoice', return: 'return', payout: 'settlement_discount' } as const;

const num = (v: unknown) => Number(v || 0);
const pct = (v: string) => `${num(v).toLocaleString('en-US', { maximumFractionDigits: 2 })}٪`;
const errText = (err: any, fallback: string) => err?.response?.data?.detail?.message || fallback;

const sumOf = (rows: Plan[], key: keyof Plan) => rows.reduce((s, r) => s + num(r[key]), 0);

export default function CustomerBonus() {
  const { can } = useAuth();
  const canPlan = can('customer.write');
  const canPay = can('voucher.write');
  const [rows, setRows] = useState<Plan[]>([]);
  const [loading, setLoading] = useState(false);
  const [search, setSearch] = useState('');
  const [current, setCurrent] = useState<{ plan: Plan; lines: Line[] } | null>(null);
  const [detailLoading, setDetailLoading] = useState(false);
  const [planOpen, setPlanOpen] = useState(false);
  const [planFor, setPlanFor] = useState<{ id: number; name: string } | null>(null);
  const [editingPlan, setEditingPlan] = useState(false);
  const [payOpen, setPayOpen] = useState(false);
  const [treasuries, setTreasuries] = useState<Treasury[]>([]);
  const [accounts, setAccounts] = useState<{ value: number; label: string }[]>([]);
  const [saving, setSaving] = useState(false);
  const [planForm] = Form.useForm();
  const [payForm] = Form.useForm();

  useLiveRefresh(REPORT_TOPICS, () => { load(); });
  const load = useCallback(async () => {
    setLoading(true);
    try {
      const r = await api.get('/api/v1/customer-bonus');
      setRows(r.data.rows || []);
    } catch (err: any) {
      setRows([]);
      message.error(errText(err, 'تعذّر تحميل البوانص'));
    } finally { setLoading(false); }
  }, []);

  useEffect(() => { load(); }, [load]);

  const openDetail = useCallback(async (customerId: number) => {
    setDetailLoading(true);
    try {
      const r = await api.get(`/api/v1/customer-bonus/${customerId}`);
      setCurrent(r.data);
    } catch (err: any) {
      message.error(errText(err, 'تعذّر تحميل كشف البونص'));
    } finally { setDetailLoading(false); }
  }, []);

  const refreshAll = async (customerId?: number) => {
    await load();
    if (customerId) await openDetail(customerId);
  };

  const startNewPlan = () => {
    setEditingPlan(false);
    setPlanFor(null);
    planForm.resetFields();
    planForm.setFieldsValue({
      poly_pct: 13, white_pct: 0, start_date: dayjs(), opening_poly_paid: 0, opening_white_paid: 0,
      active: true,
    });
    setPlanOpen(true);
  };

  const startEditPlan = (p: Plan) => {
    setEditingPlan(true);
    setPlanFor({ id: p.customer_id, name: p.customer_name });
    planForm.resetFields();
    planForm.setFieldsValue({
      customer_id: p.customer_id, poly_pct: num(p.poly_pct), white_pct: num(p.white_pct),
      start_date: dayjs(p.start_date), opening_poly_paid: num(p.opening_poly_paid),
      opening_white_paid: num(p.opening_white_paid), notes: p.notes, active: p.active,
    });
    setPlanOpen(true);
  };

  const savePlan = async (v: any) => {
    setSaving(true);
    try {
      await api.put(`/api/v1/customer-bonus/${v.customer_id}`, {
        poly_pct: v.poly_pct ?? 0,
        white_pct: v.white_pct ?? 0,
        start_date: (v.start_date as Dayjs).format('YYYY-MM-DD'),
        opening_poly_paid: v.opening_poly_paid ?? 0,
        opening_white_paid: v.opening_white_paid ?? 0,
        notes: v.notes || null,
        active: v.active ?? true,
      });
      message.success('تم حفظ بونص العميل');
      setPlanOpen(false);
      await refreshAll(v.customer_id);
    } catch (err: any) {
      message.error(errText(err, 'تعذّر الحفظ'));
    } finally { setSaving(false); }
  };

  const removePlan = async (p: Plan) => {
    try {
      await api.delete(`/api/v1/customer-bonus/${p.customer_id}`);
      message.success('تم حذف العميل من البوانص');
      setCurrent(null);
      load();
    } catch (err: any) {
      message.error(errText(err, 'تعذّر الحذف'));
    }
  };

  const loadAccounts = async (customerId: number, family: Family) => {
    try {
      const r = await api.get(`/api/v1/customer-bonus/${customerId}/accounts`, { params: { family } });
      setAccounts((r.data.accounts || []).map((a: any) => ({ value: a.id, label: a.name || a.code })));
      payForm.setFieldValue('discount_account_id', r.data.default_id ?? undefined);
    } catch (err: any) {
      setAccounts([]);
      message.error(errText(err, 'تعذّر تحميل حسابات الخصم'));
    }
  };

  const dueOf = (p: Plan, family: Family) => Math.max(0, num(family === 'بولي' ? p.poly_due : p.white_due));

  const startPayout = (p: Plan) => {
    const family: Family = dueOf(p, 'بولي') > 0 || dueOf(p, 'أبيض') <= 0 ? 'بولي' : 'أبيض';
    payForm.resetFields();
    payForm.setFieldsValue({ family, amount: dueOf(p, family) || undefined, discount_date: dayjs() });
    loadAccounts(p.customer_id, family);
    api.get<Treasury[]>('/api/v1/treasuries').then(({ data }) => {
      setTreasuries(data);
      payForm.setFieldValue('treasury_id', defaultTreasuryId(data));
    }).catch(() => setTreasuries([]));
    setPayOpen(true);
  };

  const savePayout = async (v: any) => {
    if (!current) return;
    setSaving(true);
    try {
      const r = await api.post(`/api/v1/customer-bonus/${current.plan.customer_id}/payouts`, {
        family: v.family,
        amount: v.amount,
        discount_date: (v.discount_date as Dayjs)?.format('YYYY-MM-DD'),
        discount_account_id: v.discount_account_id || null,
        treasury_id: v.treasury_id,
        notes: v.notes || null,
      });
      message.success(`تم تسجيل ${r.data.document_number}`);
      setPayOpen(false);
      await refreshAll(current.plan.customer_id);
    } catch (err: any) {
      message.error(errText(err, 'تعذّر تسجيل الصرف'));
    } finally { setSaving(false); }
  };

  const removePayout = async (line: Line) => {
    if (!current || !line.doc_id) return;
    try {
      await api.delete(`/api/v1/settlement-discounts/${line.doc_id}`);
      message.success(`تم حذف ${line.number}`);
      await refreshAll(current.plan.customer_id);
    } catch (err: any) {
      message.error(errText(err, 'تعذّر الحذف'));
    }
  };

  const filtered = useMemo(() => {
    const q = search.trim();
    if (!q) return rows;
    return rows.filter((r) => [r.customer_name, r.customer_code, r.rep_name || '']
      .some((x) => x.includes(q)));
  }, [rows, search]);

  const moneyCol = (title: string, key: keyof Plan, strong = false) => ({
    title, dataIndex: key, width: 120, align: 'right' as const,
    sorter: (a: Plan, b: Plan) => num(a[key]) - num(b[key]),
    render: (v: string) => (strong
      ? <b style={{ color: num(v) < 0 ? '#cf1322' : undefined }}>{money(v)}</b>
      : money(v)),
  });

  const columns: ColumnsType<Plan> = [
    {
      title: 'العميل', dataIndex: 'customer_name', width: 220,
      render: (v: string, r) => (<>{v}{!r.active && <Tag style={{ marginInlineStart: 6 }}>موقوف</Tag>}</>),
    },
    { title: 'المندوب', dataIndex: 'rep_name', width: 140 },
    { title: 'من تاريخ', dataIndex: 'start_date', width: 105 },
    {
      title: 'البولي',
      children: [
        { title: 'النسبة', dataIndex: 'poly_pct', width: 75, render: pct },
        moneyCol('المسحوبات', 'poly_sales'),
        moneyCol('البونص', 'poly_bonus'),
        moneyCol('المدفوع', 'poly_paid'),
        moneyCol('المستحق', 'poly_due', true),
      ],
    },
    {
      title: 'الأبيض',
      children: [
        { title: 'النسبة', dataIndex: 'white_pct', width: 75, render: pct },
        moneyCol('المسحوبات', 'white_sales'),
        moneyCol('البونص', 'white_bonus'),
        moneyCol('المدفوع', 'white_paid'),
        moneyCol('المستحق', 'white_due', true),
      ],
    },
    moneyCol('إجمالي المسحوبات', 'total_sales'),
    moneyCol('إجمالي المستحق', 'total_due', true),
  ];

  const excelColumns = [
    { title: 'العميل', dataIndex: 'customer_name' },
    { title: 'المندوب', dataIndex: 'rep_name' },
    { title: 'من تاريخ', dataIndex: 'start_date' },
    { title: 'نسبة البولي', dataIndex: 'poly_pct', render: (v: string) => num(v) },
    { title: 'مسحوبات البولي', dataIndex: 'poly_sales', render: (v: string) => num(v) },
    { title: 'بونص البولي', dataIndex: 'poly_bonus', render: (v: string) => num(v) },
    { title: 'مدفوع البولي', dataIndex: 'poly_paid', render: (v: string) => num(v) },
    { title: 'مستحق البولي', dataIndex: 'poly_due', render: (v: string) => num(v) },
    { title: 'نسبة الأبيض', dataIndex: 'white_pct', render: (v: string) => num(v) },
    { title: 'مسحوبات الأبيض', dataIndex: 'white_sales', render: (v: string) => num(v) },
    { title: 'بونص الأبيض', dataIndex: 'white_bonus', render: (v: string) => num(v) },
    { title: 'مدفوع الأبيض', dataIndex: 'white_paid', render: (v: string) => num(v) },
    { title: 'مستحق الأبيض', dataIndex: 'white_due', render: (v: string) => num(v) },
    { title: 'إجمالي المسحوبات', dataIndex: 'total_sales', render: (v: string) => num(v) },
    { title: 'إجمالي المستحق', dataIndex: 'total_due', render: (v: string) => num(v) },
  ];

  const printSummary = () => printReport<Plan>(
    { title: 'بوانص العملاء' },
    [
      { title: 'العميل', value: 'customer_name' },
      { title: 'نسبة البولي', value: (r) => pct(r.poly_pct) },
      { title: 'مسحوبات البولي', value: (r) => money(r.poly_sales), numeric: true },
      { title: 'مستحق البولي', value: (r) => money(r.poly_due), numeric: true },
      { title: 'نسبة الأبيض', value: (r) => pct(r.white_pct) },
      { title: 'مسحوبات الأبيض', value: (r) => money(r.white_sales), numeric: true },
      { title: 'مستحق الأبيض', value: (r) => money(r.white_due), numeric: true },
      { title: 'إجمالي المستحق', value: (r) => money(r.total_due), numeric: true },
    ],
    filtered,
    [
      { label: 'إجمالي المسحوبات', value: money(sumOf(filtered, 'total_sales')) },
      { label: 'إجمالي البونص', value: money(sumOf(filtered, 'poly_bonus') + sumOf(filtered, 'white_bonus')) },
      { label: 'إجمالي المدفوع', value: money(sumOf(filtered, 'poly_paid') + sumOf(filtered, 'white_paid')) },
      { label: 'إجمالي المستحق', value: money(sumOf(filtered, 'total_due')) },
    ],
  );

  const printStatement = () => {
    if (!current) return;
    const p = current.plan;
    printReport<Line>(
      {
        title: `كشف بونص ${p.customer_name}`,
        meta: [
          ['من تاريخ', p.start_date],
          ['نسبة البولي', pct(p.poly_pct)],
          ['نسبة الأبيض', pct(p.white_pct)],
        ],
      },
      [
        { title: 'التاريخ', value: 'date' },
        { title: 'البيان', value: (l) => KIND_LABEL[l.kind] },
        { title: 'المستند', value: (l) => l.number || '' },
        { title: 'الصنف', value: 'family' },
        { title: 'المسحوبات', value: (l) => money(l.sales), numeric: true },
        { title: 'البونص', value: (l) => money(l.bonus), numeric: true },
        { title: 'المدفوع', value: (l) => money(l.paid), numeric: true },
        { title: 'الرصيد', value: (l) => money(l.due), numeric: true },
      ],
      current.lines,
      [
        { label: 'مستحق البولي', value: money(p.poly_due) },
        { label: 'مستحق الأبيض', value: money(p.white_due) },
        { label: 'إجمالي المستحق', value: money(p.total_due) },
      ],
    );
  };

  const lineColumns: ColumnsType<Line> = [
    { title: 'التاريخ', dataIndex: 'date', width: 105 },
    { title: 'البيان', dataIndex: 'kind', width: 120, render: (k: Line['kind']) => KIND_LABEL[k] },
    {
      title: 'المستند', dataIndex: 'number', width: 130,
      render: (v: string | null, l) => (l.kind === 'opening'
        ? '-'
        : <DocRef kind={DOC_KIND[l.kind as keyof typeof DOC_KIND]} id={l.doc_id} label={v} />),
    },
    {
      title: 'الصنف', dataIndex: 'family', width: 80,
      render: (f: Family) => <Tag color={f === 'بولي' ? 'blue' : 'default'}>{f}</Tag>,
    },
    { title: 'المسحوبات', dataIndex: 'sales', width: 120, align: 'right', render: (v: string) => (num(v) ? money(v) : '') },
    { title: 'البونص', dataIndex: 'bonus', width: 110, align: 'right', render: (v: string) => (num(v) ? money(v) : '') },
    { title: 'المدفوع', dataIndex: 'paid', width: 110, align: 'right', render: (v: string) => (num(v) ? money(v) : '') },
    { title: 'الرصيد', dataIndex: 'due', width: 120, align: 'right', render: (v: string) => <b>{money(v)}</b> },
    { title: 'ملاحظات', dataIndex: 'notes', ellipsis: true },
    {
      title: '', key: 'x', width: 50,
      render: (_: unknown, l) => (l.kind === 'payout' && canPay ? (
        <Popconfirm title={`حذف ${l.number}؟ سيُلغى قيده.`} okText="حذف" cancelText="إلغاء"
          onConfirm={() => removePayout(l)}>
          <Button type="text" danger icon={<DeleteOutlined />} />
        </Popconfirm>
      ) : null),
    },
  ];

  const p = current?.plan;

  return (
    <>
      <ListPage
        icon={<GiftOutlined />}
        title="بوانص العملاء"
        actions={(<>
          {canPlan && (
            <Button data-shortcut="F2" type="primary" className="sl-create" icon={<PlusOutlined />}
              onClick={startNewPlan}>
              إضافة عميل
            </Button>
          )}
          <ExportExcelButton name="بوانص العملاء" rows={filtered} tableColumns={excelColumns as any}
            style={{ marginInlineStart: 0 }} />
          <Button icon={<PrinterOutlined />} onClick={printSummary}>طباعة</Button>
          <Button icon={<ReloadOutlined />} onClick={load}>تحديث</Button>
        </>)}
        filters={(
          <Input className="sl-f-search" allowClear value={search}
            placeholder="بحث بالعميل أو الكود أو المندوب" onChange={(e) => setSearch(e.target.value)} />
        )}
      >
        <Table
          className="sl-table" rowKey="customer_id" size="middle" bordered loading={loading}
          dataSource={filtered} columns={columns} scroll={{ x: 1900 }}
          pagination={{ pageSize: PAGE_SIZE, showSizeChanger: true }}
          onRow={(r) => ({ onClick: () => openDetail(r.customer_id), style: { cursor: 'pointer' } })}
          summary={() => (filtered.length ? (
            <Table.Summary.Row>
              <Table.Summary.Cell index={0} colSpan={5}><b>الإجمالي ({filtered.length})</b></Table.Summary.Cell>
              {(['poly_sales', 'poly_bonus', 'poly_paid', 'poly_due'] as (keyof Plan)[]).map((k, i) => (
                <Table.Summary.Cell key={k} index={5 + i} align="right"><b>{money(sumOf(filtered, k))}</b></Table.Summary.Cell>
              ))}
              <Table.Summary.Cell index={9} />
              {(['white_sales', 'white_bonus', 'white_paid', 'white_due', 'total_sales', 'total_due'] as (keyof Plan)[])
                .map((k, i) => (
                  <Table.Summary.Cell key={k} index={10 + i} align="right"><b>{money(sumOf(filtered, k))}</b></Table.Summary.Cell>
                ))}
            </Table.Summary.Row>
          ) : null)}
        />
      </ListPage>

      <Drawer
        open={!!current || detailLoading} width="min(1100px, 100vw)" placement="left" destroyOnClose
        title={p ? `كشف بونص ${p.customer_name}` : 'كشف البونص'}
        onClose={() => setCurrent(null)}
        extra={p && (
          <Space>
            {canPay && <Button type="primary" icon={<WalletOutlined />} onClick={() => startPayout(p)}>صرف بونص</Button>}
            {canPlan && <Button icon={<EditOutlined />} onClick={() => startEditPlan(p)}>تعديل</Button>}
            <Button icon={<PrinterOutlined />} onClick={printStatement}>طباعة</Button>
            {canPlan && (
              <Popconfirm title="حذف العميل من البوانص؟ لا تُحذف مستندات الصرف." okText="حذف" cancelText="إلغاء"
                onConfirm={() => removePlan(p)}>
                <Button danger icon={<DeleteOutlined />} />
              </Popconfirm>
            )}
          </Space>
        )}
      >
        {p && (
          <>
            <Descriptions size="small" bordered column={4} style={{ marginBottom: 16 }}>
              <Descriptions.Item label="من تاريخ">{p.start_date}</Descriptions.Item>
              <Descriptions.Item label="نسبة البولي">{pct(p.poly_pct)}</Descriptions.Item>
              <Descriptions.Item label="نسبة الأبيض">{pct(p.white_pct)}</Descriptions.Item>
              <Descriptions.Item label="المندوب">{p.rep_name || '-'}</Descriptions.Item>
              <Descriptions.Item label="مسحوبات البولي">{money(p.poly_sales)}</Descriptions.Item>
              <Descriptions.Item label="بونص البولي">{money(p.poly_bonus)}</Descriptions.Item>
              <Descriptions.Item label="مدفوع البولي">{money(p.poly_paid)}</Descriptions.Item>
              <Descriptions.Item label="مستحق البولي"><b>{money(p.poly_due)}</b></Descriptions.Item>
              <Descriptions.Item label="مسحوبات الأبيض">{money(p.white_sales)}</Descriptions.Item>
              <Descriptions.Item label="بونص الأبيض">{money(p.white_bonus)}</Descriptions.Item>
              <Descriptions.Item label="مدفوع الأبيض">{money(p.white_paid)}</Descriptions.Item>
              <Descriptions.Item label="مستحق الأبيض"><b>{money(p.white_due)}</b></Descriptions.Item>
              {p.notes && <Descriptions.Item label="ملاحظات" span={4}>{p.notes}</Descriptions.Item>}
            </Descriptions>
            <Table
              rowKey={(l) => `${l.kind}-${l.doc_id ?? l.family}`} size="small" bordered
              loading={detailLoading} dataSource={current?.lines || []} columns={lineColumns}
              pagination={{ pageSize: 50, showSizeChanger: true }}
            />
          </>
        )}
      </Drawer>

      <Modal
        open={planOpen} width={620} destroyOnClose
        title={editingPlan ? `تعديل بونص ${planFor?.name || ''}` : 'إضافة عميل إلى البوانص'}
        onCancel={() => setPlanOpen(false)} okText="حفظ" cancelText="إلغاء"
        confirmLoading={saving} onOk={() => planForm.submit()}
      >
        <Form form={planForm} layout="vertical" onFinish={savePlan}>
          <Form.Item name="customer_id" label="العميل" rules={[{ required: true, message: 'اختر العميل' }]}>
            <PartyField
              kind="customer" style={{ width: 360 }} disabled={editingPlan}
              options={planFor ? [{ value: planFor.id, label: planFor.name }] : []}
              onPicked={(c) => setPlanFor({ id: c.id, name: c.name })}
            />
          </Form.Item>
          <Space wrap size={16} align="start">
            <Form.Item name="poly_pct" label="نسبة البولي ٪" rules={[{ required: true, message: 'اكتب النسبة' }]}>
              <InputNumber min={0} max={100} step={0.5} style={{ width: 140 }} />
            </Form.Item>
            <Form.Item name="white_pct" label="نسبة الأبيض ٪" rules={[{ required: true, message: 'اكتب النسبة' }]}>
              <InputNumber min={0} max={100} step={0.5} style={{ width: 140 }} />
            </Form.Item>
            <Form.Item name="start_date" label="يُحسب من تاريخ" rules={[{ required: true, message: 'اختر التاريخ' }]}>
              <DatePicker format="YYYY-MM-DD" />
            </Form.Item>
          </Space>
          <Space wrap size={16} align="start">
            <Form.Item name="opening_poly_paid" label="مدفوع سابق بولي">
              <InputNumber style={{ width: 180 }} />
            </Form.Item>
            <Form.Item name="opening_white_paid" label="مدفوع سابق أبيض">
              <InputNumber style={{ width: 180 }} />
            </Form.Item>
            <Form.Item name="active" label="فعّال" valuePropName="checked">
              <Switch />
            </Form.Item>
          </Space>
          <Form.Item name="notes" label="ملاحظات">
            <Input.TextArea rows={2} maxLength={500} />
          </Form.Item>
        </Form>
      </Modal>

      <Modal
        open={payOpen} width={600} destroyOnClose
        title={`صرف بونص ${p?.customer_name || ''}`}
        onCancel={() => setPayOpen(false)} okText="تسجيل" cancelText="إلغاء"
        confirmLoading={saving} onOk={() => payForm.submit()}
      >
        <Form form={payForm} layout="vertical" onFinish={savePayout}>
          <Space wrap size={16} align="start">
            <Form.Item name="family" label="الصنف" rules={[{ required: true }]}>
              <Select style={{ width: 140 }}
                options={[{ value: 'بولي', label: 'بولي' }, { value: 'أبيض', label: 'أبيض' }]}
                onChange={(f: Family) => {
                  if (!p) return;
                  payForm.setFieldValue('amount', dueOf(p, f) || undefined);
                  loadAccounts(p.customer_id, f);
                }} />
            </Form.Item>
            <Form.Item name="amount" label="المبلغ" rules={[{ required: true, message: 'اكتب المبلغ' }]}>
              <InputNumber min={0.01} style={{ width: 180 }} />
            </Form.Item>
            <Form.Item name="discount_date" label="التاريخ" rules={[{ required: true, message: 'اختر التاريخ' }]}>
              <DatePicker format="YYYY-MM-DD" />
            </Form.Item>
          </Space>
          <Form.Item name="discount_account_id" label="حساب البونص"
            rules={[{ required: true, message: 'اختر الحساب' }]}>
            <Select showSearch style={{ width: 360 }} options={accounts}
              filterOption={searchFilter} filterSort={searchRank} />
          </Form.Item>
          <Form.Item noStyle shouldUpdate={(a, b) => a.amount !== b.amount}>
            {() => <TreasuryField treasuries={treasuries} amount={payForm.getFieldValue('amount')} width={360} />}
          </Form.Item>
          <Form.Item name="notes" label="البيان">
            <Input.TextArea rows={2} maxLength={500} />
          </Form.Item>
        </Form>
      </Modal>
    </>
  );
}
