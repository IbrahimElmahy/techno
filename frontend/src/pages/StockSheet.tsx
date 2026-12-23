import React, { useEffect, useMemo, useRef, useState } from 'react';
import { PAGE_SIZE, PAGE_SIZE_OPTIONS } from '../utils/pagination';
import { Badge, Button, Drawer, Input, Popconfirm as ConfirmPop, Select, Space, Tag, message } from 'antd';
import { FilterTable as Table } from '../components/FilterTable';
import dayjs, { Dayjs } from 'dayjs';
import { InputNumber } from '../components/NumberInput';
import {
  ClearOutlined, ContainerOutlined, DeleteOutlined, DownloadOutlined, EditOutlined, HistoryOutlined, PlusOutlined,
  PrinterOutlined, ReloadOutlined, SaveOutlined, SearchOutlined,
} from '@ant-design/icons';
import ListPage from '../components/ListPage';
import DateRangeFilter from '../components/DateRangeFilter';
import { useSearchParams } from 'react-router-dom';
import { api } from '../api/client';
import { useListFilter } from '../components/ListToolbar';
import ColumnSettings, { useHiddenColumns } from '../components/ColumnSettings';
import ExportExcelButton from '../components/ExportExcelButton';
import { textColumn, numberColumn, choiceColumn } from '../components/gridColumns';
import MovementHistoryLog from '../components/MovementHistoryLog';
import { useScreenShortcuts, useTableKeyboard } from '../components/keyboard';
import { exportCsv as writeCsv, type CsvColumn } from '../utils/exportCsv';
import { printReport, type PrintColumn } from '../print/reportSheet';
import {
  LOG_LIMIT, exportItemsWithLogs, fetchLog, plainQty, printItemsWithLogs,
} from '../print/itemLogSheet';
import { qty, money, numeralsLocale } from '../utils/money';
import { STOCK_TOPICS, useLiveRefresh } from '../utils/live';

interface SheetRow {
  item_id: number;
  code: string | null;
  name: string;
  category: string | null;
  unit_of_measure: string | null;
  location_kind: string;
  location_id: number;
  location: string;
  quantity: string;
  unit_cost: string;
  value: string;
}

interface TotalRow {
  item_id: number;
  code: string | null;
  name: string;
  category: string | null;
  unit_of_measure: string | null;
  quantity: number;
  value: number;
  locations: number;
}

const METHOD_LABELS: Record<string, string> = {
  average: 'المتوسط المرجح',
  last_purchase: 'آخر سعر شراء',
};

const TITLES: Record<string, string> = {
  count: 'جرد المخازن',
  general: 'جرد عام المخازن',
};

export default function StockSheet() {
  const [search] = useSearchParams();
  const view = search.get('view') === 'general' ? 'general' : 'count';
  const general = view === 'general';

  const [rows, setRows] = useState<SheetRow[]>([]);
  const [loading, setLoading] = useState(false);
  const [costingMethod, setCostingMethod] = useState<string | null>(null);
  const [openRows, setOpenRows] = useState<React.Key[]>([]);
  const [logFrom, setLogFrom] = useState<Dayjs | null>(null);
  const [logTo, setLogTo] = useState<Dayjs | null>(null);

  const load = async (opts?: { silent?: boolean }) => {
    const silent = !!opts?.silent;
    if (!silent) setLoading(true);
    try {
      const res = await api.get('/api/v1/reports/stock-as-of', {
        params: logTo ? { date_to: logTo.format('YYYY-MM-DD') } : undefined,
      });
      setRows(res.data?.rows || []);
      setCostingMethod(res.data?.costing_method ?? null);
    } catch {
      if (!silent) message.error('تعذر تحميل الجرد');
    } finally { if (!silent) setLoading(false); }
  };

  useEffect(() => { load(); }, [logTo?.format('YYYY-MM-DD')]);
  useLiveRefresh(STOCK_TOPICS, () => load({ silent: true }));

  const [locSel, setLocSel] = useState<string[]>([]);
  const [catSel, setCatSel] = useState<string[]>([]);
  const locOptions = useMemo(() => [...new Set(rows.map((r) => r.location).filter(Boolean))]
    .sort((a, b) => a.localeCompare(b, 'ar')).map((v) => ({ value: v, label: v })), [rows]);
  const catOptions = useMemo(() => [...new Set(rows.map((r) => r.category || '').filter(Boolean))]
    .sort((a, b) => a.localeCompare(b, 'ar')).map((v) => ({ value: v, label: v })), [rows]);
  const picks = useMemo(() => rows.filter((r) => (!locSel.length || locSel.includes(r.location))
    && (!catSel.length || catSel.includes(r.category || ''))), [rows, locSel, catSel]);

  const totals = useMemo<TotalRow[]>(() => {
    const byItem = new Map<number, TotalRow>();
    picks.forEach((r) => {
      const found = byItem.get(r.item_id);
      if (found) {
        found.quantity += Number(r.quantity || 0);
        found.value += Number(r.value || 0);
        found.locations += 1;
        return;
      }
      byItem.set(r.item_id, {
        item_id: r.item_id, code: r.code, name: r.name, category: r.category,
        unit_of_measure: r.unit_of_measure,
        quantity: Number(r.quantity || 0), value: Number(r.value || 0), locations: 1,
      });
    });
    return [...byItem.values()].sort((a, b) => a.name.localeCompare(b.name, 'ar'));
  }, [picks]);

  const source: any[] = general ? totals : picks;

  const filter = useListFilter<any>(source, {
    search: (r) => [r.code, r.name, r.category, r.location],
  });

  const shown = filter.filtered;
  const sumQty = shown.reduce((t, r) => t + Number(r.quantity || 0), 0);
  const sumValue = shown.reduce((t, r) => t + Number(r.value || 0), 0);

  const rowKey = (r: any) => (general
    ? `i${r.item_id}` : `${r.item_id}-${r.location_kind}-${r.location_id}`);

  const [actual, setActual] = useState<Record<string, number | null>>({});

  const diffOf = (r: any): number | null => {
    const a = actual[rowKey(r)];
    if (a === null || a === undefined) return null;
    return Number(Number(r.quantity || 0) - a);
  };

  const [savedCounts, setSavedCounts] = useState<any[]>([]);
  const [editing, setEditing] = useState<{
    id: number; document_number: string; count_date: string; warehouses: string;
  } | null>(null);
  const [saving, setSaving] = useState(false);
  const [logOpen, setLogOpen] = useState(false);

  const loadCounts = async () => {
    try {
      const res = await api.get('/api/v1/stock-counts', { params: { source: 'sheet' } });
      setSavedCounts(res.data || []);
    } catch { setSavedCounts([]); }
  };

  useEffect(() => { if (!general) loadCounts(); }, [general]);

  const saveCount = async () => {
    const lines = rows
      .filter((r) => r.location_kind === 'warehouse')
      .map((r) => ({ r, a: actual[rowKey(r)] }))
      .filter(({ a }) => a !== null && a !== undefined)
      .map(({ r, a }) => ({
        item_id: r.item_id, warehouse_id: r.location_id,
        book_quantity: Number(r.quantity || 0), counted_quantity: a,
      }));
    if (!lines.length) { message.info('لا توجد كميات معدودة للحفظ'); return; }
    const names = [...new Set(rows
      .filter((r) => r.location_kind === 'warehouse' && actual[rowKey(r)] != null)
      .map((r) => r.location))].join('، ');
    setSaving(true);
    try {
      const res = await api.post('/api/v1/stock-counts/sheet', {
        count_id: editing?.id ?? null,
        count_date: (logTo ?? dayjs()).format('YYYY-MM-DD'),
        lines,
      });
      setEditing({ id: res.data.id, document_number: res.data.document_number,
        count_date: res.data.count_date, warehouses: names });
      message.success(`تم حفظ الجرد ${res.data.document_number}`);
      loadCounts();
    } catch (err: any) {
      message.error(err?.response?.data?.detail?.message || 'تعذر حفظ الجرد');
    } finally { setSaving(false); }
  };

  const openCount = async (c: any) => {
    try {
      const res = await api.get(`/api/v1/stock-counts/${c.id}`);
      const day = dayjs(res.data.count_date);
      setLogFrom(day);
      setLogTo(day);
      const next: Record<string, number | null> = {};
      (res.data.lines || []).forEach((ln: any) => {
        if (ln.counted_quantity !== null && ln.counted_quantity !== undefined) {
          next[`${ln.item_id}-warehouse-${ln.warehouse_id}`] = Number(ln.counted_quantity);
        }
      });
      setActual(next);
      const names: string[] = [...new Set<string>((res.data.lines || []).map((ln: any) => ln.warehouse_name))];
      filter.setQuery('');
      setColFilters({ location: names });
      setEditing({ id: res.data.id, document_number: res.data.document_number,
        count_date: res.data.count_date, warehouses: names.join('، ') });
      setLogOpen(false);
    } catch (err: any) {
      message.error(err?.response?.data?.detail?.message || 'تعذر فتح الجرد');
    }
  };

  const deleteCount = async (c: any) => {
    try {
      await api.delete(`/api/v1/stock-counts/${c.id}`);
      if (editing?.id === c.id) { setEditing(null); setActual({}); }
      message.success(`تم حذف الجرد ${c.document_number}`);
      loadCounts();
    } catch (err: any) {
      message.error(err?.response?.data?.detail?.message || 'تعذر حذف الجرد');
    }
  };

  const newCount = () => { setEditing(null); setActual({}); };

  const toggleRow = (key: React.Key) =>
    setOpenRows((prev) => (prev.includes(key)
      ? prev.filter((k) => k !== key) : [...prev, key]));

  const openHistory = (r: any) => toggleRow(rowKey(r));

  const [picked, setPicked] = useState<React.Key[]>([]);

  const historyTarget = (r: any) => ({
    dateFrom: logFrom ? logFrom.format('YYYY-MM-DD') : null,
    dateTo: logTo ? logTo.format('YYYY-MM-DD') : null,
    itemId: r.item_id, itemName: r.name,
    locationKind: general ? null : r.location_kind,
    locationId: general ? null : r.location_id,
  });

  const columns = [
    { title: 'الصنف', dataIndex: 'name', key: 'name', ellipsis: true,
      ...textColumn(source, (r: any) => r.name),
      render: (v: string) => <b>{v}</b> },
    { title: 'الفئة', dataIndex: 'category', key: 'category', width: 160,
      ...textColumn(source, (r: any) => r.category),
      render: (v: string | null) => v || <span style={{ color: '#8c8c8c' }}>بدون فئة</span> },
    { title: 'الوحدة', dataIndex: 'unit_of_measure', key: 'unit', width: 100,
      ...textColumn(source, (r: any) => r.unit_of_measure),
      render: (v: string | null) => v || '-' },
    ...(general ? [{
      title: 'موجود في', dataIndex: 'locations', key: 'locations', width: 120,
      ...numberColumn((r: any) => r.locations),
      render: (v: number) => <span>{v} مخزن</span>,
    }] : [{
      title: 'الموقع', dataIndex: 'location', key: 'location', width: 190,
      ...textColumn(source, (r: any) => r.location),
    }]),
    { title: 'الكمية', dataIndex: 'quantity', key: 'quantity', width: 130, align: 'left' as const,
      ...numberColumn((r: any) => r.quantity),
      render: (v: any) => <b>{qty(v)}</b> },
    { title: 'العدد الفعلي', key: 'actual', align: 'left' as const, width: 140,
      ...numberColumn<any>((r) => actual[rowKey(r)]),
      render: (_: any, r: any) => (
        <InputNumber
          size="small" min={0} placeholder="—" style={{ width: '100%' }}
          data-grid-col="actual" keyboard={false}
          value={actual[rowKey(r)] ?? null}
          onChange={(v: any) => setActual((p) => ({ ...p, [rowKey(r)]: v as number | null }))}
        />
      ) },
    { title: 'الفرق', key: 'diff', align: 'left' as const, width: 130,
      ...choiceColumn<any>(
        [{ text: 'عجز', value: 'short' },
         { text: 'زيادة', value: 'over' },
         { text: 'مطابق', value: 'match' },
         { text: 'لم يُعدّ بعد', value: 'none' }],
        (r: any, v: string) => {
          const d = diffOf(r);
          if (v === 'none') return d === null;
          if (d === null) return false;
          if (v === 'match') return d === 0;
          return v === 'short' ? d > 0 : d < 0;
        }),
      render: (_: any, r: any) => {
        const d = diffOf(r);
        if (d === null) return <span style={{ color: '#8c8c8c' }}>—</span>;
        if (d === 0) return <Tag color="green">مطابق</Tag>;
        return (
          <a onClick={(e) => { e.stopPropagation(); openHistory(r); }}>
            <b style={{ color: d > 0 ? '#cf1322' : '#6AB42D' }}>
              {d > 0 ? `عجز ${qty(d)}` : `زيادة ${qty(Math.abs(d))}`}
            </b>
          </a>
        );
      } },
  ];

  const cols = useHiddenColumns(`stock-sheet-${view}`, []);
  const visibleColumns = cols.apply(columns);

  const kb = useTableKeyboard<any>({
    rows: shown, rowKey,
    onOpen: openHistory,
  });

  const cell = (c: any, r: any) => {
    if (c.key === 'actual') return actual[rowKey(r)] ?? '';
    if (c.key === 'diff') {
      const d = diffOf(r);
      return d === null ? '' : d === 0 ? 'مطابق' : d > 0 ? `عجز ${plainQty(d)}` : `زيادة ${plainQty(Math.abs(d))}`;
    }
    if (c.key === 'quantity') return plainQty(r.quantity);
    return r[c.dataIndex] ?? '';
  };

  const [colFilters, setColFilters] = useState<Record<string, React.Key[] | null>>({});
  const [pager, setPager] = useState({ page: 1, size: PAGE_SIZE });
  useEffect(() => { setPager((p) => ({ ...p, page: 1 })); }, [filter.query, locSel, catSel]);
  const narrowed = shown.filter((r: any) => (visibleColumns as any[]).every((c) => {
    const keep = colFilters[String(c.key ?? c.dataIndex)];
    return !keep?.length || !c.onFilter || keep.some((v) => c.onFilter(v, r));
  }));

  const forOutput = () => (picked.length
    ? narrowed.filter((r: any) => picked.includes(rowKey(r)))
    : narrowed);

  const withLogs = async (data: any[]) => {
    if (data.length > LOG_LIMIT) {
      message.info(`يُستخرج السجل لما لا يزيد عن ${LOG_LIMIT} صنف — حدّد الأصناف المطلوب سجلها.`);
      return null;
    }
    const from = logFrom ? logFrom.format('YYYY-MM-DD') : null;
    const to = logTo ? logTo.format('YYYY-MM-DD') : null;
    return Promise.all(data.map(async (r) => ({
      row: r,
      name: `${r.name}${r.location ? ` — ${r.location}` : ''}`,
      log: await fetchLog(
        {
          itemId: r.item_id,
          itemName: r.name,
          locationKind: general ? null : r.location_kind,
          locationId: general ? null : r.location_id,
        },
        from, to,
      ),
    })));
  };

  const exportCsv = async () => {
    const data = forOutput();
    if (!data.length) { message.info('لا توجد صفوف للتصدير'); return; }
    const visible = cols.apply(columns) as any[];
    const csvCols: CsvColumn<any>[] = visible.map((c) => ({
      title: String(c.title ?? ''),
      value: (r: any) => cell(c, r),
    }));
    const name = view === 'general' ? 'general-stock' : 'stock-sheet';
    const entries = await withLogs(data);
    if (entries) exportItemsWithLogs(name, csvCols, entries);
    else writeCsv(name, csvCols, data);
  };

  const printIt = async () => {
    const data = forOutput();
    if (!data.length) { message.info('لا توجد صفوف للطباعة'); return; }
    const visible = cols.apply(columns) as any[];
    const order = new Map(data.map((r: any, i: number) => [rowKey(r), i + 1]));
    const printCols: PrintColumn<any>[] = [
      { title: 'م', value: (r: any) => String(order.get(rowKey(r)) ?? '') },
      ...visible.map((c) => ({
        title: String(c.title ?? ''),
        value: (r: any) => cell(c, r),
        numeric: c.key === 'quantity' || c.key === 'actual' || c.key === 'diff',
      })),
    ];
    const entries = await withLogs(data);
    if (!entries) {
      printReport(
        {
          title: TITLES[view],
          date: (logTo ?? dayjs()).format('YYYY/MM/DD'),
          meta: [
            ...(locSel.length ? [['المخزن', locSel.join('، ')] as [string, string]] : []),
            ...(catSel.length ? [['الفئة', catSel.join('، ')] as [string, string]] : []),
            ...(filter.query ? [['بحث', filter.query] as [string, string]] : []),
            ['المطبوع', picked.length ? `${picked.length} صنف محدّد` : 'كل ما في الفلتر'],
          ],
        },
        printCols, data,
      );
      return;
    }
    printItemsWithLogs(
      {
        title: `${TITLES[view]} — بالسجل`,
        date: (logTo ?? dayjs()).format('YYYY/MM/DD'),
        meta: [
          ['فترة السجل', logFrom || logTo
            ? `${logFrom ? logFrom.format('YYYY/MM/DD') : '—'} ← ${logTo ? logTo.format('YYYY/MM/DD') : '—'}`
            : 'كل الحركات'],
        ],
      },
      printCols, entries,
    );
  };

  const searchRef = useRef<any>(null);
  useScreenShortcuts({ onSearch: () => { searchRef.current?.focus?.(); } });

  const footer = (
    <span className="sl-foot">
      <span>المعروض: <b>{shown.length.toLocaleString(numeralsLocale())}</b>
        {' '}من {source.length.toLocaleString(numeralsLocale())} سطر</span>
      {picked.length > 0 && <span>المحدد: <b>{picked.length.toLocaleString(numeralsLocale())}</b></span>}
      <span>إجمالي الكمية: <b>{qty(sumQty)}</b></span>
      <span>قيمة المخزون: <b style={{ color: '#0B5CA8' }}>{money(sumValue)}</b></span>
    </span>
  );

  return (
    <ListPage
      icon={<ContainerOutlined />}
      title={TITLES[view]}
      actions={(<>
          <Button icon={<PrinterOutlined />} onClick={printIt}>
            {picked.length ? `طباعة (${picked.length})` : 'طباعة'}
          </Button>
          <Button icon={<DownloadOutlined />} onClick={exportCsv}>
            {picked.length ? `تصدير (${picked.length})` : 'تصدير'}
          </Button>
          <ExportExcelButton
            name={TITLES[view]}
            rows={forOutput()}
            tableColumns={visibleColumns}
            style={{ marginInlineStart: 0 }}
          />
          <ColumnSettings
            choices={columns.map((c: any) => ({
              key: String(c.key), title: typeof c.title === 'string' ? c.title : '',
              locked: c.key === 'name',
            }))}
            hidden={cols.hidden} onChange={cols.setHidden}
            order={cols.order} onMove={(k, d) => cols.move(k, d, columns.map((c) => String(c.key ?? (c as any).dataIndex ?? '')))}
          />
          <Button icon={<ReloadOutlined />} onClick={() => load()}>تحديث</Button>
          {!general && (
            <Button type="primary" icon={<SaveOutlined />} loading={saving} onClick={saveCount}>
              {editing ? `حفظ ${editing.document_number}` : 'حفظ الجرد'}
            </Button>
          )}
          {!general && editing && (
            <Button icon={<PlusOutlined />} onClick={newCount}>جرد جديد</Button>
          )}
          {!general && (
            <Button icon={<HistoryOutlined />} onClick={() => { loadCounts(); setLogOpen(true); }}>
              سجل الجرد <Badge count={savedCounts.length} showZero color="#8c8c8c" size="small" />
            </Button>
          )}
      </>)}
      filters={(<>
        <Input
          className="sl-f-search" allowClear ref={searchRef}
          prefix={<SearchOutlined />}
          placeholder="بحث بالكود أو الاسم أو الفئة أو الموقع"
          value={filter.query} onChange={(e) => filter.setQuery(e.target.value)}
        />
        <Select mode="multiple" allowClear showSearch optionFilterProp="label" maxTagCount="responsive"
          style={{ minWidth: 200 }} placeholder="المخزن" options={locOptions}
          value={locSel} onChange={setLocSel} />
        <Select mode="multiple" allowClear showSearch optionFilterProp="label" maxTagCount="responsive"
          style={{ minWidth: 200 }} placeholder="الفئة" options={catOptions}
          value={catSel} onChange={setCatSel} />
        <DateRangeFilter
          className="sl-f-dates" openEnded
          value={logFrom || logTo ? [logFrom, logTo] as [Dayjs, Dayjs] : null}
          onChange={(v) => { setLogFrom(v?.[0] ?? null); setLogTo(v?.[1] ?? null); }}
        />
        <Button className="sl-f-clear" icon={<ClearOutlined />} onClick={() => { filter.reset(); setLocSel([]); setCatSel([]); }}>مسح</Button>
      </>)}
    >
      {!general && editing && (
        <div style={{
          display: 'flex', flexWrap: 'wrap', gap: 24, alignItems: 'center',
          padding: '8px 14px', marginBottom: 10, borderRadius: 8,
          background: '#f0f7eb', border: '1px solid #b7dc9a', fontSize: 15,
        }}>
          <span>جرد رقم: <b>{editing.document_number}</b></span>
          <span>التاريخ: <b>{editing.count_date}</b></span>
          {editing.warehouses && <span>المخزن: <b>{editing.warehouses}</b></span>}
        </div>
      )}
      {!general && (
        <Drawer title="سجل الجرد" placement="left" width={720} open={logOpen}
          onClose={() => setLogOpen(false)}>
          <Table
            size="small"
            rowKey="id"
            locale={{ emptyText: 'لا يوجد جرد محفوظ' }}
            dataSource={savedCounts}
            pagination={savedCounts.length > 15 ? { pageSize: 15, size: 'small' } : false}
            rowClassName={(c: any) => (editing?.id === c.id ? 'ant-table-row-selected' : '')}
            columns={[
              { title: 'الرقم', dataIndex: 'document_number', key: 'doc', width: 120 },
              { title: 'التاريخ', dataIndex: 'count_date', key: 'date', width: 110 },
              { title: 'المخزن', dataIndex: 'warehouse_name', key: 'wh',
                ...textColumn(savedCounts, (c: any) => c.warehouse_name),
                render: (v: string | null) => v || '-' },
              { title: '', key: 'act', width: 160,
                render: (_: any, c: any) => (
                  <Space size={4}>
                    <Button size="small" icon={<EditOutlined />} onClick={() => openCount(c)}>فتح</Button>
                    {c.status === 'draft' && (
                      <ConfirmPop title={`حذف الجرد ${c.document_number}؟`} description="لا يمكن التراجع عن الحذف."
                        okText="حذف" cancelText="إلغاء" okButtonProps={{ danger: true }}
                        onConfirm={() => deleteCount(c)}>
                        <Button size="small" danger icon={<DeleteOutlined />}>حذف</Button>
                      </ConfirmPop>
                    )}
                  </Space>
                ) },
            ]}
          />
        </Drawer>
      )}
      <Table
        expandable={{
          expandedRowKeys: openRows,
          onExpandedRowsChange: (keys) => setOpenRows([...keys]),
          expandedRowRender: (r: any) => (
            <MovementHistoryLog
              target={historyTarget(r)}
              periodFilter={false}
              onClose={() => toggleRow(rowKey(r))}
            />
          ),
        }}
        {...kb.tableProps}
        rowSelection={{
          selectedRowKeys: picked,
          onChange: (keys) => setPicked(keys),
          preserveSelectedRowKeys: true,
        }}
        className="sl-table"
        rowKey={rowKey}
        size="small"
        loading={loading}
        dataSource={shown}
        columns={[
          { title: 'م', key: '__no', width: 56, align: 'center' as const,
            render: (_: any, __: any, i: number) => (pager.page - 1) * pager.size + i + 1 },
          ...(visibleColumns as any[]).map((c) => ({
            ...c, filteredValue: colFilters[String(c.key ?? c.dataIndex)] ?? null,
          })),
        ]}
        onChange={(p, f) => {
          setColFilters(f as Record<string, React.Key[] | null>);
          setPager({ page: p.current || 1, size: p.pageSize || PAGE_SIZE });
        }}
        tableLayout="fixed"
        scroll={{ x: 'max-content' }}
        locale={{ emptyText: 'لا توجد أرصدة' }}
        pagination={{
          current: pager.page, pageSize: pager.size, showSizeChanger: true,
          pageSizeOptions: PAGE_SIZE_OPTIONS,
          locale: { items_per_page: '' },
          showTotal: () => footer,
        }}
        summary={(pageRows) => {
          const list = [...pageRows] as any[];
          const countedQty = list.reduce((t, r) => {
            const a = actual[rowKey(r)];
            return t + (a === null || a === undefined ? 0 : Number(a));
          }, 0);
          return (
            <Table.Summary fixed>
              <Table.Summary.Row style={{ background: '#fafafa', fontWeight: 'bold' }}>
                <Table.Summary.Cell key="__lead" index={0} colSpan={3}>
                  {`المعروض: ${shown.length} سطر`}
                </Table.Summary.Cell>
                {visibleColumns.map((c: any, j: number) => {
                  const i = j + 3;
                  if (c.key === 'quantity') {
                    return (
                      <Table.Summary.Cell key={c.key} index={i} align="left">
                        <b>{qty(sumQty)}</b>
                      </Table.Summary.Cell>
                    );
                  }
                  if (c.key === 'actual') {
                    return (
                      <Table.Summary.Cell key={c.key} index={i} align="left">
                        <b style={{ color: '#0B5CA8' }}>{qty(countedQty)}</b>
                      </Table.Summary.Cell>
                    );
                  }
                  return (
                    <Table.Summary.Cell key={c.key} index={i}>
                      {null}
                    </Table.Summary.Cell>
                  );
                })}
              </Table.Summary.Row>
            </Table.Summary>
          );
        }}
      />
    </ListPage>
  );
}
