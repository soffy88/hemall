/**
 * 前台陈列品类 (2026-12-10 用户确认小象超市参考方案):
 *   11 个常设展示类目 + 1 个季节专题「火锅到家」,生鲜在前、包装品在后。
 *
 * 这是**展示层**映射,不动系统管理类目与秤面分类:
 *   - 合并改名:鲜肉+禽蛋豆制品→肉禽蛋、粮油米面+调味品→粮油调味;
 *   - 豆制品(豆腐/豆干/千张/腐竹等)从禽蛋豆制品按品名挪入蔬菜豆制品;
 *   - 新增展示类目对应数据层新建的干净类目 slug
 *     (beverages / snacks-retail / prepared-foods / daily-cleaning),
 *     旧导入类目(snacks/drinks/daily/electronics 等)不在白名单内,前台不显示,
 *     避免旧导入已发布商品涌入商城;酒类(drinks)仍走年龄门禁,不进展示层。
 *   - 火锅到家是场景专题:按品名关键词拼现有冻品/肉菜/底料,零专属库存。
 */
export interface DisplayCategory {
  key: string;
  name: string;
  icon: string;
  /** 数据层类目 slug(管理类目),可多个合并展示;专题为空 */
  slugs: readonly string[];
  /** 专题品名关键词(任一命中即收录) */
  topicKeywords?: readonly string[];
}

export const DISPLAY_CATEGORIES: readonly DisplayCategory[] = [
  { key: 'fruits', name: '水果', icon: '🍎', slugs: ['fruits'] },
  { key: 'vegetables', name: '蔬菜豆制品', icon: '🥬', slugs: ['vegetables'] },
  {
    key: 'meat-poultry-eggs',
    name: '肉禽蛋',
    icon: '🥩',
    slugs: ['fresh-meat', 'eggs-tofu'],
  },
  { key: 'seafood-frozen', name: '水产冻品', icon: '🦐', slugs: ['seafood-frozen'] },
  { key: 'dairy-bakery', name: '乳品烘焙', icon: '🥛', slugs: ['dairy-bakery'] },
  { key: 'prepared-foods', name: '熟食快手菜', icon: '🍱', slugs: ['prepared-foods'] },
  { key: 'beverages', name: '酒水饮料', icon: '🥤', slugs: ['beverages'] },
  { key: 'snacks-retail', name: '休闲零食', icon: '🍪', slugs: ['snacks-retail'] },
  {
    key: 'grain-oil-seasonings',
    name: '粮油调味',
    icon: '🌾',
    slugs: ['grain-oil', 'seasonings'],
  },
  { key: 'dry-goods', name: '干货煲汤', icon: '🍄', slugs: ['dry-goods'] },
  { key: 'daily-cleaning', name: '日用清洁', icon: '🧻', slugs: ['daily-cleaning'] },
  {
    key: 'hotpot',
    name: '火锅到家',
    icon: '🍲',
    slugs: [],
    topicKeywords: [
      '肥牛卷',
      '羊肉卷',
      '牛肉丸',
      '虾滑',
      '鱼豆腐',
      '冻豆腐',
      '油豆腐',
      '娃娃菜',
      '金针菇',
      '香菇',
      '玉米',
      '火锅底料',
      '沙茶酱',
      '凉茶',
    ],
  },
];

/** 豆制品品名关键词:禽蛋豆制品类目下的豆制品展示时挪入蔬菜豆制品。 */
const TOFU_KEYWORDS = ['豆腐', '豆干', '千张', '腐竹', '豆皮', '油豆腐', '魔芋'];

export const VISIBLE_CATEGORY_SLUGS: readonly string[] = DISPLAY_CATEGORIES.flatMap(
  (c) => c.slugs,
);

export function isVisibleCategorySlug(slug: string | null | undefined): boolean {
  return !!slug && VISIBLE_CATEGORY_SLUGS.includes(slug);
}

export interface AssortmentProductLike {
  category_slug?: string | null;
  title?: string | null;
}

/** 商品所属展示类目 key;不在陈列范围(旧导入类目等)返回 null。 */
export function displayCategoryKeyForProduct(
  product: AssortmentProductLike,
): string | null {
  const slug = product.category_slug;
  if (!slug) return null;
  if (
    slug === 'eggs-tofu' &&
    product.title &&
    TOFU_KEYWORDS.some((kw) => product.title!.includes(kw))
  ) {
    return 'vegetables';
  }
  const cat = DISPLAY_CATEGORIES.find((c) => c.slugs.includes(slug));
  return cat ? cat.key : null;
}

export function isAssortmentProduct(product: AssortmentProductLike): boolean {
  return displayCategoryKeyForProduct(product) !== null;
}

/** 商品是否属于某展示类目(专题按品名关键词,且须本身在陈列范围内)。 */
export function matchesDisplayCategory(
  product: AssortmentProductLike,
  key: string,
): boolean {
  const cat = DISPLAY_CATEGORIES.find((c) => c.key === key);
  if (!cat) return false;
  if (cat.topicKeywords) {
    return (
      isAssortmentProduct(product) &&
      !!product.title &&
      cat.topicKeywords.some((kw) => product.title!.includes(kw))
    );
  }
  return displayCategoryKeyForProduct(product) === key;
}

export function isDisplayCategoryKey(key: string | null | undefined): boolean {
  return !!key && DISPLAY_CATEGORIES.some((c) => c.key === key);
}
