'use client';

import { useCallback, useEffect, useState } from 'react';
import { api } from '@/lib/api-client';
import { errMessage } from '@/lib/errors';
import type { Product, SoldoutListResponse } from '@/types/api';

export default function SoldoutPage() {
  const [data, setData] = useState<SoldoutListResponse | null>(null);
  const [error, setError] = useState('');
  const [ok, setOk] = useState('');
  const [keyword, setKeyword] = useState('');
  const [results, setResults] = useState<Product[]>([]);
  const [searching, setSearching] = useState(false);
  const [busyId, setBusyId] = useState('');

  const load = useCallback(() => {
    api
      .adminSoldoutList()
      .then(setData)
      .catch((e) => setError(errMessage(e)));
  }, []);

  useEffect(() => {
    load();
  }, [load]);

  async function search(e: React.FormEvent) {
    e.preventDefault();
    setSearching(true);
    setError('');
    try {
      const list = await api.adminListProducts({
        search: keyword.trim() || undefined,
        limit: 20,
      });
      setResults(list);
    } catch (err) {
      setError(errMessage(err));
    } finally {
      setSearching(false);
    }
  }

  async function setSoldout(p: Product) {
    setBusyId(p.id);
    setError('');
    setOk('');
    try {
      await api.adminSetSoldout(p.id);
      setOk(`已设为今日沽清：${p.title}`);
      load();
    } catch (err) {
      setError(errMessage(err));
    } finally {
      setBusyId('');
    }
  }

  async function clearSoldout(productId: string, title: string | null) {
    setBusyId(productId);
    setError('');
    setOk('');
    try {
      await api.adminClearSoldout(productId);
      setOk(`已取消沽清：${title ?? productId}`);
      load();
    } catch (err) {
      setError(errMessage(err));
    } finally {
      setBusyId('');
    }
  }

  const soldoutIds = new Set((data?.items ?? []).map((i) => i.product_id));

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-xl font-semibold">沽清管理</h1>
        <p className="mt-1 text-sm text-gray-500">
          实物卖完但系统还有库存时，在这里设为沽清：顾客端当天立即停售（列表显示「今日售罄」、加购拦截），
          次日自动失效，不用再手动恢复。柜台结算不受影响，店员按实物判断。
        </p>
      </div>

      {error && (
        <div className="rounded bg-red-50 px-4 py-3 text-sm text-red-700">{error}</div>
      )}
      {ok && (
        <div className="rounded bg-green-50 px-4 py-3 text-sm text-green-700">{ok}</div>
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
            <tbody>
              {results.map((p) => (
                <tr key={p.id} className="border-b last:border-0">
                  <td className="px-4 py-2">{p.title}</td>
                  <td className="px-4 py-2 text-gray-500">
                    库存 {p.total_stock} · 状态 {p.status}
                  </td>
                  <td className="px-4 py-2 text-right">
                    {soldoutIds.has(p.id) ? (
                      <span className="text-gray-400">已沽清</span>
                    ) : (
                      <button
                        onClick={() => setSoldout(p)}
                        disabled={busyId === p.id}
                        className="rounded bg-red-600 px-3 py-1 text-white disabled:opacity-50"
                      >
                        设为沽清
                      </button>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      <div>
        <h2 className="mb-2 text-base font-semibold">
          今日沽清（{data?.date ?? ''}）共 {data?.items.length ?? 0} 个
        </h2>
        <div className="overflow-x-auto rounded-lg bg-white shadow">
          <table className="w-full text-left text-sm">
            <thead>
              <tr className="border-b bg-gray-50">
                <th className="px-4 py-2 font-medium text-gray-600">商品</th>
                <th className="px-4 py-2 font-medium text-gray-600">标记时间</th>
                <th className="px-4 py-2 font-medium text-gray-600">经办</th>
                <th className="px-4 py-2 font-medium text-gray-600">操作</th>
              </tr>
            </thead>
            <tbody>
              {(data?.items ?? []).map((it) => (
                <tr key={it.product_id} className="border-b last:border-0">
                  <td className="px-4 py-2">{it.title ?? it.product_id}</td>
                  <td className="px-4 py-2 text-gray-500">
                    {it.created_at
                      ? new Date(it.created_at).toLocaleTimeString('zh-CN', {
                          timeZone: 'Asia/Shanghai',
                          hour12: false,
                        })
                      : '—'}
                  </td>
                  <td className="px-4 py-2 text-gray-500">{it.operator_id ?? '—'}</td>
                  <td className="px-4 py-2">
                    <button
                      onClick={() => clearSoldout(it.product_id, it.title)}
                      disabled={busyId === it.product_id}
                      className="rounded border border-gray-300 px-3 py-1 disabled:opacity-50"
                    >
                      取消沽清
                    </button>
                  </td>
                </tr>
              ))}
              {(data?.items.length ?? 0) === 0 && (
                <tr>
                  <td colSpan={4} className="px-4 py-6 text-center text-gray-400">
                    今天还没有沽清的商品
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
