import React, { useEffect, useState } from 'react';
import { usePersistentState } from '../utils/persistentState';
import { createPortal } from 'react-dom';
import { PAGE_SIZE, PAGE_SIZE_OPTIONS } from '../utils/pagination';
import { searchFilter, searchRank, sortByName } from '../utils/arabicSort';
import { Table, Select, Tag, Button, Divider, Empty } from 'antd';
import { InputNumber } from '../components/NumberInput';
import { useFocusedIds, FocusedRowsBanner } from '../components/FocusedRows';
import {
  FileExcelOutlined, ReloadOutlined, BuildOutlined, DatabaseOutlined,
  DeleteOutlined, HourglassOutlined, ShoppingOutlined,
} from '@ant-design/icons';
import { api } from '../api/client';
import { useQueryTab } from '../components/useQueryTab';
import dayjs from 'dayjs';
import type { Dayjs } from 'dayjs';
import { textColumn, numberColumn, dateColumn } from '../components/gridColumns';
import { useTableColumns } from '../components/ColumnSettings';
import DateRangeFilter from '../components/DateRangeFilter';
import StatementFilter, { statementColumn } from '../components/StatementFilter';

import ListPage from '../components/ListPage';
import { useCanSeeStats } from '../components/StatsRow';
import { useAuth } from '../components/AuthProvider';
import { numeralsLocale } from '../utils/money';
import { REPORT_TOPICS, useLiveRefresh } from '../utils/live';
type Period = 'week' | 'month' | 'year';
type Range = [Dayjs | null, Dayjs | null] | null;

const egp = (v: string | number | null | undefined) =>
  Number(v ?? 0).toLocaleString(numeralsLocale(), { minimumFractionDigits: 2, maximumFractionDigits: 2 }) + '';

const qty = (v: string | number | null | undefined) =>
  Number(v ?? 0).toLocaleString(numeralsLocale(), { minimumFractionDigits: 0, maximumFractionDigits: 3 });

const PERIOD_LABEL: Record<Period, string> = { week: 'أسبوعي', month: 'شهري', year: 'سنوي' };

interface Lookup { id: number; name: string; }

const dateParams = (range: Range): Record<string, string> => {
  const p: Record<string, string> = {};
  if (range?.[0]) p.date_from = range[0].format('YYYY-MM-DD');
  if (range?.[1]) p.date_to = range[1].format('YYYY-MM-DD');
  return p;
};

const handleExport = async (reportType: string, extra: Record<string, string> = {}) => {
  try {
    const res = await api.get('/api/v1/reports/export', {
      params: { report_type: reportType, ...extra },
      responseType: 'blob',
    });
    const url = URL.createObjectURL(res.data as Blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = `report_${reportType}.csv`;
    document.body.appendChild(a);
    a.click();
    a.remove();
    URL.revokeObjectURL(url);
  } catch (err) {
    console.error(err);
  }
};

function ExportButton({ type, label, params }: {
  type: string; label: string; params?: Record<string, string>;
}) {
  return (
    <Button
      icon={<FileExcelOutlined />}
      onClick={() => handleExport(type, params)}
      style={{ backgroundColor: '#107c41', borderColor: '#107c41', color: '#fff' }}
    >
      {label}
    </Button>
  );
}

export default function Reports() {
  const [tab, setTab] = useQueryTab('stagnant', 'view');
  const [period, setPeriod] = usePersistentState<Period>('rp:period', 'month');
  const [range, setRange] = usePersistentState<Range>('rp:range', null);
  const [warehouses, setWarehouses] = useState<Lookup[]>([]);
  const [items, setItems] = useState<Lookup[]>([]);

  useEffect(() => {
    api.get('/api/v1/warehouses').then((r) => setWarehouses(r.data)).catch((err) => console.error(err));
    api.get('/api/v1/items').then((r) => setItems(r.data)).catch((err) => console.error(err));
  }, []);

  const [visited, setVisited] = useState<Set<string>>(() => new Set([tab]));
  useEffect(() => {
    setVisited((v) => (v.has(tab) ? v : new Set(v).add(tab)));
  }, [tab]);

  const [filtersSlot, setFiltersSlot] = useState<HTMLElement | null>(null);
  const [actionsSlot, setActionsSlot] = useState<HTMLElement | null>(null);

  const shared = { period, range, warehouses, items };
  const TABS: { key: string; label: string; icon: React.ReactNode; dot?: string;
    render: (slots?: Slots) => React.ReactNode }[] = [
    { key: 'production', label: 'تقرير الانتاج', icon: <BuildOutlined />,
      render: (slots) => <ProductionTab {...shared} slots={slots} /> },
    { key: 'inventory', label: 'المخازن (الأرصدة)', icon: <DatabaseOutlined />,
      render: (slots) => <InventoryTab {...shared} slots={slots} /> },
    { key: 'wastage', label: 'الهوالك', icon: <DeleteOutlined />,
      render: (slots) => <WastageTab {...shared} slots={slots} /> },
    { key: 'stagnant', label: 'الرواكد', icon: <HourglassOutlined />, dot: '#cf1322',
      render: (slots) => <StagnantTab {...shared} slots={slots} /> },
    { key: 'sales', label: 'المبيعات', icon: <ShoppingOutlined />,
      render: (slots) => <SalesTab {...shared} slots={slots} /> },
  ];
  const cur = TABS.find((t) => t.key === tab);

  return (
    <ListPage
      icon={cur?.icon ?? <BuildOutlined />}
      title={cur?.label ?? 'التقارير الشاملة'}
      muted="(التقارير الشاملة)"
      tabs={TABS.map((t) => ({ key: t.key, label: <>{t.icon} {t.label}</>, dot: t.dot }))}
      activeTab={tab}
      onTabChange={setTab}
      actions={(<>
        <span ref={setActionsSlot} className="sl-slot" />
      </>)}
      filters={(<>
        <Select<Period>
          value={period}
          onChange={setPeriod}
          labelRender={({ label }) => <>الفترة: {label}</>}
          options={(Object.keys(PERIOD_LABEL) as Period[]).map((p) => ({ value: p, label: PERIOD_LABEL[p] }))}
        />
        <DateRangeFilter
          className="sl-f-dates"
          value={range as any}
          onChange={(v) => setRange(v as Range)}
        />
        <span ref={setFiltersSlot} style={{ display: 'contents' }} />
      </>)}
    >
      {TABS.filter((t) => visited.has(t.key)).map((t) => (
        <div key={t.key} style={{ display: t.key === tab ? undefined : 'none' }}>
          {t.render(t.key === tab ? { filters: filtersSlot, actions: actionsSlot } : undefined)}
        </div>
      ))}
    </ListPage>
  );
}

interface Slots { filters: HTMLElement | null; actions: HTMLElement | null }

function Slot({ to, children }: { to?: HTMLElement | null; children: React.ReactNode }) {
  return to ? createPortal(children, to) : null;
}

const PAGINATION = {
  defaultPageSize: PAGE_SIZE, showSizeChanger: true, pageSizeOptions: PAGE_SIZE_OPTIONS,
  locale: { items_per_page: '' },
};

interface TabProps {
  period: Period;
  range: Range;
  warehouses: Lookup[];
  items: Lookup[];
  slots?: Slots;
}

interface ProdRow {
  _key?: string;
  document_number: string;
  statement?: string | null;
  product_name: string;
  produced_quantity: string;
  consumed_quantity: string;
  material_cost: string;
  resource_cost: string;
  total_cost: string;
  created_at: string;
}
interface ProdPeriodRow {
  period: string;
  produced_quantity: string;
  consumed_quantity: string;
  total_cost: string;
}

function ProductionTab({ period, range, items, slots }: TabProps) {
  const [productId, setProductId] = usePersistentState<number | undefined>('rp:prod-item', undefined);
  const [statement, setStatement] = usePersistentState('rp:prod-statement', '');
  const [statementOn, setStatementOn] = usePersistentState('rp:prod-statement-on', false);
  const [rows, setRows] = useState<ProdRow[]>([]);
  const [byPeriod, setByPeriod] = useState<ProdPeriodRow[]>([]);
  const [loading, setLoading] = useState(false);

  useLiveRefresh(REPORT_TOPICS, () => { load(); });
  const load = async () => {
    setLoading(true);
    try {
      const params: Record<string, any> = { period, ...dateParams(range) };
      if (productId) params.product_id = productId;
      if (statement) params.statement = statement;
      const res = await api.get('/api/v1/reports/production', { params });
      setStatementOn(!!res.data.statement_supported);
      setRows((res.data.rows || []).map((r: any, i: number) => ({ ...r, _key: String(i) })));
      setByPeriod(res.data.by_period || []);
    } catch (err) { console.error(err); } finally { setLoading(false); }
  };
  useEffect(() => { load(); }, [period, range, productId, statement]);

  const periodCols = [
    { title: 'الفترة', dataIndex: 'period', key: 'period', ...textColumn(byPeriod, (r: any) => r.period) },
    { title: 'المنتَج', dataIndex: 'produced_quantity', key: 'produced_quantity', ...numberColumn<any>((r) => r.produced_quantity), align: 'left' as const, render: qty },
    { title: 'المستهلَك', dataIndex: 'consumed_quantity', key: 'consumed_quantity', ...numberColumn<any>((r) => r.consumed_quantity), align: 'left' as const, render: qty },
    { title: 'إجمالي التكلفة', dataIndex: 'total_cost', key: 'total_cost', ...numberColumn<any>((r) => r.total_cost), align: 'left' as const, render: (v: string) => <strong>{egp(v)}</strong> },
  ];

  const detailCols = [
    { title: 'رقم المستند', dataIndex: 'document_number', key: 'document_number', ...textColumn(rows, (r: any) => r.document_number), render: (c: string) => <Tag color="blue">{c}</Tag> },
    { title: 'المنتج', dataIndex: 'product_name', key: 'product_name', ...textColumn(rows, (r: any) => r.product_name) },
    ...(statementOn ? [statementColumn(rows)] : []),
    { title: 'المنتَج', dataIndex: 'produced_quantity', key: 'produced_quantity', ...numberColumn<any>((r) => r.produced_quantity), align: 'left' as const, render: qty },
    { title: 'المستهلَك', dataIndex: 'consumed_quantity', key: 'consumed_quantity', ...numberColumn<any>((r) => r.consumed_quantity), align: 'left' as const, render: qty },
    { title: 'تكلفة الخامات', dataIndex: 'material_cost', key: 'material_cost', ...numberColumn<any>((r) => r.material_cost), align: 'left' as const, render: egp },
    { title: 'تكلفة الموارد', dataIndex: 'resource_cost', key: 'resource_cost', ...numberColumn<any>((r) => r.resource_cost), align: 'left' as const, render: egp },
    { title: 'إجمالي التكلفة', dataIndex: 'total_cost', key: 'total_cost', ...numberColumn<any>((r) => r.total_cost), align: 'left' as const, render: (v: string) => <strong>{egp(v)}</strong> },
    { title: 'التاريخ', dataIndex: 'created_at', key: 'created_at', ...dateColumn<any>((r) => r.created_at), render: (d: string) => d ? dayjs(d).format('YYYY-MM-DD') : '-' },
  ];

  return (
    <div>
      <Slot to={slots?.filters}>
        <Select
          allowClear showSearch placeholder="كل المنتجات"
          style={{ width: 240 }} value={productId} onChange={setProductId}
          options={items.map((i) => ({ value: i.id, label: i.name }))} filterOption={searchFilter} filterSort={searchRank}/>
        {(statementOn || statement) && (
          <StatementFilter value={statement} onChange={setStatement} style={{ width: 240 }} />
        )}
        <Button type="primary" icon={<ReloadOutlined />} onClick={load} loading={loading}>تطبيق</Button>
      </Slot>

      <Divider orientation="right">ملخص حسب الفترة ({PERIOD_LABEL[period]})</Divider>
      <Table className="sl-table" rowKey={(r) => r.period} size="small" loading={loading} pagination={false}
        dataSource={byPeriod} columns={periodCols}
        locale={{ emptyText: <Empty description="لا توجد بيانات" /> }} />

      <Divider orientation="right">التفاصيل</Divider>
      <Table className="sl-table" size="small" rowKey="_key" loading={loading} pagination={PAGINATION}
        dataSource={rows} columns={detailCols}
        locale={{ emptyText: <Empty description="لا توجد بيانات" /> }} />
    </div>
  );
}

interface InvRow {
  item_name: string;
  warehouse_id: number;
  on_hand: string;
  unit_cost: string;
  value: string;
}

function InventoryTab({ warehouses, items, slots }: TabProps) {
  const canCost = useAuth().can('reports.profit');
  const [warehouseId, setWarehouseId] = usePersistentState<number | undefined>('rp:inv-wh', undefined);
  const [itemId, setItemId] = usePersistentState<number | undefined>('rp:inv-item', undefined);
  const [rows, setRows] = useState<InvRow[]>([]);
  const [loading, setLoading] = useState(false);

  const whName = (id: number) => warehouses.find((w) => w.id === id)?.name ?? `#${id}`;

  useLiveRefresh(REPORT_TOPICS, () => { load(); });
  const load = async () => {
    setLoading(true);
    try {
      const params: Record<string, any> = {};
      if (warehouseId) params.warehouse_id = warehouseId;
      if (itemId) params.item_id = itemId;
      const res = await api.get('/api/v1/reports/inventory', { params });
      setRows((res.data.rows || []).map((r: any, i: number) => ({ ...r, _key: String(i) })));
    } catch (err) { console.error(err); } finally { setLoading(false); }
  };
  useEffect(() => { load(); }, [warehouseId, itemId]);

  const columns = [
    { title: 'الصنف', dataIndex: 'item_name', key: 'item_name', ...textColumn(rows, (r: any) => r.item_name) },
    { title: 'المخزن', dataIndex: 'warehouse_id', key: 'warehouse_id', ...textColumn(rows, (r: any) => whName(r.warehouse_id)), render: (id: number) => <Tag color="geekblue">{whName(id)}</Tag> },
    { title: 'الرصيد', dataIndex: 'on_hand', key: 'on_hand', ...numberColumn<any>((r) => r.on_hand), align: 'left' as const, render: qty },
    ...(canCost ? [
      { title: 'تكلفة الوحدة', dataIndex: 'unit_cost', key: 'unit_cost', ...numberColumn<any>((r) => r.unit_cost), align: 'left' as const, render: egp },
      { title: 'القيمة', dataIndex: 'value', key: 'value', ...numberColumn<any>((r) => r.value), align: 'left' as const, render: (v: string) => <strong>{egp(v)}</strong> },
    ] : []),
  ];

  const inventoryTabCols = useTableColumns('rep-inventory', columns, {
    export: { name: 'المخازن (الأرصدة)', rows },
  });

  return (
    <div>
      <Slot to={slots?.filters}>
        <Select showSearch
          allowClear placeholder="كل المخازن" style={{ width: 200 }} value={warehouseId} onChange={setWarehouseId}
          options={sortByName(warehouses, (w) => w.name).map((w) => ({ value: w.id, label: w.name }))} filterOption={searchFilter} filterSort={searchRank} />
        <Select
          allowClear showSearch placeholder="كل الأصناف"
          style={{ width: 240 }} value={itemId} onChange={setItemId}
          options={items.map((i) => ({ value: i.id, label: i.name }))} filterOption={searchFilter} filterSort={searchRank}/>
        <Button type="primary" icon={<ReloadOutlined />} onClick={load} loading={loading}>تطبيق</Button>
      </Slot>
      <Slot to={slots?.actions}>{inventoryTabCols.control}</Slot>

      <Table className="sl-table" size="small" rowKey="_key" loading={loading} pagination={PAGINATION}
        dataSource={rows} columns={inventoryTabCols.columns}
        summary={canCost ? (data) => {
          const total = data.reduce((s, r) => s + Number(r.value ?? 0), 0);
          return (
            <Table.Summary.Row style={{ background: '#fafafa', fontWeight: 'bold' }}>
              <Table.Summary.Cell index={0} colSpan={4}>إجمالي القيمة</Table.Summary.Cell>
              <Table.Summary.Cell index={4} align="left">{egp(total)}</Table.Summary.Cell>
            </Table.Summary.Row>
          );
        } : undefined}
        locale={{ emptyText: <Empty description="لا توجد بيانات" /> }} />
    </div>
  );
}

interface WasteRow {
  source: 'manufacturing' | 'document';
  statement?: string | null;
  document_number: string;
  item_name: string;
  warehouse_id: number;
  quantity: string;
  cost: string;
  created_at: string;
}

function WastageTab({ range, warehouses, items, slots }: TabProps) {
  const [itemId, setItemId] = usePersistentState<number | undefined>('rp:waste-item', undefined);
  const [warehouseId, setWarehouseId] = usePersistentState<number | undefined>('rp:waste-wh', undefined);
  const [statement, setStatement] = usePersistentState('rp:waste-statement', '');
  const [statementOn, setStatementOn] = usePersistentState('rp:waste-statement-on', false);
  const [rows, setRows] = useState<WasteRow[]>([]);
  const [totalQty, setTotalQty] = useState<string>('0');
  const [totalCost, setTotalCost] = useState<string>('0');
  const [loading, setLoading] = useState(false);

  const whName = (id: number) => warehouses.find((w) => w.id === id)?.name ?? `#${id}`;

  useLiveRefresh(REPORT_TOPICS, () => { load(); });
  const load = async () => {
    setLoading(true);
    try {
      const params: Record<string, any> = { ...dateParams(range) };
      if (itemId) params.item_id = itemId;
      if (warehouseId) params.warehouse_id = warehouseId;
      if (statement) params.statement = statement;
      const res = await api.get('/api/v1/reports/wastage', { params });
      setStatementOn(!!res.data.statement_supported);
      setRows((res.data.rows || []).map((r: any, i: number) => ({ ...r, _key: String(i) })));
      setTotalQty(res.data.total_quantity ?? '0');
      setTotalCost(res.data.total_cost ?? '0');
    } catch (err) { console.error(err); } finally { setLoading(false); }
  };
  useEffect(() => { load(); }, [range, itemId, warehouseId, statement]);

  const columns = [
    { title: 'المصدر', dataIndex: 'source', key: 'source', ...textColumn(rows, (r: any) => r.source), width: 110,
      render: (s: string) => s === 'manufacturing'
        ? <Tag color="orange">تصنيع</Tag>
        : <Tag color="volcano">إذن هالك</Tag> },
    { title: 'رقم المستند', dataIndex: 'document_number', key: 'document_number', ...textColumn(rows, (r: any) => r.document_number), render: (c: string) => <Tag color="blue">{c}</Tag> },
    { title: 'الصنف', dataIndex: 'item_name', key: 'item_name', ...textColumn(rows, (r: any) => r.item_name) },
    { title: 'المخزن', dataIndex: 'warehouse_id', key: 'warehouse_id', ...textColumn(rows, (r: any) => whName(r.warehouse_id)), render: (id: number) => <Tag color="geekblue">{whName(id)}</Tag> },
    ...(statementOn ? [statementColumn(rows)] : []),
    { title: 'الكمية', dataIndex: 'quantity', key: 'quantity', ...numberColumn<any>((r) => r.quantity), align: 'left' as const, render: qty },
    { title: 'التكلفة', dataIndex: 'cost', key: 'cost', ...numberColumn<any>((r) => r.cost), align: 'left' as const, render: (v: string) => <strong>{egp(v)}</strong> },
    { title: 'التاريخ', dataIndex: 'created_at', key: 'created_at', ...dateColumn<any>((r) => r.created_at), render: (d: string) => d ? dayjs(d).format('YYYY-MM-DD') : '-' },
  ];

  const wastageTabCols = useTableColumns('rep-wastage', columns, {
    export: { name: 'الهوالك', rows },
  });

  const canSeeStats = useCanSeeStats();
  const footer = canSeeStats ? (
    <span className="sl-foot">
      <span>إجمالي كمية الهالك: <b className="is-neg">{qty(totalQty)}</b></span>
      <span>إجمالي تكلفة الهالك: <b className="is-neg">{egp(totalCost)}</b></span>
    </span>
  ) : null;

  return (
    <div>
      <Slot to={slots?.filters}>
        <Select
          allowClear showSearch placeholder="كل الأصناف"
          style={{ width: 240 }} value={itemId} onChange={setItemId}
          options={items.map((i) => ({ value: i.id, label: i.name }))} filterOption={searchFilter} filterSort={searchRank}/>
        <Select showSearch
          allowClear placeholder="كل المخازن" style={{ width: 200 }} value={warehouseId} onChange={setWarehouseId}
          options={sortByName(warehouses, (w) => w.name).map((w) => ({ value: w.id, label: w.name }))} filterOption={searchFilter} filterSort={searchRank} />
        {(statementOn || statement) && (
          <StatementFilter value={statement} onChange={setStatement} style={{ width: 240 }} />
        )}
        <Button type="primary" icon={<ReloadOutlined />} onClick={load} loading={loading}>تطبيق</Button>
      </Slot>

      <Slot to={slots?.actions}>{wastageTabCols.control}</Slot>

      <Table className="sl-table" size="small" rowKey="_key" loading={loading}
        pagination={{ ...PAGINATION, showTotal: () => footer }}
        dataSource={rows} columns={wastageTabCols.columns}
        locale={{ emptyText: <Empty description="لا توجد بيانات" /> }} />
    </div>
  );
}

interface StagnantRow {
  item_name: string;
  warehouse_id: number;
  on_hand: string;
  last_out_date: string | null;
  value: string;
  category?: string | null;
  purchase_price?: string;
  sale_price?: string | null;
  discount_pct?: string | null;
}

function StagnantTab({ warehouses, slots }: TabProps) {
  const canCost = useAuth().can('reports.profit');
  const [days, setDays] = usePersistentState<number>('rp:stagnant-days', 90);
  const [warehouseId, setWarehouseId] = usePersistentState<number | undefined>('rp:stagnant-wh', undefined);
  const [rows, setRows] = useState<StagnantRow[]>([]);
  const [asOf, setAsOf] = useState<string>('');
  const [loading, setLoading] = useState(false);

  const whName = (id: number) => warehouses.find((w) => w.id === id)?.name ?? `#${id}`;

  useLiveRefresh(REPORT_TOPICS, () => { load(); });
  const load = async () => {
    setLoading(true);
    try {
      const params: Record<string, any> = { days };
      if (warehouseId) params.warehouse_id = warehouseId;
      const res = await api.get('/api/v1/reports/stagnant', { params });
      setRows((res.data.rows || []).map((r: any, i: number) => ({ ...r, _key: String(i) })));
      setAsOf(res.data.as_of || '');
    } catch (err) { console.error(err); } finally { setLoading(false); }
  };
  useEffect(() => { load(); }, [days, warehouseId]);

  const columns = [
    { title: 'الصنف', dataIndex: 'item_name', key: 'item_name', ...textColumn(rows, (r: any) => r.item_name) },
    { title: 'الفئة', dataIndex: 'category', key: 'category', ...textColumn(rows, (r: any) => r.category), render: (v: string | null) => v || '' },
    { title: 'المخزن', dataIndex: 'warehouse_id', key: 'warehouse_id', ...textColumn(rows, (r: any) => whName(r.warehouse_id)), render: (id: number) => <Tag color="geekblue">{whName(id)}</Tag> },
    { title: 'الرصيد', dataIndex: 'on_hand', key: 'on_hand', ...numberColumn<any>((r) => r.on_hand), align: 'left' as const, render: qty },
    { title: 'آخر صرف', dataIndex: 'last_out_date', key: 'last_out_date', ...dateColumn<any>((r) => r.last_out_date),
      render: (d: string | null) => d
        ? dayjs(d).format('YYYY-MM-DD')
        : <Tag color="red">لم يتحرك مطلقاً</Tag> },
    ...(canCost ? [{ title: 'سعر الشراء', dataIndex: 'purchase_price', key: 'purchase_price', ...numberColumn<any>((r) => r.purchase_price), align: 'left' as const, total: false, render: (v: string) => egp(v) } as any] : []),
    { title: 'سعر البيع', dataIndex: 'sale_price', key: 'sale_price', ...numberColumn<any>((r) => r.sale_price), align: 'left' as const, total: false, render: (v: string | null) => (v == null ? '' : egp(v)) } as any,
    { title: 'الخصم ٪', dataIndex: 'discount_pct', key: 'discount_pct', ...numberColumn<any>((r) => r.discount_pct), align: 'left' as const, total: false, render: (v: string | null) => (v == null || Number(v) === 0 ? '' : `${Number(v)}٪`) } as any,
    ...(canCost ? [{ title: 'القيمة', dataIndex: 'value', key: 'value', ...numberColumn<any>((r) => r.value), align: 'left' as const, render: (v: string) => <strong>{egp(v)}</strong> }] : []),
  ];

  const focus = useFocusedIds();
  const shownRows = focus.filter(rows, (r: any) => r.item_id);

  const stagnantTabCols = useTableColumns('rep-stagnant', columns, {
    export: { name: 'الرواكد', rows },
  });

  return (
    <div>
      <Slot to={slots?.filters}>
        <span style={{ display: 'inline-flex', alignItems: 'center', gap: 6 }}>
          <span>عدد الأيام دون حركة:</span>
          <InputNumber min={1} value={days} onChange={(v) => setDays(v || 90)} style={{ width: 120 }} />
        </span>
        <Select showSearch
          allowClear placeholder="كل المخازن" style={{ width: 200 }} value={warehouseId} onChange={setWarehouseId}
          options={sortByName(warehouses, (w) => w.name).map((w) => ({ value: w.id, label: w.name }))} filterOption={searchFilter} filterSort={searchRank} />
        <Button type="primary" danger icon={<ReloadOutlined />} onClick={load} loading={loading}>تطبيق</Button>
        {asOf && <Tag color="default">حتى تاريخ: {dayjs(asOf).format('YYYY-MM-DD')}</Tag>}
      </Slot>
      <Slot to={slots?.actions}>{stagnantTabCols.control}</Slot>

      <FocusedRowsBanner focus={focus} total={rows.length} noun="صنف"
                         shown={shownRows.length} />
      <Table className="sl-table" size="small" rowKey="_key" loading={loading} pagination={PAGINATION}
        dataSource={shownRows} columns={stagnantTabCols.columns}
        rowClassName={(r) => (r.last_out_date === null ? 'stagnant-never-moved' : '')}
        onRow={(r) => (r.last_out_date === null ? { style: { background: '#fff1f0' } } : {})}
        summary={canCost ? (data) => {
          const total = data.reduce((s, r) => s + Number(r.value ?? 0), 0);
          return (
            <Table.Summary.Row style={{ background: '#fafafa', fontWeight: 'bold' }}>
              <Table.Summary.Cell index={0} colSpan={4}>إجمالي قيمة الرواكد</Table.Summary.Cell>
              <Table.Summary.Cell index={4} align="left">{egp(total)}</Table.Summary.Cell>
            </Table.Summary.Row>
          );
        } : undefined}
        locale={{ emptyText: <Empty description="لا توجد رواكد" /> }} />
    </div>
  );
}

interface SalesRow {
  document_number: string;
  customer_id: number | null;
  customer_name?: string | null;
  statement?: string | null;
  gross: string;
  net: string;
  created_at: string;
}
interface SalesPeriodRow {
  period: string;
  gross: string;
  invoices?: string;
  returns?: string;
  net: string;
}

function SalesTab({ period, range, slots }: TabProps) {
  const [statement, setStatement] = usePersistentState('rp:sales-statement', '');
  const [rows, setRows] = useState<SalesRow[]>([]);
  const [byPeriod, setByPeriod] = useState<SalesPeriodRow[]>([]);
  const [grossTotal, setGrossTotal] = useState<string>('0');
  const [netTotal, setNetTotal] = useState<string>('0');
  const [invoicesTotal, setInvoicesTotal] = useState<string>('0');
  const [returnsTotal, setReturnsTotal] = useState<string>('0');
  const [loading, setLoading] = useState(false);

  useLiveRefresh(REPORT_TOPICS, () => { load(); });
  const load = async () => {
    setLoading(true);
    try {
      const params: Record<string, any> = { period, ...dateParams(range) };
      if (statement) params.statement = statement;
      const res = await api.get('/api/v1/reports/sales', { params });
      setInvoicesTotal(res.data.invoices_total ?? '0');
      setReturnsTotal(res.data.returns_total ?? '0');
      setRows((res.data.rows || []).map((r: any, i: number) => ({ ...r, _key: String(i) })));
      setByPeriod(res.data.by_period || []);
      setGrossTotal(res.data.gross_total ?? '0');
      setNetTotal(res.data.net_total ?? '0');
    } catch (err) { console.error(err); } finally { setLoading(false); }
  };
  useEffect(() => { load(); }, [period, range, statement]);

  const canSeeStats = useCanSeeStats();
  const footer = canSeeStats ? (
    <span className="sl-foot">
      <span>إجمالي المبيعات: <b>{egp(grossTotal)}</b></span>
      <span>صافي الفواتير: <b>{egp(invoicesTotal)}</b></span>
      <span>المرتجعات: <b>{egp(returnsTotal)}</b></span>
      <span>صافي المبيعات: <b className="is-pos">{egp(netTotal)}</b></span>
    </span>
  ) : null;

  const periodCols = [
    { title: 'الفترة', dataIndex: 'period', key: 'period', ...textColumn(byPeriod, (r: any) => r.period) },
    { title: 'الإجمالي', dataIndex: 'gross', key: 'gross', ...numberColumn<any>((r) => r.gross), align: 'left' as const, render: egp },
    { title: 'صافي الفواتير', dataIndex: 'invoices', key: 'invoices', ...numberColumn<any>((r) => r.invoices), align: 'left' as const, render: egp },
    { title: 'المرتجعات', dataIndex: 'returns', key: 'returns', ...numberColumn<any>((r) => r.returns), align: 'left' as const, render: egp },
    { title: 'صافي المبيعات', dataIndex: 'net', key: 'net', ...numberColumn<any>((r) => r.net), align: 'left' as const, render: (v: string) => <strong>{egp(v)}</strong> },
  ];

  const detailCols = [
    { title: 'رقم المستند', dataIndex: 'document_number', key: 'document_number', ...textColumn(rows, (r: any) => r.document_number), render: (c: string) => <Tag color="blue">{c}</Tag> },
    { title: 'العميل', dataIndex: 'customer_name', key: 'customer_name', ...textColumn(rows, (r: any) => r.customer_name), render: (v: string | null) => v || '-' },
    statementColumn(rows),
    { title: 'الإجمالي', dataIndex: 'gross', key: 'gross', ...numberColumn<any>((r) => r.gross), align: 'left' as const, render: egp },
    { title: 'الصافي', dataIndex: 'net', key: 'net', ...numberColumn<any>((r) => r.net), align: 'left' as const, render: (v: string) => <strong>{egp(v)}</strong> },
    { title: 'التاريخ', dataIndex: 'created_at', key: 'created_at', ...dateColumn<any>((r) => r.created_at), render: (d: string) => d ? dayjs(d).format('YYYY-MM-DD') : '-' },
  ];

  return (
    <div>
      <Slot to={slots?.filters}>
        <StatementFilter value={statement} onChange={setStatement} style={{ width: 240 }} />
        <Button type="primary" icon={<ReloadOutlined />} onClick={load} loading={loading}>تطبيق</Button>
      </Slot>
      <Slot to={slots?.actions}>
        <ExportButton type="sales" label="تصدير CSV"
          params={{ ...dateParams(range), ...(statement ? { statement } : {}) }} />
      </Slot>

      <Divider orientation="right">ملخص حسب الفترة ({PERIOD_LABEL[period]})</Divider>
      <Table className="sl-table" rowKey={(r) => r.period} size="small" loading={loading} pagination={false}
        dataSource={byPeriod} columns={periodCols}
        locale={{ emptyText: <Empty description="لا توجد بيانات" /> }} />

      <Divider orientation="right">التفاصيل</Divider>
      <Table className="sl-table" size="small" rowKey={(r) => r.document_number} loading={loading}
        pagination={{ ...PAGINATION, showTotal: () => footer }}
        dataSource={rows} columns={detailCols}
        locale={{ emptyText: <Empty description="لا توجد بيانات" /> }} />
    </div>
  );
}
