/**
 * 前台陈列品类 (2026-12-01 用户定版: 三套分类统一为 8 类):
 *   蔬菜 / 水果 / 鲜肉 / 禽蛋豆制品 / 水产冻品 / 粮油米面 / 调味品 / 干货煲汤
 * 与门店商品管理体系、托利多秤分类页完全一致 (广东社区生鲜模型)。
 * 本决定取代 2026-11-08 "线上范围比门店广" 的口径: 零食/酒水/日用/数码等
 * 广品类已下架 (分类置 inactive、数据保留在库里, 前台不显示)。
 * 恢复显示: 把 slug 加回 VISIBLE_CATEGORY_SLUGS 即可。
 */
export const VISIBLE_CATEGORY_SLUGS: readonly string[] = [
  'vegetables',
  'fruits',
  'fresh-meat',
  'eggs-tofu',
  'seafood-frozen',
  'grain-oil',
  'seasonings',
  'dry-goods',
];

export function isVisibleCategorySlug(slug: string | null | undefined): boolean {
  return !!slug && VISIBLE_CATEGORY_SLUGS.includes(slug);
}

export function isAssortmentProduct(product: {
  category_slug?: string | null;
}): boolean {
  return isVisibleCategorySlug(product.category_slug);
}
