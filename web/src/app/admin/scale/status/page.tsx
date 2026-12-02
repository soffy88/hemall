'use client';

import { useCallback, useEffect, useState } from 'react';
import { api } from '@/lib/api-client';
import { errMessage } from '@/lib/errors';
import type { ScaleStatusResponse } from '@/types/api';

function fmtTime(iso: string | null): string {
  if (!iso) return '—';
  return new Date(iso).toLocaleString('zh-CN', {
    timeZone: 'Asia/Shanghai',
    hour12: false,
  });
}

const DEVICE_STATUS_LABEL: Record<string, string> = {
  connected: '已连接',
  connecting: '连接中',
  disconnected: '未连接',
  error: '异常',
};

export default function ScaleStatusPage() {
  const [status, setStatus] = useState<ScaleStatusResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');

  const load = useCallback(() => {
    setLoading(true);
    setError('');
    api
      .getScaleStatus()
      .then(setStatus)
      .catch((e) => setError(errMessage(e)))
      .finally(() => setLoading(false));
  }, []);

  useEffect(() => {
    load();
  }, [load]);

  const p = status?.pending;
  const hint = status?.bridge_hint;
  const rec = status?.recognition;

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <h1 className="text-xl font-semibold">秤与外设状态</h1>
          <p className="mt-1 text-sm text-gray-500">
            待结算池现状、设备配置清单与识别服务状态。桥（秤端程序）没有心跳，
            只能按最后一笔入账时间推断它是否还活着。
          </p>
        </div>
        <button
          onClick={load}
          disabled={loading}
          className="rounded border border-gray-300 px-3 py-2 text-sm disabled:opacity-50"
        >
          刷新
        </button>
      </div>

      {error && (
        <div className="rounded bg-red-50 px-4 py-3 text-sm text-red-700">{error}</div>
      )}

      <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
        {[
          ['当前待结算', p ? `${p.pending_total} 笔` : '—', 'text-amber-600'],
          ['今日已结算', p ? `${p.today.settled} 笔` : '—', 'text-emerald-600'],
          ['今日已作废', p ? `${p.today.void} 笔` : '—', 'text-gray-400'],
          ['今日入账未结', p ? `${p.today.pending} 笔` : '—', ''],
        ].map(([label, value, cls]) => (
          <div key={label} className="rounded-lg bg-white p-3 shadow-sm">
            <div className="text-sm text-gray-500">{label}</div>
            <div className={`mt-1 text-2xl font-semibold ${cls}`}>{value}</div>
          </div>
        ))}
      </div>

      <div className="rounded-lg bg-white p-4 shadow-sm">
        <h2 className="text-base font-semibold">桥活性（推断）</h2>
        <div className="mt-2 text-sm text-gray-600">
          最后一笔入账：
          <span className="font-medium text-gray-900">{fmtTime(p?.last_pending_at ?? null)}</span>
          {hint &&
            (hint.minutes_ago == null ? (
              <span className="ml-2 text-gray-400">（暂无入账记录）</span>
            ) : (
              <span className="ml-2 text-gray-500">（距今 {hint.minutes_ago} 分钟）</span>
            ))}
        </div>
        {hint && (
          <div className="mt-3 rounded bg-amber-50 px-3 py-2 text-sm text-amber-700">
            {hint.note}
          </div>
        )}
      </div>

      {status && rec && (
        <div className="rounded-lg bg-white p-4 shadow-sm">
          <h2 className="text-base font-semibold">AI 识别服务</h2>
          <div className="mt-2 text-sm text-gray-600">
            状态：
            <span className="font-medium text-gray-900">
              {rec.loaded ? '已加载' : '未加载（首次识别时自动加载）'}
            </span>
            <span className="ml-4">
              索引条数：
              <span className="font-medium text-gray-900">
                {rec.index_size == null ? '—' : rec.index_size}
              </span>
            </span>
          </div>
        </div>
      )}

      <div>
        <h2 className="mb-2 text-base font-semibold">
          设备配置清单（{status?.devices.length ?? 0} 台）
        </h2>
        <div className="overflow-x-auto rounded-lg bg-white shadow">
          <table className="w-full text-left text-sm">
            <thead>
              <tr className="border-b bg-gray-50">
                <th className="px-4 py-2 font-medium text-gray-600">设备</th>
                <th className="px-4 py-2 font-medium text-gray-600">串口 / 波特率</th>
                <th className="px-4 py-2 font-medium text-gray-600">协议</th>
                <th className="px-4 py-2 font-medium text-gray-600">状态</th>
                <th className="px-4 py-2 font-medium text-gray-600">桥接</th>
                <th className="px-4 py-2 font-medium text-gray-600">备注</th>
                <th className="px-4 py-2 font-medium text-gray-600">更新时间</th>
              </tr>
            </thead>
            <tbody>
              {(status?.devices ?? []).map((d) => (
                <tr key={d.id} className="border-b last:border-0">
                  <td className="px-4 py-2">{d.name}</td>
                  <td className="px-4 py-2">
                    {d.port_path}
                    <span className="ml-1 text-xs text-gray-400">{d.baud_rate}</span>
                  </td>
                  <td className="px-4 py-2">{d.protocol}</td>
                  <td className="px-4 py-2">
                    {DEVICE_STATUS_LABEL[d.status] ?? d.status}
                  </td>
                  <td className="px-4 py-2">
                    {d.bridge_enabled
                      ? `开启${d.bridge_ws_port ? `（端口 ${d.bridge_ws_port}）` : ''}`
                      : '—'}
                  </td>
                  <td className="px-4 py-2">{d.note || '—'}</td>
                  <td className="whitespace-nowrap px-4 py-2 text-gray-500">
                    {fmtTime(d.updated_at)}
                  </td>
                </tr>
              ))}
              {!loading && (status?.devices.length ?? 0) === 0 && (
                <tr>
                  <td colSpan={7} className="px-4 py-6 text-center text-gray-400">
                    暂无设备配置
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
