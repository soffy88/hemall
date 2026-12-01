'use client';

import { useCallback, useEffect, useState } from 'react';
import Link from 'next/link';
import { api } from '@/lib/api-client';
import { formatMoney } from '@/lib/format';
import { getCustomerAuth, initCustomerAuth } from '@/lib/customer-auth-store';
import { useToast } from '@/components/Toast';
import { errMessage } from '@/lib/errors';
import type { ScaleClaimLine, ScaleClaimQuote } from '@/types/api';

export const dynamic = 'force-dynamic';

function lineMeta(line: ScaleClaimLine): string {
  const qty =
    line.pricing_mode === 'weight'
      ? `${line.weight_grams ?? 0} 克`
      : `× ${line.quantity ?? 0}`;
  const time = line.created_at
    ? new Date(line.created_at).toLocaleTimeString('zh-CN', {
        hour: '2-digit',
        minute: '2-digit',
      })
    : '';
  return `${qty} · ${time}`;
}

export default function ScaleClaimsPage() {
  const show = useToast();
  const [ready, setReady] = useState(false);
  const [loggedIn, setLoggedIn] = useState(false);
  const [barcode, setBarcode] = useState('');
  const [mine, setMine] = useState<ScaleClaimLine[]>([]);
  const [quote, setQuote] = useState<ScaleClaimQuote | null>(null);
  const [recent, setRecent] = useState<ScaleClaimLine[]>([]);
  const [busy, setBusy] = useState(false);

  const refresh = useCallback(async () => {
    try {
      const [m, r] = await Promise.all([api.scaleClaimsMine(), api.scaleClaimsRecent()]);
      setMine(m.lines);
      setQuote(m.quote);
      setRecent(r.lines);
    } catch (e) {
      show(errMessage(e, '加载待结算记录失败'), 'error');
    }
  }, [show]);

  useEffect(() => {
    initCustomerAuth();
    const auth = getCustomerAuth();
    setLoggedIn(Boolean(auth));
    setReady(true);
    if (auth) void refresh();
  }, [refresh]);

  const act = async (fn: () => Promise<unknown>, okMsg: string) => {
    setBusy(true);
    try {
      await fn();
      show(okMsg, 'success');
      await refresh();
    } catch (e) {
      show(errMessage(e, '操作失败'), 'error');
    } finally {
      setBusy(false);
    }
  };

  if (!ready) return <main className="mx-auto max-w-2xl p-6">加载中…</main>;

  if (!loggedIn) {
    return (
      <main className="mx-auto max-w-2xl space-y-4 p-6">
        <h1 className="text-xl font-bold">🧾 我的称重待结算</h1>
        <p className="text-sm text-slate-600">请先登录会员账号，再认领你在自助秤上称的商品。</p>
        <Link href="/shop/login" className="inline-block rounded bg-emerald-600 px-4 py-2 text-white">
          去登录
        </Link>
      </main>
    );
  }

  return (
    <main className="mx-auto max-w-2xl space-y-6 p-4 sm:p-6">
      <h1 className="text-xl font-bold">🧾 我的称重待结算</h1>

      <section className="space-y-2 rounded-lg border bg-white p-4">
        <h2 className="font-semibold">扫签认领</h2>
        <p className="text-sm text-slate-500">
          输入称重标签条码下方的数字（18 位），即可把那一笔认领到你的账户。
        </p>
        <div className="flex gap-2">
          <input
            value={barcode}
            onChange={(e) => setBarcode(e.target.value.trim())}
            placeholder="如 233001100097001629"
            inputMode="numeric"
            className="min-w-0 flex-1 rounded border px-3 py-2"
          />
          <button
            disabled={busy || barcode.length < 10}
            onClick={() =>
              void act(async () => {
                await api.scaleClaimsScan(barcode);
                setBarcode('');
              }, '认领成功')
            }
            className="rounded bg-emerald-600 px-4 py-2 text-white disabled:opacity-50"
          >
            认领
          </button>
        </div>
      </section>

      <section className="space-y-2 rounded-lg border bg-white p-4">
        <h2 className="font-semibold">我认领的（{mine.length}）</h2>
        {mine.length === 0 && <p className="text-sm text-slate-500">还没有认领的记录。</p>}
        {mine.map((line) => (
          <div key={line.id} className="flex items-center justify-between gap-2 border-b py-2 last:border-0">
            <div>
              <div className="font-medium">{line.name}</div>
              <div className="text-sm text-slate-500">{lineMeta(line)}</div>
            </div>
            <div className="flex items-center gap-3">
              <span className="font-semibold">{formatMoney(line.amount_cents)}</span>
              <button
                disabled={busy}
                onClick={() => void act(() => api.scaleReleaseClaim(line.id), '已释放')}
                className="text-sm text-slate-500 underline"
              >
                释放
              </button>
            </div>
          </div>
        ))}
        {quote && mine.length > 0 && (
          <div className="space-y-1 rounded bg-slate-50 p-3 text-sm">
            <div className="flex justify-between"><span>合计</span><span>{formatMoney(quote.subtotal_cents)}</span></div>
            {quote.member_discount_cents > 0 && (
              <div className="flex justify-between text-emerald-700"><span>会员价优惠</span><span>-{formatMoney(quote.member_discount_cents)}</span></div>
            )}
            {quote.voucher_cents > 0 && (
              <div className="flex justify-between text-emerald-700"><span>购物券</span><span>-{formatMoney(quote.voucher_cents)}</span></div>
            )}
            {quote.cash_voucher_cents > 0 && (
              <div className="flex justify-between text-emerald-700"><span>代金券</span><span>-{formatMoney(quote.cash_voucher_cents)}</span></div>
            )}
            <div className="flex justify-between border-t pt-1 text-base font-bold">
              <span>应付（试算）</span><span>{formatMoney(quote.payable_cents)}</span>
            </div>
            <p className="text-xs text-slate-400">试算金额，正式结算时复核。微信自助付款开通中，暂请到收银台结算。</p>
          </div>
        )}
      </section>

      <section className="space-y-2 rounded-lg border bg-white p-4">
        <h2 className="font-semibold">最近的称重记录</h2>
        <p className="text-sm text-slate-500">标签不好扫时，从这里按商品和时间认领自己的一笔（仅显示近 2 小时）。</p>
        {recent.length === 0 && <p className="text-sm text-slate-500">暂无未认领记录。</p>}
        {recent.map((line) => (
          <div key={line.id} className="flex items-center justify-between gap-2 border-b py-2 last:border-0">
            <div>
              <div className="font-medium">{line.name}</div>
              <div className="text-sm text-slate-500">{lineMeta(line)}</div>
            </div>
            <div className="flex items-center gap-3">
              <span className="font-semibold">{formatMoney(line.amount_cents)}</span>
              <button
                disabled={busy}
                onClick={() => void act(() => api.scaleClaimById(line.id), '认领成功')}
                className="rounded bg-emerald-600 px-3 py-1 text-sm text-white disabled:opacity-50"
              >
                认领
              </button>
            </div>
          </div>
        ))}
      </section>
    </main>
  );
}
