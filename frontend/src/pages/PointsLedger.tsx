import React, { useEffect, useMemo, useRef, useState } from 'react';
import { searchFilter, searchRank, sortByName } from '../utils/arabicSort';
import { useActiveIds } from '../utils/activeIds';
import { useNavigate } from 'react-router-dom';
import {
  Table, Select, Button, Tag, Typography, message, Drawer,
} from 'antd';
import type { ColumnsType } from 'antd/es/table';
import { ReloadOutlined, DownloadOutlined, StarOutlined } from '@ant-design/icons';
import type { Dayjs } from 'dayjs';
import { api } from '../api/client';
import DateRangeFilter from '../components/DateRangeFilter';
import { DocRef, type DocKind } from '../components/DocumentLink';
import { useTableColumns } from '../components/ColumnSettings';
import { exportCsv as writeCsv, type CsvColumn } from '../utils/exportCsv';
import ListPage, { ListStat } from '../components/ListPage';
import { repOptions } from '../utils/reps';
import { useCanSeeStats } from '../components/StatsRow';
import { qty as num } from '../utils/money';
import { REPORT_TOPICS, useLiveRefresh } from '../utils/live';
const { Text } = Typography;

interface PointRow {
  id: number;
  customer_id: number;
  customer_name: string | null;
  date: string | null;
  kind: string;
  kind_label: string;
  delta: string;
  earned: string;
  spent: string;
  doc_kind: string | null;
  doc_id: number | null;
  doc_number: string | null;
}

interface LedgerData {
  rows: PointRow[];
  customers: { customer_id: number; customer_name: string; earned: string; spent: string }[];
  count: number;
  earned: string;
  spent: string;
  net: string;
  kinds: Record<string, string>;
}

const PAGE_SIZE = 50;

interface CustomerTotal {
  customer_id: number;
  customer_name: string;
  earned: number;
  spent: number;
}

export default function PointsLedger() {
  const navigate = useNavigate();
  const [data, setData] = useState<LedgerData | null>(null);
  const [loading, setLoading] = useState(false);
  const [customers, setCustomers] = useState<any[]>([]);

  const [customerId, setCustomerId] = useState<number | undefined>();
  const [repId, setRepId] = useState<number | undefined>();
  const [reps, setReps] = useState<any[]>([]);
  const [kinds, setKinds] = useState<string[]>([]);
  const [range, setRange] = useState<[Dayjs, Dayjs] | null>(null);
  const [page, setPage] = useState(1);

  useLiveRefresh(REPORT_TOPICS, () => { load(); });
  const load = async () => {
    setLoading(true);
    try {
      const params: Record<string, any> = { limit: 1, offset: 0 };
      if (customerId) params.customer_id = customerId;
      if (repId) params.rep_id = repId;
      if (kinds.length) params.kind = kinds;
      if (range) {
        params.date_from = range[0].format('YYYY-MM-DD');
        params.date_to = range[1].format('YYYY-MM-DD');
      }
      const res = await api.get('/api/v1/points/ledger', { params });
      setData(res.data);
    } catch (err: any) {
      message.error(err.response?.data?.message || 'تعذر تحميل سجل النقاط');
      setData(null);
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    api.get('/api/v1/customers/options', { params: { limit: 20000 } }).then((r) => setCustomers(r.data || [])).catch(() => {});
    api.get('/api/v1/users').then((r) => setReps((r.data || []).filter((u: any) => (u.role?.name ?? u.role) === 'sales_rep'))).catch(() => {});
  }, []);

  const filterKey = JSON.stringify([
    customerId ?? null, repId ?? null, kinds, range ? range.map((d) => d.format('YYYY-MM-DD')) : null]);
  const lastFilterKey = useRef(filterKey);
  useEffect(() => {
    if (lastFilterKey.current !== filterKey) {
      lastFilterKey.current = filterKey;
      setPage(1);
    }
    load();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [filterKey]);

  const kindOptions = useMemo(
    () => Object.entries(data?.kinds || {}).map(([value, label]) => ({ value, label })),
    [data?.kinds],
  );

  const activeOf = useActiveIds(range);
  const customerOptions = useMemo(
    () => sortByName(activeOf('customers', customers, (c: any) => c.id, customerId), (c) => c.name)
      .map((c) => ({ value: c.id, label: c.name })),
    [customers, activeOf, customerId],
  );

  const rawColumns: ColumnsType<PointRow> = [
    { title: 'التاريخ', dataIndex: 'date', key: 'date', width: 110,
      render: (d: string | null) => d || '-' },
    { title: 'العميل', dataIndex: 'customer_name', key: 'customer', width: 220,
      render: (name: string | null, r: PointRow) => (
        <a onClick={(e) => { e.stopPropagation(); navigate(`/customers/${r.customer_id}`); }}>
          {name || `عميل #${r.customer_id}`}
        </a>
      ) },
    { title: 'النوع', dataIndex: 'kind_label', key: 'kind', width: 160,
      render: (label: string) => <Tag>{label}</Tag> },
    { title: 'المستند', key: 'doc', width: 170,
      render: (_: any, r: PointRow) => {
        if (!r.doc_number) return <Text type="secondary">-</Text>;
        if (r.doc_kind === 'invoice' || r.doc_kind === 'return') {
          return <DocRef kind={r.doc_kind as DocKind} id={r.doc_id} label={r.doc_number} />;
        }
        return <Tag>{r.doc_number}</Tag>;
      } },
    { title: 'وارد', dataIndex: 'earned', key: 'earned', width: 110, align: 'left',
      render: (v: string) => (Number(v) > 0
        ? <b style={{ color: '#3f8600' }}>{num(v)}</b> : <Text type="secondary">-</Text>) },
    { title: 'منصرف', dataIndex: 'spent', key: 'spent', width: 110, align: 'left',
      render: (v: string) => (Number(v) > 0
        ? <b style={{ color: '#cf1322' }}>{num(v)}</b> : <Text type="secondary">-</Text>) },
  ];

  const { columns, control: columnSettings } = useTableColumns('points-ledger', rawColumns);

  const exportCustomers = () => {
    const cols: CsvColumn<CustomerTotal>[] = [
      { title: 'العميل', value: (r) => r.customer_name },
      { title: 'الوارد', value: (r) => String(r.earned) },
      { title: 'المنصرف', value: (r) => String(r.spent) },
      { title: 'الصافي', value: (r) => String(r.earned - r.spent) },
    ];
    writeCsv('points-ledger', cols, byCustomer);
  };


  const [detail, setDetail] = useState<{ customer: CustomerTotal; side: 'earned' | 'spent' } | null>(null);

  const byCustomer = useMemo<CustomerTotal[]>(() => (data?.customers || [])
    .map((c) => ({
      customer_id: c.customer_id,
      customer_name: c.customer_name || `عميل #${c.customer_id}`,
      earned: Number(c.earned || 0),
      spent: Number(c.spent || 0),
    }))
    .sort((a, b) => a.customer_name.localeCompare(b.customer_name, 'ar')), [data?.customers]);

  const [detailAll, setDetailAll] = useState<PointRow[]>([]);
  const [detailLoading, setDetailLoading] = useState(false);
  useEffect(() => {
    if (!detail) { setDetailAll([]); return; }
    const params: Record<string, any> = { customer_id: detail.customer.customer_id, limit: 20000, offset: 0 };
    if (kinds.length) params.kind = kinds;
    if (range) {
      params.date_from = range[0].format('YYYY-MM-DD');
      params.date_to = range[1].format('YYYY-MM-DD');
    }
    setDetailLoading(true);
    api.get('/api/v1/points/ledger', { params })
      .then((r) => setDetailAll(r.data?.rows || []))
      .catch(() => setDetailAll([]))
      .finally(() => setDetailLoading(false));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [detail?.customer.customer_id]);

  const detailRows = useMemo(() => (detail
    ? detailAll.filter((r) => Number(r[detail.side] || 0) > 0)
    : []), [detail, detailAll]);

  const openDetail = (customer: CustomerTotal, side: 'earned' | 'spent') => setDetail({ customer, side });

  const groupedColumns: ColumnsType<CustomerTotal> = [
    { title: 'العميل', dataIndex: 'customer_name', key: 'customer',
      sorter: (a, b) => a.customer_name.localeCompare(b.customer_name, 'ar'),
      render: (name: string, r) => (
        <a onClick={(e) => { e.stopPropagation(); navigate(`/customers/${r.customer_id}`); }}>{name}</a>
      ) },
    { title: 'الوارد', dataIndex: 'earned', key: 'earned', width: 140, align: 'left',
      sorter: (a, b) => a.earned - b.earned,
      render: (v: number, r) => (v > 0
        ? <a onClick={() => openDetail(r, 'earned')}><b style={{ color: '#3f8600' }}>{num(v)}</b></a>
        : <Text type="secondary">-</Text>) },
    { title: 'المنصرف', dataIndex: 'spent', key: 'spent', width: 140, align: 'left',
      sorter: (a, b) => a.spent - b.spent,
      render: (v: number, r) => (v > 0
        ? <a onClick={() => openDetail(r, 'spent')}><b style={{ color: '#cf1322' }}>{num(v)}</b></a>
        : <Text type="secondary">-</Text>) },
    { title: 'الصافي', key: 'net', width: 140, align: 'left',
      sorter: (a, b) => (a.earned - a.spent) - (b.earned - b.spent),
      render: (_: unknown, r) => <b>{num(r.earned - r.spent)}</b> },
  ];

  const net = Number(data?.net || 0);
  const shown = byCustomer.length;
  const total = data?.count || 0;

  const canSeeStats = useCanSeeStats();
  const footer = (
    <span className="sl-foot">
      <span>عدد الحركات: <b>{num(total)}</b></span>
      <span>العملاء: <b>{num(shown)}</b></span>
      <span>وارد: <b className="is-pos">{num(data?.earned)}</b></span>
      <span>منصرف: <b className="is-neg">{num(data?.spent)}</b></span>
      <span>الصافي: <b className={net < 0 ? 'is-neg' : 'is-pos'}>{num(data?.net)}</b></span>
    </span>
  );

  return (
    <ListPage
      icon={<StarOutlined />}
      title="سجل النقاط"
      actions={(<>
        {columnSettings}
        <Button icon={<DownloadOutlined />} onClick={exportCustomers} disabled={!shown}>
          تصدير الصفحة
        </Button>
        <Button icon={<ReloadOutlined />} onClick={load} loading={loading}>تحديث</Button>
      </>)}
      summary={(<>
        <ListStat label="عدد الحركات" value={num(total)} />
        <ListStat label="وارد" value={num(data?.earned)} tone="pos" />
        <ListStat label="منصرف" value={num(data?.spent)} tone="neg" />
        <ListStat label="الصافي" value={num(data?.net)} tone="strong" />
      </>)}
      filters={(<>
        <Select
          allowClear showSearch
          placeholder="كل المناديب"
          value={repId}
          onChange={setRepId}
          style={{ minWidth: 200 }}
          options={repOptions(activeOf('reps', reps, (r: any) => r.id, repId))} filterOption={searchFilter} filterSort={searchRank} />
        <Select
          className="sl-f-customer"
          allowClear showSearch
          placeholder="كل التجار والعملاء"
          value={customerId}
          onChange={setCustomerId}
          options={customerOptions} filterOption={searchFilter} filterSort={searchRank}/>
        <Select
          allowClear mode="multiple"
          placeholder="كل أنواع الحركة"
          value={kinds}
          onChange={setKinds}
          options={kindOptions}
          maxTagCount="responsive"
        />
        <DateRangeFilter className="sl-f-dates" value={range} onChange={setRange} />
      </>)}
    >
      <Drawer
        open={!!detail} onClose={() => setDetail(null)} width={760} placement="left"
        title={detail ? `${detail.customer.customer_name} — ${detail.side === 'earned' ? 'الوارد' : 'المنصرف'}` : ''}>
        <Table<PointRow>
          className="sl-table" size="small" rowKey="id"
          dataSource={detailRows}
          loading={detailLoading}
          columns={columns.filter((c: any) => c.key !== 'customer'
            && c.key !== (detail?.side === 'earned' ? 'spent' : 'earned'))}
          pagination={{ defaultPageSize: 50, showSizeChanger: true, size: 'small' }}
        />
      </Drawer>
      <Table<CustomerTotal>
        className="sl-table"
        size="small"
        rowKey="customer_id"
        loading={loading}
        dataSource={byCustomer}
        columns={groupedColumns}
        summary={() => (byCustomer.length ? (
          <Table.Summary fixed="bottom">
            <Table.Summary.Row style={{ background: '#fafafa', fontWeight: 700 }}>
              <Table.Summary.Cell index={0}>الإجمالي ({num(byCustomer.length)} عميل)</Table.Summary.Cell>
              <Table.Summary.Cell index={1} align="left"><b style={{ color: '#3f8600' }}>{num(data?.earned)}</b></Table.Summary.Cell>
              <Table.Summary.Cell index={2} align="left"><b style={{ color: '#cf1322' }}>{num(data?.spent)}</b></Table.Summary.Cell>
              <Table.Summary.Cell index={3} align="left"><b>{num(data?.net)}</b></Table.Summary.Cell>
            </Table.Summary.Row>
          </Table.Summary>
        ) : null)}
        pagination={{
          current: page,
          defaultPageSize: PAGE_SIZE,
          showSizeChanger: true,
          pageSizeOptions: [50, 100, 500, 2000],
          onChange: (p) => setPage(p),
          showTotal: () => footer,
        }}
      />
    </ListPage>
  );
}
