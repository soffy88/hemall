'use client';

import { useCallback, useEffect, useState } from 'react';
import { api } from '@/lib/api-client';
import { formatMoney } from '@/lib/format';
import { errMessage } from '@/lib/errors';
import type { PrepackBoardResponse } from '@/types/api';

function shanghaiToday(): string {
  return new Date().toLocaleDateString('en-CA', { timeZone: 'Asia/Shanghai' });
}

export default function PrepackBoardPage() {
  const [day, setDay] = useState(shanghaiToday());
  const [board, setBoard] = useState<PrepackBoardResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [ok, setOk] = useState('');
  const [voidingId, setVoidingId] = useState('');

  const load = useCallback(() => {
    setLoading(true);
    api
      .scalePrepackBoard(day)
      .then(setBoard)
      .catch((e) => setError(errMessage(e)))
      .finally(() => setLoading(false));
  }, [day]);

  useEffect(() => {
    load();
  }, [load]);

  async function voidLine(lineId: string, name: string) {
    if (!window.confirm(`作废这一包「${name}」？作废后不能结算。`)) return;
    setVoidingId(lineId);
    setError('');
    setOk('');
    try {
      await api.scaleVoidPendingLine(lineId);
      setOk(`已作废：${name}`);
      load();
    } catch (e) {
      setError(errMessage(e));
    } finally {
      setVoidingId('');
    }
  }

  const t = board?.totals;

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <h1 className="text-xl font-semibold">预包装工作台</h1>
          <p className="mt-1 text-sm text-gray-500">
            秤上打签的每一包都在这里：预包装上架的和顾客自助称重的都算。
            看售出率安排明天打包量；卖不掉或打错签的包，在待售明细里作废。
          </p>
        </div>
        <label className="block">
          <span className="text-sm text-gray-600">日期</span>
          <input
            type="date"
            value={day}
            onChange={(e) => setDay(e.target.value)}
            className="mt-1 block rounded border px-3 py-2"
          />
        </label>
      </div>

      {error && (
        <div className="rounded bg-red-50 px-4 py-3 text-sm text-red-700">{error}</div>
      )}
      {ok && (
        <div className="rounded bg-green-50 px-4 py-3 text-sm text-green-700">{ok}</div>
      )}

      <div className="grid grid-cols-2 gap-3 md:grid-cols-5">
        {[
          ['今日打签', t ? `${t.packs} 包` : '—', ''],
          ['已售出', t ? `${t.settled} 包` : '—', 'text-emerald-600'],
          ['待售', t ? `${t.pending} 包` : '—', 'text-amber-600'],
          ['待售金额', t ? formatMoney(t.pending_amount_cents) : '—', ''],
          ['已作废', t ? `${t.void} 包` : '—', 'text-gray-400'],
        ].map(([label, value, cls]) => (
          <div key={label} className="rounded-lg bg-white p-3 shadow-sm">
            <div className="text-sm text-gray-500">{label}</div>
            <div className={`mt-1 text-2xl font-semibold ${cls}`}>{value}</div>
          </div>
        ))}
      </div>

      <div className="overflow-x-auto rounded-lg bg-white shadow">
        <table className="w-full text-left text-sm">
          <thead>
            <tr className="border-b bg-gray-50">
              <th className="px-4 py-2 font-medium text-gray-600">商品</th>
              <th className="px-4 py-2 font-medium text-gray-600">包数（待售/售出/作废）</th>
              <th className="px-4 py-2 font-medium text-gray-600">总重量/数量</th>
              <th className="px-4 py-2 font-medium text-gray-600">待售金额</th>
              <th className="px-4 py-2 font-medium text-gray-600">已售金额</th>
              <th className="px-4 py-2 font-medium text-gray-600">售出率</th>
            </tr>
          </thead>
          <tbody>
            {(board?.groups ?? []).map((g) => (
              <tr key={`${g.sku_code}-${g.pricing_mode}`} className="border-b last:border-0">
                <td className="px-4 py-2">
                  {g.name}
                  <span className="ml-1 text-xs text-gray-400">{g.sku_code}</span>
                </td>
                <td className="px-4 py-2">
                  {g.packs}（{g.pending}/{g.settled}/{g.void}）
                </td>
                <td className="px-4 py-2">
                  {g.pricing_mode === 'weight'
                    ? `${(g.weight_grams / 1000).toFixed(2)} kg`
                    : `${g.quantity} 件`}
                </td>
                <td className="px-4 py-2">{formatMoney(g.pending_amount_cents)}</td>
                <td className="px-4 py-2">{formatMoney(g.settled_amount_cents)}</td>
                <td className="px-4 py-2">
                  {g.sell_through == null
                    ? '—'
                    : `${Math.round(g.sell_through * 100)}%`}
                </td>
              </tr>
            ))}
            {!loading && (board?.groups.length ?? 0) === 0 && (
              <tr>
                <td colSpan={6} className="px-4 py-6 text-center text-gray-400">
                  这天还没有打签记录
                </td>
              </tr>
            )}
          </tbody>
        </table>
      </div>

      <div>
        <h2 className="mb-2 text-base font-semibold">
          待售明细（{board?.pending_lines.length ?? 0} 包）
        </h2>
        <div className="overflow-x-auto rounded-lg bg-white shadow">
          <table className="w-full text-left text-sm">
            <thead>
              <tr className="border-b bg-gray-50">
                <th className="px-4 py-2 font-medium text-gray-600">时间</th>
                <th className="px-4 py-2 font-medium text-gray-600">商品</th>
                <th className="px-4 py-2 font-medium text-gray-600">重量/数量</th>
                <th className="px-4 py-2 font-medium text-gray-600">金额</th>
                <th className="px-4 py-2 font-medium text-gray-600">核对</th>
                <th className="px-4 py-2 font-medium text-gray-600">操作</th>
              </tr>
            </thead>
            <tbody>
              {(board?.pending_lines ?? []).map((l) => (
                <tr key={l.id} className="border-b last:border-0">
                  <td className="whitespace-nowrap px-4 py-2 text-gray-500">
                    {new Date(l.created_at).toLocaleTimeString('zh-CN', {
                      timeZone: 'Asia/Shanghai',
                      hour12: false,
                    })}
                  </td>
                  <td className="px-4 py-2">{l.name}</td>
                  <td className="px-4 py-2">
                    {l.pricing_mode === 'weight'
                      ? `${l.weight_grams ?? 0} g`
                      : `${l.quantity ?? 0} 件`}
                  </td>
                  <td className="px-4 py-2">{formatMoney(l.amount_cents)}</td>
                  <td className="px-4 py-2">
                    {l.price_match ? (
                      <span className="text-gray-400">一致</span>
                    ) : (
                      <span className="text-red-600">秤价不符</span>
                    )}
                  </td>
                  <td className="px-4 py-2">
                    <button
                      onClick={() => voidLine(l.id, l.name)}
                      disabled={voidingId === l.id}
                      className="rounded border border-gray-300 px-3 py-1 disabled:opacity-50"
                    >
                      作废
                    </button>
                  </td>
                </tr>
              ))}
              {(board?.pending_lines.length ?? 0) === 0 && (
                <tr>
                  <td colSpan={6} className="px-4 py-6 text-center text-gray-400">
                    没有待售的包
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        </div>
      </div>
    </div>
  );
}
