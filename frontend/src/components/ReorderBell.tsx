import { useCallback, useEffect, useRef, useState } from 'react';
import { Badge, Button, Empty, Popover, Tooltip, notification } from 'antd';
import { BellOutlined } from '@ant-design/icons';
import { useNavigate } from 'react-router-dom';
import { api } from '../api/client';
import { STOCK_TOPICS, useLiveRefresh } from '../utils/live';
import { useAuth } from './AuthProvider';
import { qty } from '../utils/money';

interface Alert {
  key: string;
  item_id: number;
  name: string;
  unit: string | null;
  warehouse_id: number | null;
  warehouse_name: string | null;
  on_hand: string;
  min_stock: string;
}

const BELL_TOPICS = [...STOCK_TOPICS, 'reports', 'items'];

export default function ReorderBell() {
  const { can } = useAuth();
  const allowed = can('stock.read');
  const navigate = useNavigate();
  const [rows, setRows] = useState<Alert[]>([]);
  const [open, setOpen] = useState(false);
  const known = useRef<Set<string> | null>(null);

  const load = useCallback(async () => {
    if (!allowed) return;
    try {
      const res = await api.get<{ rows: Alert[] }>('/api/v1/reports/reorder/alerts');
      const next = res.data.rows || [];
      const before = known.current;
      if (before) {
        const fresh = next.filter((r) => !before.has(r.key));
        fresh.slice(0, 3).forEach((r) => notification.warning({
          key: `reorder-${r.key}`,
          message: 'وصل إلى حد إعادة الطلب',
          description: `${r.name}${r.warehouse_name ? ` — ${r.warehouse_name}` : ''}: الرصيد ${qty(r.on_hand)} والحد ${qty(r.min_stock)}`,
          placement: 'bottomLeft',
          duration: 0,
        }));
        if (fresh.length > 3) {
          notification.warning({
            key: 'reorder-more',
            message: `${fresh.length - 3} أصناف أخرى وصلت إلى حد إعادة الطلب`,
            placement: 'bottomLeft',
            duration: 0,
          });
        }
      }
      known.current = new Set(next.map((r) => r.key));
      setRows(next);
    } catch {
    }
  }, [allowed]);

  useEffect(() => { load(); }, [load]);
  useLiveRefresh(BELL_TOPICS, load, { enabled: allowed });

  if (!allowed) return null;

  const go = (path: string) => { setOpen(false); navigate(path); };

  const content = (
    <div style={{ width: 340, maxHeight: 380, overflowY: 'auto' }}>
      {rows.length === 0
        ? <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="لا توجد أصناف تحت الحد" />
        : rows.map((r) => (
          <div key={r.key} onClick={() => go(r.warehouse_id ? '/stock-alerts' : `/catalog/${r.item_id}`)}
            style={{ padding: '6px 4px', borderBottom: '1px solid #f0f0f0', cursor: 'pointer' }}>
            <div style={{ fontWeight: 600 }}>{r.name}</div>
            <div style={{ fontSize: 12, color: '#8c8c8c', display: 'flex', justifyContent: 'space-between' }}>
              <span>{r.warehouse_name || 'كل المخازن'}</span>
              <span>
                الرصيد <b style={{ color: '#cf1322' }}>{qty(r.on_hand)}</b> / الحد {qty(r.min_stock)}
              </span>
            </div>
          </div>
        ))}
      <Button type="link" block onClick={() => go('/stock-alerts')}>حد إعادة الطلب</Button>
    </div>
  );

  return (
    <Popover trigger="click" placement="bottomLeft" open={open} onOpenChange={setOpen}
      title="أصناف تحت حد إعادة الطلب" content={content}>
      <Tooltip title="حد إعادة الطلب">
        <Badge count={rows.length} size="small" overflowCount={99}>
          <Button type="text" shape="circle" icon={<BellOutlined />} />
        </Badge>
      </Tooltip>
    </Popover>
  );
}
