/**
 * 商城首页(参考小象超市布局)纯逻辑:
 *   - 分类图标网格的代表图挑选与色块兜底;
 *   - 扫码结果分类(称重标签店内码 / 商品条码 / 无效)。
 *
 * 代表图只取该展示类目内已发布商品的真实商品图;已知错图的品
 * (香菜=芫荽籽图、花菜=大蒜图,2026-12-06 巡检)排除在外,
 * 宁可色块兜底也不拿错图当类目门面。
 */
import { matchesDisplayCategory } from './storefront-assortment';
import { productImage } from './product-image';
import type { StorefrontProduct } from '@/types/api';

/** 已知商品图与实物不符的品名关键词,不得用作分类代表图。 */
const WRONG_IMAGE_TITLE_KEYWORDS = ['香菜', '花菜'] as const;

export interface CategoryTileFallback {
  /** 圆形色块中央的汉字标记 */
  char: string;
  /** Tailwind 渐变类(静态字符串,保证 JIT 能扫到) */
  gradient: string;
}

const TILE_FALLBACKS: Record<string, CategoryTileFallback> = {
  fruits: { char: '果', gradient: 'from-rose-400 to-orange-300' },
  vegetables: { char: '菜', gradient: 'from-emerald-500 to-lime-400' },
  'meat-poultry-eggs': { char: '肉', gradient: 'from-red-400 to-rose-300' },
  'seafood-frozen': { char: '冻', gradient: 'from-sky-500 to-cyan-300' },
  'dairy-bakery': { char: '乳', gradient: 'from-amber-400 to-yellow-300' },
  'prepared-foods': { char: '熟', gradient: 'from-orange-500 to-amber-300' },
  beverages: { char: '饮', gradient: 'from-teal-500 to-emerald-300' },
  'snacks-retail': { char: '零', gradient: 'from-fuchsia-400 to-pink-300' },
  'grain-oil-seasonings': { char: '粮', gradient: 'from-yellow-500 to-amber-300' },
  'dry-goods': { char: '干', gradient: 'from-stone-500 to-amber-400' },
  'daily-cleaning': { char: '洁', gradient: 'from-cyan-500 to-sky-300' },
  hotpot: { char: '锅', gradient: 'from-red-600 to-orange-400' },
  all: { char: '全', gradient: 'from-emerald-600 to-teal-400' },
};

export function categoryTileFallback(key: string): CategoryTileFallback {
  return TILE_FALLBACKS[key] ?? { char: '鲜', gradient: 'from-emerald-500 to-lime-400' };
}

/**
 * 挑分类代表图:该展示类目内有图、非已知错图的商品,
 * 有库存优先;没有合适的返回 null(调用方用色块+汉字兜底)。
 */
export function pickCategoryCoverImage(
  products: readonly StorefrontProduct[],
  categoryKey: string,
): string | null {
  const candidates = products.filter(
    (p) =>
      matchesDisplayCategory(p, categoryKey) &&
      !WRONG_IMAGE_TITLE_KEYWORDS.some((kw) => p.title?.includes(kw)),
  );
  const ranked = [...candidates].sort(
    (a, b) => Number((b.total_stock ?? 0) > 0) - Number((a.total_stock ?? 0) > 0),
  );
  for (const p of ranked) {
    const img = productImage(p);
    if (img) return img;
  }
  return null;
}

export type ScannedCodeKind = 'label' | 'barcode' | 'invalid';

/** GS1 校验位:与后端 app/scale_barcode.py 同口径(自右起权重 3,1 交替)。 */
function gs1CheckDigit(first17: string): number {
  let total = 0;
  const reversed = [...first17].reverse();
  reversed.forEach((ch, i) => {
    total += Number(ch) * (i % 2 === 0 ? 3 : 1);
  });
  return (10 - (total % 10)) % 10;
}

/**
 * 扫码结果分类:
 *   - label:托利多称重标签店内码(18 位、以 2 开头、校验位通过);
 *   - barcode:普通商品条码(EAN-8/UPC/EAN-13 等 8–14 位数字);
 *   - invalid:其余(二维码链接、残缺读数等),不跳转。
 */
export function classifyScannedCode(raw: string): ScannedCodeKind {
  const code = (raw ?? '').trim();
  if (/^2\d{17}$/.test(code) && gs1CheckDigit(code.slice(0, 17)) === Number(code[17])) {
    return 'label';
  }
  if (/^\d{8,14}$/.test(code)) return 'barcode';
  return 'invalid';
}

/**
 * 扫到码后的去向:认领页走既有 scaleClaimsScan
 * (包装商品按条码入车、称重标签认领入车),code 预填并自动提交。
 */
export function scanTargetUrl(raw: string): string | null {
  const code = (raw ?? '').trim();
  if (classifyScannedCode(code) === 'invalid') return null;
  return `/shop/scale-claims?code=${encodeURIComponent(code)}`;
}
