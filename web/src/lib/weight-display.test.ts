import { describe, expect, it } from 'vitest';
import { jinText, kgText, weightDisplay } from './weight-display';

describe('jinText', () => {
  it('500 克 = 1 斤', () => expect(jinText(500)).toBe('1'));
  it('580 克 = 1.16 斤', () => expect(jinText(580)).toBe('1.16'));
  it('250 克 = 0.5 斤', () => expect(jinText(250)).toBe('0.5'));
  it('290 克 = 0.58 斤', () => expect(jinText(290)).toBe('0.58'));
});

describe('kgText', () => {
  it('580 克 = 0.580 公斤', () => expect(kgText(580)).toBe('0.580'));
  it('1500 克 = 1.500 公斤', () => expect(kgText(1500)).toBe('1.500'));
});

describe('weightDisplay', () => {
  it('称重行：斤为主、公斤对照', () => {
    expect(weightDisplay({ pricing_mode: 'weight', weight_grams: 580 })).toEqual({
      main: '1.16 斤',
      sub: '0.580 公斤',
    });
  });
  it('按件品不显示重量', () => {
    expect(weightDisplay({ pricing_mode: 'piece', weight_grams: 580 })).toBeNull();
  });
  it('无重量返回 null', () => {
    expect(weightDisplay({ pricing_mode: 'weight', weight_grams: null })).toBeNull();
  });
});
