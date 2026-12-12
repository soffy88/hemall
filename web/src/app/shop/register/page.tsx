'use client';

import { useEffect, useState } from 'react';
import Link from 'next/link';
import { useRouter } from 'next/navigation';
import { api } from '@/lib/api-client';
import { customerRegister } from '@/lib/customer-auth-store';
import { errMessage } from '@/lib/errors';

export default function CustomerRegisterPage() {
  const router = useRouter();
  const [phone, setPhone] = useState('');
  const [password, setPassword] = useState('');
  const [referralCode, setReferralCode] = useState('');
  const [consent, setConsent] = useState(false);
  const [consentVersion, setConsentVersion] = useState('');
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(false);

  useEffect(() => {
    const ref = new URLSearchParams(window.location.search).get('ref');
    if (ref) setReferralCode(ref);
    api.storeComplianceStatus()
      .then((status) => {
        setConsentVersion(status.consent_version);
      })
      .catch((err) => setError(errMessage(err)));
  }, []);

  async function handleSubmit(e: React.FormEvent) {
    e.preventDefault();
    setError('');
    if (!/^1[3-9]\d{9}$/.test(phone.trim())) {
      setError('请填写 11 位手机号');
      return;
    }
    if (!/^\d{6}$/.test(password)) {
      setError('密码须为 6 位数字');
      return;
    }
    if (!consent || !consentVersion) {
      setError('请先阅读并同意隐私政策与用户协议');
      return;
    }
    setLoading(true);
    try {
      await customerRegister({
        phone: phone.trim(),
        password,
        referral_code: referralCode || undefined,
        privacy_consent: consent,
        terms_consent: consent,
        consent_version: consentVersion,
      });
      router.push('/shop/account');
    } catch (err) {
      setError(errMessage(err) || '注册失败');
    } finally {
      setLoading(false);
    }
  }

  const inputClass =
    'w-full px-3 py-2 border border-gray-300 rounded-lg focus:ring-2 focus:ring-emerald-500 focus:border-emerald-500 text-sm';

  return (
    <div className="max-w-sm mx-auto">
      <div className="bg-white rounded-xl border border-gray-200 p-8 space-y-6">
        <div className="text-center">
          <h1 className="text-2xl font-bold text-gray-900">注册账号</h1>
          <p className="mt-2 text-sm text-gray-500">手机号 + 6 位数字密码，注册即得三重礼</p>
        </div>
        <form onSubmit={handleSubmit} className="space-y-4">
          <div>
            <label className="block text-sm font-medium text-gray-700 mb-1">手机号</label>
            <input
              type="tel"
              inputMode="numeric"
              autoComplete="tel"
              maxLength={11}
              value={phone}
              onChange={(e) => setPhone(e.target.value.replace(/\D/g, ''))}
              placeholder="11 位手机号"
              className={inputClass}
              required
            />
          </div>
          <div>
            <label className="block text-sm font-medium text-gray-700 mb-1">密码（6 位数字）</label>
            <input
              type="password"
              inputMode="numeric"
              autoComplete="new-password"
              maxLength={6}
              value={password}
              onChange={(e) => setPassword(e.target.value.replace(/\D/g, ''))}
              placeholder="设置 6 位数字密码"
              className={inputClass}
              required
            />
          </div>
          <div>
            <label className="block text-sm font-medium text-gray-700 mb-1">推荐人（选填）</label>
            <input
              value={referralCode}
              onChange={(e) => setReferralCode(e.target.value)}
              placeholder="推荐码，如 HM123456"
              className={inputClass}
            />
            <p className="mt-1 text-xs text-gray-500">填写推荐人的推荐码；绑定后不可更改。注册即得三重礼：4 张 5 元购物券（共 20 元） + 鸡蛋/青菜二选一 + 抽奖机会。</p>
          </div>
          <label className="flex items-start gap-2 rounded-lg border border-gray-200 bg-gray-50 p-3 text-sm text-gray-600">
            <input
              type="checkbox"
              checked={consent}
              onChange={(e) => setConsent(e.target.checked)}
              className="mt-0.5"
              required
            />
            <span>
              我已阅读并同意
              <Link href="/privacy" target="_blank" className="mx-1 text-emerald-700 underline">
                隐私政策
              </Link>
              与
              <Link href="/terms" target="_blank" className="mx-1 text-emerald-700 underline">
                用户协议
              </Link>
              （版本 {consentVersion || '加载中'}）
            </span>
          </label>
          {error && <p className="text-sm text-red-600">{error}</p>}
          <button
            type="submit"
            disabled={loading}
            className="w-full py-2 px-4 bg-emerald-600 text-white rounded-lg hover:bg-emerald-700 disabled:opacity-50 transition font-medium text-sm"
          >
            {loading ? '注册中...' : '注册'}
          </button>
        </form>
        <p className="text-center text-sm text-gray-500">
          已有账号？<Link href="/shop/login" className="text-emerald-600 hover:underline">直接登录</Link>
        </p>
      </div>
    </div>
  );
}
