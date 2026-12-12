'use client';

import { useEffect, useRef, useState } from 'react';
import { api } from '@/lib/api-client';
import { formatCurrency } from '@/lib/format';
import { weightDisplay } from '@/lib/weight-display';
import type { ScalePendingLine } from '@/types/api';

// 顾客副屏：禁止静态生成（数据实时轮询）
export const dynamic = 'force-dynamic';

/** 轮询间隔：约 1.5 秒拉一次待结算池 */
const POLL_MS = 1500;
/** 池子持续为空超过该时长（毫秒）后切到宣传轮播 */
const IDLE_TO_CAROUSEL_MS = 10_000;
/** 轮播每张停留时长（毫秒） */
const SLIDE_MS = 6000;
/** 列表区最多展示最近几行 */
const MAX_LIST_LINES = 5;

/**
 * 宣传轮播文案：严格取自 v4 定版
 * opening-marketing/files/xiaosong-posters-v4-copy.md
 * （会员 98 折 / 注册三重礼 / 园主招募 / 周六会员日），不得自创口径。
 */
const SLIDES: { title: string; lines: string[] }[] = [
  {
    title: '会员 98 折',
    lines: ['全场会员价，标价再省 2%', '特价品、烟酒等除外'],
  },
  {
    title: '注册三重礼',
    lines: ['鸡蛋 6 枚 或 青菜 1 把', '4 张 5 元购物券（共 20 元）', '再送抽奖 1 次'],
  },
  {
    title: '园主招募',
    lines: ['推荐消费返代金券 1:1', '毛利率 10%–20% 返 5% · 20% 以上返 10%', '首批 10 名，前 5 名免年费'],
  },
  {
    title: '周六会员日',
    lines: ['抽奖 100% 中奖', '1–2 个商品会员特价购'],
  },
];

/** 称重行单价（元/斤）：档案价为 unit_price_cents / price_basis_grams 克 */
function pricePerJinText(line: ScalePendingLine): string {
  if (!line.price_basis_grams) return '';
  const centsPerJin = (line.unit_price_cents * 500) / line.price_basis_grams;
  return (centsPerJin / 100).toFixed(2);
}

/** 重量展示：斤为主显眼、公斤小字对照；按件品只显示件数 */
function MeasureText({ line, subClassName }: { line: ScalePendingLine; subClassName: string }) {
  const w = weightDisplay(line);
  if (w) {
    return (
      <>
        <span className="font-semibold text-gray-900">{w.main}</span>
        <span className={subClassName}>（{w.sub}）</span>
      </>
    );
  }
  if (line.quantity != null) return <>{line.quantity} 件</>;
  return null;
}

function unitPriceText(line: ScalePendingLine): string {
  if (line.pricing_mode === 'weight') {
    const p = pricePerJinText(line);
    return p ? `¥${p} / 斤` : '';
  }
  return `${formatCurrency(line.unit_price_cents)} / 件`;
}

function byNewest(lines: ScalePendingLine[]): ScalePendingLine[] {
  return [...lines].sort((a, b) => b.created_at.localeCompare(a.created_at));
}

export default function CustomerDisplayPage() {
  const [lines, setLines] = useState<ScalePendingLine[]>([]);
  const [totalCents, setTotalCents] = useState<number>(0);
  const [hasLoaded, setHasLoaded] = useState(false);
  const [emptySince, setEmptySince] = useState<number | null>(null);
  const [now, setNow] = useState<number>(() => Date.now());
  const [slideIdx, setSlideIdx] = useState(0);
  const inFlight = useRef(false);

  // 轮询待结算池；失败时保留上一帧、不清数据、不展示错误
  useEffect(() => {
    let alive = true;
    const load = async () => {
      if (inFlight.current) return;
      inFlight.current = true;
      try {
        const res = await api.scaleListPendingLines();
        if (!alive) return;
        const sorted = byNewest(res.lines);
        setLines(sorted);
        setTotalCents(res.total_cents ?? sorted.reduce((s, l) => s + l.amount_cents, 0));
        setHasLoaded(true);
        setEmptySince(sorted.length === 0 ? prev => prev ?? Date.now() : null);
      } catch {
        // 网络抖动/未登录：保持上一帧画面，下一轮自动重试
      } finally {
        inFlight.current = false;
      }
    };
    load();
    const t = setInterval(load, POLL_MS);
    return () => {
      alive = false;
      clearInterval(t);
    };
  }, []);

  // 空闲计时（驱动「空池超时切轮播」）
  useEffect(() => {
    const t = setInterval(() => setNow(Date.now()), 500);
    return () => clearInterval(t);
  }, []);

  const showCarousel = lines.length === 0 && emptySince != null && now - emptySince > IDLE_TO_CAROUSEL_MS;

  // 轮播走张
  useEffect(() => {
    if (!showCarousel) return;
    const t = setInterval(() => setSlideIdx(i => (i + 1) % SLIDES.length), SLIDE_MS);
    return () => clearInterval(t);
  }, [showCarousel]);

  const latest = lines[0];
  const rest = lines.slice(1, MAX_LIST_LINES);
  const slide = SLIDES[slideIdx % SLIDES.length];

  return (
    <div className="flex min-h-screen flex-col bg-gray-50 text-gray-900">
      {/* 页眉：品牌绿 + logo + 店名 */}
      <header className="flex items-center gap-4 bg-emerald-700 px-8 py-4 text-white">
        {/* eslint-disable-next-line @next/next/no-img-element */}
        <img src="/logo-header.png" alt="小宋菜园" className="h-14 w-14 rounded-full bg-white object-cover" />
        <div>
          <p className="text-4xl font-bold leading-tight">小宋菜园</p>
          <p className="text-lg text-emerald-100">社区生鲜 · 新鲜每一天</p>
        </div>
        <p className="ml-auto hidden text-xl text-emerald-100 md:block">称重结账 · 明码标价</p>
      </header>

      {lines.length > 0 && latest ? (
        <main className="flex flex-1 flex-col px-8 py-6">
          {/* 最新一行：品名 / 重量 / 单价 / 金额 */}
          <section className="rounded-3xl border border-emerald-100 bg-white px-8 py-6 shadow-sm">
            <p className="text-lg font-medium text-emerald-700">正在称重</p>
            <div className="mt-2 flex flex-wrap items-end justify-between gap-6">
              <div>
                <p className="text-7xl font-bold leading-none lg:text-8xl">{latest.name}</p>
                <p className="mt-4 text-5xl text-gray-700">
                  <MeasureText line={latest} subClassName="ml-2 text-2xl text-gray-400" />
                  <span className="ml-4 text-3xl text-gray-500">{unitPriceText(latest)}</span>
                </p>
              </div>
              <p className="text-7xl font-bold leading-none text-emerald-700 lg:text-8xl">
                {formatCurrency(latest.amount_cents)}
              </p>
            </div>
          </section>

          {/* 池内其它行 */}
          {rest.length > 0 && (
            <section className="mt-6 space-y-3">
              {rest.map(l => (
                <div
                  key={l.id}
                  className="flex items-baseline justify-between rounded-2xl bg-white px-6 py-3 text-3xl shadow-sm"
                >
                  <span className="font-medium">{l.name}</span>
                  <span className="text-gray-500"><MeasureText line={l} subClassName="ml-1 text-xl text-gray-400" /></span>
                  <span className="font-semibold">{formatCurrency(l.amount_cents)}</span>
                </div>
              ))}
            </section>
          )}

          {/* 小计 */}
          <section className="mt-auto flex flex-wrap items-end justify-between gap-4 pt-6">
            <p className="text-3xl text-gray-600">
              共 {lines.length} 项 · 小计
              <span className="ml-3 text-6xl font-bold text-gray-900">{formatCurrency(totalCents)}</span>
            </p>
            <p className="rounded-full bg-emerald-50 px-5 py-2 text-2xl font-medium text-emerald-700">
              会员结账再享 98 折
            </p>
          </section>
        </main>
      ) : showCarousel ? (
        <main className="flex flex-1 flex-col items-center justify-center px-8 text-center">
          <p className="text-7xl font-bold text-emerald-700 lg:text-8xl">{slide.title}</p>
          <div className="mt-8 space-y-4">
            {slide.lines.map(s => (
              <p key={s} className="text-4xl text-gray-700 lg:text-5xl">
                {s}
              </p>
            ))}
          </div>
          <div className="mt-12 flex gap-3">
            {SLIDES.map((s, i) => (
              <span
                key={s.title}
                className={`h-3 w-10 rounded-full ${i === slideIdx % SLIDES.length ? 'bg-emerald-600' : 'bg-gray-300'}`}
              />
            ))}
          </div>
        </main>
      ) : (
        <main className="flex flex-1 flex-col items-center justify-center px-8 text-center">
          <p className="text-6xl font-bold text-emerald-700 lg:text-7xl">欢迎光临小宋菜园</p>
          <p className="mt-6 text-3xl text-gray-500">选好商品放到秤上，这里会显示重量和金额</p>
          {!hasLoaded && (
            <p className="mt-16 text-sm text-gray-300">店员提示：本机需先登录店主账号，副屏数据才会自动刷新</p>
          )}
        </main>
      )}
    </div>
  );
}
