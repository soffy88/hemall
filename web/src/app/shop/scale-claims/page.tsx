'use client';

import { useCallback, useEffect, useRef, useState } from 'react';
import Link from 'next/link';
import { api } from '@/lib/api-client';
import { formatMoney } from '@/lib/format';
import { getCustomerAuth, initCustomerAuth } from '@/lib/customer-auth-store';
import { useToast } from '@/components/Toast';
import { errMessage } from '@/lib/errors';
import type { ScaleClaimLine, ScaleClaimQuote, ScalePieceItem } from '@/types/api';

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
  const [weigh, setWeigh] = useState<ScaleClaimLine[]>([]);
  const [pieces, setPieces] = useState<ScalePieceItem[]>([]);
  const [quote, setQuote] = useState<ScaleClaimQuote | null>(null);
  const [recent, setRecent] = useState<ScaleClaimLine[]>([]);
  const [busy, setBusy] = useState(false);
  // 首页扫码跳入(?code=)只自动提交一次
  const autoScannedRef = useRef(false);

  const refresh = useCallback(async () => {
    try {
      const [cart, r] = await Promise.all([api.scaleClaimsCart(), api.scaleClaimsRecent()]);
      setWeigh(cart.weigh_lines);
      setPieces(cart.piece_items);
      setQuote(cart.quote);
      setRecent(r.lines);
    } catch (e) {
      show(errMessage(e, '加载购物车失败'), 'error');
    }
  }, [show]);

  useEffect(() => {
    initCustomerAuth();
    const auth = getCustomerAuth();
    setLoggedIn(Boolean(auth));
    setReady(true);
    // 首页搜索框扫描键扫到的码:?code= 预填,已登录则自动入车/认领一次。
    const code = new URLSearchParams(window.location.search).get('code')?.trim();
    if (code) setBarcode(code);
    if (auth) {
      void refresh();
      if (code && code.length >= 8 && !autoScannedRef.current) {
        autoScannedRef.current = true;
        setBusy(true);
        api
          .scaleClaimsScan(code)
          .then(() => {
            setBarcode('');
            show('已加入购物车', 'success');
            return refresh();
          })
          .catch((e) => show(errMessage(e, '扫码加入失败'), 'error'))
          .finally(() => setBusy(false));
      }
    }
  }, [refresh, show]);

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
        <h1 className="text-xl font-bold">🛒 自助扫码购</h1>
        <p className="text-sm text-slate-600">请先登录会员账号，再扫码自助购物。</p>
        <Link href="/shop/login" className="inline-block rounded bg-emerald-600 px-4 py-2 text-white">
          去登录
        </Link>
      </main>
    );
  }

  const empty = weigh.length === 0 && pieces.length === 0;

  return (
    <main className="mx-auto max-w-2xl space-y-6 p-4 sm:p-6">
      <h1 className="text-xl font-bold">🛒 自助扫码购</h1>

      <section className="space-y-2 rounded-lg border bg-white p-4">
        <h2 className="font-semibold">扫码加入购物车</h2>
        <p className="text-sm text-slate-500">
          扫（或输入）商品条码：包装商品直接入车；称重商品扫标签条码即可认领入车。
        </p>
        <div className="flex gap-2">
          <input
            value={barcode}
            onChange={(e) => setBarcode(e.target.value.trim())}
            placeholder="输入条码号"
            inputMode="numeric"
            className="min-w-0 flex-1 rounded border px-3 py-2"
          />
          <button
            disabled={busy || barcode.length < 8}
            onClick={() =>
              void act(async () => {
                const out = await api.scaleClaimsScan(barcode);
                setBarcode('');
                return out;
              }, '已加入购物车')
            }
            className="rounded bg-emerald-600 px-4 py-2 text-white disabled:opacity-50"
          >
            加入
          </button>
        </div>
      </section>

      <section className="space-y-2 rounded-lg border bg-white p-4">
        <h2 className="font-semibold">我的购物车</h2>
        {empty && <p className="text-sm text-slate-500">购物车是空的，扫商品条码开始吧。</p>}

        {weigh.map((line) => (
          <div key={line.id} className="flex items-center justify-between gap-2 border-b py-2">
            <div>
              <div className="font-medium">
                {line.name} <span className="ml-1 rounded bg-sky-100 px-1 text-xs text-sky-700">称重</span>
              </div>
              <div className="text-sm text-slate-500">{lineMeta(line)}</div>
            </div>
            <div className="flex items-center gap-3">
              <span className="font-semibold">{formatMoney(line.amount_cents)}</span>
              <button
                disabled={busy}
                aria-label="移除"
                onClick={() => void act(() => api.scaleReleaseClaim(line.id), '已移除')}
                className="rounded border px-2 py-0.5 text-slate-500"
              >
                ✕
              </button>
            </div>
          </div>
        ))}

        {pieces.map((item) => (
          <div key={item.id} className="flex items-center justify-between gap-2 border-b py-2">
            <div>
              <div className="font-medium">
                {item.name} <span className="ml-1 rounded bg-amber-100 px-1 text-xs text-amber-700">扫码</span>
              </div>
              <div className="text-sm text-slate-500">单价 {formatMoney(item.unit_price_cents)}</div>
            </div>
            <div className="flex items-center gap-2">
              <button
                disabled={busy}
                aria-label="减少"
                onClick={() =>
                  void act(
                    () => api.scaleSetCartQty(item.id, Math.max(0, item.quantity - 1)),
                    '已更新',
                  )
                }
                className="rounded border px-2 py-0.5"
              >
                −
              </button>
              <span className="w-6 text-center">{item.quantity}</span>
              <button
                disabled={busy}
                aria-label="增加"
                onClick={() =>
                  void act(() => api.scaleSetCartQty(item.id, item.quantity + 1), '已更新')
                }
                className="rounded border px-2 py-0.5"
              >
                +
              </button>
              <span className="w-16 text-right font-semibold">{formatMoney(item.amount_cents)}</span>
              <button
                disabled={busy}
                aria-label="移除"
                onClick={() => void act(() => api.scaleRemoveCartItem(item.id), '已移除')}
                className="rounded border px-2 py-0.5 text-slate-500"
              >
                ✕
              </button>
            </div>
          </div>
        ))}

        {quote && !empty && (
          <div className="space-y-1 rounded bg-slate-50 p-3 text-sm">
            <div className="flex justify-between"><span>合计</span><span>{formatMoney(quote.subtotal_cents)}</span></div>
            {quote.member_discount_cents > 0 && (
              <div className="flex justify-between text-emerald-700"><span>会员价优惠</span><span>-{formatMoney(quote.member_discount_cents)}</span></div>
            )}
            {(quote.member_day_cents ?? 0) > 0 && (
              <div className="flex justify-between text-red-600"><span>会员日特价</span><span>-{formatMoney(quote.member_day_cents ?? 0)}</span></div>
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
