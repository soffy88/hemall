'use client';

import { useEffect, useState } from 'react';
import Link from 'next/link';
import { api } from '@/lib/api-client';
import type { V2Wallet } from '@/types/api';

function money(cents: number): string {
  return `¥${(cents / 100).toFixed(2)}`;
}

export default function GardenOwnerPage() {
  const [wallet, setWallet] = useState<V2Wallet | null>(null);

  useEffect(() => {
    api.getMyV2Wallet().then(setWallet).catch(() => setWallet(null));
  }, []);

  return (
    <div className="mx-auto max-w-2xl space-y-5 p-4">
      <div className="rounded-2xl bg-emerald-700 p-6 text-white">
        <h1 className="text-2xl font-bold">成为小宋菜园园主</h1>
        <p className="mt-2 text-sm text-emerald-50">
          园主是小宋菜园的共同主人：不用进货、不用租店，把好菜分享给亲友，
          他们每消费一单，您就按商品毛利率分档获得代金券——1 元抵 1 元，
          在店里买什么都能用。笼络十几个亲友家庭，返券基本能覆盖自家食材开销。
        </p>
      </div>

      {wallet?.is_owner ? (
        <div className="rounded-xl border border-emerald-200 bg-emerald-50 p-5 text-sm space-y-1">
          <p className="font-semibold text-emerald-800">您已是园主（生效中）</p>
          <p>代金券余额：{money(wallet.cash_voucher_balance_cents)}</p>
          <p>累计获得代金券：{money(wallet.cash_voucher_total_accrued_cents)}</p>
          <p>已推荐好友：{wallet.referred_count} 人</p>
        </div>
      ) : (
        <div className="rounded-xl border border-gray-200 bg-white p-5 text-sm space-y-2">
          <h2 className="font-semibold">开通方式</h2>
          <p><span className="font-bold text-emerald-700">首批 20 名，前 5 名免年费</span>，先到先得，满额即止（第 6–20 名及后续批次 599 元/年）。</p>
          <p>到店收银台或在「小宋菜园园主群」里联系店员即可开通；开通后 7 天内、且未产生返券时可无条件退出。</p>
          <p className="text-gray-500">开通后，把您的专属推荐码分享给亲友，他们注册时填写（或由您预登记手机号），消费返券自动记入您的账户。</p>
        </div>
      )}

      <div className="rounded-xl border border-gray-200 bg-white p-5 text-sm">
        <h2 className="mb-3 font-semibold">代金券返多少？按商品毛利率分档</h2>
        <table className="w-full text-left">
          <thead>
            <tr className="text-gray-500">
              <th className="py-1">商品毛利率</th>
              <th className="py-1">返代金券</th>
            </tr>
          </thead>
          <tbody>
            <tr className="border-t"><td className="py-1.5">低于 8%</td><td>不参与</td></tr>
            <tr className="border-t"><td className="py-1.5">8% – 不足 15%</td><td>实付金额的 2%</td></tr>
            <tr className="border-t"><td className="py-1.5">15% – 不足 25%</td><td>实付金额的 5%</td></tr>
            <tr className="border-t"><td className="py-1.5">25% 及以上</td><td>实付金额的 10%</td></tr>
          </tbody>
        </table>
        <p className="mt-3 text-xs text-gray-500">
          基数为商品会员价后实付金额（不含券抵扣部分）；代金券 1 元抵 1 元、不限门槛、12 个月有效、不可转让提现；退款订单按比例扣回。
          园主本人自购只享会员价、不返券，推广他人消费才返代金券。
        </p>
      </div>

      <div className="rounded-xl border border-gray-200 bg-white p-5 text-sm space-y-2">
        <h2 className="font-semibold">会员也划算</h2>
        <p>所有注册会员购物享 98 折会员价；每周六会员日还有抽奖活动、100% 中奖，会员日当天打开抽奖页即自动获得 1 次机会，没用完可攒着。</p>
        <Link href="/shop/account" className="inline-block text-emerald-700 underline">去我的账户看看券余额</Link>
      </div>
    </div>
  );
}
