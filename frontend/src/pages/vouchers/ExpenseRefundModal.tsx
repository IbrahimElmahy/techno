import React, { useEffect, useState } from 'react';
import { DatePicker, Form, Input, message } from 'antd';
import dayjs from 'dayjs';
import { InputNumber } from '../../components/NumberInput';
import { TabModal } from '../../components/TabModal';
import { TreasuryField } from '../../components/VoucherFields';
import { api } from '../../api/client';
import { money, VoucherRecord } from './types';

export default function ExpenseRefundModal({
  voucher, onClose, onSaved, treasuries,
}: {
  voucher: VoucherRecord | null;
  onClose: () => void;
  onSaved: () => void;
  treasuries: any[];
}) {
  const [form] = Form.useForm();
  const [remaining, setRemaining] = useState<number | null>(null);
  const [posting, setPosting] = useState(false);

  useEffect(() => {
    if (!voucher) return;
    setRemaining(null);
    form.resetFields();
    form.setFieldsValue({ voucher_date: dayjs(), treasury_id: voucher.treasury_id ?? undefined });
    api.get(`/api/v1/vouchers/expenses/${voucher.id}/refundable`).then(({ data }) => {
      const left = Number(data.remaining);
      setRemaining(left);
      form.setFieldsValue({ amount: left });
    }).catch(() => setRemaining(null));
  }, [voucher?.id]);

  return (
    <TabModal
      open={!!voucher}
      title={voucher ? `استرداد مصروف — ${voucher.document_number}` : ''}
      okText="تسجيل الاسترداد" cancelText="إلغاء"
      confirmLoading={posting}
      okButtonProps={{ disabled: remaining !== null && remaining <= 0 }}
      onCancel={onClose}
      onOk={() => form.submit()}
      destroyOnHidden
      width={480}
    >
      {voucher && (
        <div style={{ marginBottom: 12 }}>
          مبلغ المصروف: <b>{money(voucher.amount)}</b>
          {remaining !== null && <> — المتبقي للاسترداد: <b>{money(remaining)}</b></>}
        </div>
      )}
      <Form
        form={form}
        layout="vertical"
        onFinish={async (v) => {
          if (!voucher) return;
          setPosting(true);
          try {
            await api.post(`/api/v1/vouchers/expenses/${voucher.id}/refund`, {
              ...v,
              amount: String(v.amount),
              voucher_date: v.voucher_date ? v.voucher_date.format('YYYY-MM-DD') : null,
            });
            message.success('تم تسجيل الاسترداد');
            onClose();
            onSaved();
          } catch (err: any) {
            message.error(err?.response?.data?.detail?.message || 'تعذر تسجيل الاسترداد');
          } finally {
            setPosting(false);
          }
        }}
      >
        <Form.Item name="amount" label="المبلغ المسترد"
          rules={[{ required: true, message: 'اكتب المبلغ' }]}>
          <InputNumber style={{ width: 200 }} min={0.01} max={remaining ?? undefined} />
        </Form.Item>
        <Form.Item name="voucher_date" label="تاريخ الاسترداد"
          rules={[{ required: true, message: 'اختر التاريخ' }]}>
          <DatePicker style={{ width: 200 }}
            disabledDate={(d) => !!voucher && d.isBefore(dayjs(voucher.voucher_date), 'day')} />
        </Form.Item>
        <TreasuryField treasuries={treasuries} optional placeholder="خزينة المصروف" />
        <Form.Item name="description" label="البيان">
          <Input maxLength={255} placeholder={voucher ? `استرداد من ${voucher.document_number}` : ''} />
        </Form.Item>
        <Form.Item name="external_document_number" label="رقم المستند الورقي">
          <Input maxLength={40} />
        </Form.Item>
      </Form>
    </TabModal>
  );
}
