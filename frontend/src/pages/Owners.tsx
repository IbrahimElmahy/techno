import React, { useEffect, useState, useMemo } from 'react';
import { searchFilter, searchRank, sortByName } from '../utils/arabicSort';
import { PAGE_SIZE } from '../utils/pagination';
import {
  Table,
  Input,
  Select,
  Tag,
  Button,
  Modal,
  Descriptions,
  Space,
  Typography,
  Form,
  message,
} from 'antd';
import type { ColumnsType } from 'antd/es/table';
import {
  ReloadOutlined,
  EyeOutlined,
  EditOutlined,
  HomeOutlined,
  UserOutlined,
} from '@ant-design/icons';
import { api } from '../api/client';
import { useTableColumns } from '../components/ColumnSettings';
import ListPage from '../components/ListPage';
import { numeralsLocale } from '../utils/money';

const { Text, Title } = Typography;

interface OwnerListItem {
  id: number;
  code: string | null;
  name: string;
  phone: string | null;
  national_id: string | null;
  address: string | null;
  floor_number: string | null;
  notes: string | null;
  territory_id: number | null;
  branch_id: number | null;
  service_rep_id: number | null;
  active: boolean;
  created_at: string;
  inspection_count: number;
  last_inspection_date: string | null;
}

interface OwnerInspectionBrief {
  id: number;
  document_number: string;
  certificate_number: number | null;
  inspection_date: string;
  visit_type: string;
  status: string;
  printed: boolean;
  technician_name: string | null;
  technician_phone: string | null;
  purchase_shop: string | null;
  total_points: string;
}

interface OwnerDetail extends OwnerListItem {
  inspections: OwnerInspectionBrief[];
}

interface UserOption {
  id: number;
  full_name: string | null;
}

interface TerritoryOption {
  id: number;
  name: string;
}

export default function Owners() {
  const [owners, setOwners] = useState<OwnerListItem[]>([]);
  const [loading, setLoading] = useState(false);
  const [search, setSearch] = useState('');
  const [territoryId, setTerritoryId] = useState<number | undefined>();
  const [serviceRepId, setServiceRepId] = useState<number | undefined>();
  const [hasInspections, setHasInspections] = useState<boolean | undefined>();

  const [users, setUsers] = useState<UserOption[]>([]);
  const [territories, setTerritories] = useState<TerritoryOption[]>([]);

  const [selectedOwner, setSelectedOwner] = useState<OwnerDetail | null>(null);
  const [editing, setEditing] = useState<OwnerListItem | null>(null);
  const [saving, setSaving] = useState(false);
  const [editForm] = Form.useForm();
  const [detailLoading, setDetailLoading] = useState(false);

  const fetchUsersAndTerritories = async () => {
    try {
      const [uRes, tRes] = await Promise.all([
        api.get<UserOption[]>('/api/v1/users'),
        api.get<TerritoryOption[]>('/api/v1/territories'),
      ]);
      setUsers(Array.isArray(uRes.data) ? uRes.data : []);
      setTerritories(Array.isArray(tRes.data) ? tRes.data : []);
    } catch {
    }
  };

  const fetchOwners = async () => {
    setLoading(true);
    try {
      const params: Record<string, any> = { limit: 2000 };
      if (search.trim()) params.search = search.trim();
      if (territoryId) params.territory_id = territoryId;
      if (serviceRepId) params.service_rep_id = serviceRepId;
      if (hasInspections !== undefined) params.has_inspections = hasInspections;

      const res = await api.get<OwnerListItem[]>('/api/v1/owners', { params });
      const rows: any = res.data;
      setOwners(Array.isArray(rows) ? rows : (rows?.rows ?? []));
    } catch (err: any) {
      message.error(err.response?.data?.message || 'تعذر تحميل بيانات الملّاك');
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    fetchUsersAndTerritories();
  }, []);

  useEffect(() => {
    fetchOwners();
  }, [territoryId, serviceRepId, hasInspections]);

  const openEdit = (o: OwnerListItem) => {
    setEditing(o);
    editForm.setFieldsValue({
      name: o.name, phone: o.phone ?? '', phone2: (o as any).phone2 ?? '',
      national_id: o.national_id ?? '', address: o.address ?? '', floor_number: o.floor_number ?? '',
    });
  };

  const saveEdit = async () => {
    if (!editing) return;
    const v = await editForm.validateFields();
    setSaving(true);
    try {
      await api.patch(`/api/v1/owners/${editing.id}`, v);
      message.success('تم حفظ بيانات المالك');
      const id = editing.id;
      setEditing(null);
      fetchOwners();
      if (selectedOwner?.id === id) openOwnerDetail(id);
    } catch (err: any) {
      message.error(err?.response?.data?.detail?.message || 'تعذر حفظ بيانات المالك');
    } finally {
      setSaving(false);
    }
  };

  const openOwnerDetail = async (id: number) => {
    setDetailLoading(true);
    try {
      const res = await api.get<OwnerDetail>(`/api/v1/owners/${id}`);
      setSelectedOwner(res.data);
    } catch (err: any) {
      message.error(err.response?.data?.message || 'تعذر تحميل كارت المالك');
    } finally {
      setDetailLoading(false);
    }
  };

  const usersMap = useMemo(() => {
    const map = new Map<number, string>();
    users.forEach((u) => map.set(u.id, u.full_name || `مستخدم #${u.id}`));
    return map;
  }, [users]);

  const territoriesMap = useMemo(() => {
    const map = new Map<number, string>();
    territories.forEach((t) => map.set(t.id, t.name));
    return map;
  }, [territories]);

  const rawColumns: ColumnsType<OwnerListItem> = [
    {
      title: 'كود المالك',
      dataIndex: 'code',
      width: 110,
      render: (v: string | null) => <Text code>{v || '—'}</Text>,
    },
    {
      title: 'اسم المالك (صاحب البيت)',
      dataIndex: 'name',
      width: 200,
      render: (name: string, record: OwnerListItem) => (
        <a
          style={{ fontWeight: 600 }}
          onClick={(e) => {
            e.preventDefault();
            openOwnerDetail(record.id);
          }}
        >
          {name}
        </a>
      ),
    },
    {
      title: 'الهاتف',
      dataIndex: 'phone',
      width: 120,
      render: (v: string | null) => v || '—',
    },
    {
      title: 'العنوان',
      dataIndex: 'address',
      width: 220,
      render: (v: string | null, record: OwnerListItem) => {
        const floor = record.floor_number ? ` (الطابق ${record.floor_number})` : '';
        return v ? `${v}${floor}` : '—';
      },
    },
    {
      title: 'المنطقة',
      dataIndex: 'territory_id',
      width: 130,
      render: (id: number | null) => (id ? territoriesMap.get(id) || `منطقة #${id}` : '—'),
    },
    {
      title: 'مندوب الخدمة',
      dataIndex: 'service_rep_id',
      width: 140,
      render: (id: number | null) => (id ? usersMap.get(id) || `مندوب #${id}` : '—'),
    },
    {
      title: 'عدد المعاينات',
      dataIndex: 'inspection_count',
      width: 110,
      align: 'center' as const,
      sorter: (a: OwnerListItem, b: OwnerListItem) => a.inspection_count - b.inspection_count,
      render: (cnt: number) =>
        cnt > 0 ? (
          <Tag color="blue" style={{ fontSize: 15, padding: '2px 8px' }}>
            {cnt}
          </Tag>
        ) : (
          <Tag>0</Tag>
        ),
    },
    {
      title: 'آخر معاينة',
      dataIndex: 'last_inspection_date',
      width: 110,
      align: 'center' as const,
      render: (d: string | null) => d || '—',
    },
    {
      title: 'إجراءات',
      key: 'actions',
      width: 120,
      align: 'center' as const,
      render: (_: any, record: OwnerListItem) => (
        <Space size={4}>
          <Button
            size="small"
            icon={<EyeOutlined />}
            onClick={() => openOwnerDetail(record.id)}
          >
            عرض
          </Button>
          <Button size="small" icon={<EditOutlined />} onClick={() => openEdit(record)} />
        </Space>
      ),
    },
  ];

  const tableCols = useTableColumns('owners_list', rawColumns, {
    export: { name: 'الملّاك', rows: owners },
  });

  return (
    <>
      <ListPage
        icon={<HomeOutlined />}
        title="الملّاك" muted="(أصحاب البيوت)"
        actions={(<>
          {tableCols.control}
          <Button icon={<ReloadOutlined />} onClick={fetchOwners} loading={loading}>
            تحديث
          </Button>
        </>)}
        filters={(<>
          <Input.Search
            className="sl-f-search"
            placeholder="بحث بالاسم أو الهاتف أو الكود أو العنوان..."
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            onSearch={fetchOwners}
            allowClear
          />
          <Select showSearch
            placeholder="المنطقة"
            allowClear
            value={territoryId}
            onChange={setTerritoryId}
            options={sortByName(territories, (t) => t.name).map((t) => ({ label: t.name, value: t.id }))} filterOption={searchFilter} filterSort={searchRank} />
          <Select showSearch
            placeholder="مندوب الخدمة"
            allowClear
            value={serviceRepId}
            onChange={setServiceRepId}
            options={sortByName(users, (u) => u.full_name).map((u) => ({ label: u.full_name || `#${u.id}`, value: u.id }))} filterOption={searchFilter} filterSort={searchRank} />
          <Select
            placeholder="المعاينات"
            allowClear
            value={hasInspections}
            onChange={setHasInspections}
            options={[
              { label: 'لديه معاينات', value: true },
              { label: 'بدون معاينات', value: false },
            ]}
          />
        </>)}
      >
        <Table<OwnerListItem>
          className="sl-table"
          rowKey="id"
          columns={tableCols.columns}
          dataSource={owners}
          loading={loading}
          size="small"
          pagination={{
            pageSize: PAGE_SIZE, showSizeChanger: true, locale: { items_per_page: '' },
            showTotal: (t) => (
              <span className="sl-foot">
                <span>إجمالي الملّاك: <b>{t.toLocaleString(numeralsLocale())}</b></span>
              </span>
            ),
          }}
        />
      </ListPage>

      <Modal
        title={
          <Space>
            <UserOutlined />
            <span>كارت المالك: {selectedOwner?.name}</span>
            {selectedOwner?.code && <Tag color="blue">{selectedOwner.code}</Tag>}
          </Space>
        }
        open={Boolean(selectedOwner)}
        onCancel={() => setSelectedOwner(null)}
        footer={[
          <Button key="edit" icon={<EditOutlined />} onClick={() => selectedOwner && openEdit(selectedOwner)}>
            تعديل
          </Button>,
          <Button key="close" type="primary" onClick={() => setSelectedOwner(null)}>
            إغلاق
          </Button>,
        ]}
        width={850}
        loading={detailLoading}
      >
        {selectedOwner && (
          <div>
            <Descriptions bordered size="small" column={{ xs: 1, sm: 2, md: 3 }} style={{ marginBottom: 20 }}>
              <Descriptions.Item label="الاسم">{selectedOwner.name}</Descriptions.Item>
              <Descriptions.Item label="الهاتف">{selectedOwner.phone || '—'}</Descriptions.Item>
              <Descriptions.Item label="رقم البطاقة">{selectedOwner.national_id || '—'}</Descriptions.Item>
              <Descriptions.Item label="العنوان">{selectedOwner.address || '—'}</Descriptions.Item>
              <Descriptions.Item label="الطابق">{selectedOwner.floor_number || '—'}</Descriptions.Item>
              <Descriptions.Item label="المنطقة">
                {selectedOwner.territory_id ? territoriesMap.get(selectedOwner.territory_id) || '—' : '—'}
              </Descriptions.Item>
              <Descriptions.Item label="مندوب الخدمة">
                {selectedOwner.service_rep_id ? usersMap.get(selectedOwner.service_rep_id) || '—' : '—'}
              </Descriptions.Item>
              <Descriptions.Item label="عدد المعاينات">
                <Tag color="blue">{selectedOwner.inspection_count}</Tag>
              </Descriptions.Item>
              <Descriptions.Item label="آخر معاينة">{selectedOwner.last_inspection_date || '—'}</Descriptions.Item>
              {selectedOwner.notes && (
                <Descriptions.Item label="ملاحظات" span={3}>
                  {selectedOwner.notes}
                </Descriptions.Item>
              )}
            </Descriptions>

            <Title level={5} style={{ marginBottom: 12 }}>
              سجل المعاينات المنفذة للطرف ({selectedOwner.inspections.length}):
            </Title>

            <Table<OwnerInspectionBrief>
              rowKey="id"
              dataSource={selectedOwner.inspections}
              size="small"
              pagination={false}
              columns={[
                {
                  title: 'رقم المستند',
                  dataIndex: 'document_number',
                  width: 120,
                  render: (v: string) => (
                    <a href={`#/inspections?doc=${v}`} onClick={() => setSelectedOwner(null)}>
                      {v}
                    </a>
                  ),
                },
                { title: 'التاريخ', dataIndex: 'inspection_date', width: 100 },
                {
                  title: 'نوع الزيارة',
                  dataIndex: 'visit_type',
                  width: 90,
                  render: (v: string) => <Tag color={v === 'مرمة' ? 'orange' : 'cyan'}>{v}</Tag>,
                },
                {
                  title: 'الطباعة',
                  dataIndex: 'printed',
                  width: 80,
                  render: (v: boolean) => (v ? <Tag color="blue">تم</Tag> : <Tag>لا</Tag>),
                },
                { title: 'الفني', dataIndex: 'technician_name', render: (v: string | null) => v || '—' },
                { title: 'التاجر / محل الشراء', dataIndex: 'purchase_shop', render: (v: string | null) => v || '—' },
                { title: 'النقاط', dataIndex: 'total_points', width: 80, align: 'center' },
              ]}
            />
          </div>
        )}
      </Modal>

      <Modal
        title={`تعديل بيانات المالك: ${editing?.name ?? ''}`}
        open={Boolean(editing)}
        onCancel={() => setEditing(null)}
        onOk={saveEdit}
        okText="حفظ"
        cancelText="إلغاء"
        confirmLoading={saving}
        destroyOnHidden
        width={520}
      >
        <Form form={editForm} layout="vertical">
          <Form.Item name="name" label="الاسم" rules={[{ required: true, whitespace: true, message: 'اكتب الاسم' }]}>
            <Input maxLength={160} />
          </Form.Item>
          <Space style={{ display: 'flex' }} align="start">
            <Form.Item name="phone" label="الهاتف"><Input maxLength={32} dir="ltr" /></Form.Item>
            <Form.Item name="phone2" label="هاتف آخر"><Input maxLength={32} dir="ltr" /></Form.Item>
          </Space>
          <Form.Item name="national_id" label="الرقم القومي"><Input maxLength={32} dir="ltr" /></Form.Item>
          <Form.Item name="address" label="العنوان"><Input maxLength={255} /></Form.Item>
          <Form.Item name="floor_number" label="الدور"><Input maxLength={16} /></Form.Item>
        </Form>
      </Modal>
    </>
  );
}
