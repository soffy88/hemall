'use client';

import { useCallback, useEffect, useState } from 'react';
import Link from 'next/link';
import { api } from '@/lib/api-client';
import { formatMoney } from '@/lib/format';
import { getCustomerAuth, initCustomerAuth } from '@/lib/customer-auth-store';
import { useToast } from '@/components/Toast';
import { errMessage } from '@/lib/errors';
import type { LotteryDraw, LotteryStatus } from '@/types/api';

export const dynamic = 'force-dynamic';

const TIER_LABEL: Record<number, string> = {
  1: '一等奖',
  2: '二等奖',
  3: '三等奖',
  4: '四等奖',
  5: '五等奖',
};

function drawNote(draw: LotteryDraw): string {
  if (draw.prize_kind === 'shopping_voucher') {
    return '购物券已存入账户，满 29 元可用，30 天内有效';
  }
  if (draw.redemption_status === 'redeemed') return '实物奖已领取';
  return '实物奖请到店领取（开业后凭本记录领取）';
}

export default function LotteryPage() {
  const show = useToast();
  const [ready, setReady] = useState(false);
  const [loggedIn, setLoggedIn] = useState(false);
  const [status, setStatus] = useState<LotteryStatus | null>(null);
  const [busy, setBusy] = useState(false);
  const [lastDraw, setLastDraw] = useState<LotteryDraw | null>(null);

  const refresh = useCallback(async () => {
    try {
      setStatus(await api.lotteryStatus());
    } catch (e) {
      show(errMessage(e, '加载抽奖信息失败'), 'error');
    }
  }, [show]);

  useEffect(() => {
    initCustomerAuth();
    const auth = getCustomerAuth();
    setLoggedIn(Boolean(auth));
    setReady(true);
    if (auth) void refresh();
  }, [refresh]);

  if (!ready) return <main className="mx-auto max-w-2xl p-6">加载中…</main>;

  if (!loggedIn) {
    return (
      <main className="mx-auto max-w-2xl space-y-4 p-6">
        <h1 className="text-xl font-bold">🎁 注册抽奖</h1>
        <p className="text-sm text-slate-600">请先登录会员账号，再来抽奖（注册即有 1 次机会，100% 中奖）。</p>
        <Link href="/shop/login" className="inline-block rounded bg-emerald-600 px-4 py-2 text-white">
          去登录
        </Link>
      </main>
    );
  }

  const campaign = status?.campaign;
  const canDraw = Boolean(campaign?.open_now) && (status?.chances_left ?? 0) > 0;

  const doDraw = async () => {
    setBusy(true);
    try {
      const out = await api.lotteryDraw();
      setLastDraw(out.draw);
      show(`恭喜抽中${TIER_LABEL[out.draw.prize_tier ?? 0] ?? ''}：${out.draw.prize_name ?? ''}`, 'success');
      await refresh();
    } catch (e) {
      show(errMessage(e, '抽奖失败'), 'error');
    } finally {
      setBusy(false);
    }
  };

  return (
    <main className="mx-auto max-w-2xl space-y-6 p-4 sm:p-6">
      <h1 className="text-xl font-bold">🎁 注册抽奖</h1>

      <section className="space-y-3 rounded-lg border bg-white p-4">
        {campaign && !campaign.open_now && (
          <p className="text-sm text-amber-700">
            {campaign.recurring_enabled
              ? '常态化开放：每周六（会员日）和每月最后一天（抽奖日）当天可抽，开放日打开本页即自动获得 1 次机会。'
              : campaign.enabled
                ? `活动时间：${campaign.starts_at ? new Date(campaign.starts_at).toLocaleString('zh-CN') : ''} 至 ${campaign.ends_at ? new Date(campaign.ends_at).toLocaleString('zh-CN') : ''}，活动期间内可抽奖。`
                : '活动暂未开放，敬请期待。'}
          </p>
        )}
        <p className="text-sm text-slate-600">
          您有 <span className="text-base font-bold text-emerald-700">{status?.chances_left ?? 0}</span> 次抽奖机会（注册礼 1 次；每周六会员日、每月最后一天抽奖日各 +1，没用完可攒着）
        </p>
        <button
          disabled={busy || !canDraw}
          onClick={() => void doDraw()}
          className="w-full rounded bg-emerald-600 px-4 py-3 text-lg font-semibold text-white disabled:opacity-50"
        >
          {busy ? '抽奖中…' : canDraw ? '立即抽奖' : '暂无可用机会'}
        </button>
        {lastDraw && (
          <div className="rounded border border-emerald-200 bg-emerald-50 p-3 text-center">
            <div className="text-lg font-bold text-emerald-800">
              🎉 {TIER_LABEL[lastDraw.prize_tier ?? 0] ?? ''} · {lastDraw.prize_name}
            </div>
            <div className="mt-1 text-sm text-emerald-700">{drawNote(lastDraw)}</div>
          </div>
        )}
      </section>

      <section className="space-y-2 rounded-lg border bg-white p-4">
        <h2 className="font-semibold">奖品一览</h2>
        {(status?.prizes ?? []).map((p) => (
          <div key={p.id} className="flex items-center justify-between border-b py-2 last:border-0">
            <div>
              <span className="font-medium">{TIER_LABEL[p.tier] ?? ''}</span>
              <span className="ml-2">{p.name}</span>
              {p.kind === 'shopping_voucher' && (
                <span className="ml-2 text-sm text-slate-500">{formatMoney(p.amount_cents)} · 满 29 可用</span>
              )}
              {p.kind === 'physical' && <span className="ml-2 text-sm text-slate-500">到店领取</span>}
            </div>
            <span className="text-sm text-slate-500">中奖率 {(p.probability_bp / 100).toFixed(0)}%</span>
          </div>
        ))}
      </section>

      <section className="space-y-2 rounded-lg border bg-white p-4">
        <h2 className="font-semibold">我的奖品</h2>
        {(status?.draws ?? []).length === 0 && (
          <p className="text-sm text-slate-500">还没有抽过奖，快用掉您的机会吧。</p>
        )}
        {(status?.draws ?? []).map((d) => (
          <div key={d.id} className="flex items-center justify-between border-b py-2 last:border-0">
            <div>
              <div className="font-medium">
                {TIER_LABEL[d.prize_tier ?? 0] ?? ''} · {d.prize_name}
              </div>
              <div className="text-sm text-slate-500">
                {d.created_at ? new Date(d.created_at).toLocaleString('zh-CN') : ''}
              </div>
            </div>
            <span
              className={
                d.redemption_status === 'pending'
                  ? 'rounded bg-amber-100 px-2 py-0.5 text-xs text-amber-700'
                  : 'rounded bg-emerald-100 px-2 py-0.5 text-xs text-emerald-700'
              }
            >
              {d.prize_kind === 'shopping_voucher'
                ? '已到账'
                : d.redemption_status === 'redeemed'
                  ? '已领取'
                  : '待到店领取'}
            </span>
          </div>
        ))}
      </section>
    </main>
  );
}
