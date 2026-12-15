'use client';

import { useState } from 'react';
import { useRouter, usePathname } from 'next/navigation';
import { OAppShell, OSideBar } from '@helios/oui';
import type { SideBarNavItem } from '@helios/oui';
import { logout } from '@/lib/auth-store';
import AdminOrderAlerts from '@/components/ops/AdminOrderAlerts';

const navItems: SideBarNavItem[] = [
  { id: 'dashboard', label: '仪表盘', href: '/admin' },
  { id: 'today', label: '今日待办', href: '/admin/today' },
  { id: 'products', label: '商品管理', href: '/admin/products' },
  { id: 'photo', label: '拍照换图', href: '/admin/photo' },
  { id: 'catalog', label: '分类与合集', href: '/admin/catalog' },
  { id: 'orders', label: '订单管理', href: '/admin/orders' },
  { id: 'reports', label: '每日报表', href: '/admin/reports' },
  { id: 'journal', label: '进销存日记', href: '/admin/journal' },
  { id: 'draft-orders', label: '草稿订单', href: '/admin/draft-orders' },
  { id: 'preorders', label: '预订配货', href: '/admin/preorders' },
  { id: 'manual-order', label: '代客下单', href: '/admin/manual-order' },
  { id: 'customers', label: '客户管理', href: '/admin/customers' },
  { id: 'marketing', label: '营销管理', href: '/admin/marketing' },
  { id: 'lottery', label: '抽奖管理', href: '/admin/lottery' },
  { id: 'member-day', label: '会员日特价', href: '/admin/member-day' },
  { id: 'regpack', label: '注册礼包', href: '/admin/regpack' },
  { id: 'aftersales', label: '售后管理', href: '/admin/aftersales' },
  { id: 'inventory', label: '库存与渠道', href: '/admin/inventory' },
  { id: 'inventory-loss', label: '库存报损', href: '/admin/inventory/loss' },
  { id: 'inventory-expiry', label: '效期看板', href: '/admin/inventory/expiry' },
  { id: 'inventory-soldout', label: '沽清管理', href: '/admin/inventory/soldout' },
  { id: 'inventory-prepack', label: '预包装', href: '/admin/inventory/prepack' },
  { id: 'inventory-stocktake', label: '盘点', href: '/admin/inventory/stocktake' },
  { id: 'inventory-labels', label: '价签打印', href: '/admin/inventory/labels' },
  { id: 'scale-status', label: '设备状态', href: '/admin/scale/status' },
  { id: 'supply-chain', label: '供应链运维', href: '/admin/supply-chain' },
  { id: 'fulfillment', label: '履约运维', href: '/admin/fulfillment' },
  { id: 'settlement', label: '分润结算运维', href: '/admin/settlement' },
  { id: 'growth', label: '增长运维', href: '/admin/growth' },
  { id: 'settings', label: '区域与税率', href: '/admin/settings' },
  { id: 'batch-jobs', label: '批处理任务', href: '/admin/batch-jobs' },
  { id: 'users', label: '管理员账号', href: '/admin/users' },
];

export default function AdminLayout({ children }: { children: React.ReactNode }) {
  const router = useRouter();
  const pathname = usePathname();
  const [collapsed, setCollapsed] = useState(false);
  const [mobileMenuOpen, setMobileMenuOpen] = useState(false);

  const activeId = navItems.find(
    (item) => item.href === pathname || (item.href !== '/admin' && pathname.startsWith(item.href!))
  )?.id || 'dashboard';

  function handleItemClick(item: SideBarNavItem) {
    if (item.href) router.push(item.href);
  }

  async function handleLogout() {
    // 通知后端清 HttpOnly cookie，再清本地状态（clearAuth 无法删 cookie）。
    await logout();
    router.push('/login');
  }

  return (
    <div className="h-screen flex flex-col">
      <OAppShell
        topbar={
          <div className="flex items-center justify-between w-full px-4 h-14 bg-white border-b border-gray-200">
            <div className="flex items-center gap-3">
              <button
                type="button"
                aria-label="打开功能菜单"
                onClick={() => setMobileMenuOpen(true)}
                className="md:hidden inline-flex items-center justify-center w-10 h-10 rounded-lg border border-gray-300 text-gray-700 text-xl leading-none"
              >
                ☰
              </button>
              <span className="text-base md:text-lg font-semibold text-gray-900">小宋菜园 商家后台</span>
            </div>
            <div className="flex items-center gap-3">
              <AdminOrderAlerts />
              <a href="/shop" target="_blank" className="text-sm text-blue-600 hover:underline">访问商城</a>
              <button onClick={handleLogout} className="text-sm text-gray-500 hover:text-red-600">退出</button>
            </div>
          </div>
        }
        sidebar={
          <OSideBar
            items={navItems}
            activeId={activeId}
            collapsed={collapsed}
            onCollapsedChange={setCollapsed}
            onItemClick={handleItemClick}
          />
        }
        sidebarCollapsed={collapsed}
        onSidebarCollapsedChange={setCollapsed}
      >
        <div className="p-6 overflow-auto">
          {children}
        </div>
      </OAppShell>
      {mobileMenuOpen && (
        <div className="fixed inset-0 z-50 md:hidden">
          <div className="absolute inset-0 bg-black/40" onClick={() => setMobileMenuOpen(false)} />
          <div className="absolute left-0 top-0 h-full w-72 max-w-[85vw] bg-white shadow-xl overflow-y-auto">
            <div className="flex items-center justify-between px-4 h-14 border-b border-gray-200">
              <span className="font-semibold text-gray-900">功能菜单</span>
              <button type="button" aria-label="关闭功能菜单" onClick={() => setMobileMenuOpen(false)} className="w-10 h-10 text-2xl text-gray-500">×</button>
            </div>
            <a
              href="/admin/photo"
              onClick={() => setMobileMenuOpen(false)}
              className="block mx-3 mt-3 px-4 py-3 rounded-xl bg-green-600 text-white font-semibold text-center"
            >
              📷 拍照换图
            </a>
            <nav className="py-2">
              {navItems.map((item) => (
                <a
                  key={item.id}
                  href={item.href}
                  onClick={() => setMobileMenuOpen(false)}
                  className={`block px-5 py-3 text-base ${item.id === activeId ? 'bg-green-50 text-green-700 font-semibold' : 'text-gray-800'}`}
                >
                  {item.label}
                </a>
              ))}
            </nav>
          </div>
        </div>
      )}
    </div>
  );
}
