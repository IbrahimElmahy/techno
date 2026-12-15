import React, { useCallback, useEffect, useMemo, useState } from 'react';
import {
  Button, DatePicker, Form, Input, InputNumber, Modal, Popconfirm, Select, Space, Table, Tag, message,
} from 'antd';
import { DeleteOutlined, GiftOutlined, PlusOutlined, ReloadOutlined } from '@ant-design/icons';
import dayjs, { Dayjs } from 'dayjs';
import { api } from '../api/client';
import ListPage from '../components/ListPage';
import DateRangeFilter from '../components/DateRangeFilter';
import { PAGE_SIZE } from '../utils/pagination';
import { searchFilter, searchRank } from '../utils/arabicSort';

interface GiftDoc {
  id: number;
  document_number: string;
  issue_date: string;
  warehouse: string | null;
  technician_customer_id: number;
  technician: string | null;
  points: string;
  notes: string | null;
  cancelled: boolean;
  lines: { item_id: number; item: string | null; quantity: string }[];
}

interface StockRow { item_id: number; name: string; on_hand: string }
interface Line { key: number; item_id?: number; quantity: number }

const errText = (e: any, fallback: string) => e?.response?.data?.detail?.message || fallback;

export default function GiftIssues() {
  const [range, setRange] = useState<[Dayjs, Dayjs] | null>(() => [dayjs().startOf('year'), dayjs()]);
  const [techFilter, setTechFilter] = useState<number | undefined>();
  const [rows, setRows] = useState<GiftDoc[]>([]);
  const [loading, setLoading] = useState(false);
  const [open, setOpen] = useState(false);
  const [saving, setSaving] = useState(false);
  const [warehouses, setWarehouses] = useState<{ id: number; name: string }[]>([]);
  const [techs, setTechs] = useState<{ id: number; name: string }[]>([]);
  const [stock, setStock] = useState<StockRow[]>([]);
  const [lines, setLines] = useState<Line[]>([{ key: 1, quantity: 1 }]);
  const [form] = Form.useForm();
  const warehouseId: number | undefined = Form.useWatch('warehouse_id', form);

  const load = useCallback(() => {
    setLoading(true);
    const params: Record<string, string | number> = {};
    if (range) {
      params.date_from = range[0].format('YYYY-MM-DD');
      params.date_to = range[1].format('YYYY-MM-DD');
    }
    if (techFilter) params.technician_customer_id = techFilter;
    api.get<GiftDoc[]>('/api/v1/gift-issues', { params })
      .then((r) => setRows(r.data || []))
      .catch((e) => message.error(errText(e, 'تعذر تحميل أذون الهدايا')))
      .finally(() => setLoading(false));
  }, [range, techFilter]);

  useEffect(() => { load(); }, [load]);

  useEffect(() => {
    api.get('/api/v1/warehouses')
      .then((r) => setWarehouses((r.data || []).filter((w: any) => w.active !== false)))
      .catch(() => setWarehouses([]));
    api.get('/api/v1/customers', { params: { customer_type: 'plumber', active: true } })
      .then((r) => setTechs((r.data?.items ?? r.data ?? []).map((c: any) => ({ id: c.id, name: c.name }))))
      .catch(() => setTechs([]));
  }, []);

  useEffect(() => {
    if (!warehouseId) { setStock([]); return; }
    api.get<StockRow[]>('/api/v1/stock/by-location', {
      params: { location_kind: 'warehouse', location_id: warehouseId, only_available: true },
    }).then((r) => setStock(r.data || [])).catch(() => setStock([]));
  }, [warehouseId]);

  const stockOptions = useMemo(() => stock.map((s) => ({
    value: s.item_id, label: `${s.name} (${Number(s.on_hand)})`,
  })), [stock]);

  const startNew = () => {
    form.resetFields();
    form.setFieldsValue({ issue_date: dayjs() });
    setLines([{ key: Date.now(), quantity: 1 }]);
    setOpen(true);
  };

  const save = async () => {
    const v = await form.validateFields();
    const filled = lines.filter((l) => l.item_id && l.quantity > 0);
    if (!filled.length) { message.warning('اختر الهدية من المخزن'); return; }
    setSaving(true);
    try {
      await api.post('/api/v1/gift-issues', {
        issue_date: v.issue_date.format('YYYY-MM-DD'),
        warehouse_id: v.warehouse_id,
        technician_customer_id: v.technician_customer_id,
        points: v.points,
        notes: v.notes || null,
        lines: filled.map((l) => ({ item_id: l.item_id, quantity: l.quantity })),
      });
      message.success('تم حفظ إذن صرف الهدايا');
      setOpen(false);
      load();
    } catch (e) {
      message.error(errText(e, 'تعذر حفظ الإذن'));
    } finally {
      setSaving(false);
    }
  };

  const cancel = async (id: number) => {
    try {
      await api.post(`/api/v1/gift-issues/${id}/cancel`);
      message.success('تم إلغاء الإذن وإرجاع الهدية للمخزن');
      load();
    } catch (e) {
      message.error(errText(e, 'تعذر إلغاء الإذن'));
    }
  };

  const techOptions = useMemo(() => techs.map((t) => ({ value: t.id, label: t.name })), [techs]);

  const columns = [
    { title: 'رقم الإذن', dataIndex: 'document_number', key: 'document_number', width: 120,
      render: (v: string, r: GiftDoc) => (r.cancelled ? <Tag>{v} — ملغي</Tag> : <Tag color="blue">{v}</Tag>) },
    { title: 'التاريخ', dataIndex: 'issue_date', key: 'issue_date', width: 110 },
    { title: 'الفني', dataIndex: 'technician', key: 'technician' },
    { title: 'الهدايا', key: 'lines',
      render: (_: unknown, r: GiftDoc) => r.lines.map((l) => `${l.item ?? ''} (${Number(l.quantity)})`).join(' · ') },
    { title: 'المخزن', dataIndex: 'warehouse', key: 'warehouse', width: 150 },
    { title: 'النقاط', dataIndex: 'points', key: 'points', width: 110, align: 'left' as const,
      render: (v: string, r: GiftDoc) => (r.cancelled ? <s>{Number(v)}</s> : <b>{Number(v)}</b>) },
    { title: 'ملاحظات', dataIndex: 'notes', key: 'notes', render: (v: string | null) => v || '-' },
    { title: '', key: 'actions', width: 60,
      render: (_: unknown, r: GiftDoc) => (r.cancelled ? null : (
        <Popconfirm title="إلغاء الإذن وإرجاع الهدية للمخزن؟" okText="إلغاء الإذن" cancelText="رجوع"
          onConfirm={() => cancel(r.id)}>
          <Button type="text" danger icon={<DeleteOutlined />} />
        </Popconfirm>)) },
  ];

  const live = rows.filter((r) => !r.cancelled);
  const totalPoints = live.reduce((s, r) => s + Number(r.points || 0), 0);

  return (
    <ListPage
      icon={<GiftOutlined />}
      title="إذن صرف هدايا"
      actions={(<>
        <Button type="primary" icon={<PlusOutlined />} onClick={startNew}>إذن جديد</Button>
        <Button icon={<ReloadOutlined />} onClick={load}>تحديث</Button>
      </>)}
      filters={(<>
        <Select allowClear showSearch placeholder="كل الفنيين" style={{ minWidth: 220 }}
          value={techFilter} onChange={setTechFilter} options={techOptions}
          filterOption={searchFilter} filterSort={searchRank} />
        <DateRangeFilter value={range} onChange={setRange} />
      </>)}
    >
      <Table
        className="sl-table" size="small" rowKey="id" loading={loading}
        dataSource={rows} columns={columns} summary={() => null}
        pagination={{
          defaultPageSize: PAGE_SIZE, showSizeChanger: true,
          showTotal: () => (
            <span className="sl-foot">
              <span>الأذون: <b>{live.length}</b></span>
              <span>النقاط المنصرفة: <b>{totalPoints}</b></span>
            </span>),
        }}
        locale={{ emptyText: 'لا توجد أذون في هذه الفترة' }}
      />

      <Modal open={open} title="إذن صرف هدايا" onCancel={() => setOpen(false)} onOk={save}
        okText="حفظ" cancelText="إغلاق" confirmLoading={saving} width={720} destroyOnClose>
        <Form form={form} layout="vertical">
          <Space size={12} wrap style={{ width: '100%' }}>
            <Form.Item name="issue_date" label="التاريخ" rules={[{ required: true, message: 'التاريخ مطلوب' }]}>
              <DatePicker format="YYYY-MM-DD" />
            </Form.Item>
            <Form.Item name="warehouse_id" label="المخزن" rules={[{ required: true, message: 'اختر المخزن' }]}>
              <Select showSearch style={{ minWidth: 220 }} placeholder="مخزن الهدايا"
                options={warehouses.map((w) => ({ value: w.id, label: w.name }))}
                filterOption={searchFilter}
                onChange={() => setLines([{ key: Date.now(), quantity: 1 }])} />
            </Form.Item>
            <Form.Item name="technician_customer_id" label="الفني" rules={[{ required: true, message: 'اختر الفني' }]}>
              <Select showSearch style={{ minWidth: 240 }} placeholder="الفني"
                options={techOptions} filterOption={searchFilter} filterSort={searchRank} />
            </Form.Item>
            <Form.Item name="points" label="نقاط الهدية" rules={[{ required: true, message: 'أدخل عدد النقاط' }]}>
              <InputNumber min={0.001} style={{ width: 140 }} />
            </Form.Item>
          </Space>

          <Table
            size="small" pagination={false} rowKey="key" dataSource={lines}
            columns={[
              { title: 'الهدية', key: 'item',
                render: (_: unknown, l: Line) => (
                  <Select showSearch style={{ width: '100%' }} value={l.item_id}
                    placeholder={warehouseId ? 'اختر الهدية' : 'اختر المخزن أولاً'}
                    disabled={!warehouseId} options={stockOptions} filterOption={searchFilter}
                    onChange={(v) => setLines((p) => p.map((x) => (x.key === l.key ? { ...x, item_id: v } : x)))} />) },
              { title: 'الكمية', key: 'qty', width: 120,
                render: (_: unknown, l: Line) => (
                  <InputNumber min={0.001} value={l.quantity} style={{ width: '100%' }}
                    onChange={(v) => setLines((p) => p.map((x) => (x.key === l.key ? { ...x, quantity: Number(v || 0) } : x)))} />) },
              { title: '', key: 'del', width: 50,
                render: (_: unknown, l: Line) => (lines.length > 1 ? (
                  <Button type="text" danger icon={<DeleteOutlined />}
                    onClick={() => setLines((p) => p.filter((x) => x.key !== l.key))} />) : null) },
            ]}
          />
          <Button type="dashed" icon={<PlusOutlined />} style={{ marginTop: 8 }}
            onClick={() => setLines((p) => [...p, { key: Date.now(), quantity: 1 }])}>هدية أخرى</Button>

          <Form.Item name="notes" label="ملاحظات" style={{ marginTop: 12 }}>
            <Input.TextArea rows={2} maxLength={500} />
          </Form.Item>
        </Form>
      </Modal>
    </ListPage>
  );
}
