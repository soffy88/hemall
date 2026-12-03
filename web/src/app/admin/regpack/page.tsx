'use client';

import { useState } from 'react';
import { api } from '@/lib/api-client';
import { errMessage } from '@/lib/errors';
import type { RegpackStatus } from '@/types/api';

const PAYMENT_LABEL: Record<string, string> = {
  cash: '现金',
  wechat: '微信',
  alipay: '支付宝',
};

/** 后端 detail 是英文原文，这里翻成人话；认不出的原样透出，不白屏。 */
function friendlyError(e: unknown, fallback: string): string {
  const raw = errMessage(e, '');
  if (raw.includes('customer not found')) return '该手机号还没有注册会员，请先让顾客完成注册再来购买。';
  if (raw.includes('invalid phone')) return '手机号格式不正确，请检查后重试。';
  if (raw.includes('already purchased')) return '该会员已购买过注册礼包（每人限购 1 份），不能重复购买。';
  if (raw.includes('not purchased')) return '该会员尚未购买注册礼包，没有可领取的实物。';
  if (raw.includes('already claimed')) return '这项实物已经领取过了，不能重复领取。';
  if (raw.includes('invalid payment_method')) return '支付方式不正确，请重新选择。';
  return raw || fallback;
}

function fmtTime(iso?: string | null): string {
  return iso ? new Date(iso).toLocaleString('zh-CN') : '—';
}

export default function RegpackAdminPage() {
  const [phone, setPhone] = useState('');
  const [status, setStatus] = useState<RegpackStatus | null>(null);
  const [queriedPhone, setQueriedPhone] = useState('');
  const [paymentMethod, setPaymentMethod] = useState('wechat');
  const [confirming, setConfirming] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const [busy, setBusy] = useState(false);

  const query = async () => {
    const p = phone.trim();
    if (!p) return;
    setBusy(true);
    setError('');
    setNotice('');
    setConfirming(false);
    try {
      const s = await api.regpackAdminStatus(p);
      setStatus(s);
      setQueriedPhone(p);
    } catch (e) {
      setStatus(null);
      setError(friendlyError(e, '查询失败（请确认已用员工账号登录）'));
    } finally {
      setBusy(false);
    }
  };

  const sell = async () => {
    setBusy(true);
    setError('');
    try {
      const s = await api.regpackAdminSell(queriedPhone, paymentMethod);
      setStatus(s);
      setConfirming(false);
      setNotice('售卖成功：200 元购物券已发放、鲜米与花生油待领取。');
    } catch (e) {
      setError(friendlyError(e, '售卖失败'));
    } finally {
      setBusy(false);
    }
  };

  const claimRice = async () => {
    setBusy(true);
    setError('');
    try {
      const s = await api.regpackAdminClaimRice(queriedPhone);
      setStatus(s);
      setNotice('鲜米已核销领取。');
    } catch (e) {
      setError(friendlyError(e, '核销失败'));
    } finally {
      setBusy(false);
    }
  };

  const claimOil = async () => {
    setBusy(true);
    setError('');
    try {
      const s = await api.regpackAdminClaimOil(queriedPhone);
      setStatus(s);
      setNotice('花生油已核销领取。');
    } catch (e) {
      setError(friendlyError(e, '核销失败'));
    } finally {
      setBusy(false);
    }
  };

  return (
    <main className="space-y-6 p-4 sm:p-6">
      <h1 className="text-xl font-bold">注册礼包（柜台）</h1>
      <p className="text-sm text-slate-500">
        礼包 ¥200 一份，每人限购 1 份：鲜米 50 斤 + 花生油 5 升（到店领取，可分别核销）+ 200 元购物券（满 29 可用、30 天有效）。
        柜台收款为记账式登记，系统不核验到账，请先确认顾客已付款再点售卖。
      </p>
      {error && <p className="rounded bg-red-50 p-3 text-sm text-red-700">{error}</p>}
      {notice && <p className="rounded bg-emerald-50 p-3 text-sm text-emerald-700">{notice}</p>}

      <section className="space-y-3 rounded-lg border bg-white p-4">
        <h2 className="font-semibold">按手机号查询</h2>
        <form
          className="flex flex-wrap items-center gap-2"
          onSubmit={(e) => {
            e.preventDefault();
            void query();
          }}
        >
          <input
            value={phone}
            onChange={(e) => setPhone(e.target.value)}
            placeholder="会员手机号"
            inputMode="tel"
            className="w-52 rounded border px-2 py-1.5"
          />
          <button
            type="submit"
            disabled={busy || !phone.trim()}
            className="rounded bg-emerald-600 px-3 py-1.5 text-white disabled:opacity-50"
          >
            查询状态
          </button>
        </form>
        {!status && <p className="text-sm text-slate-500">先查询会员状态，确认是否已购后再售卖或核销实物。</p>}
      </section>

      {status && (
        <section className="space-y-2 rounded-lg border bg-white p-4">
          <h2 className="font-semibold">礼包状态</h2>
          <div className="grid gap-1 text-sm sm:grid-cols-2">
            <div>
              手机号：<span className="font-medium">{queriedPhone}</span>
            </div>
            <div className="text-slate-500">顾客 ID：{status.customer_id}</div>
            <div>
              是否已购：<span className="font-medium">{status.purchased ? '已购买' : '未购买'}</span>
            </div>
            {status.purchased && (
              <>
                <div>购买时间：{fmtTime(status.created_at)}</div>
                <div>
                  售价：¥{((status.price_cents ?? 20000) / 100).toFixed(0)}（
                  {PAYMENT_LABEL[status.payment_method ?? ''] ?? status.payment_method ?? ''}）
                </div>
                <div>礼包购物券：200 元（满 29 可用、30 天有效），购买时已发放到账</div>
              </>
            )}
            <div>
              鲜米（50 斤）领取：
              <span className="font-medium">
                {!status.purchased
                  ? '未购买'
                  : status.rice_status === 'pending'
                    ? '待领取'
                    : status.rice_status === 'claimed'
                      ? `已领取（${fmtTime(status.claimed_at)}）`
                      : '—'}
              </span>
            </div>
            <div>
              花生油（5 升）领取：
              <span className="font-medium">
                {!status.purchased
                  ? '未购买'
                  : status.oil_status === 'pending'
                    ? '待领取'
                    : status.oil_status === 'claimed'
                      ? `已领取（${fmtTime(status.oil_claimed_at)}）`
                      : '—'}
              </span>
            </div>
          </div>
          {status.purchased && status.rice_status === 'pending' && (
            <div className="border-t pt-3">
              <button
                disabled={busy}
                onClick={() => void claimRice()}
                className="rounded bg-emerald-600 px-3 py-1.5 text-white disabled:opacity-50"
              >
                核销领取鲜米
              </button>
              <span className="ml-2 text-sm text-slate-500">顾客到店领鲜米时点此核销，点后不可撤销。</span>
            </div>
          )}
          {status.purchased && status.oil_status === 'pending' && (
            <div className="border-t pt-3">
              <button
                disabled={busy}
                onClick={() => void claimOil()}
                className="rounded bg-emerald-600 px-3 py-1.5 text-white disabled:opacity-50"
              >
                核销领取花生油
              </button>
              <span className="ml-2 text-sm text-slate-500">顾客到店领花生油时点此核销，点后不可撤销。</span>
            </div>
          )}
        </section>
      )}

      {status && (
        <section className="space-y-3 rounded-lg border bg-white p-4">
          <h2 className="font-semibold">售卖礼包</h2>
          {status.purchased ? (
            <>
              <p className="text-sm text-slate-500">该会员已购买注册礼包，每人限购 1 份，不能重复购买。</p>
              <button disabled className="rounded bg-slate-300 px-3 py-1.5 text-white disabled:opacity-50">
                已购买（限购 1 份）
              </button>
            </>
          ) : (
            <>
              <div className="flex flex-wrap items-center gap-2">
                <label className="text-sm" htmlFor="regpack-pay-method">
                  支付方式
                </label>
                <select
                  id="regpack-pay-method"
                  value={paymentMethod}
                  onChange={(e) => {
                    setPaymentMethod(e.target.value);
                    setConfirming(false);
                  }}
                  className="rounded border px-2 py-1.5"
                >
                  <option value="wechat">微信</option>
                  <option value="cash">现金</option>
                  <option value="alipay">支付宝</option>
                </select>
                {!confirming && (
                  <button
                    disabled={busy}
                    onClick={() => setConfirming(true)}
                    className="rounded bg-emerald-600 px-3 py-1.5 text-white disabled:opacity-50"
                  >
                    售卖礼包 ¥200
                  </button>
                )}
              </div>
              {confirming && (
                <div className="space-y-2 rounded bg-amber-50 p-3 text-sm">
                  <p>
                    确认向手机号 {queriedPhone} 的会员售卖注册礼包一份？金额 ¥200，支付方式：
                    {PAYMENT_LABEL[paymentMethod]}。每人限购 1 份；售出后立即发放 200
                    元购物券（满 29 可用、30 天有效），鲜米与花生油记为待领取。
                  </p>
                  <div className="flex gap-2">
                    <button
                      disabled={busy}
                      onClick={() => void sell()}
                      className="rounded bg-emerald-600 px-3 py-1.5 text-white disabled:opacity-50"
                    >
                      确认售卖
                    </button>
                    <button
                      disabled={busy}
                      onClick={() => setConfirming(false)}
                      className="rounded border px-3 py-1.5 disabled:opacity-50"
                    >
                      取消
                    </button>
                  </div>
                </div>
              )}
            </>
          )}
        </section>
      )}
    </main>
  );
}
