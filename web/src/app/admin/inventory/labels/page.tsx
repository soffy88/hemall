'use client';

import { useMemo, useState } from 'react';
import { api } from '@/lib/api-client';
import { errMessage } from '@/lib/errors';
import type { Product } from '@/types/api';

type LabelSize = 'large' | 'small';

function yuan(cents: number): string {
  return (cents / 100).toFixed(2);
}

/** 会员价 = 售价 × 0.98，四舍五入到分（规则 v2：98 折即会员价）。 */
function memberCents(cents: number): number {
  return Math.round(cents * 0.98);
}

const SIZE_STYLES: Record<
  LabelSize,
  { grid: string; box: string; name: string; price: string; member: string; sku: string }
> = {
  large: {
    grid: 'grid-cols-2',
    box: 'p-4',
    name: 'text-base font-semibold',
    price: 'text-3xl font-bold',
    member: 'text-xl font-semibold text-orange-600',
    sku: 'text-xs text-gray-500',
  },
  small: {
    grid: 'grid-cols-4',
    box: 'p-2',
    name: 'text-xs font-semibold',
    price: 'text-xl font-bold',
    member: 'text-sm font-semibold text-orange-600',
    sku: 'text-[10px] text-gray-500',
  },
};

export default function LabelsPage() {
  const [keyword, setKeyword] = useState('');
  const [results, setResults] = useState<Product[]>([]);
  const [searching, setSearching] = useState(false);
  const [error, setError] = useState('');
  const [selected, setSelected] = useState<Record<string, Product>>({});
  const [size, setSize] = useState<LabelSize>('large');

  const selectedList = useMemo(() => Object.values(selected), [selected]);
  const allChecked = results.length > 0 && results.every((p) => selected[p.id]);

  async function search(e: React.FormEvent) {
    e.preventDefault();
    setSearching(true);
    setError('');
    try {
      const list = await api.adminListProducts({
        search: keyword.trim() || undefined,
        limit: 50,
      });
      setResults(list);
    } catch (err) {
      setError(errMessage(err));
    } finally {
      setSearching(false);
    }
  }

  function toggle(p: Product) {
    setSelected((prev) => {
      const next = { ...prev };
      if (next[p.id]) delete next[p.id];
      else next[p.id] = p;
      return next;
    });
  }

  function toggleAll() {
    setSelected((prev) => {
      const next = { ...prev };
      if (allChecked) {
        results.forEach((p) => delete next[p.id]);
      } else {
        results.forEach((p) => {
          next[p.id] = p;
        });
      }
      return next;
    });
  }

  const st = SIZE_STYLES[size];

  return (
    <div className="space-y-6">
      {/* 打印时只输出价签网格：其余元素全部隐藏，签内移除按钮不打印。 */}
      <style>{`
        @media print {
          body * { visibility: hidden; }
          .labels-print-area, .labels-print-area * { visibility: visible; }
          .labels-print-area { position: absolute; left: 0; top: 0; width: 100%; }
          .labels-print-area .label-remove { display: none; }
        }
      `}</style>

      <div>
        <h1 className="text-xl font-semibold">价签打印</h1>
        <p className="mt-1 text-sm text-gray-500">
          搜商品、勾选后生成价签：每张签同时印售价与会员价（售价 × 0.98），贴到货架上让顾客一眼看到价差。
          v1 为浏览器打印通用版面，签上只印 SKU 编号文本、不画条码图形。
        </p>
      </div>

      {error && (
        <div className="rounded bg-red-50 px-4 py-3 text-sm text-red-700">{error}</div>
      )}

      <form onSubmit={search} className="flex gap-2">
        <input
          value={keyword}
          onChange={(e) => setKeyword(e.target.value)}
          placeholder="搜商品名（留空显示最近商品）"
          className="w-80 rounded border px-3 py-2"
        />
        <button
          type="submit"
          disabled={searching}
          className="rounded bg-gray-800 px-4 py-2 text-white disabled:opacity-50"
        >
          {searching ? '搜索中…' : '搜索'}
        </button>
      </form>

      {results.length > 0 && (
        <div className="overflow-x-auto rounded-lg bg-white shadow">
          <table className="w-full text-left text-sm">
            <thead>
              <tr className="border-b bg-gray-50">
                <th className="px-4 py-2">
                  <input
                    type="checkbox"
                    checked={allChecked}
                    onChange={toggleAll}
                    aria-label="全选当前结果"
                  />
                </th>
                <th className="px-4 py-2 font-medium text-gray-600">商品</th>
                <th className="px-4 py-2 font-medium text-gray-600">售价</th>
                <th className="px-4 py-2 font-medium text-gray-600">库存 · 状态</th>
              </tr>
            </thead>
            <tbody>
              {results.map((p) => (
                <tr key={p.id} className="border-b last:border-0">
                  <td className="px-4 py-2">
                    <input
                      type="checkbox"
                      checked={!!selected[p.id]}
                      onChange={() => toggle(p)}
                      aria-label={`选择 ${p.title}`}
                    />
                  </td>
                  <td className="px-4 py-2">{p.title}</td>
                  <td className="px-4 py-2">
                    {p.min_price_cents != null ? `¥${yuan(p.min_price_cents)}` : '未定价'}
                  </td>
                  <td className="px-4 py-2 text-gray-500">
                    库存 {p.total_stock} · 状态 {p.status}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      <div className="flex flex-wrap items-center gap-3">
        <span className="text-sm text-gray-600">已选 {selectedList.length} 个商品</span>
        <div className="flex overflow-hidden rounded border">
          <button
            onClick={() => setSize('large')}
            className={`px-3 py-1 text-sm ${size === 'large' ? 'bg-gray-800 text-white' : 'bg-white'}`}
          >
            大签
          </button>
          <button
            onClick={() => setSize('small')}
            className={`px-3 py-1 text-sm ${size === 'small' ? 'bg-gray-800 text-white' : 'bg-white'}`}
          >
            小签
          </button>
        </div>
        <button
          onClick={() => setSelected({})}
          disabled={selectedList.length === 0}
          className="rounded border border-gray-300 px-3 py-1 text-sm disabled:opacity-50"
        >
          清空选择
        </button>
        <button
          onClick={() => window.print()}
          disabled={selectedList.length === 0}
          className="rounded bg-gray-800 px-4 py-2 text-white disabled:opacity-50"
        >
          打印价签
        </button>
        {selectedList.length === 0 && (
          <span className="text-sm text-gray-400">先在上面勾选商品，才能打印价签</span>
        )}
      </div>

      {selectedList.length > 0 && (
        <div>
          <h2 className="mb-2 text-base font-semibold">价签预览</h2>
          <div className={`labels-print-area grid gap-3 ${st.grid}`}>
            {selectedList.map((p) => (
              <div
                key={p.id}
                className={`relative rounded border border-gray-300 bg-white ${st.box}`}
              >
                <button
                  onClick={() => toggle(p)}
                  className="label-remove absolute right-1 top-1 px-1 text-gray-400 hover:text-gray-700"
                  aria-label={`移除 ${p.title}`}
                >
                  ×
                </button>
                <div className={st.name}>{p.title}</div>
                {p.min_price_cents != null ? (
                  <>
                    <div className={st.price}>¥{yuan(p.min_price_cents)}</div>
                    <div className={st.member}>
                      会员价 ¥{yuan(memberCents(p.min_price_cents))}
                    </div>
                  </>
                ) : (
                  <div className={st.price}>未定价</div>
                )}
                <div className={st.sku}>{p.variants[0]?.sku_code ?? '—'}</div>
              </div>
            ))}
          </div>
        </div>
      )}
    </div>
  );
}
