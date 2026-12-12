/** 称重行重量展示：市斤为主（1 斤 = 500 克），公斤小字对照。纯展示层，不动结算/库存。 */

/** 克 → 斤文本，最多两位小数、去掉末尾 0（580 克 → "1.16"，500 克 → "1"） */
export function jinText(grams: number): string {
  return String(parseFloat((grams / 500).toFixed(2)));
}

/** 克 → 公斤文本，三位小数与秤面读数对齐（580 克 → "0.580"） */
export function kgText(grams: number): string {
  return (grams / 1000).toFixed(3);
}

export interface WeightDisplay {
  /** 主显：如 "1.16 斤" */
  main: string;
  /** 小字对照：如 "0.580 公斤" */
  sub: string;
}

/** 称重行重量展示；非称重行或无重量返回 null（按件品不显示重量） */
export function weightDisplay(line: {
  pricing_mode?: string | null;
  weight_grams?: number | null;
}): WeightDisplay | null {
  if (line.pricing_mode !== 'weight' || line.weight_grams == null) return null;
  return {
    main: `${jinText(line.weight_grams)} 斤`,
    sub: `${kgText(line.weight_grams)} 公斤`,
  };
}
