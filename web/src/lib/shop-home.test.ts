import { describe, expect, it } from 'vitest';
import {
  categoryTileFallback,
  classifyScannedCode,
  pickCategoryCoverImage,
  scanTargetUrl,
} from './shop-home';
import type { StorefrontProduct } from '@/types/api';

function product(partial: Partial<StorefrontProduct>): StorefrontProduct {
  return {
    id: 'p1',
    title: '生菜',
    slug: 'p1',
    description: null,
    category_id: 'c1',
    category_slug: 'vegetables',
    variants: [],
    total_stock: 10,
    min_price_cents: 299,
    ...partial,
  } as StorefrontProduct;
}

function withImage(url: string): StorefrontProduct['variants'] {
  return [
    {
      id: 'v1',
      sku_code: 'VEG-001',
      option_values: {},
      reference_price_cents: null,
      image_url: url,
      status: 'active',
      batches: [],
      total_stock: 10,
      min_price_cents: 299,
    },
  ];
}

describe('shop home 分类代表图', () => {
  it('取该类目内有库存商品的真实图', () => {
    const products = [
      product({ id: 'a', title: '生菜', total_stock: 0, variants: withImage('/img/lettuce.jpg') }),
      product({ id: 'b', title: '大白菜', total_stock: 41, variants: withImage('/img/cabbage.jpg') }),
      product({ id: 'c', title: '红富士苹果', category_slug: 'fruits', variants: withImage('/img/apple.jpg') }),
    ];
    expect(pickCategoryCoverImage(products, 'vegetables')).toBe('/img/cabbage.jpg');
    expect(pickCategoryCoverImage(products, 'fruits')).toBe('/img/apple.jpg');
  });

  it('已知错图(香菜/花菜)不作代表图,无合适图返回 null 走色块', () => {
    const products = [
      product({ id: 'a', title: '香菜', variants: withImage('/img/wrong-seed.jpg') }),
      product({ id: 'b', title: '花菜', variants: withImage('/img/wrong-garlic.jpg') }),
    ];
    expect(pickCategoryCoverImage(products, 'vegetables')).toBeNull();
    expect(pickCategoryCoverImage([], 'vegetables')).toBeNull();
  });

  it('色块兜底:每类有汉字标记,未知 key 有默认', () => {
    expect(categoryTileFallback('fruits').char).toBe('果');
    expect(categoryTileFallback('hotpot').char).toBe('锅');
    expect(categoryTileFallback('daily-cleaning').char).toBe('洁');
    expect(categoryTileFallback('nope').char).toBe('鲜');
  });
});

describe('shop home 扫码分类', () => {
  it('称重标签店内码(18位/2开头/校验位对)判 label', () => {
    // 2026-12-01 实物标签:土豆 233001100097001629
    expect(classifyScannedCode('233001100097001629')).toBe('label');
    expect(classifyScannedCode(' 233001100097001629 ')).toBe('label');
  });

  it('校验位不对的 18 位码不判 label', () => {
    expect(classifyScannedCode('233001100097001620')).toBe('invalid');
  });

  it('普通商品条码判 barcode', () => {
    expect(classifyScannedCode('6907201300202')).toBe('barcode'); // 风行蓝莓单瓶码
    expect(classifyScannedCode('12345678')).toBe('barcode');
  });

  it('链接/残缺读数判 invalid 且不跳转', () => {
    expect(classifyScannedCode('https://example.com/x')).toBe('invalid');
    expect(classifyScannedCode('123')).toBe('invalid');
    expect(classifyScannedCode('')).toBe('invalid');
    expect(scanTargetUrl('https://example.com/x')).toBeNull();
  });

  it('有效码跳认领页并预填 code', () => {
    expect(scanTargetUrl('6907201300202')).toBe('/shop/scale-claims?code=6907201300202');
    expect(scanTargetUrl('233001100097001629')).toBe(
      '/shop/scale-claims?code=233001100097001629',
    );
  });
});
