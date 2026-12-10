import { describe, expect, it } from 'vitest';
import {
  DISPLAY_CATEGORIES,
  displayCategoryKeyForProduct,
  isAssortmentProduct,
  isVisibleCategorySlug,
  matchesDisplayCategory,
} from './storefront-assortment';

describe('storefront assortment (11+1 展示类目)', () => {
  it('11 个常设类目 + 火锅专题,生鲜在前包装在后', () => {
    expect(DISPLAY_CATEGORIES).toHaveLength(12);
    expect(DISPLAY_CATEGORIES.map((c) => c.name)).toEqual([
      '水果', '蔬菜豆制品', '肉禽蛋', '水产冻品', '乳品烘焙', '熟食快手菜',
      '酒水饮料', '休闲零食', '粮油调味', '干货煲汤', '日用清洁', '火锅到家',
    ]);
  });

  it('合并改名:鲜肉/禽蛋→肉禽蛋,粮油/调味→粮油调味', () => {
    expect(displayCategoryKeyForProduct({ category_slug: 'fresh-meat', title: '排骨' }))
      .toBe('meat-poultry-eggs');
    expect(displayCategoryKeyForProduct({ category_slug: 'eggs-tofu', title: '鲜鸡蛋' }))
      .toBe('meat-poultry-eggs');
    expect(displayCategoryKeyForProduct({ category_slug: 'grain-oil', title: '东北大米' }))
      .toBe('grain-oil-seasonings');
    expect(displayCategoryKeyForProduct({ category_slug: 'seasonings', title: '生抽酱油' }))
      .toBe('grain-oil-seasonings');
  });

  it('豆制品从禽蛋豆制品挪入蔬菜豆制品', () => {
    expect(displayCategoryKeyForProduct({ category_slug: 'eggs-tofu', title: '嫩豆腐' }))
      .toBe('vegetables');
    expect(displayCategoryKeyForProduct({ category_slug: 'eggs-tofu', title: '千张豆皮' }))
      .toBe('vegetables');
  });

  it('新类目 slug 可见,旧导入/酒类 slug 不可见', () => {
    for (const slug of ['dairy-bakery', 'beverages', 'snacks-retail', 'prepared-foods', 'daily-cleaning']) {
      expect(isVisibleCategorySlug(slug)).toBe(true);
    }
    for (const slug of ['snacks', 'drinks', 'daily', 'electronics', 'seafood', 'meat-eggs']) {
      expect(isVisibleCategorySlug(slug)).toBe(false);
      expect(isAssortmentProduct({ category_slug: slug, title: '旧导入品' })).toBe(false);
    }
  });

  it('火锅到家专题按品名拼货,且不收旧导入类目', () => {
    expect(matchesDisplayCategory({ category_slug: 'seafood-frozen', title: '肥牛卷' }, 'hotpot'))
      .toBe(true);
    expect(matchesDisplayCategory({ category_slug: 'grain-oil', title: '火锅底料' }, 'hotpot'))
      .toBe(true);
    expect(matchesDisplayCategory({ category_slug: 'snacks', title: '火锅底料味薯片' }, 'hotpot'))
      .toBe(false);
    expect(matchesDisplayCategory({ category_slug: 'vegetables', title: '生菜' }, 'hotpot'))
      .toBe(false);
  });
});
