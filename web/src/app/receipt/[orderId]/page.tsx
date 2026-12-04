'use client';

import { useEffect, useRef, useState } from 'react';
import { useParams } from 'next/navigation';
import { api } from '@/lib/api-client';
import type { OrderReceipt } from '@/types/api';

function yuan(cents: number): string {
  return `¥${(cents / 100).toFixed(2)}`;
}

function fmtTime(iso: string | null): string {
  if (!iso) return '';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleString('zh-CN', { hour12: false });
}

/** 克 → 斤（500 克 = 1 斤），最多 3 位小数、去掉尾随 0。 */
function jin(grams: number): string {
  return (grams / 500).toFixed(3).replace(/0+$/, '').replace(/\.$/, '');
}

function ReceiptCopy({ data, copyLabel }: { data: OrderReceipt; copyLabel: string }) {
  const pay = data.payment;
  return (
    <div>
      <div style={{ textAlign: 'center', marginBottom: 4 }}>
        <div style={{ fontWeight: 700, fontSize: '15px' }}>{data.store_name}</div>
        <div>购物小票 · {copyLabel}</div>
      </div>
      <div>
        <div>单号：{data.order_no ?? data.order_id.slice(0, 8)}</div>
        <div>时间：{fmtTime(data.settled_at ?? data.created_at)}</div>
        {data.cashier_id && <div>收银员：{data.cashier_id}</div>}
        {data.customer_phone_masked && <div>会员：{data.customer_phone_masked}</div>}
      </div>
      <div style={{ borderTop: '1px dashed #000', margin: '4px 0' }} />
      <div>
        {data.lines.map((line, i) => (
          <div key={i} style={{ marginBottom: 3 }}>
            <div style={{ display: 'flex', justifyContent: 'space-between', gap: 6 }}>
              <span>{line.title}</span>
              <span>{yuan(line.line_total_cents)}</span>
            </div>
            <div style={{ color: '#333', fontSize: '10px' }}>
              {line.pricing_mode === 'weight'
                ? `${jin(line.weight_grams ?? 0)}斤（${line.weight_grams ?? 0}克） × ${yuan(line.unit_price_per_jin_cents)}/斤`
                : `${line.quantity} × ${yuan(line.unit_price_cents)}`}
            </div>
          </div>
        ))}
      </div>
      <div style={{ borderTop: '1px dashed #000', margin: '4px 0' }} />
      <div>
        <div style={{ display: 'flex', justifyContent: 'space-between' }}>
          <span>商品合计</span>
          <span>{yuan(data.subtotal_cents)}</span>
        </div>
        {data.member_discount_cents > 0 && (
          <div style={{ display: 'flex', justifyContent: 'space-between' }}>
            <span>会员优惠</span>
            <span>-{yuan(data.member_discount_cents)}</span>
          </div>
        )}
        {data.voucher_redeemed_cents > 0 && (
          <div style={{ display: 'flex', justifyContent: 'space-between' }}>
            <span>购物券抵扣</span>
            <span>-{yuan(data.voucher_redeemed_cents)}</span>
          </div>
        )}
        {data.cash_voucher_redeemed_cents > 0 && (
          <div style={{ display: 'flex', justifyContent: 'space-between' }}>
            <span>代金券抵扣</span>
            <span>-{yuan(data.cash_voucher_redeemed_cents)}</span>
          </div>
        )}
        <div
          style={{
            display: 'flex',
            justifyContent: 'space-between',
            fontWeight: 700,
            fontSize: '13px',
            marginTop: 2,
          }}
        >
          <span>应付</span>
          <span>{yuan(data.grand_total_cents)}</span>
        </div>
        {pay ? (
          <div style={{ marginTop: 2 }}>
            <div style={{ display: 'flex', justifyContent: 'space-between' }}>
              <span>支付方式</span>
              <span>{pay.method_label}</span>
            </div>
            {pay.method === 'cash' && (
              <>
                <div style={{ display: 'flex', justifyContent: 'space-between' }}>
                  <span>实收</span>
                  <span>{yuan(pay.amount_received_cents)}</span>
                </div>
                <div style={{ display: 'flex', justifyContent: 'space-between' }}>
                  <span>找零</span>
                  <span>{yuan(pay.change_cents)}</span>
                </div>
              </>
            )}
          </div>
        ) : (
          <div style={{ marginTop: 2 }}>（无柜台结算记录）</div>
        )}
      </div>
      <div style={{ borderTop: '1px dashed #000', margin: '4px 0' }} />
      <div style={{ textAlign: 'center' }}>
        <div>请当面核对，如有疑问请凭此小票到店处理</div>
        <div>谢谢惠顾，欢迎再来！</div>
      </div>
    </div>
  );
}

export default function ReceiptPage() {
  const params = useParams<{ orderId: string }>();
  const orderId = params?.orderId;
  const [data, setData] = useState<OrderReceipt | null>(null);
  const [error, setError] = useState('');
  const printedRef = useRef(false);

  useEffect(() => {
    if (!orderId) return;
    // 双通道：先试员工令牌（待结算池/工作台会话），失败再试顾客令牌（柜台页商家会话）。
    api
      .getOrderReceipt(orderId, true)
      .catch(() => api.getOrderReceipt(orderId, 'customer'))
      .then((d) => setData(d))
      .catch((e) => setError(String(e)));
  }, [orderId]);

  useEffect(() => {
    if (data && !printedRef.current) {
      printedRef.current = true;
      const t = setTimeout(() => window.print(), 400);
      return () => clearTimeout(t);
    }
  }, [data]);

  return (
    <div className="min-h-screen bg-gray-100 py-4">
      <style>{`
        @media print {
          body * { visibility: hidden; }
          #receipt-area, #receipt-area * { visibility: visible; }
          #receipt-area { position: absolute; left: 0; top: 0; width: 58mm; }
          .no-print { display: none !important; }
        }
        @page { size: 58mm auto; margin: 0; }
      `}</style>
      <div className="no-print max-w-md mx-auto flex items-center justify-between mb-3 px-2">
        <h1 className="text-lg font-bold text-gray-900">打印小票</h1>
        <div className="flex gap-2">
          <button
            onClick={() => window.print()}
            className="px-3 py-2 rounded-lg text-sm bg-gray-900 text-white"
          >
            打印
          </button>
          <button
            onClick={() => window.close()}
            className="px-3 py-2 rounded-lg text-sm border bg-white"
          >
            关闭
          </button>
        </div>
      </div>
      <div className="no-print max-w-md mx-auto text-xs text-gray-500 mb-3 px-2">
        一次打印出两联：顾客联给顾客对单，店存联留店备查。页面打开后会自动调起打印；
        打印机请选择柜台 58mm 小票机、纸张 58mm。
      </div>
      {error && (
        <div className="max-w-md mx-auto text-red-600 text-sm px-2">
          小票加载失败：{error}（需店员或商家账号登录后查看）
        </div>
      )}
      {data && (
        <div
          id="receipt-area"
          className="mx-auto bg-white text-black shadow"
          style={{ width: '58mm', fontSize: '11px', lineHeight: 1.5, padding: '3mm' }}
        >
          <ReceiptCopy data={data} copyLabel="顾客联" />
          <div
            style={{
              borderTop: '1px dashed #000',
              margin: '8px 0',
              textAlign: 'center',
              fontSize: '10px',
            }}
          >
            沿此线裁剪
          </div>
          <ReceiptCopy data={data} copyLabel="店存联" />
        </div>
      )}
    </div>
  );
}
