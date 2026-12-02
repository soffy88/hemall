'use client';

import { useEffect, useState } from 'react';
import { api } from '@/lib/api-client';
import { formatMoney } from '@/lib/format';
import { errMessage } from '@/lib/errors';
import type { ExpiryBoardResponse } from '@/types/api';

const BUCKET_ORDER = ['expired', 'today', 'd3', 'd7', 'later'] as const;

const BUCKET_STYLES: Record<string, string> = {
  expired: 'bg-red-100 text-red-700 border-red-300',
  today: 'bg-orange-100 text-orange-700 border-orange-300',
  d3: 'bg-amber-100 text-amber-700 border-amber-300',
  d7: 'bg-blue-100 text-blue-700 border-blue-300',
  later: 'bg-gray-100 text-gray-600 border-gray-300',
};

const CHIP_STYLES: Record<string, string> = {
  expired: 'bg-red-100 text-red-700',
  today: 'bg-orange-100 text-orange-700',
  d3: 'bg-amber-100 text-amber-700',
  d7: 'bg-blue-100 text-blue-700',
  later: 'bg-gray-100 text-gray-600',
};

export default function ExpiryBoardPage() {
  const [board, setBoard] = useState<ExpiryBoardResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [filter, setFilter] = useState<string>('all');

  useEffect(() => {
    api
      .adminExpiryBoard()
      .then(setBoard)
      .catch((e) => setError(errMessage(e)))
      .finally(() => setLoading(false));
  }, []);

  const items = (board?.items ?? []).filter(
    (it) => filter === 'all' || it.bucket === filter,
  );

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-xl font-semibold">效期看板</h1>
        <p className="mt-1 text-sm text-gray-500">
          有可用库存的批次按到期日分桶（上海日历日）。已过期的请及时报损下架；临期批次可配合临期降价规则清仓。
        </p>
      </div>

      {error && (
        <div className="rounded bg-red-50 px-4 py-3 text-sm text-red-700">{error}</div>
      )}

      <div className="grid grid-cols-2 gap-3 md:grid-cols-6">
        <button
          onClick={() => setFilter('all')}
          className={`rounded-lg border bg-white p-3 text-left shadow-sm ${
            filter === 'all' ? 'border-gray-800' : 'border-gray-200'
          }`}
        >
          <div className="text-sm text-gray-500">全部批次</div>
          <div className="mt-1 text-2xl font-semibold">
            {board?.items.length ?? 0}
          </div>
        </button>
        {BUCKET_ORDER.map((key) => {
          const agg = board?.buckets[key];
          const label = board?.bucket_labels[key] ?? key;
          return (
            <button
              key={key}
              onClick={() => setFilter(key)}
              className={`rounded-lg border p-3 text-left shadow-sm ${BUCKET_STYLES[key]} ${
                filter === key ? 'ring-2 ring-gray-700' : ''
              }`}
            >
              <div className="text-sm">{label}</div>
              <div className="mt-1 text-2xl font-semibold">{agg?.count ?? 0} 批</div>
              <div className="text-xs">
                数量 {agg?.total_qty ?? 0} · 成本 {formatMoney(agg?.total_value_cents ?? 0)}
                {(agg?.unvalued_count ?? 0) > 0 &&
                  ` · ${agg?.unvalued_count} 批未计价`}
              </div>
            </button>
          );
        })}
      </div>

      <div className="overflow-x-auto rounded-lg bg-white shadow">
        <table className="w-full text-left text-sm">
          <thead>
            <tr className="border-b bg-gray-50">
              <th className="px-4 py-2 font-medium text-gray-600">商品</th>
              <th className="px-4 py-2 font-medium text-gray-600">批次</th>
              <th className="px-4 py-2 font-medium text-gray-600">到期日</th>
              <th className="px-4 py-2 font-medium text-gray-600">剩余</th>
              <th className="px-4 py-2 font-medium text-gray-600">可用量</th>
              <th className="px-4 py-2 font-medium text-gray-600">现价</th>
              <th className="px-4 py-2 font-medium text-gray-600">临期标签</th>
              <th className="px-4 py-2 font-medium text-gray-600">库存成本</th>
              <th className="px-4 py-2 font-medium text-gray-600">操作</th>
            </tr>
          </thead>
          <tbody>
            {items.map((it) => (
              <tr key={it.batch_id} className="border-b last:border-0">
                <td className="px-4 py-2">
                  {it.title}
                  {it.sku_code && (
                    <span className="ml-1 text-xs text-gray-400">{it.sku_code}</span>
                  )}
                </td>
                <td className="px-4 py-2 text-gray-500">{it.batch_no}</td>
                <td className="whitespace-nowrap px-4 py-2 text-gray-500">
                  {it.expiration_time.slice(0, 10)}
                </td>
                <td className="px-4 py-2">
                  <span
                    className={`rounded px-2 py-0.5 text-xs ${CHIP_STYLES[it.bucket]}`}
                  >
                    {it.days_remaining < 0
                      ? `已过期 ${-it.days_remaining} 天`
                      : it.days_remaining === 0
                        ? '今天到期'
                        : `${it.days_remaining} 天`}
                  </span>
                </td>
                <td className="px-4 py-2">{it.available_qty}</td>
                <td className="px-4 py-2">{formatMoney(it.current_price_cents)}</td>
                <td className="px-4 py-2 text-gray-500">{it.discount_label ?? '—'}</td>
                <td className="px-4 py-2">{formatMoney(it.stock_value_cents)}</td>
                <td className="whitespace-nowrap px-4 py-2">
                  {it.bucket === 'expired' ? (
                    <a
                      href={`/admin/inventory/loss?batch=${it.batch_id}`}
                      className="text-red-600 underline"
                    >
                      去报损
                    </a>
                  ) : (
                    <span className="text-gray-300">—</span>
                  )}
                </td>
              </tr>
            ))}
            {!loading && items.length === 0 && (
              <tr>
                <td colSpan={9} className="px-4 py-6 text-center text-gray-400">
                  该范围内暂无批次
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
