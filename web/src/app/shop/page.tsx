'use client';

/**
 * /shop — 生鲜日用超市主页 (对标小象超市)
 *
 * 整个 shop 就是生鲜日用品类：
 *   - 顶部搜索栏 + 分类胶囊条 (9 大分类横向滚动)
 *   - 2 列商品网格: 真实图片 (shelf_image_url, emoji 兜底) + 名称 + 规格 +
 *     划线价 + 现价 + 库存预警 + 加购
 *   - ⚡ 极速抢入口: 附近微仓位置 Feed (不同模式, 保留为快捷入口)
 */

import { useEffect, useMemo, useState } from 'react';
import Link from 'next/link';
import { api } from '@/lib/api-client';
import { isAssortmentProduct } from '@/lib/storefront-assortment';
import { productIcon, productGradient } from '@/lib/product-visual';
import { productImage } from '@/lib/product-image';
import { useToast } from '@/components/Toast';
import type { GroceryCategory, StorefrontProduct } from '@/types/api';
import { errMessage } from '@/lib/errors';
import { getSelectedRegion } from '@/lib/region-store';
import { getCustomerAuth, initCustomerAuth } from '@/lib/customer-auth-store';

// 分类图标映射 (后端只存 name/slug，图标前端映射)
const CATEGORY_ICONS: Record<string, string> = {
  vegetables: '🥬', fruits: '🍎', 'fresh-meat': '🥩', 'eggs-tofu': '🥚',
  'seafood-frozen': '🦐', 'grain-oil': '🌾', seasonings: '🧂', 'dry-goods': '🍄',
};

export default function ShopPage() {
  const showToast = useToast();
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

  // 社区小超市模型: 只显示模型内品类的商品, 其余仅前台隐藏 (数据保留)。
  const visibleProducts = useMemo(
    () => products.filter(isAssortmentProduct),
    [products],
  );

  function load() {
    api.storeProducts({ limit: 500 })
      .then((data) => {
        setProducts(data);
        // 菜单栏分类下拉带 ?cat= 进来: 非法分类回落全部。
        const cat = new URLSearchParams(window.location.search).get('cat');
        if (cat && cat !== 'all' && !data.some((p) => p.category_id === cat && isAssortmentProduct(p))) {
          setActiveCat('all');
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

  // 搜索走后端（分词/别名在 SQL 里），300ms 防抖；空串回退全量。
  useEffect(() => {
    const q = search.trim();
    if (!q) return;
    const timer = setTimeout(() => {
      api.storeProducts({ search: q, limit: 500 })
        .then((data) => setSearchResults(data.filter(isAssortmentProduct)))
        .catch((e) => {
          showToast(errMessage(e) || '搜索失败', 'error');
          setSearchResults([]);
        })
        .finally(() => setSearching(false));
    }, 300);
    return () => clearTimeout(timer);
  }, [search]);

  // 聚合分类 (按 category_id + 后端返回的分类名/图标映射)
  const categories: GroceryCategory[] = useMemo(() => {
    const map = new Map<string, GroceryCategory>();
    for (const p of visibleProducts) {
      if (!p.category_id) continue;
      if (!map.has(p.category_id)) {
        const slug = p.category_slug ?? p.category_id;
        map.set(p.category_id, {
          id: p.category_id,
          name: p.category_name ?? '分类',
          slug,
          icon: CATEGORY_ICONS[slug] ?? '🛒',
          count: 0,
        });
      }
      map.get(p.category_id)!.count++;
    }
    // 保持模型内 5 个分类的展示顺序
    const order = Object.keys(CATEGORY_ICONS);
    return Array.from(map.values()).sort((a, b) => {
      const ia = order.indexOf(a.slug);
      const ib = order.indexOf(b.slug);
      if (ia === -1 && ib === -1) return 0;
      if (ia === -1) return 1;
      if (ib === -1) return -1;
      return ia - ib;
    });
  }, [visibleProducts]);

  const filtered = useMemo(() => {
    // 整个 shop 就是社区小超市模型: 只显示模型内品类 (其余仅前台隐藏)
    const base = searchResults ?? visibleProducts;
    let list = base.filter((p) => p.category_id);
    if (activeCat !== 'all') {
      list = list.filter((p) => p.category_id === activeCat);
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
      {/* 顶部搜索栏 */}
      <div className="sticky top-0 z-30 bg-emerald-700 px-4 pb-3 pt-4 shadow-lg">
        <div className="flex items-center gap-2">
          <div className="relative flex-1 rounded-full bg-white/95 px-4 py-2.5">
            <input
              value={search}
              onChange={(e) => {
                const value = e.target.value;
                setSearch(value);
                if (value.trim()) {
                  setSearching(true);
                } else {
                  setSearchResults(null);
                  setSearching(false);
                }
              }}
              placeholder="🔍 搜索生鲜日用（支持别名，如 青菜/蒜头）"
              className="w-full bg-transparent text-[15px] outline-none"
            />
            {searching && (
              <span className="absolute right-3 top-1/2 -translate-y-1/2 text-xs text-gray-400">搜索中…</span>
            )}
          </div>
          <Link
            href="/shop/feed"
            className="shrink-0 rounded-full bg-amber-400 px-4 py-2.5 text-sm font-black text-emerald-900 active:scale-95"
          >
            ⚡ 极速抢
          </Link>
        </div>

        {/* 分类胶囊条 (横向滚动) */}
        <div className="mt-3 flex gap-2 overflow-x-auto pb-1 [-ms-overflow-style:none] [scrollbar-width:none] [&::-webkit-scrollbar]:hidden">
          <button
            type="button"
            onClick={() => setActiveCat('all')}
            className={`shrink-0 rounded-full px-4 py-2 text-[13px] font-bold transition ${
              activeCat === 'all'
                ? 'bg-white text-emerald-700'
                : 'bg-emerald-800/60 text-emerald-50'
            }`}
          >
            🛒 全部 {filtered.length}
          </button>
          {categories.map((c) => (
            <button
              key={c.id}
              type="button"
              onClick={() => setActiveCat(c.id)}
              className={`shrink-0 rounded-full px-4 py-2 text-[13px] font-bold transition ${
                activeCat === c.id
                  ? 'bg-white text-emerald-700'
                  : 'bg-emerald-800/60 text-emerald-50'
              }`}
            >
              {c.icon} {c.name} {c.count}
            </button>
          ))}
        </div>
      </div>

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
                    <div className="mt-0.5 text-[11px] font-semibold text-amber-600">
                      会员价 ¥{((retail * 0.98) / 100).toFixed(2)}
                    </div>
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
