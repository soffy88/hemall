'use client';

import { useCallback, useEffect, useState } from 'react';
import { api } from '@/lib/api-client';
import { formatMoney } from '@/lib/format';
import { errMessage } from '@/lib/errors';
import type { StocktakeDetail, StocktakeSession } from '@/types/api';

const STATUS_LABELS: Record<string, string> = {
  draft: '盘点中',
  confirmed: '已确认',
  cancelled: '已取消',
};

function fmtTime(iso?: string | null): string {
  if (!iso) return '—';
  return new Date(iso).toLocaleString('zh-CN', {
    timeZone: 'Asia/Shanghai',
    hour12: false,
  });
}

export default function StocktakePage() {
  const [sessions, setSessions] = useState<StocktakeSession[]>([]);
  const [detail, setDetail] = useState<StocktakeDetail | null>(null);
  const [inputs, setInputs] = useState<Record<string, string>>({});
  const [note, setNote] = useState('');
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [ok, setOk] = useState('');

  const loadList = useCallback(() => {
    api
      .adminListStocktakes()
      .then((r) => setSessions(r.items))
      .catch((e) => setError(errMessage(e)))
      .finally(() => setLoading(false));
  }, []);

  useEffect(() => {
    loadList();
  }, [loadList]);

  const applyDetail = useCallback((d: StocktakeDetail) => {
    setDetail(d);
    const seed: Record<string, string> = {};
    for (const line of d.items) {
      seed[line.batch_id] =
        line.counted_qty == null ? '' : String(line.counted_qty);
    }
    setInputs(seed);
  }, []);

  const openSession = useCallback(
    (id: string) => {
      setError('');
      setOk('');
      api
        .adminGetStocktake(id)
        .then(applyDetail)
        .catch((e) => setError(errMessage(e)));
    },
    [applyDetail],
  );

  async function handleCreate() {
    setBusy(true);
    setError('');
    setOk('');
    try {
      const s = await api.adminCreateStocktake({
        note: note.trim() || undefined,
      });
      setNote('');
      loadList();
      openSession(s.id);
    } catch (e) {
      setError(errMessage(e));
    } finally {
      setBusy(false);
    }
  }

  async function handleSaveCounts() {
    if (!detail) return;
    const counts: { batch_id: string; counted_qty: number }[] = [];
    for (const line of detail.items) {
      const raw = (inputs[line.batch_id] ?? '').trim();
      if (raw === '') continue;
      const qty = Number(raw);
      if (!Number.isInteger(qty) || qty < 0) {
        setError(
          `「${line.product_title ?? line.batch_id}」的实盘数必须是大于等于 0 的整数`,
        );
        return;
      }
      counts.push({ batch_id: line.batch_id, counted_qty: qty });
    }
    if (counts.length === 0) {
      setError('还没有录入任何实盘数');
      return;
    }
    setBusy(true);
    setError('');
    setOk('');
    try {
      const d = await api.adminSetStocktakeCounts(detail.id, counts);
      applyDetail(d);
      setOk(`已保存 ${counts.length} 行实盘数`);
    } catch (e) {
      setError(errMessage(e));
    } finally {
      setBusy(false);
    }
  }

  async function handleConfirm() {
    if (!detail) return;
    if (
      !window.confirm(
        '确认盘点后将按实盘数调整库存并写入流水，未盘的行不调整。确定确认？',
      )
    ) {
      return;
    }
    setBusy(true);
    setError('');
    setOk('');
    try {
      const d = await api.adminConfirmStocktake(detail.id);
      applyDetail(d);
      setOk('盘点已确认，库存已按实盘数调整');
      loadList();
    } catch (e) {
      setError(errMessage(e));
    } finally {
      setBusy(false);
    }
  }

  async function handleCancel() {
    if (!detail) return;
    if (!window.confirm('确定取消这张盘点单？已录入的实盘数将作废。')) {
      return;
    }
    setBusy(true);
    setError('');
    setOk('');
    try {
      const d = await api.adminCancelStocktake(detail.id);
      applyDetail(d);
      setOk('盘点单已取消');
      loadList();
    } catch (e) {
      setError(errMessage(e));
    } finally {
      setBusy(false);
    }
  }

  const isDraft = detail?.status === 'draft';
  const summary = detail?.summary;

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-xl font-semibold">盘点</h1>
        <p className="mt-1 text-sm text-gray-500">
          建单时快照全部在架批次的账面数，逐批录入实盘数；确认后按差异调整库存（盘盈/盘亏自动记流水），未盘的行不调整。
        </p>
      </div>

      {error && (
        <div className="rounded bg-red-50 px-4 py-3 text-sm text-red-700">{error}</div>
      )}
      {ok && (
        <div className="rounded bg-green-50 px-4 py-3 text-sm text-green-700">{ok}</div>
      )}

      {!detail && (
        <>
          <div className="flex flex-wrap items-end gap-3 rounded-lg bg-white p-4 shadow">
            <label className="block grow">
              <span className="text-sm text-gray-600">备注（可选）</span>
              <input
                value={note}
                onChange={(e) => setNote(e.target.value)}
                maxLength={500}
                placeholder="如：月末盘点"
                className="mt-1 w-full rounded border px-3 py-2"
              />
            </label>
            <button
              onClick={handleCreate}
              disabled={busy}
              className="rounded bg-gray-800 px-4 py-2 text-white disabled:opacity-50"
            >
              {busy ? '建单中…' : '新建盘点单'}
            </button>
          </div>

          <div className="overflow-x-auto rounded-lg bg-white shadow">
            <table className="w-full text-left text-sm">
              <thead>
                <tr className="border-b bg-gray-50">
                  <th className="px-4 py-2 font-medium text-gray-600">创建时间</th>
                  <th className="px-4 py-2 font-medium text-gray-600">状态</th>
                  <th className="px-4 py-2 font-medium text-gray-600">行数</th>
                  <th className="px-4 py-2 font-medium text-gray-600">已盘</th>
                  <th className="px-4 py-2 font-medium text-gray-600">经办</th>
                  <th className="px-4 py-2 font-medium text-gray-600">备注</th>
                  <th className="px-4 py-2 font-medium text-gray-600">操作</th>
                </tr>
              </thead>
              <tbody>
                {sessions.map((s) => (
                  <tr key={s.id} className="border-b last:border-0">
                    <td className="whitespace-nowrap px-4 py-2 text-gray-500">
                      {fmtTime(s.created_at)}
                    </td>
                    <td className="px-4 py-2">
                      {STATUS_LABELS[s.status] ?? s.status}
                    </td>
                    <td className="px-4 py-2">{s.line_count ?? '—'}</td>
                    <td className="px-4 py-2">{s.counted_count ?? '—'}</td>
                    <td className="px-4 py-2 text-gray-500">{s.operator_id ?? '—'}</td>
                    <td className="px-4 py-2 text-gray-500">{s.note ?? '—'}</td>
                    <td className="px-4 py-2">
                      <button
                        onClick={() => openSession(s.id)}
                        className="text-blue-600 hover:underline"
                      >
                        {s.status === 'draft' ? '继续盘点' : '查看'}
                      </button>
                    </td>
                  </tr>
                ))}
                {!loading && sessions.length === 0 && (
                  <tr>
                    <td colSpan={7} className="px-4 py-6 text-center text-gray-400">
                      暂无盘点单
                    </td>
                  </tr>
                )}
                {loading && (
                  <tr>
                    <td colSpan={7} className="px-4 py-6 text-center text-gray-400">
                      加载中…
                    </td>
                  </tr>
                )}
              </tbody>
            </table>
          </div>
        </>
      )}

      {detail && (
        <>
          <div className="flex flex-wrap items-center gap-3">
            <button
              onClick={() => {
                setDetail(null);
                loadList();
              }}
              className="rounded border bg-white px-3 py-1.5 text-sm text-gray-600"
            >
              ← 返回列表
            </button>
            <div className="text-sm text-gray-600">
              状态 <b>{STATUS_LABELS[detail.status] ?? detail.status}</b> ·
              建单 {fmtTime(detail.created_at)}
              {detail.status === 'confirmed' &&
                ` · 确认 ${fmtTime(detail.confirmed_at)}（${detail.confirmed_by ?? ''}）`}
              {detail.note && ` · ${detail.note}`}
            </div>
            {summary && (
              <div className="text-sm text-gray-600">
                共 <b>{summary.line_count}</b> 行 · 已盘 <b>{summary.counted_count}</b>{' '}
                行 · 差异数量 <b>{summary.total_variance_qty}</b> · 差异金额{' '}
                <b>{formatMoney(summary.total_variance_value_cents)}</b>
                {summary.valued_count < summary.counted_count &&
                  `（其中 ${summary.counted_count - summary.valued_count} 行未计价）`}
              </div>
            )}
          </div>

          {isDraft && (
            <div className="flex flex-wrap gap-3">
              <button
                onClick={handleSaveCounts}
                disabled={busy}
                className="rounded bg-blue-600 px-4 py-2 text-white disabled:opacity-50"
              >
                {busy ? '处理中…' : '保存录入'}
              </button>
              <button
                onClick={handleConfirm}
                disabled={busy}
                className="rounded bg-gray-800 px-4 py-2 text-white disabled:opacity-50"
              >
                确认盘点（调整库存）
              </button>
              <button
                onClick={handleCancel}
                disabled={busy}
                className="rounded border border-red-300 px-4 py-2 text-red-600 disabled:opacity-50"
              >
                取消单据
              </button>
            </div>
          )}

          <div className="overflow-x-auto rounded-lg bg-white shadow">
            <table className="w-full text-left text-sm">
              <thead>
                <tr className="border-b bg-gray-50">
                  <th className="px-4 py-2 font-medium text-gray-600">商品</th>
                  <th className="px-4 py-2 font-medium text-gray-600">批次</th>
                  <th className="px-4 py-2 font-medium text-gray-600">账面数</th>
                  <th className="px-4 py-2 font-medium text-gray-600">已预留</th>
                  <th className="px-4 py-2 font-medium text-gray-600">成本单价</th>
                  <th className="px-4 py-2 font-medium text-gray-600">实盘数</th>
                  <th className="px-4 py-2 font-medium text-gray-600">差异</th>
                  <th className="px-4 py-2 font-medium text-gray-600">差异金额</th>
                </tr>
              </thead>
              <tbody>
                {detail.items.map((line) => {
                  const raw = (inputs[line.batch_id] ?? '').trim();
                  const parsed = raw === '' ? null : Number(raw);
                  const liveVariance =
                    parsed != null && Number.isInteger(parsed) && parsed >= 0
                      ? parsed - line.book_qty
                      : line.variance;
                  return (
                    <tr key={line.batch_id} className="border-b last:border-0">
                      <td className="px-4 py-2">
                        {line.product_title ?? line.product_id}
                        {line.sku_code && (
                          <span className="ml-1 text-xs text-gray-400">
                            {line.sku_code}
                          </span>
                        )}
                      </td>
                      <td className="px-4 py-2 text-gray-500">{line.batch_no ?? '—'}</td>
                      <td className="px-4 py-2">{line.book_qty}</td>
                      <td className="px-4 py-2 text-gray-500">{line.reserved_qty}</td>
                      <td className="px-4 py-2">{formatMoney(line.cost_price_cents)}</td>
                      <td className="px-4 py-2">
                        <input
                          value={inputs[line.batch_id] ?? ''}
                          onChange={(e) =>
                            setInputs((prev) => ({
                              ...prev,
                              [line.batch_id]: e.target.value,
                            }))
                          }
                          disabled={!isDraft}
                          inputMode="numeric"
                          placeholder="未盘"
                          className="w-24 rounded border px-2 py-1 disabled:bg-gray-50"
                        />
                      </td>
                      <td
                        className={`px-4 py-2 ${
                          liveVariance != null && liveVariance !== 0
                            ? liveVariance > 0
                              ? 'text-green-600'
                              : 'text-red-600'
                            : ''
                        }`}
                      >
                        {liveVariance == null
                          ? '—'
                          : liveVariance > 0
                            ? `+${liveVariance}`
                            : liveVariance}
                      </td>
                      <td className="px-4 py-2">
                        {formatMoney(line.variance_value_cents)}
                      </td>
                    </tr>
                  );
                })}
                {detail.items.length === 0 && (
                  <tr>
                    <td colSpan={8} className="px-4 py-6 text-center text-gray-400">
                      本单没有批次行（建单时没有在架批次）
                    </td>
                  </tr>
                )}
              </tbody>
            </table>
          </div>
        </>
      )}
    </div>
  );
}
