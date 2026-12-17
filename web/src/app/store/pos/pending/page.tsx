'use client';

import { useCallback, useEffect, useRef, useState } from 'react';
import { api } from '@/lib/api-client';
import { useToast } from '@/components/Toast';
import { formatCurrency } from '@/lib/format';
import { weightDisplay } from '@/lib/weight-display';
import type { OnlineDraftOrder, ScaleMemberLookupResponse, ScalePendingLine } from '@/types/api';

// 禁止静态生成：需要认证
export const dynamic = 'force-dynamic';

/** 重量展示：斤为主、公斤小字对照；按件品只显示件数 */
function LineMeasure({ line }: { line: ScalePendingLine }) {
  const w = weightDisplay(line);
  if (w) {
    return (
      <>
        <span className="font-medium text-gray-700">{w.main}</span>
        <span className="text-xs text-gray-400">（{w.sub}）</span>
      </>
    );
  }
  if (line.quantity != null) return <>{line.quantity} 件</>;
  return null;
}

function lineTime(iso: string): string {
  const d = new Date(iso);
  return d.toLocaleTimeString('zh-CN', { hour12: false });
}

// 扫码加行失败时把接口错误翻成柜台能直接照做的提示（英文原文兜底直显）
function scanErrorText(e: unknown): string {
  const msg = e instanceof Error ? e.message : String(e);
  if (msg.startsWith('barcode not registered')) return '条码未登记，请先在商品档案里登记该条码';
  if (msg.includes('称重商品请过秤打签')) return '称重品请用秤称重打签，不能扫码添加';
  if (msg.includes('标签商品号未登记')) return '这个称重标签的商品号未登记，请联系管理员登记';
  if (msg.includes('variant has no price')) return '该商品尚未定价，不能添加';
  if (msg.includes('barcode required')) return '请先扫码或输入条码';
  return msg;
}

function newScanTransactionId(): string {
  const rand =
    typeof crypto !== 'undefined' && 'randomUUID' in crypto
      ? crypto.randomUUID()
      : `${Date.now()}-${Math.random().toString(36).slice(2, 10)}`;
  return `pos-scan-${rand}`;
}

export default function ScalePendingPage() {
  const showToast = useToast();
  const [lines, setLines] = useState<ScalePendingLine[]>([]);
  const [selected, setSelected] = useState<Set<string>>(new Set());
  // 收银员手动取消勾选过的行 id：轮询刷新时不自动勾回（默认全选的唯一例外）
  const deselectedRef = useRef<Set<string>>(new Set());
  // 预包装行默认不勾；手动勾中/扫标签勾中的预包装行记在这里，刷新不丢
  const prepackSelectedRef = useRef<Set<string>>(new Set());
  const [prepackMode, setPrepackMode] = useState(false);
  const [cashYuan, setCashYuan] = useState('');
  const [settling, setSettling] = useState(false);
  const [lastSettle, setLastSettle] = useState<{ orderId: string; payable: number } | null>(null);
  const [memberPhone, setMemberPhone] = useState('');
  const [memberInfo, setMemberInfo] = useState<ScaleMemberLookupResponse | null>(null);
  const [lookingUp, setLookingUp] = useState(false);
  const [paymentMethod, setPaymentMethod] = useState<'cash' | 'wechat' | 'alipay'>('cash');
  // 扫码添加包装品：输入框常驻聚焦，扫码枪回车即加行，可连续扫
  const [scanCode, setScanCode] = useState('');
  const [scanMsg, setScanMsg] = useState<{ ok: boolean; text: string } | null>(null);
  const [adding, setAdding] = useState(false);
  const scanInputRef = useRef<HTMLInputElement>(null);
  // 线上待确认收款订单（商城/小程序下单到店付款）：与称重池同屏，收钱后一键确认
  const [onlineOrders, setOnlineOrders] = useState<OnlineDraftOrder[]>([]);
  const [confirmingId, setConfirmingId] = useState<string | null>(null);

  const loadOnline = useCallback(async () => {
    try {
      const res = await api.scaleListOnlineOrders();
      setOnlineOrders(res.orders);
    } catch {
      // 线上单加载失败不挡称重结算，静默等下一轮轮询
    }
  }, []);

  useEffect(() => {
    loadOnline();
    const t = setInterval(loadOnline, 10000);
    return () => clearInterval(t);
  }, [loadOnline]);

  useEffect(() => {
    api.scaleGetPrepackMode().then(r => setPrepackMode(r.enabled)).catch(() => {});
  }, []);

  const togglePrepackMode = async () => {
    try {
      const r = await api.scaleSetPrepackMode(!prepackMode);
      setPrepackMode(r.enabled);
      showToast(
        r.enabled
          ? '预包装模式已开：新称重自动进预包装区，每包金额含0.10元保鲜袋费，打完记得关'
          : '预包装模式已关：新称重回到普通区',
        'success',
      );
    } catch (e) {
      showToast('切换预包装模式失败: ' + String(e), 'error');
    }
  };

  const markPrepackaged = async (line: ScalePendingLine, toPrepack: boolean) => {
    try {
      await api.scaleMarkPrepackaged(line.id, toPrepack);
      if (toPrepack) prepackSelectedRef.current.delete(line.id);
      await load();
    } catch (e) {
      showToast('标记失败: ' + String(e), 'error');
    }
  };

  const confirmOnline = async (o: OnlineDraftOrder) => {
    if (!window.confirm(`确认已收到这笔线上订单的 ${formatCurrency(o.grand_total_cents)}？确认后订单转已确认。`)) return;
    setConfirmingId(o.id);
    try {
      await api.scaleConfirmOnlineOrderPaid(o.id, paymentMethod);
      showToast('线上订单已确认收款', 'success');
      await loadOnline();
    } catch (e) {
      showToast('确认收款失败: ' + String(e), 'error');
    } finally {
      setConfirmingId(null);
    }
  };

  const lookupMember = async () => {
    const phone = memberPhone.trim();
    if (!phone) return;
    setLookingUp(true);
    try {
      const res = await api.scaleLookupMember(phone);
      setMemberInfo(res);
      if (!res.found) showToast('该手机号未注册会员', 'error');
    } catch (e) {
      showToast('查询会员失败: ' + String(e), 'error');
    } finally {
      setLookingUp(false);
    }
  };

  const load = useCallback(async () => {
    try {
      const res = await api.scaleListPendingLines();
      setLines(res.lines);
      const alive = new Set(res.lines.map(l => l.id));
      // 已离池（结算/作废）的行不再保留手动勾选记录
      deselectedRef.current.forEach(id => {
        if (!alive.has(id)) deselectedRef.current.delete(id);
      });
      prepackSelectedRef.current.forEach(id => {
        if (!alive.has(id)) prepackSelectedRef.current.delete(id);
      });
      // 普通行默认全选（手动取消过的不勾回）；预包装待售行默认不勾，
      // 只有手动勾中/扫标签勾中的才计入，防待售包误结进顾客账里
      setSelected(
        new Set(
          res.lines
            .filter(l =>
              l.is_prepackaged
                ? prepackSelectedRef.current.has(l.id)
                : !deselectedRef.current.has(l.id),
            )
            .map(l => l.id),
        ),
      );
    } catch (e) {
      showToast('加载待结算池失败: ' + String(e), 'error');
    }
  }, [showToast]);

  useEffect(() => {
    load();
    const t = setInterval(load, 5000);
    return () => clearInterval(t);
  }, [load]);

  // 打开页面即聚焦扫码框，柜台拿起扫码枪就能扫
  useEffect(() => {
    scanInputRef.current?.focus();
  }, []);

  const addByBarcode = async () => {
    const code = scanCode.trim();
    if (!code || adding) return;
    setAdding(true);
    setScanMsg(null);
    try {
      const line = await api.scaleAddPendingByBarcode(code, newScanTransactionId());
      setScanCode('');
      if (line.scan_action === 'matched') {
        // 扫称重标签：勾中池里对应那包（预包装行靠这个进结算）
        prepackSelectedRef.current.add(line.id);
        deselectedRef.current.delete(line.id);
        setScanMsg({ ok: true, text: `已勾中：${line.name} ${formatCurrency(line.amount_cents)}` });
      } else {
        setScanMsg({ ok: true, text: `已加入：${line.name} ${formatCurrency(line.amount_cents)}` });
      }
      await load();
    } catch (e) {
      setScanMsg({ ok: false, text: scanErrorText(e) });
    } finally {
      setAdding(false);
      scanInputRef.current?.focus();
    }
  };

  const toggle = (line: ScalePendingLine) => {
    setSelected(prev => {
      const next = new Set(prev);
      if (next.has(line.id)) {
        next.delete(line.id);
        deselectedRef.current.add(line.id);
        prepackSelectedRef.current.delete(line.id);
      } else {
        next.add(line.id);
        deselectedRef.current.delete(line.id);
        if (line.is_prepackaged) prepackSelectedRef.current.add(line.id);
      }
      return next;
    });
  };

  const normalLines = lines.filter(l => !l.is_prepackaged);
  const prepackLines = lines.filter(l => l.is_prepackaged);
  const selectedLines = lines.filter(l => selected.has(l.id));
  const normalSelectedCount = normalLines.filter(l => selected.has(l.id)).length;
  const allSelected = normalLines.length > 0 && normalSelectedCount === normalLines.length;
  const someSelected = normalSelectedCount > 0 && !allSelected;

  // 全选只管普通区，预包装待售行永不被全选带进账
  const toggleAll = () => {
    if (allSelected) {
      normalLines.forEach(l => deselectedRef.current.add(l.id));
      setSelected(prev => new Set([...prev].filter(id => !normalLines.some(l => l.id === id))));
    } else {
      normalLines.forEach(l => deselectedRef.current.delete(l.id));
      setSelected(prev => new Set([...prev, ...normalLines.map(l => l.id)]));
    }
  };
  const selectedTotal = selectedLines.reduce((s, l) => s + l.amount_cents, 0);
  const cashCents = Math.round((parseFloat(cashYuan) || 0) * 100);
  const change = cashCents - selectedTotal;

  const settle = async () => {
    if (selectedLines.length === 0) {
      showToast('先勾选要一起结算的商品', 'error');
      return;
    }
    if (paymentMethod === 'cash' && !memberInfo?.found && cashCents < selectedTotal) {
      showToast('实收现金不足', 'error');
      return;
    }
    setSettling(true);
    try {
      const res = await api.scaleSettlePending({
        line_ids: selectedLines.map(l => l.id),
        cash_received_cents: paymentMethod === 'cash' ? cashCents : 0,
        customer_phone: memberPhone.trim() || undefined,
        payment_method: paymentMethod,
      });
      showToast(
        res.discount_cents > 0
          ? `结算成功：${selectedLines.length} 项，合计 ${formatCurrency(res.total_cents)}，会员优惠 ${formatCurrency(res.discount_cents)}，应付 ${formatCurrency(res.payable_cents)}`
          : `结算成功：${selectedLines.length} 项，合计 ${formatCurrency(res.total_cents)}`,
        'success',
      );
      setLastSettle({ orderId: res.order_id, payable: res.payable_cents });
      setSelected(new Set());
      setCashYuan('');
      setMemberPhone('');
      setMemberInfo(null);
      setPaymentMethod('cash');
      await load();
    } catch (e) {
      showToast('结算失败: ' + String(e), 'error');
    } finally {
      setSettling(false);
    }
  };

  const voidLine = async (line: ScalePendingLine) => {
    if (!window.confirm(`作废这一笔「${line.name}」？作废后不能恢复。`)) return;
    try {
      await api.scaleVoidPendingLine(line.id);
      showToast('已作废', 'success');
      await load();
    } catch (e) {
      showToast('作废失败: ' + String(e), 'error');
    }
  };

  const renderLine = (line: ScalePendingLine) => {
    const isPiece = line.pricing_mode !== 'weight';
    const checked = selected.has(line.id);
    return (
      <li key={line.id} className="py-3 flex items-center gap-3">
        <input
          type="checkbox"
          checked={checked}
          onChange={() => toggle(line)}
          className="w-5 h-5 rounded border-gray-300 text-emerald-600 focus:ring-emerald-500 disabled:opacity-40"
        />
        <div className="flex-1 min-w-0">
          <div className="flex items-center gap-2 flex-wrap">
            <span className="font-medium text-gray-900">{line.name}</span>
            <span className="text-xs text-gray-400">{line.sku_code}</span>
            {line.is_prepackaged && (
              <span className="text-xs px-2 py-0.5 rounded-full bg-violet-100 text-violet-800">预包装</span>
            )}
            {!line.price_match && (
              <span className="text-xs px-2 py-0.5 rounded-full bg-amber-100 text-amber-800">
                价格待核对：秤 {formatCurrency(line.scale_total_cents)} / 系统{' '}
                {formatCurrency(line.amount_cents)}
              </span>
            )}
            {isPiece && (
              <span className="text-xs px-2 py-0.5 rounded-full bg-sky-100 text-sky-800">按件</span>
            )}
          </div>
          <div className="text-sm text-gray-500">
            <LineMeasure line={line} /> · 单价 {formatCurrency(line.unit_price_cents)}
            {line.pricing_mode === 'weight' ? '/斤' : '/件'} · {lineTime(line.created_at)}
          </div>
        </div>
        <div className="text-right font-semibold text-gray-900">{formatCurrency(line.amount_cents)}</div>
        {line.pricing_mode === 'weight' && (
          <button
            onClick={() => markPrepackaged(line, !line.is_prepackaged)}
            className="px-3 py-1.5 text-sm text-violet-700 border border-violet-200 rounded-lg hover:bg-violet-50 transition"
          >
            {line.is_prepackaged ? '移回普通区' : '标预包装'}
          </button>
        )}
        <button
          onClick={() => voidLine(line)}
          className="px-3 py-1.5 text-sm text-red-600 border border-red-200 rounded-lg hover:bg-red-50 transition"
        >
          作废
        </button>
      </li>
    );
  };

  return (
    <div className="max-w-5xl mx-auto space-y-6">
      <div className="flex items-center justify-between">
        <h2 className="text-xl font-semibold text-gray-900">🧾 秤入账 · 待结算池</h2>
        <a
          href="/store/pos"
          className="px-4 py-2 bg-white border border-gray-300 text-gray-700 rounded-lg text-sm hover:bg-gray-50 transition"
        >
          ← 返回收银台
        </a>
      </div>

      {lastSettle && (
        <div className="bg-emerald-50 border border-emerald-200 rounded-xl p-4 flex items-center justify-between gap-3">
          <p className="text-sm text-emerald-900">
            上一笔结算已完成，应付 {formatCurrency(lastSettle.payable)}。请打印小票：顾客联交顾客对单，店存联留店备查。
          </p>
          <div className="flex gap-2 shrink-0">
            <button
              onClick={() => window.open(`/receipt/${lastSettle.orderId}`, '_blank')}
              className="px-4 py-2 bg-emerald-600 text-white rounded-lg text-sm hover:bg-emerald-700 transition"
            >
              打印小票
            </button>
            <button
              onClick={() => setLastSettle(null)}
              className="px-3 py-2 bg-white border border-gray-300 text-gray-600 rounded-lg text-sm hover:bg-gray-50 transition"
            >
              关闭
            </button>
          </div>
        </div>
      )}

      {onlineOrders.length > 0 && (
        <div className="bg-amber-50 rounded-xl border border-amber-200 p-4">
          <p className="text-sm font-medium text-amber-900 mb-3">
            🛒 线上待确认收款（{onlineOrders.length} 单，合计 {formatCurrency(onlineOrders.reduce((sum, o) => sum + o.grand_total_cents, 0))}）
          </p>
          <ul className="space-y-2">
            {onlineOrders.map(o => (
              <li key={o.id} className="flex flex-wrap items-center gap-3 bg-white rounded-lg border border-amber-100 px-3 py-2 text-sm">
                <span className="text-gray-500">{lineTime(o.created_at)}</span>
                <span className="font-medium text-gray-800">
                  {o.customer_name || '顾客'}{o.customer_phone ? ` · ${o.customer_phone}` : ''}
                </span>
                <span className="text-gray-500">
                  {o.line_items.map(i => `${i.product_title || '商品'}×${i.quantity}`).join('、')}
                </span>
                <span className="font-bold text-gray-900">{formatCurrency(o.grand_total_cents)}</span>
                {o.confirmable ? (
                  <button
                    onClick={() => confirmOnline(o)}
                    disabled={confirmingId === o.id}
                    className="ml-auto px-4 py-1.5 bg-amber-600 text-white rounded-lg text-sm hover:bg-amber-700 transition disabled:opacity-50"
                  >
                    {confirmingId === o.id ? '确认中…' : '已收款，确认'}
                  </button>
                ) : (
                  <span className="ml-auto text-xs text-red-600">称重金额未定版，先完成称重结算</span>
                )}
              </li>
            ))}
          </ul>
        </div>
      )}

      <div className="bg-white rounded-xl border border-gray-200 p-4">
        <form
          onSubmit={e => {
            e.preventDefault();
            addByBarcode();
          }}
          className="flex flex-wrap items-center gap-3"
        >
          <label className="flex items-center gap-2 text-sm font-medium text-gray-700">
            📦 扫码添加商品
            <input
              ref={scanInputRef}
              type="text"
              value={scanCode}
              onChange={e => setScanCode(e.target.value)}
              className="w-64 px-3 py-2 border border-gray-300 rounded-lg text-sm focus:outline-none focus:ring-2 focus:ring-emerald-500"
              placeholder="扫条码，或输入条码后回车"
              autoComplete="off"
            />
          </label>
          <button
            type="submit"
            disabled={adding || !scanCode.trim()}
            className="px-4 py-2 bg-emerald-700 text-white rounded-lg text-sm hover:bg-emerald-800 transition disabled:opacity-50"
          >
            {adding ? '添加中…' : '添加'}
          </button>
          <span className="text-xs text-gray-400">
            包装品扫码即入池；预包装称重标签扫码自动勾中对应那包，可连续扫。
          </span>
        </form>
        {scanMsg && (
          <p className={`mt-2 text-sm ${scanMsg.ok ? 'text-emerald-700' : 'text-red-600'}`}>
            {scanMsg.text}
          </p>
        )}
      </div>

      <div className={`rounded-xl border p-4 flex flex-wrap items-center gap-3 ${prepackMode ? 'bg-violet-50 border-violet-300' : 'bg-white border-gray-200'}`}>
        <span className="text-sm font-medium text-gray-800">📦 预包装模式</span>
        <button
          onClick={togglePrepackMode}
          className={`px-4 py-1.5 rounded-lg text-sm text-white transition ${prepackMode ? 'bg-violet-700 hover:bg-violet-800' : 'bg-gray-500 hover:bg-gray-600'}`}
        >
          {prepackMode ? '已开启，点击关闭' : '已关闭，点击开启'}
        </button>
        <span className="text-xs text-gray-500">
          批量打预包装签前开启：新称重自动进下方预包装区、默认不勾，每包金额含0.10元保鲜袋费（小票不单列）；顾客拿包来结算时扫标签条码自动勾中。打完记得关。
        </span>
      </div>

      <div className="bg-white rounded-xl border border-gray-200 p-4">
        <p className="text-sm text-gray-500 mb-4">
          顾客在自助秤称重打签后，每一笔自动入账到这里。把同一位顾客的几笔勾到一起，一次汇总收银。
        </p>
        {lines.length === 0 ? (
          <p className="text-gray-400 text-sm py-8 text-center">暂无待结算的称重记录</p>
        ) : (
          <>
          <div className="flex items-center gap-3 pb-3 border-b border-gray-100">
            <input
              type="checkbox"
              checked={allSelected}
              ref={el => {
                if (el) el.indeterminate = someSelected;
              }}
              onChange={toggleAll}
              className="w-5 h-5 rounded border-gray-300 text-emerald-600 focus:ring-emerald-500"
              aria-label="全选普通区全部记录"
            />
            <span className="text-sm text-gray-600">
              全选普通区（已选 {normalSelectedCount} / 共 {normalLines.length} 项）
            </span>
          </div>
          {normalLines.length === 0 ? (
            <p className="text-gray-400 text-sm py-4 text-center">普通区暂无待结算记录</p>
          ) : (
            <ul className="divide-y divide-gray-100">{normalLines.map(renderLine)}</ul>
          )}
          {prepackLines.length > 0 && (
            <div className="mt-4 rounded-lg border border-violet-200 bg-violet-50/60 px-3">
              <p className="text-sm font-medium text-violet-900 pt-3">
                📦 预包装待售（{prepackLines.length} 包，合计{' '}
                {formatCurrency(prepackLines.reduce((sum, l) => sum + l.amount_cents, 0))}
                ）· 默认不勾，顾客拿包来扫标签条码自动勾中
              </p>
              <ul className="divide-y divide-violet-100">{prepackLines.map(renderLine)}</ul>
            </div>
          )}
          </>
        )}
      </div>

      <div className="bg-white rounded-xl border border-gray-200 p-4 space-y-3">
        <div className="flex flex-wrap items-center gap-3">
          <label className="flex items-center gap-2 text-sm text-gray-600">
            会员手机号
            <input
              type="tel"
              value={memberPhone}
              onChange={e => {
                setMemberPhone(e.target.value);
                setMemberInfo(null);
              }}
              className="w-40 px-3 py-2 border border-gray-300 rounded-lg text-sm focus:outline-none focus:ring-2 focus:ring-emerald-500"
              placeholder="选填，先查会员"
            />
          </label>
          <button
            onClick={lookupMember}
            disabled={lookingUp || !memberPhone.trim()}
            className="px-4 py-2 bg-white border border-emerald-600 text-emerald-700 rounded-lg text-sm hover:bg-emerald-50 transition disabled:opacity-50"
          >
            {lookingUp ? '查询中…' : '查询会员'}
          </button>
          {memberInfo?.found && (
            <span className="text-sm text-emerald-800">
              {memberInfo.name || '会员'} · 购物券 {formatCurrency(memberInfo.voucher_balance_cents || 0)} ·
              代金券 {formatCurrency(memberInfo.cash_voucher_balance_cents || 0)}
              <span className="text-gray-500">（会员价与券在结算时自动计算）</span>
            </span>
          )}
          {memberInfo && !memberInfo.found && (
            <span className="text-sm text-red-600">未注册会员，按散客结算</span>
          )}
        </div>
        <div className="flex flex-wrap items-center gap-4">
        <div className="text-sm text-gray-600">
          已选 <span className="font-semibold text-gray-900">{selectedLines.length}</span> 项，合计{' '}
          <span className="text-lg font-bold text-emerald-800">{formatCurrency(selectedTotal)}</span>
        </div>
        <div className="flex items-center gap-2 text-sm text-gray-600">
          支付
          {(
            [
              ['cash', '💵 现金'],
              ['wechat', '微信'],
              ['alipay', '支付宝'],
            ] as const
          ).map(([value, label]) => (
            <label key={value} className="flex items-center gap-1">
              <input
                type="radio"
                name="pending-payment"
                checked={paymentMethod === value}
                onChange={() => setPaymentMethod(value)}
                className="text-emerald-600 focus:ring-emerald-500"
              />
              {label}
            </label>
          ))}
        </div>
        {paymentMethod === 'cash' && (
        <label className="flex items-center gap-2 text-sm text-gray-600">
          实收现金（元）
          <input
            type="number"
            min={0}
            step="0.01"
            value={cashYuan}
            onChange={e => setCashYuan(e.target.value)}
            className="w-32 px-3 py-2 border border-gray-300 rounded-lg text-sm focus:outline-none focus:ring-2 focus:ring-emerald-500"
            placeholder="0.00"
          />
        </label>
        )}
        {paymentMethod === 'cash' && cashYuan !== '' && selectedLines.length > 0 && (
          <div className="text-sm text-gray-600">
            找零{' '}
            <span className={change < 0 ? 'text-red-600 font-semibold' : 'font-semibold text-gray-900'}>
              {formatCurrency(Math.max(change, 0))}
            </span>
          </div>
        )}
        <button
          onClick={settle}
          disabled={settling || selectedLines.length === 0}
          className="ml-auto px-6 py-2.5 bg-emerald-700 text-white rounded-lg hover:bg-emerald-800 transition disabled:opacity-50"
        >
          {settling ? '结算中…' : '汇总收银'}
        </button>
        </div>
      </div>
    </div>
  );
}
