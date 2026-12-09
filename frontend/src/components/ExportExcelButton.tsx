import React, { useState } from 'react';
import { Button, message } from 'antd';
import { FileExcelOutlined } from '@ant-design/icons';
import { columnsFromTable, exportExcel, type ExcelColumn } from '../utils/exportExcel';

export interface ExcelExport {
  name: string;
  rows: any[];
  sheet?: string;
  columns?: ExcelColumn<any>[];
  fetchRows?: () => Promise<any[]>;
}

interface Props extends ExcelExport {
  tableColumns: { title?: unknown; dataIndex?: any; render?: any }[];
  disabled?: boolean;
  style?: React.CSSProperties;
}

export default function ExportExcelButton({
  name, rows, sheet, columns, fetchRows, tableColumns, disabled, style,
}: Props) {
  const [busy, setBusy] = useState(false);
  const run = async () => {
    const cols = columns ?? columnsFromTable(tableColumns);
    if (!cols.length) { message.info('لا توجد أعمدة للتصدير'); return; }
    let data = rows;
    if (fetchRows) {
      setBusy(true);
      try {
        data = await fetchRows();
      } catch {
        message.error('تعذر تحميل البيانات للتصدير');
        return;
      } finally {
        setBusy(false);
      }
    }
    if (!data?.length) { message.info('لا توجد بيانات للتصدير'); return; }
    exportExcel(name, cols, data, sheet);
  };

  return (
    <Button
      icon={<FileExcelOutlined />}
      onClick={run}
      loading={busy}
      disabled={disabled}
      style={{ marginInlineStart: 8, flexShrink: 0, ...style }}
    >
      تصدير Excel
    </Button>
  );
}
