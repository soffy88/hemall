'use client';

import { useCallback, useEffect, useState } from 'react';
import { api } from '@/lib/api-client';
import { errMessage } from '@/lib/errors';
import type { MemberDayPriceItem } from '@/types/api';

function yuan(cents: number | null | undefined): string {
  return cents == null ? '—' : `¥${(cents / 100).toFixed(2)}`;
}

function unitLabel(item: MemberDayPriceItem): string {
  return item.pricing_mode === 'weight' ? '/斤' : '/件';
}

/** 会员日特价管理（v4 M8）：每周六选 1–2 个商品设会员特价。
 *  特价只在周六对会员生效、不叠 98 折、非会员不享；提前设置会在商城
 *  商品卡以「周六会员特价」预告展示，周六当天变为生效价标识。 */
export default function MemberDayAdminPage() {
  const [isMemberDay, setIsMemberDay] = useState(false);
  const [items, setItems] = useState<MemberDayPriceItem[]>([]);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [query, setQuery] = useState('');
  const [results, setResults] = useState<MemberDayPriceItem[]>([]);
  const [searched, setSearched] = useState(false);
  const [draft, setDraft] = useState<Record<string, string>>({});

  const load = useCallback(async () => {
    try {
      const res = await api.memberDayPriceList();
      setIsMemberDay(res.is_member_day);
      setItems(res.items);
      setError('');
    } catch (e) {
      setError(errMessage(e, '加载失败（请确认已用员工账号登录）'));
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  const act = async (fn: () => Promise<unknown>, okMsg: string) => {
    setBusy(true);
    try {
      await fn();
      alert(okMsg);
      await load();
      if (searched && query.trim()) {
        const res = await api.memberDayPriceSearch(query.trim());
        setResults(res.items);
      }
    } catch (e) {
      alert(errMessage(e, '操作失败'));
    } finally {
      setBusy(false);
    }
  };

  const search = async () => {
    const q = query.trim();
    if (!q) return;
    setBusy(true);
    try {
      const res = await api.memberDayPriceSearch(q);
      setResults(res.items);
      setSearched(true);
      setError('');
    } catch (e) {
      setError(errMessage(e, '搜索失败'));
    } finally {
      setBusy(false);
    }
  };

  const save = (item: MemberDayPriceItem) =>
    act(async () => {
      const raw = (draft[item.variant_id] ?? '').trim();
      const yuanValue = Number(raw);
      if (!raw || !Number.isFinite(yuanValue) || yuanValue <= 0) {
        throw new Error('请填大于 0 的特价（元）');
      }
      const cents = Math.round(yuanValue * 100);
      const unit = item.effective_unit_price_cents;
      if (unit != null && cents >= unit) {
        throw new Error(`特价须低于标价 ${yuan(unit)}${unitLabel(item)}`);
      }
      await api.memberDayPriceSet(item.variant_id, cents);
    }, `已设置：${item.title} 周六会员特价 ${yuan(Math.round(Number(draft[item.variant_id]) * 100))}${unitLabel(item)}`);

  const clear = (item: MemberDayPriceItem) =>
    act(
      () => api.memberDayPriceSet(item.variant_id, null),
      `已清除：${item.title} 的会员日特价`,
    );

  const row = (item: MemberDayPriceItem) => (
    <div
      key={item.variant_id}
      className="flex flex-wrap items-center gap-2 border-b py-2 last:border-0"
    >
      <div className="min-w-48 flex-1">
        <div className="font-medium">
          {item.title}
          {item.product_status !== 'published' && (
            <span className="ml-2 rounded bg-slate-100 px-1.5 py-0.5 text-xs text-slate-500">
              {item.product_status === 'draft' ? '草稿·未上架' : item.product_status}
            </span>
          )}
          {(item.voucher_excluded || item.night_clearance) && (
            <span className="ml-2 rounded bg-red-50 px-1.5 py-0.5 text-xs text-red-600">
              除外品·特价不生效
            </span>
          )}
        </div>
        <div className="text-sm text-slate-500">
          {item.sku_code}
          {item.barcode ? ` · 条码 ${item.barcode}` : ''} · 标价{' '}
          {yuan(item.effective_unit_price_cents)}
          {unitLabel(item)}
          {item.member_day_price_cents != null && (
            <span className="ml-2 font-semibold text-red-600">
              现特价 {yuan(item.member_day_price_cents)}
              {unitLabel(item)}
            </span>
          )}
        </div>
      </div>
      <input
        value={
          draft[item.variant_id] ??
          (item.member_day_price_cents == null
            ? ''
            : (item.member_day_price_cents / 100).toFixed(2))
        }
        onChange={(e) => setDraft((d) => ({ ...d, [item.variant_id]: e.target.value }))}
        placeholder={`特价（元${unitLabel(item)}）`}
        inputMode="decimal"
        className="w-36 rounded border px-2 py-1.5"
      />
      <button
        disabled={busy}
        onClick={() => void save(item)}
        className="rounded bg-emerald-600 px-3 py-1.5 text-white disabled:opacity-50"
      >
        保存特价
      </button>
      {item.member_day_price_cents != null && (
        <button
          disabled={busy}
          onClick={() => void clear(item)}
          className="rounded border px-3 py-1.5 text-red-600 disabled:opacity-50"
        >
          清除
        </button>
      )}
    </div>
  );

  return (
    <main className="space-y-6 p-4 sm:p-6">
      <h1 className="text-xl font-bold">会员日特价</h1>
      <p className="text-sm text-slate-500">
        每周六为会员日：选 1–2 个商品设会员特价，会员当天按特价购买（不叠 98 折、非会员不享，
        特价行不计购物券满 29 池）。提前设置会在商城以「周六会员特价」预告展示；
        称重品按元/斤填、按件品按元/件填。
        {isMemberDay ? (
          <span className="ml-1 font-semibold text-red-600">今天是周六，特价正在生效。</span>
        ) : (
          <span className="ml-1">今天不是周六，特价暂不生效（商城显示预告）。</span>
        )}
      </p>
      {error && <p className="rounded bg-red-50 p-3 text-sm text-red-700">{error}</p>}

      <section className="space-y-3 rounded-lg border bg-white p-4">
        <h2 className="font-semibold">已设特价（{items.length}）</h2>
        {items.length === 0 && (
          <p className="text-sm text-slate-500">暂未设置任何会员日特价，在下方搜索商品设置。</p>
        )}
        {items.map(row)}
      </section>

      <section className="space-y-3 rounded-lg border bg-white p-4">
        <h2 className="font-semibold">搜索商品设置特价</h2>
        <div className="flex flex-wrap items-center gap-2">
          <input
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === 'Enter') void search();
            }}
            placeholder="品名 / SKU / 条码"
            className="w-64 rounded border px-2 py-1.5"
          />
          <button
            disabled={busy || !query.trim()}
            onClick={() => void search()}
            className="rounded bg-emerald-600 px-3 py-1.5 text-white disabled:opacity-50"
          >
            搜索
          </button>
        </div>
        {searched && results.length === 0 && (
          <p className="text-sm text-slate-500">没找到匹配的商品。</p>
        )}
        {results.map(row)}
      </section>
    </main>
  );
}
