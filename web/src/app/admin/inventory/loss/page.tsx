'use client';

import { useCallback, useEffect, useState } from 'react';
import { api } from '@/lib/api-client';
import { formatMoney } from '@/lib/format';
import { errMessage } from '@/lib/errors';
import type {
  InventoryBatch,
  StockLossListResponse,
} from '@/types/api';

type BatchOption = InventoryBatch & {
  product_title?: string;
  sku_code?: string;
};

function shanghaiDateStr(d: Date): string {
  return d.toLocaleDateString('en-CA', { timeZone: 'Asia/Shanghai' });
}

function daysAgoStr(n: number): string {
  return shanghaiDateStr(new Date(Date.now() - n * 86400000));
}

export default function InventoryLossPage() {
  const [batches, setBatches] = useState<BatchOption[]>([]);
  const [categories, setCategories] = useState<Record<string, string>>({});
  const [data, setData] = useState<StockLossListResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [ok, setOk] = useState('');

  const [batchId, setBatchId] = useState('');
  const [qty, setQty] = useState('');
  const [category, setCategory] = useState('damaged');
  const [note, setNote] = useState('');
  const [submitting, setSubmitting] = useState(false);

  const [range, setRange] = useState<'today' | '7d' | 'all'>('7d');
  const [fCategory, setFCategory] = useState('');

  const loadBatches = useCallback(() => {
    api
      .adminListBatches()
      .then((b) => setBatches(b as BatchOption[]))
      .catch(() => {});
  }, []);

  const loadLosses = useCallback(() => {
    const params: {
      date_from?: string;
      date_to?: string;
      category?: string;
      limit?: number;
    } = { limit: 200 };
    if (range === 'today') {
      params.date_from = shanghaiDateStr(new Date());
      params.date_to = params.date_from;
    } else if (range === '7d') {
      params.date_from = daysAgoStr(6);
      params.date_to = shanghaiDateStr(new Date());
    }
    if (fCategory) params.category = fCategory;
    api
      .adminListLosses(params)
      .then(setData)
      .catch((e) => setError(errMessage(e)))
      .finally(() => setLoading(false));
  }, [range, fCategory]);

  useEffect(() => {
    loadBatches();
    api.adminLossCategories().then(setCategories).catch(() => {});
    // 效期看板「去报损」带 ?batch= 跳转时预选批次
    const pre = new URLSearchParams(window.location.search).get('batch');
    if (pre) setBatchId(pre);
  }, [loadBatches]);

  useEffect(() => {
    loadLosses();
  }, [loadLosses]);

  const selected = batches.find((b) => b.id === batchId);
  const selectable = batches.filter(
    (b) => b.status === 'active' && b.available_qty > 0,
  );

  async function handleSubmit(e: React.FormEvent) {
    e.preventDefault();
    setError('');
    setOk('');
    const quantity = Number(qty);
    if (!batchId) {
      setError('请选择批次');
      return;
    }
    if (!Number.isInteger(quantity) || quantity <= 0) {
      setError('数量必须是正整数');
      return;
    }
    if (selected && quantity > selected.available_qty) {
      setError(`数量超过该批次可用库存 (${selected.available_qty})`);
      return;
    }
    setSubmitting(true);
    try {
      const rec = await api.adminRecordLoss({
        batch_id: batchId,
        quantity,
        category,
        note: note.trim() || undefined,
      });
      setOk(
        `已登记报损：${selected?.product_title ?? ''} × ${rec.quantity}，` +
          `损失 ${formatMoney(rec.loss_value_cents)}${rec.loss_value_cents == null ? '（未计价）' : ''}`,
      );
      setQty('');
      setNote('');
      loadBatches();
      loadLosses();
    } catch (err) {
      setError(errMessage(err));
    } finally {
      setSubmitting(false);
    }
  }

  const summary = data?.summary;

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-xl font-semibold">库存报损</h1>
        <p className="mt-1 text-sm text-gray-500">
          按批次登记报损：扣减可用库存（不占用已预留部分），损失按批次成本价计入台账。
        </p>
      </div>

      {error && (
        <div className="rounded bg-red-50 px-4 py-3 text-sm text-red-700">{error}</div>
      )}
      {ok && (
        <div className="rounded bg-green-50 px-4 py-3 text-sm text-green-700">{ok}</div>
      )}

      <form
        onSubmit={handleSubmit}
        className="grid grid-cols-1 gap-4 rounded-lg bg-white p-4 shadow md:grid-cols-5"
      >
        <label className="block md:col-span-2">
          <span className="text-sm text-gray-600">批次（仅显示有可用库存）</span>
          <select
            value={batchId}
            onChange={(e) => setBatchId(e.target.value)}
            className="mt-1 w-full rounded border px-3 py-2"
          >
            <option value="">请选择批次</option>
            {selectable.map((b) => (
              <option key={b.id} value={b.id}>
                {b.product_title ?? ''} {b.sku_code ?? ''} · 批次 {b.batch_no} · 可用{' '}
                {b.available_qty}
                {b.expiration_time
                  ? ` · 到期 ${String(b.expiration_time).slice(0, 10)}`
                  : ''}
              </option>
            ))}
          </select>
        </label>
        <label className="block">
          <span className="text-sm text-gray-600">数量</span>
          <input
            value={qty}
            onChange={(e) => setQty(e.target.value)}
            inputMode="numeric"
            placeholder={selected ? `可用 ${selected.available_qty}` : ''}
            className="mt-1 w-full rounded border px-3 py-2"
          />
        </label>
        <label className="block">
          <span className="text-sm text-gray-600">类别</span>
          <select
            value={category}
            onChange={(e) => setCategory(e.target.value)}
            className="mt-1 w-full rounded border px-3 py-2"
          >
            {Object.entries(categories).map(([k, v]) => (
              <option key={k} value={k}>
                {v}
              </option>
            ))}
          </select>
        </label>
        <label className="block">
          <span className="text-sm text-gray-600">备注</span>
          <input
            value={note}
            onChange={(e) => setNote(e.target.value)}
            maxLength={500}
            placeholder="可选"
            className="mt-1 w-full rounded border px-3 py-2"
          />
        </label>
        <div className="flex items-end">
          <button
            type="submit"
            disabled={submitting}
            className="w-full rounded bg-red-600 px-4 py-2 text-white disabled:opacity-50"
          >
            {submitting ? '登记中…' : '登记报损'}
          </button>
        </div>
      </form>

      <div className="flex flex-wrap items-center gap-3">
        <div className="flex overflow-hidden rounded border">
          {(
            [
              ['today', '今天'],
              ['7d', '近 7 天'],
              ['all', '全部'],
            ] as const
          ).map(([k, label]) => (
            <button
              key={k}
              onClick={() => setRange(k)}
              className={`px-3 py-1.5 text-sm ${
                range === k ? 'bg-gray-800 text-white' : 'bg-white text-gray-600'
              }`}
            >
              {label}
            </button>
          ))}
        </div>
        <select
          value={fCategory}
          onChange={(e) => setFCategory(e.target.value)}
          className="rounded border px-3 py-1.5 text-sm"
        >
          <option value="">全部类别</option>
          {Object.entries(categories).map(([k, v]) => (
            <option key={k} value={k}>
              {v}
            </option>
          ))}
        </select>
        {summary && (
          <div className="text-sm text-gray-600">
            共 <b>{summary.record_count}</b> 笔 · 数量 <b>{summary.total_qty}</b> ·
            损失合计 <b className="text-red-600">{formatMoney(summary.total_value_cents)}</b>
            {summary.valued_count < summary.record_count &&
              `（其中 ${summary.record_count - summary.valued_count} 笔未计价）`}
          </div>
        )}
      </div>

      <div className="overflow-x-auto rounded-lg bg-white shadow">
        <table className="w-full text-left text-sm">
          <thead>
            <tr className="border-b bg-gray-50">
              <th className="px-4 py-2 font-medium text-gray-600">时间</th>
              <th className="px-4 py-2 font-medium text-gray-600">商品</th>
              <th className="px-4 py-2 font-medium text-gray-600">批次</th>
              <th className="px-4 py-2 font-medium text-gray-600">类别</th>
              <th className="px-4 py-2 font-medium text-gray-600">数量</th>
              <th className="px-4 py-2 font-medium text-gray-600">成本单价</th>
              <th className="px-4 py-2 font-medium text-gray-600">损失金额</th>
              <th className="px-4 py-2 font-medium text-gray-600">经办</th>
              <th className="px-4 py-2 font-medium text-gray-600">备注</th>
            </tr>
          </thead>
          <tbody>
            {(data?.items ?? []).map((r) => (
              <tr key={r.id} className="border-b last:border-0">
                <td className="whitespace-nowrap px-4 py-2 text-gray-500">
                  {new Date(r.created_at).toLocaleString('zh-CN', {
                    timeZone: 'Asia/Shanghai',
                    hour12: false,
                  })}
                </td>
                <td className="px-4 py-2">
                  {r.product_title ?? r.product_id}
                  {r.sku_code && (
                    <span className="ml-1 text-xs text-gray-400">{r.sku_code}</span>
                  )}
                </td>
                <td className="px-4 py-2 text-gray-500">{r.batch_no ?? '—'}</td>
                <td className="px-4 py-2">{r.category_label ?? r.category}</td>
                <td className="px-4 py-2">{r.quantity}</td>
                <td className="px-4 py-2">{formatMoney(r.cost_price_cents)}</td>
                <td className="px-4 py-2 text-red-600">
                  {formatMoney(r.loss_value_cents)}
                </td>
                <td className="px-4 py-2 text-gray-500">{r.operator_id ?? '—'}</td>
                <td className="px-4 py-2 text-gray-500">{r.note ?? '—'}</td>
              </tr>
            ))}
            {!loading && (data?.items.length ?? 0) === 0 && (
              <tr>
                <td colSpan={9} className="px-4 py-6 text-center text-gray-400">
                  暂无报损记录
                </td>
              </tr>
            )}
            {loading && (
              <tr>
                <td colSpan={9} className="px-4 py-6 text-center text-gray-400">
                  加载中…
                </td>
              </tr>
            )}
          </tbody>
        </table>
      </div>
    </div>
  );
}
