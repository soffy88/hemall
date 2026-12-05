import type { Metadata } from 'next';

export const metadata: Metadata = {
  title: '小宋菜园 · 顾客屏',
  description: '小宋菜园顾客副屏：实时称重与会员活动',
};

export default function DisplayLayout({ children }: { children: React.ReactNode }) {
  return <>{children}</>;
}
