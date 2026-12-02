'use client';

import { useCallback, useEffect, useState } from 'react';
import { api } from '@/lib/api-client';
import { errMessage } from '@/lib/errors';
import type { LotteryAdminState, LotteryDraw, LotteryPrize } from '@/types/api';

const TIER_LABEL: Record<number, string> = {
  1: '一等奖',
  2: '二等奖',
  3: '三等奖',
  4: '四等奖',
  5: '五等奖',
};

function toLocalInput(iso: string | null): string {
  if (!iso) return '';
  const d = new Date(iso);
  const pad = (n: number) => String(n).padStart(2, '0');
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

export default function LotteryAdminPage() {
  const [state, setState] = useState<LotteryAdminState | null>(null);
  const [pending, setPending] = useState<LotteryDraw[]>([]);
  const [recent, setRecent] = useState<LotteryDraw[]>([]);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [stockDraft, setStockDraft] = useState<Record<string, string>>({});
  const [grantPhone, setGrantPhone] = useState('');
  const [grantCount, setGrantCount] = useState(1);
  const [startsAt, setStartsAt] = useState('');
  const [endsAt, setEndsAt] = useState('');
  const [recurringFrom, setRecurringFrom] = useState('');

  const load = useCallback(async () => {
    try {
      const [s, p, r] = await Promise.all([
        api.lotteryAdminPrizes(),
        api.lotteryAdminDraws('pending'),
        api.lotteryAdminDraws(),
      ]);
      setState(s);
      setPending(p.draws);
      setRecent(r.draws);
      setStartsAt(toLocalInput(s.config.starts_at));
      setEndsAt(toLocalInput(s.config.ends_at));
      setRecurringFrom(s.config.recurring_from ?? '');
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
    } catch (e) {
      alert(errMessage(e, '操作失败'));
    } finally {
      setBusy(false);
    }
  };

  const saveStock = (prize: LotteryPrize) =>
    act(async () => {
      const raw = (stockDraft[prize.id] ?? '').trim();
      const value = raw === '' ? null : Number(raw);
      if (value !== null && (!Number.isInteger(value) || value < 0)) {
        throw new Error('库存须为非负整数，留空表示不限');
      }
      await api.lotteryAdminUpdatePrize(prize.id, { stock_remaining: value });
    }, '库存已保存');

  const saveWindow = () =>
    act(async () => {
      await api.lotteryAdminUpdateConfig({
        starts_at: startsAt ? new Date(startsAt).toISOString() : undefined,
        ends_at: endsAt ? new Date(endsAt).toISOString() : undefined,
      });
    }, '活动时间已保存');

  const saveRecurring = () =>
    act(async () => {
      await api.lotteryAdminUpdateConfig({
        recurring_from: recurringFrom || undefined,
      });
    }, '常态化起始日已保存');

  return (
    <main className="space-y-6 p-4 sm:p-6">
      <h1 className="text-xl font-bold">抽奖管理</h1>
      {error && <p className="rounded bg-red-50 p-3 text-sm text-red-700">{error}</p>}

      <section className="space-y-2 rounded-lg border bg-white p-4">
        <h2 className="font-semibold">待领取实物奖（{pending.length}）</h2>
        {pending.length === 0 && <p className="text-sm text-slate-500">暂无待领取记录。</p>}
        {pending.map((d) => (
          <div key={d.id} className="flex flex-wrap items-center justify-between gap-2 border-b py-2 last:border-0">
            <div>
              <div className="font-medium">
                {TIER_LABEL[d.prize_tier ?? 0] ?? ''} · {d.prize_name}
              </div>
              <div className="text-sm text-slate-500">
                {d.customer_name ?? ''} {d.customer_phone ?? d.customer_email ?? ''} ·{' '}
                {d.created_at ? new Date(d.created_at).toLocaleString('zh-CN') : ''}
                {d.substituted_from_prize_id ? ' · 已降档' : ''}
              </div>
            </div>
            <button
              disabled={busy}
              onClick={() => void act(() => api.lotteryAdminRedeem(d.id), '已核销')}
              className="rounded bg-emerald-600 px-3 py-1.5 text-white disabled:opacity-50"
            >
              核销领取
            </button>
          </div>
        ))}
      </section>

      <section className="space-y-3 rounded-lg border bg-white p-4">
        <h2 className="font-semibold">奖池与库存</h2>
        <p className="text-sm text-slate-500">
          实物奖库存留空 = 不限（预热期）；到货后填入可领份数，领完（0）后该档自动降档为 5 元购物券。概率为定版口径，一般不要改。
        </p>
        {(state?.prizes ?? []).map((p) => (
          <div key={p.id} className="flex flex-wrap items-center gap-2 border-b py-2 last:border-0">
            <span className="w-40">
              {TIER_LABEL[p.tier] ?? ''} · {p.name}
            </span>
            <span className="text-sm text-slate-500">概率 {(p.probability_bp / 100).toFixed(0)}%</span>
            {p.kind === 'physical' && (
              <>
                <input
                  value={stockDraft[p.id] ?? (p.stock_remaining == null ? '' : String(p.stock_remaining))}
                  onChange={(e) => setStockDraft((s) => ({ ...s, [p.id]: e.target.value }))}
                  placeholder="库存（空=不限）"
                  inputMode="numeric"
                  className="w-32 rounded border px-2 py-1"
                />
                <button
                  disabled={busy}
                  onClick={() => void saveStock(p)}
                  className="rounded border px-3 py-1 disabled:opacity-50"
                >
                  保存库存
                </button>
              </>
            )}
          </div>
        ))}
      </section>

      <section className="space-y-3 rounded-lg border bg-white p-4">
        <h2 className="font-semibold">活动开关与时间</h2>
        <div className="flex flex-wrap items-center gap-2">
          <label className="text-sm">
            <input
              type="checkbox"
              checked={state?.config.enabled ?? false}
              disabled={busy || !state}
              onChange={(e) =>
                void act(() => api.lotteryAdminUpdateConfig({ enabled: e.target.checked }), '已保存')
              }
              className="mr-1"
            />
            启用抽奖
          </label>
          <input type="datetime-local" value={startsAt} onChange={(e) => setStartsAt(e.target.value)} className="rounded border px-2 py-1" />
          <span className="text-sm text-slate-500">至</span>
          <input type="datetime-local" value={endsAt} onChange={(e) => setEndsAt(e.target.value)} className="rounded border px-2 py-1" />
          <button disabled={busy} onClick={() => void saveWindow()} className="rounded border px-3 py-1 disabled:opacity-50">
            保存时间
          </button>
        </div>
        <div className="flex flex-wrap items-center gap-2 border-t pt-3">
          <label className="text-sm">
            <input
              type="checkbox"
              checked={state?.config.recurring_enabled ?? false}
              disabled={busy || !state}
              onChange={(e) =>
                void act(() => api.lotteryAdminUpdateConfig({ recurring_enabled: e.target.checked }), '已保存')
              }
              className="mr-1"
            />
            启用常态化（每周六会员日 + 每月最后一天抽奖日，开放日每人 +1 次机会）
          </label>
          <span className="text-sm text-slate-500">自</span>
          <input type="date" value={recurringFrom} onChange={(e) => setRecurringFrom(e.target.value)} className="rounded border px-2 py-1" />
          <button disabled={busy} onClick={() => void saveRecurring()} className="rounded border px-3 py-1 disabled:opacity-50">
            保存起始日
          </button>
        </div>
      </section>

      <section className="space-y-3 rounded-lg border bg-white p-4">
        <h2 className="font-semibold">补发抽奖机会</h2>
        <div className="flex flex-wrap items-center gap-2">
          <input
            value={grantPhone}
            onChange={(e) => setGrantPhone(e.target.value.trim())}
            placeholder="会员手机号"
            inputMode="tel"
            className="w-44 rounded border px-2 py-1.5"
          />
          <input
            type="number"
            min={1}
            max={10}
            value={grantCount}
            onChange={(e) => setGrantCount(Number(e.target.value))}
            className="w-20 rounded border px-2 py-1.5"
          />
          <button
            disabled={busy || !grantPhone}
            onClick={() =>
              void act(() => api.lotteryAdminGrant({ phone: grantPhone, count: grantCount }), '已补发')
            }
            className="rounded bg-emerald-600 px-3 py-1.5 text-white disabled:opacity-50"
          >
            补发
          </button>
        </div>
      </section>

      <section className="space-y-2 rounded-lg border bg-white p-4">
        <h2 className="font-semibold">最近中奖记录</h2>
        {recent.slice(0, 30).map((d) => (
          <div key={d.id} className="flex items-center justify-between border-b py-1.5 text-sm last:border-0">
            <span>
              {d.customer_name ?? ''} {d.customer_phone ?? ''} · {TIER_LABEL[d.prize_tier ?? 0] ?? ''} {d.prize_name}
            </span>
            <span className="text-slate-500">
              {d.redemption_status === 'pending'
                ? '待领取'
                : d.redemption_status === 'redeemed'
                  ? '已领取'
                  : '券已到账'}
              {' · '}
              {d.created_at ? new Date(d.created_at).toLocaleString('zh-CN') : ''}
            </span>
          </div>
        ))}
      </section>
    </main>
  );
}
