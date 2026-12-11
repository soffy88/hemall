'use client';

/**
 * /shop — 生鲜日用超市主页 (对标小象超市)
 *
 * 整个 shop 就是生鲜日用品类：
 *   - 顶部搜索框(框内左扫描键 + 右绿色搜索键) + 分类图标网格(参考小象超市)
 *   - 2 列商品网格: 真实图片 (shelf_image_url, emoji 兜底) + 名称 + 规格 +
 *     划线价 + 现价 + 库存预警 + 加购
 *   - ⚡ 极速抢入口: 附近微仓位置 Feed (不同模式, 保留为快捷入口)
 */

import { useCallback, useEffect, useMemo, useState } from 'react';
import Link from 'next/link';
import { useRouter } from 'next/navigation';
import { api } from '@/lib/api-client';
import {
  DISPLAY_CATEGORIES,
  displayCategoryKeyForProduct,
  isAssortmentProduct,
  isDisplayCategoryKey,
  matchesDisplayCategory,
} from '@/lib/storefront-assortment';
import { productIcon, productGradient } from '@/lib/product-visual';
import { productImage } from '@/lib/product-image';
import { useToast } from '@/components/Toast';
import BarcodeScanner from '@/components/BarcodeScanner';
import {
  categoryTileFallback,
  pickCategoryCoverImage,
  scanTargetUrl,
} from '@/lib/shop-home';
import type { GroceryCategory, StorefrontProduct } from '@/types/api';
import { errMessage } from '@/lib/errors';
import { getSelectedRegion } from '@/lib/region-store';
import { getCustomerAuth, initCustomerAuth } from '@/lib/customer-auth-store';

export default function ShopPage() {
  const showToast = useToast();
  const router = useRouter();
  const [products, setProducts] = useState<StorefrontProduct[]>([]);
  const [loading, setLoading] = useState(true);
  const [activeCat, setActiveCat] = useState<string>('all');
  const [search, setSearch] = useState('');
  // 后端搜索结果（null=未搜索，用全量列表）；中文子串与别名由后端匹配。
  const [searchResults, setSearchResults] = useState<StorefrontProduct[] | null>(null);
  const [searching, setSearching] = useState(false);
  // 图片加载失败的 product id — 回落占位图而不是隐藏 (缺图不再留白块)
  const [brokenImgs, setBrokenImgs] = useState<Set<string>>(new Set());
  const [addingId, setAddingId] = useState<string | null>(null);
  const [scannerOpen, setScannerOpen] = useState(false);
  // 分类代表图加载失败的类目 key — 回落色块+汉字
  const [brokenCovers, setBrokenCovers] = useState<Set<string>>(new Set());

  // 社区小超市模型: 只显示模型内品类的商品, 其余仅前台隐藏 (数据保留)。
  const visibleProducts = useMemo(
    () => products.filter(isAssortmentProduct),
    [products],
  );

  function load() {
    api.storeProducts({ limit: 500 })
      .then((data) => {
        setProducts(data);
        // 菜单栏分类下拉带 ?cat= 进来: 展示类目 key 直接用;
        // 旧链接的 category_id 映射到所属展示类目;非法分类回落全部。
        const cat = new URLSearchParams(window.location.search).get('cat');
        if (cat && cat !== 'all' && !isDisplayCategoryKey(cat)) {
          const hit = data.find((p) => p.category_id === cat && isAssortmentProduct(p));
          setActiveCat(hit ? (displayCategoryKeyForProduct(hit) ?? 'all') : 'all');
        }
      })
      .catch((e) => {
        showToast(errMessage(e) || '加载失败');
      })
      .finally(() => {
        setLoading(false);
      });
  }

  useEffect(() => {
    const cat = new URLSearchParams(window.location.search).get('cat');
    if (cat) setActiveCat(cat);
    load();
  }, []);

  // 搜索走后端（分词/别名在 SQL 里）；输入 300ms 防抖,点「搜索」键立即搜。
  const runSearch = useCallback(
    (raw: string) => {
      const q = raw.trim();
      if (!q) {
        setSearchResults(null);
        setSearching(false);
        return;
      }
      setSearching(true);
      api.storeProducts({ search: q, limit: 500 })
        .then((data) => setSearchResults(data.filter(isAssortmentProduct)))
        .catch((e) => {
          showToast(errMessage(e) || '搜索失败', 'error');
          setSearchResults([]);
        })
        .finally(() => setSearching(false));
    },
    [showToast],
  );

  useEffect(() => {
    if (!search.trim()) return;
    const timer = setTimeout(() => runSearch(search), 300);
    return () => clearTimeout(timer);
  }, [search, runSearch]);

  // 扫码:商品条码/称重标签跳认领页(既有 scaleClaimsScan 入车/认领)。
  const handleScan = useCallback(
    (code: string) => {
      const url = scanTargetUrl(code);
      if (!url) {
        showToast('没认出这个码,请对准商品条码或称重标签', 'error');
        return;
      }
      setScannerOpen(false);
      router.push(url);
    },
    [router, showToast],
  );

  // 聚合分类: 按展示类目配置 (11 常设 + 火锅专题) 归并计数,空类目不显示。
  const categories: (GroceryCategory & { cover: string | null })[] = useMemo(
    () =>
      DISPLAY_CATEGORIES.map((c) => ({
        id: c.key,
        name: c.name,
        slug: c.key,
        icon: c.icon,
        count: visibleProducts.filter((p) => matchesDisplayCategory(p, c.key)).length,
        cover: pickCategoryCoverImage(visibleProducts, c.key),
      })).filter((c) => c.count > 0),
    [visibleProducts],
  );

  const filtered = useMemo(() => {
    // 整个 shop 就是社区小超市模型: 只显示模型内品类 (其余仅前台隐藏)
    const base = searchResults ?? visibleProducts;
    let list = base.filter((p) => p.category_id);
    if (activeCat !== 'all') {
      list = list.filter((p) => matchesDisplayCategory(p, activeCat));
    }
    return [...list].sort((a, b) => (a.min_price_cents ?? 0) - (b.min_price_cents ?? 0));
  }, [visibleProducts, searchResults, activeCat]);

  // 取商品划线价 (variant.reference_price_cents 优先)
  function referencePrice(p: StorefrontProduct): number | null {
    const v = p.variants?.[0];
    return v?.reference_price_cents ?? null;
  }

  function specOf(p: StorefrontProduct): string {
    const ov = p.variants?.[0]?.option_values;
    if (ov && typeof ov === 'object') {
      const spec = (ov as Record<string, string>)['规格'];
      if (spec) return spec;
    }
    return '';
  }

  async function addToCart(p: StorefrontProduct) {
    if (addingId) return;
    const variant =
      p.variants.find((v) => (v.total_stock ?? 0) > 0) || p.variants[0];
    if (!variant) {
      showToast('该商品暂无可选规格', 'error');
      return;
    }
    const batch =
      variant.batches.find((b) => b.available_qty > 0) || variant.batches[0] || null;

    setAddingId(p.id);
    try {
      let cartId = sessionStorage.getItem('hemall_cart_id');
      if (!cartId) {
        const region = getSelectedRegion();
        const cart = region
          ? await api.createCart(region.code, region.currency)
          : await api.createCart();
        cartId = cart.cart_id;
        sessionStorage.setItem('hemall_cart_id', cartId);

        await initCustomerAuth();
        const customerAuth = getCustomerAuth();
        if (customerAuth) {
          await api.setCartCustomer(cartId, customerAuth.customerId).catch(() => {});
        }
      }

      if (batch) {
        await api.addLineItem(cartId, batch.id, 1);
        showToast(`已加入购物车: ${p.title}`);
      } else {
        await api.addVariantLineItem(cartId, variant.id, 1);
        showToast(`已按预订加入购物车: ${p.title}`);
      }
    } catch (e) {
      showToast(errMessage(e), 'error');
    } finally {
      setAddingId(null);
    }
  }

  return (
    <div className="min-h-screen bg-gray-50">
      {/* 顶部搜索框(参考小象):框内左扫描键、右绿色搜索键 */}
      <div className="sticky top-0 z-30 bg-emerald-700 px-3 pb-3 pt-3 shadow-lg sm:px-4">
        <div className="mx-auto flex max-w-7xl items-center rounded-full bg-white py-1 pl-1.5 pr-1 shadow-sm">
          <button
            type="button"
            onClick={() => setScannerOpen(true)}
            aria-label="扫码"
            className="shrink-0 rounded-full p-2 text-gray-700 transition active:scale-90"
          >
            <svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" aria-hidden="true">
              <path d="M3 7V5a2 2 0 0 1 2-2h2" />
              <path d="M17 3h2a2 2 0 0 1 2 2v2" />
              <path d="M21 17v2a2 2 0 0 1-2 2h-2" />
              <path d="M7 21H5a2 2 0 0 1-2-2v-2" />
              <path d="M7 8v8M11 8v8M14 8v8M17 8v8" strokeWidth="1.6" />
            </svg>
          </button>
          <span className="h-5 w-px shrink-0 bg-gray-200" aria-hidden="true" />
          <input
            value={search}
            onChange={(e) => {
              const value = e.target.value;
              setSearch(value);
              if (!value.trim()) {
                setSearchResults(null);
                setSearching(false);
              }
            }}
            onKeyDown={(e) => {
              if (e.key === 'Enter') runSearch(search);
            }}
            placeholder="搜菜名、商品(如 青菜/蒜头)"
            className="min-w-0 flex-1 bg-transparent px-2.5 text-[15px] outline-none placeholder:text-gray-400"
          />
          {search && (
            <button
              type="button"
              aria-label="清空搜索"
              onClick={() => {
                setSearch('');
                setSearchResults(null);
                setSearching(false);
              }}
              className="shrink-0 rounded-full px-1.5 text-lg leading-none text-gray-400 active:scale-90"
            >
              ×
            </button>
          )}
          <button
            type="button"
            onClick={() => runSearch(search)}
            disabled={searching}
            className="shrink-0 rounded-full bg-emerald-600 px-5 py-2 text-sm font-bold text-white transition active:scale-95 disabled:opacity-60"
          >
            {searching ? '搜索中' : '搜索'}
          </button>
        </div>
      </div>

      {/* 分类图标网格(参考小象):圆形代表图/色块 + 类目名,空类目隐藏 */}
      <div className="mx-auto max-w-7xl px-3 pt-3 sm:px-4">
        <div className="rounded-3xl bg-white px-2 py-2 shadow-sm">
          <div className="grid grid-cols-5 sm:grid-cols-8 lg:grid-cols-10">
            {[{ id: 'all', name: '全部', cover: null as string | null }, ...categories].map((c) => {
              const active = activeCat === c.id;
              const fallback = categoryTileFallback(c.id);
              const cover = c.cover && !brokenCovers.has(c.id) ? c.cover : null;
              return (
                <button
                  key={c.id}
                  type="button"
                  onClick={() => setActiveCat(c.id)}
                  aria-pressed={active}
                  className="flex flex-col items-center gap-1 rounded-2xl px-0.5 py-2 transition active:scale-95"
                >
                  <span
                    className={`flex h-12 w-12 items-center justify-center overflow-hidden rounded-full sm:h-14 sm:w-14 ${
                      active ? 'ring-2 ring-emerald-600 ring-offset-2' : ''
                    } ${cover ? 'bg-white' : `bg-gradient-to-br ${fallback.gradient}`}`}
                  >
                    {cover ? (
                      // eslint-disable-next-line @next/next/no-img-element
                      <img
                        src={cover}
                        alt={c.name}
                        loading="lazy"
                        className="h-full w-full object-cover"
                        onError={() =>
                          setBrokenCovers((prev) => new Set(prev).add(c.id))
                        }
                      />
                    ) : (
                      <span className="text-lg font-black text-white">{fallback.char}</span>
                    )}
                  </span>
                  <span
                    className={`max-w-full truncate text-[11px] leading-tight sm:text-xs ${
                      active ? 'font-bold text-emerald-700' : 'text-gray-700'
                    }`}
                  >
                    {c.name}
                  </span>
                </button>
              );
            })}
            <Link
              href="/shop/feed"
              className="flex flex-col items-center gap-1 rounded-2xl px-0.5 py-2 transition active:scale-95"
            >
              <span className="flex h-12 w-12 items-center justify-center rounded-full bg-gradient-to-br from-amber-400 to-orange-400 sm:h-14 sm:w-14">
                <svg width="22" height="22" viewBox="0 0 24 24" fill="white" aria-hidden="true">
                  <path d="M13 2 4.5 13.5H11L9.5 22 19 10h-6.5L13 2z" />
                </svg>
              </span>
              <span className="max-w-full truncate text-[11px] leading-tight text-gray-700 sm:text-xs">
                极速抢
              </span>
            </Link>
          </div>
        </div>
      </div>

      {scannerOpen && (
        <BarcodeScanner
          open={scannerOpen}
          onClose={() => setScannerOpen(false)}
          onDetect={handleScan}
        />
      )}

      {/* 商品网格 — 自适应: 手机 2 列, 大屏多列 */}
      <div className="mx-auto max-w-7xl px-3 pb-24 pt-3">
        {loading ? (
          <div className="flex justify-center py-16">
            <div className="h-10 w-10 animate-spin rounded-full border-4 border-emerald-600 border-t-transparent" />
          </div>
        ) : filtered.length === 0 ? (
          <div className="py-16 text-center">
            <div className="mb-2 text-5xl">🥬</div>
            <p className="text-gray-500">该分类暂无商品</p>
          </div>
        ) : (
          <div className="grid grid-cols-2 gap-3 sm:grid-cols-3 md:grid-cols-4 lg:grid-cols-5 xl:grid-cols-6">
            {filtered.map((p) => {
              const img = brokenImgs.has(p.id) ? null : productImage(p);
              const ref = referencePrice(p);
              const weightVariant = p.variants?.find((v) => v.pricing_mode === 'weight');
              const isWeight = !!weightVariant;
              const retail = isWeight
                ? (weightVariant?.unit_price_cents ?? p.min_price_cents ?? 0)
                : (p.min_price_cents ?? 0);
              const stock = p.total_stock ?? 0;
              const spec = specOf(p);
              // 会员日特价（v4）：周六生效价标识，非周六为预告（提前设置+群公告口径）
              const specialVariant = p.variants?.find(
                (v) =>
                  v.member_day_price_cents != null &&
                  v.member_day_price_cents <
                    (v.pricing_mode === 'weight'
                      ? (v.unit_price_cents ?? retail)
                      : (v.min_price_cents ?? retail)),
              );
              const specialCents = specialVariant?.member_day_price_cents ?? null;
              return (
                <div
                  key={p.id}
                  className="group overflow-hidden rounded-2xl border border-gray-100 bg-white shadow-sm transition hover:shadow-md"
                >
                  {/* 图片区 */}
                  <Link href={`/shop/products/${p.id}`} className="block">
                    <div className="relative aspect-square w-full overflow-hidden bg-white">
                      {img ? (
                        // eslint-disable-next-line @next/next/no-img-element
                        <img
                          src={img}
                          alt={p.title}
                          loading="lazy"
                          className="h-full w-full object-contain p-2 transition-transform group-hover:scale-105"
                          onError={() => {
                            setBrokenImgs((prev) => new Set(prev).add(p.id));
                          }}
                        />
                      ) : (
                        <div className={`flex h-full w-full items-center justify-center bg-gradient-to-br ${productGradient(p.id)}`}>
                          <span className="text-5xl">{productIcon(p.title)}</span>
                        </div>
                      )}
                      {stock <= 5 && stock > 0 && (
                        <span className="absolute left-2 top-2 rounded-full bg-red-500 px-2 py-0.5 text-[10px] font-black text-white">
                          仅剩{stock}
                        </span>
                      )}
                      {stock === 0 && (
                        <span className="absolute left-2 top-2 rounded-full bg-amber-500 px-2 py-0.5 text-[10px] font-black text-white">
                          缺货可预订
                        </span>
                      )}
                      {specialCents != null && p.member_day_active && (
                        <span className="absolute right-2 top-2 rounded-full bg-red-600 px-2 py-0.5 text-[10px] font-black text-white">
                          会员日特价
                        </span>
                      )}
                    </div>
                  </Link>

                  {/* 信息区 — 商品名与价格同一排, 压矮卡片高度 */}
                  <div className="px-2 pb-2 pt-1.5">
                    <div className="flex items-center justify-between gap-1">
                      <Link href={`/shop/products/${p.id}`} className="block min-w-0">
                        <h3 className="truncate text-[13px] font-semibold text-gray-800">
                          {p.title}
                        </h3>
                        {spec && <div className="mt-0.5 truncate text-[11px] text-gray-400">{spec}</div>}
                      </Link>
                      <div className="flex shrink-0 items-baseline gap-1">
                        <span className="font-black text-emerald-700" style={{ fontSize: 18, fontWeight: 800 }}>
                          ¥{(retail / 100).toFixed(2)}
                          {isWeight && <span className="text-[10px] font-medium text-gray-500">/斤</span>}
                        </span>
                        {!isWeight && ref && ref > retail && (
                          <span className="text-[10px] text-gray-400 line-through">
                            ¥{(ref / 100).toFixed(2)}
                          </span>
                        )}
                      </div>
                    </div>
                    {specialCents != null ? (
                      <div
                        className={`mt-0.5 text-[11px] font-semibold ${
                          p.member_day_active ? 'text-red-600' : 'text-amber-600'
                        }`}
                      >
                        {p.member_day_active ? '会员日特价' : '周六会员特价'} ¥
                        {(specialCents / 100).toFixed(2)}
                        {isWeight ? '/斤' : ''}
                        {p.member_day_active ? '（会员专享）' : ' 预告'}
                      </div>
                    ) : (
                      <div className="mt-0.5 text-[11px] font-semibold text-amber-600">
                        会员价 ¥{((retail * 0.98) / 100).toFixed(2)}
                      </div>
                    )}
                    <button
                      type="button"
                      onClick={() => addToCart(p)}
                      disabled={addingId === p.id || p.sold_out}
                      className={`mt-1.5 w-full rounded-lg py-1.5 text-[13px] font-bold text-white transition active:scale-95 ${
                        p.sold_out ? 'bg-gray-400' : stock === 0 ? 'bg-amber-500' : 'bg-emerald-600'
                      } disabled:cursor-wait disabled:opacity-60`}
                    >
                      {addingId === p.id ? '加入中...' : p.sold_out ? '今日售罄' : stock === 0 ? '预订' : '+ 加购'}
                    </button>
                  </div>
                </div>
              );
            })}
          </div>
        )}
      </div>
    </div>
  );
}
