/** hemall 前端 — API 客户端，覆盖所有后端接口。 */

import type {
  MerchantWeighRow,
  MerchantWeighSettlement,
  Address,
  AdminPreorder,
  InventoryBatch,
  StockLossListResponse,
  StockLossRecord,
  StocktakeDetail,
  StocktakeListResponse,
  StocktakeSession,
  ExpiryBoardResponse,
  InviteGiftStatus,
  AdminRegion,
  AgentCommandResult,
  AgentIngestResult,
  AgentTool,
  AppUser,
  BatchJob,
  Cart,
  CartLockResponse,
  CheckoutResult,
  Claim,
  Customer,
  CustomerAddress,
  CustomerGroup,
  CustomerPreorder,
  CustomerTokenResponse,
  DashboardKPIs,
  Discount,
  Fulfillment,
  GiftCard,
  Health,
  IngestResult,
  CounterProduct,
  CounterTicket,
  CounterWeighLine,
  CounterSettlement,
  CounterShift,
  CounterDailyReport,
  CounterRecognizeResult,
  CounterMembershipSummary,
  CounterPointsAccrual,
  CounterStoredValueSpend,
  CounterOrder,
  MerchantReserveItem,
  MerchantReserveOrderResult,
  MyReferral,
  V2Wallet,
  SignupGiftStatus,
  NearbyFeedResponse,
  Order,
  OmodulResult,
  PickupTicket,
  PaymentIntentResponse,
  PaymentStatusResponse,
  PriceList,
  PhotoDraftResult,
  PhotoReferenceResponse,
  Product,
  SoldoutListResponse,
  SoldoutItem,
  ProductCategory,
  ProductPhoto,
  ProductCollection,
  PurchaseRequest,
  RecommendationResult,
  RefundAuditEntry,
  RefundCreateBody,
  RefundRequest,
  Region,
  ReturnRequest,
  RmaClaim,
  SalesChannel,
  StockLocation,
  StorefrontProduct,
  SubmitClaimResult,
  SupplierStatus,
  Swap,
  TaxRate,
  TokenResponse,
  VoucherList,
  // Scale / POS / Pick Weigh
  ScaleDevice,
  ScaleReading,
  ScaleParseResponse,
  RecognitionCandidate,
  RecognizeResponse,
  ProductSearchResult,
  SearchProductResponse,
  ScaleMemberLookupResponse,
  LotteryAdminState,
  MemberDayPriceItem,
  RegpackStatus,
  LotteryDraw,
  LotteryPrize,
  LotteryStatus,
  ScaleClaimLine,
  ScaleClaimsMineResponse,
  ScaleCartResponse,
  ScaleScanResponse,
  ScalePendingLine,
  PrepackBoardResponse,
  ScaleStatusResponse,
  ScalePendingLinesResponse,
  OnlineDraftOrdersResponse,
  OrderReceipt,
  ScalePendingSettleResponse,
  TicketLine,
  SettleRequest,
  SettleResponse,
  PickOrderLine,
  PickOrder,
  PickOrdersResponse,
  RecordPickWeightRequest,
  SkipPickLineRequest,
} from '@/types/api';

import { errMessage } from '@/lib/errors';

/**
 * 同源 BFF 反代前缀（F-01/F-03/F-05）：浏览器只调 /api/* 同源路径，由 Next 路由
 * 处理器透明转发到后端（cookie 自动附带、CSRF 头透传）。不再使用
 * NEXT_PUBLIC_API_URL / window.location 推导直连地址——生产构建缺
 * NEXT_PUBLIC_API_URL 时 next.config.ts 直接构建失败，杜绝"静默指向错误后端"。
 *
 * 会话令牌只存 HttpOnly cookie，客户端 JS 不可读；这里也不接触任何 token。
 */
const BASE = '/api';

/** CSRF 双重提交 token 的 cookie 名（后端 /auth/login、/auth/refresh 签发，非 HttpOnly）。 */
const CSRF_COOKIE_NAME = 'hemall_csrf_token';
const CSRF_HEADER_NAME = 'X-CSRF-Token';

function csrfTokenFromCookie(): string | null {
  if (typeof document === 'undefined') return null;
  const match = document.cookie.match(new RegExp(`(?:^|;\\s*)${CSRF_COOKIE_NAME}=([^;]+)`));
  return match ? decodeURIComponent(match[1]) : null;
}

/** 状态改变请求前确保拿到 CSRF token（缺失时先取 /api/auth/csrf-token）。 */
async function ensureCsrfToken(): Promise<string | null> {
  const existing = csrfTokenFromCookie();
  if (existing) return existing;
  try {
    const res = await fetch(`${BASE}/auth/csrf-token`, { credentials: 'include' });
    if (!res.ok) return null;
    const data = await res.json();
    return data.csrf_token ?? null;
  } catch {
    return null;
  }
}

/** FastAPI 422 校验错误的 detail 是对象数组（非字符串），需拍平成可读文本。 */
function errorMessage(body: unknown, status: number): string {
  const b = (body && typeof body === 'object' ? body : {}) as {
    detail?: unknown;
    error?: { message?: unknown } | null;
  };
  if (typeof b.detail === 'string') return b.detail;
  if (Array.isArray(b.detail)) {
    return b.detail
      .map((d: unknown) => {
        const msg = (d as { msg?: unknown } | null)?.msg;
        return typeof msg === 'string' && msg ? msg : JSON.stringify(d);
      })
      .join('; ');
  }
  const msg = errMessage(b.error, '');
  if (msg) return msg;
  return `HTTP ${status}`;
}

/** 业务失败识别（F-04）：HTTP 200 但响应体是 OmodulResult 失败态时必须抛错。 */
function assertNotBusinessFailure(data: unknown): void {
  if (!data || typeof data !== 'object' || Array.isArray(data)) return;
  const r = data as {
    ok?: unknown;
    status?: unknown;
    error?: { message?: unknown; type?: unknown } | null;
  };
  const message = r.error && typeof r.error === 'object' ? errMessage(r.error, '') : '';
  const fallback = r.error && typeof r.error === 'object' && typeof r.error.type === 'string' ? r.error.type : '';
  if (r.ok === false) {
    throw new Error(message || fallback || '业务处理失败');
  }
  if (r.status === 'failed' || r.status === 'cancelled') {
    throw new Error(
      message || fallback || `业务处理${r.status === 'failed' ? '失败' : '已取消'}（${r.status}）`,
    );
  }
  if (message) {
    throw new Error(message);
  }
}

/** 401 自动刷新一次；刷新失败/再 401 → 抛错并广播未登录事件（store 层跳登录页）。 */
async function fetchWithSession(
  path: string,
  opts: RequestInit,
  auth: boolean | 'customer',
): Promise<Response> {
  const res = await fetch(`${BASE}${path}`, opts);
  if (res.status !== 401 || auth === false) return res;

  let refreshed = false;
  try {
    const refreshRes = await fetch(`${BASE}/auth/refresh`, {
      method: 'POST',
      credentials: 'include',
    });
    refreshed = refreshRes.ok;
  } catch {
    refreshed = false;
  }

  if (!refreshed) {
    window.dispatchEvent(
      new CustomEvent('hemall:unauthorized', { detail: { kind: auth === 'customer' ? 'customer' : 'staff' } }),
    );
    throw new Error('登录已过期，请重新登录');
  }

  const retry = await fetch(`${BASE}${path}`, opts);
  if (retry.status === 401) {
    window.dispatchEvent(
      new CustomEvent('hemall:unauthorized', { detail: { kind: auth === 'customer' ? 'customer' : 'staff' } }),
    );
  }
  return retry;
}

async function request<T>(
  path: string,
  opts: RequestInit = {},
  auth: boolean | 'customer' = false,
): Promise<T> {
  const headers: Record<string, string> = {
    'Content-Type': 'application/json',
    ...(opts.headers as Record<string, string> || {}),
  };
  // F-03: 状态改变请求带双重提交 CSRF 头（同源 cookie 自动附带）
  if (opts.method && !['GET', 'HEAD', 'OPTIONS'].includes(opts.method.toUpperCase())) {
    const csrf = await ensureCsrfToken();
    if (csrf) headers[CSRF_HEADER_NAME] = csrf;
  }
  const res = await fetchWithSession(
    path,
    { ...opts, headers, credentials: 'include' },
    auth,
  );
  if (!res.ok) {
    const body = await res.json().catch(() => ({ detail: res.statusText }));
    throw new Error(errorMessage(body, res.status));
  }
  const data = await res.json();
  assertNotBusinessFailure(data);
  return data;
}

/** multipart 上传：不设 Content-Type（boundary 由浏览器生成），带 CSRF 头。 */
async function requestForm<T>(path: string, form: FormData, auth: boolean | 'customer' = true): Promise<T> {
  const headers: Record<string, string> = {};
  const csrf = await ensureCsrfToken();
  if (csrf) headers[CSRF_HEADER_NAME] = csrf;
  const res = await fetchWithSession(path, {
    method: 'POST',
    body: form,
    headers,
    credentials: 'include',
  }, auth);
  if (!res.ok) {
    const body = await res.json().catch(() => ({ detail: res.statusText }));
    throw new Error(errorMessage(body, res.status));
  }
  const data = await res.json();
  assertNotBusinessFailure(data);
  return data;
}

// ── Phase 7 Task 3: 设备指纹 (空间-行为矩阵的数据源标识) ──────────────
// 零登录端点 (nearby-feed / 限流层) 都用 X-Device-Id 识别设备；浏览器端用
// localStorage 持久化一个随机指纹，checkout 后后端据此记录购买轨迹，Feed
// 才能把关联商品 (买过牛肉 → 番茄/洋葱) 插队到视野最前方。
export function deviceId(): string {
  if (typeof window === 'undefined') return '';
  let id = window.localStorage.getItem('hemall_device_id');
  if (!id) {
    id = `dev-${Math.random().toString(36).slice(2, 10)}${Date.now().toString(36)}`;
    window.localStorage.setItem('hemall_device_id', id);
  }
  return id;
}

/** 通用 omodul 写端点调用：POST /<domain>/<name>，请求体即 Input 模型。 */
function omodul<T = OmodulResult>(domain: string, name: string, data: object, auth: boolean = true) {
  return request<T>(`/${domain}/${name}`, { method: 'POST', body: JSON.stringify(data) }, auth);
}

// ── Auth ────────────────────────────────────────────────────────

export const api = {
  health: () => request<Health>('/health'),

  login: (email: string, password: string) =>
    request<TokenResponse>('/auth/login', {
      method: 'POST',
      body: JSON.stringify({ email, password }),
    }),

  // ── Admin: Products ─────────────────────────────────────────

  adminListProducts: (params?: { status?: string; search?: string; limit?: number; offset?: number }) => {
    const qs = new URLSearchParams();
    if (params?.status) qs.set('status', params.status);
    if (params?.search) qs.set('search', params.search);
    if (params?.limit) qs.set('limit', String(params.limit));
    if (params?.offset) qs.set('offset', String(params.offset));
    return request<Product[]>(`/admin/products?${qs}`, {}, true);
  },

  adminSoldoutList: () =>
    request<SoldoutListResponse>(`/admin/soldout`, {}, true),

  adminSetSoldout: (productId: string) =>
    request<{ product_id: string; soldout_date: string; created_at: string | null }>(`/admin/soldout`, {
      method: 'POST',
      body: JSON.stringify({ product_id: productId }),
    }, true),

  adminClearSoldout: (productId: string) =>
    request<{ ok: boolean }>(`/admin/soldout/${productId}`, {
      method: 'DELETE',
    }, true),

  adminGetProduct: (id: string) =>
    request<Product>(`/admin/products/${id}`, {}, true),

  createProduct: (data: { title: string; slug: string; description?: string; status?: string }) =>
    request<OmodulResult>('/catalog/create_product', {
      method: 'POST',
      body: JSON.stringify(data),
    }, true),

  updateProduct: (data: { product_id: string; title?: string; description?: string; status?: string }) =>
    request<OmodulResult>('/catalog/update_product', {
      method: 'POST',
      body: JSON.stringify(data),
    }, true),

  deleteProduct: (data: { product_id: string }) =>
    request<OmodulResult>('/catalog/delete_product', {
      method: 'POST',
      body: JSON.stringify(data),
    }, true),

  createProductVariant: (data: { product_id: string; sku_code: string; option_values?: Record<string, string>; reference_price_cents?: number }) =>
    request<OmodulResult>('/catalog/create_product_variant', {
      method: 'POST',
      body: JSON.stringify(data),
    }, true),

  createInventoryBatch: (data: {
    variant_id: string;
    batch_no: string;
    location_id: string;
    stock_qty: number;
    retail_price_cents: number;
    cost_price_cents: number;
    video_url: string;
    currency?: string;
    expiration_time?: string;
    origin_region?: string;
    storage_condition?: string;
    shelf_life_days?: number;
    quality_certificate_url?: string;
    is_test_batch?: boolean;
  }) =>
    request<OmodulResult>('/inventory/create_inventory_batch', {
      method: 'POST',
      body: JSON.stringify(data),
    }, true),

  // ── Admin: Orders ───────────────────────────────────────────

  adminListOrders: (params?: { status?: string; limit?: number; offset?: number }) => {
    const qs = new URLSearchParams();
    if (params?.status) qs.set('status', params.status);
    if (params?.limit) qs.set('limit', String(params.limit));
    if (params?.offset) qs.set('offset', String(params.offset));
    return request<Order[]>(`/admin/orders?${qs}`, {}, true);
  },

  adminGetOrder: (id: string) =>
    request<Order>(`/admin/orders/${id}`, {}, true),

  // ── Admin: Customers ────────────────────────────────────────

  adminListCustomers: (params?: { limit?: number; offset?: number }) => {
    const qs = new URLSearchParams();
    if (params?.limit) qs.set('limit', String(params.limit));
    if (params?.offset) qs.set('offset', String(params.offset));
    return request<Customer[]>(`/admin/customers?${qs}`, {}, true);
  },

  // ── Admin: Dashboard ────────────────────────────────────────

  adminDashboardKPIs: () =>
    request<DashboardKPIs>('/admin/dashboard/kpis', {}, true),

  // ── Admin: Fulfillments / Marketing / Aftersales / Inventory settings ──

  adminListFulfillments: (orderId: string) =>
    request<Fulfillment[]>(`/admin/orders/${orderId}/fulfillments`, {}, true),

  adminListDiscounts: () =>
    request<Discount[]>('/admin/discounts', {}, true),

  adminListGiftCards: () =>
    request<GiftCard[]>('/admin/gift-cards', {}, true),

  adminListReturns: (orderId?: string) =>
    request<ReturnRequest[]>(`/admin/returns${orderId ? `?order_id=${orderId}` : ''}`, {}, true),

  adminListSwaps: (orderId?: string) =>
    request<Swap[]>(`/admin/swaps${orderId ? `?order_id=${orderId}` : ''}`, {}, true),

  adminListClaims: (orderId?: string) =>
    request<Claim[]>(`/admin/claims${orderId ? `?order_id=${orderId}` : ''}`, {}, true),

  adminListPriceLists: () =>
    request<PriceList[]>('/admin/price-lists', {}, true),

  adminListStockLocations: () =>
    request<StockLocation[]>('/admin/stock-locations', {}, true),

  adminListSalesChannels: () =>
    request<SalesChannel[]>('/admin/sales-channels', {}, true),

  adminListRegions: () =>
    request<AdminRegion[]>('/admin/regions', {}, true),

  adminListTaxRates: (regionCode?: string) =>
    request<TaxRate[]>(`/admin/tax-rates${regionCode ? `?region_code=${regionCode}` : ''}`, {}, true),

  adminFulfillmentSettings: () =>
    request<{
      shipping: {
        service_area: string;
        delivery_windows: string[];
        methods: Record<string, { name: string; price_cents: number; free_threshold_cents: number }>;
      };
      notification: {
        provider: string;
        configured: boolean;
        real_delivery_enabled: boolean;
        message: string;
        failed: number | null;
        sent: number | null;
        last_sent_at: string | null;
        last_failed_at: string | null;
      };
      notification_provider_source: string;
    }>('/admin/operations/fulfillment', {}, true),

  adminUpdateFulfillmentSettings: (data: {
    service_area: string;
    delivery_windows: string[];
    methods: Record<string, { name?: string; price_cents?: number; free_threshold_cents?: number }>;
  }) =>
    request<{ ok: boolean; shipping: Record<string, unknown> }>('/admin/operations/fulfillment', {
      method: 'PUT',
      body: JSON.stringify(data),
    }, true),

  adminListCategories: () =>
    request<ProductCategory[]>('/admin/categories', {}, true),

  adminListCollections: () =>
    request<ProductCollection[]>('/admin/collections', {}, true),

  adminListCustomerGroups: () =>
    request<CustomerGroup[]>('/admin/customer-groups', {}, true),

  adminListCustomerAddresses: (customerId: string) =>
    request<CustomerAddress[]>(`/admin/customers/${customerId}/addresses`, {}, true),

  adminListUsers: () =>
    request<AppUser[]>('/admin/users', {}, true),

  adminListBatchJobs: () =>
    request<BatchJob[]>('/admin/batch-jobs', {}, true),

  // ── Storefront: Products ────────────────────────────────────

  storeProducts: (params?: { search?: string; min_price?: number; max_price?: number; limit?: number; offset?: number }) => {
    const qs = new URLSearchParams();
    if (params?.search) qs.set('search', params.search);
    if (params?.min_price) qs.set('min_price', String(params.min_price));
    if (params?.max_price) qs.set('max_price', String(params.max_price));
    if (params?.limit) qs.set('limit', String(params.limit));
    if (params?.offset) qs.set('offset', String(params.offset));
    return request<StorefrontProduct[]>(`/store/products?${qs}`);
  },

  storeProduct: (id: string) =>
    request<StorefrontProduct>(`/store/products/${id}`),

  storeCategories: () =>
    request<Array<{ id: string; name: string; slug: string; count: number }>>('/store/categories'),

  alcoholStatus: () =>
    request<{ enabled: boolean; min_age: number; verified: boolean; notice: string }>(
      '/store/alcohol/status',
    ),

  verifyAlcoholAge: (birth_date: string) =>
    request<{ verified: boolean; min_age: number; expires_at: number; notice: string }>(
      '/store/alcohol/verify-age',
      { method: 'POST', body: JSON.stringify({ birth_date }) },
    ),

  storeRegions: () =>
    request<Region[]>('/store/regions'),

  // ── Storefront: 推荐 (热门 / 相似商品；product_id 列表需自行对照 storeProducts 数据渲染) ──

  storeRecommendHot: (topK: number = 12) =>
    request<{ data: RecommendationResult }>(`/recommend/hot?top_k=${topK}`),

  storeRecommendSimilar: (productId: string, topK: number = 8) =>
    request<{ data: RecommendationResult }>(`/recommend/${productId}/similar?top_k=${topK}`),

  // ── Storefront: Cart ────────────────────────────────────────

  createCart: (regionCode: string = 'cn-east', currency: string = 'CNY') =>
    request<{ cart_id: string; currency: string; region_code: string }>('/store/carts', {
      method: 'POST',
      body: JSON.stringify({ region_code: regionCode, currency }),
    }),

  getCart: (cartId: string) =>
    request<Cart>(`/store/carts/${cartId}`),

  addLineItem: (
    cartId: string,
    batchId: string,
    quantity: number = 1,
    weight?: { weight_grams?: number; weight_option_label?: string },
  ) =>
    request<{ line_item_id: string; new_quantity: number }>('/store/carts/line-items', {
      method: 'POST',
      body: JSON.stringify({ cart_id: cartId, batch_id: batchId, quantity, ...(weight || {}) }),
    }),

  /** 称重商品：按变体加购并指定预估重量档（无批次时可预订）。 */
  addWeightLineItem: (
    cartId: string,
    variantId: string,
    weight: { weight_grams?: number; weight_option_label?: string },
    quantity: number = 1,
  ) =>
    request<{ line_item_id: string; new_quantity: number }>('/store/carts/line-items', {
      method: 'POST',
      body: JSON.stringify({
        cart_id: cartId,
        variant_id: variantId,
        quantity,
        ...weight,
      }),
    }),

  /** 无批次商品按变体加购（缺货预订）：后端按 variant 建行，下单时拆预订量。 */
  addVariantLineItem: (cartId: string, variantId: string, quantity: number = 1) =>
    request<{ line_item_id: string; new_quantity: number }>('/store/carts/line-items', {
      method: 'POST',
      body: JSON.stringify({ cart_id: cartId, variant_id: variantId, quantity }),
    }),

  updateLineItem: (cartId: string, lineItemId: string, quantity: number) =>
    request<{ line_item_id: string; new_quantity: number }>('/store/carts/line-items', {
      method: 'PUT',
      body: JSON.stringify({ cart_id: cartId, line_item_id: lineItemId, quantity }),
    }),

  deleteLineItem: (cartId: string, lineItemId: string) =>
    request<{ ok: boolean }>('/store/carts/line-items', {
      method: 'DELETE',
      body: JSON.stringify({ cart_id: cartId, line_item_id: lineItemId }),
    }),

  setCartBillingAddress: (cartId: string, address: Address) =>
    request<{ ok: boolean }>('/store/carts/billing-address', {
      method: 'POST',
      body: JSON.stringify({ cart_id: cartId, address }),
    }),

  setCartShippingAddress: (cartId: string, address: Address) =>
    request<{ ok: boolean }>('/store/carts/shipping-address', {
      method: 'POST',
      body: JSON.stringify({ cart_id: cartId, address }),
    }),

  setCartCustomer: (cartId: string, customerId: string) =>
    request<{ ok: boolean }>('/store/carts/customer', {
      method: 'POST',
      body: JSON.stringify({ cart_id: cartId, customer_id: customerId }),
    }),

  // ── Storefront: Discounts / gift cards / shipping / region ──

  storeApplyDiscount: (cartId: string, code: string) =>
    request<{ discount_id: string; discount_cents: number; grand_total_cents: number }>('/store/carts/discount', {
      method: 'POST',
      body: JSON.stringify({ cart_id: cartId, code }),
    }),

  storeRemoveDiscount: (cartId: string, discountId: string) =>
    request<{ ok: boolean }>('/store/carts/discount', {
      method: 'DELETE',
      body: JSON.stringify({ cart_id: cartId, discount_id: discountId }),
    }),

  storeApplyGiftCard: (cartId: string, code: string) =>
    request<{ gift_card_id: string; applied_cents: number; amount_due_cents: number }>('/store/carts/gift-card', {
      method: 'POST',
      body: JSON.stringify({ cart_id: cartId, code }),
    }),

  storeRemoveGiftCard: (cartId: string, giftCardId: string) =>
    request<{ ok: boolean }>('/store/carts/gift-card', {
      method: 'DELETE',
      body: JSON.stringify({ cart_id: cartId, gift_card_id: giftCardId }),
    }),

  storeShippingOptions: () =>
    request<{
      service_area: string;
      delivery_windows: string[];
      methods: { code: string; name: string; price_cents: number; free_threshold_cents: number }[];
      quoted_by_server: true;
    }>('/store/shipping-options'),

  storeComplianceStatus: () =>
    request<{
      official_open: boolean;
      site_notice: string;
      consent_version: string;
      all_required_documents_published: boolean;
      documents: {
        slug: string;
        title: string;
        version: string;
        published: boolean;
        status: 'published' | 'coming_soon';
      }[];
      sms: { provider: string; configured: boolean; enabled: boolean; message: string };
    }>('/store/compliance/status'),

  storeComplianceDocument: (slug: string) =>
    request<{
      slug: string;
      title: string;
      version: string;
      published: boolean;
      status: 'published' | 'coming_soon';
      content: string;
      official_open: boolean;
      site_notice: string;
      consent_version: string;
    }>(`/store/compliance/documents/${encodeURIComponent(slug)}`),

  storeAddShippingMethod: (cartId: string, methodName: string) =>
    request<{ shipping_cents: number; grand_total_cents: number; quote: Record<string, unknown> }>('/store/carts/shipping-method', {
      method: 'POST',
      body: JSON.stringify({ cart_id: cartId, method_name: methodName }),
    }),

  storePaymentOptions: () =>
    request<{
      online_payment_available: boolean;
      online_provider: string | null;
      manual_payment_enabled: boolean;
      methods: { code: string; name: string; mode: 'online' | 'offline' }[];
    }>('/store/payment-options'),

  storeSetCartRegion: (cartId: string, regionCode: string, currency: string) =>
    request<{ ok: boolean }>('/store/carts/region', {
      method: 'PUT',
      body: JSON.stringify({ cart_id: cartId, region_code: regionCode, currency }),
    }),

  // ── Storefront: Checkout ────────────────────────────────────

  checkout: (data: {
    cart_id: string;
    billing_address?: Address;
    shipping_address?: Address;
    customer_id?: string;
    provider?: string;
    privacy_consent: boolean;
    terms_consent: boolean;
    consent_version: string;
  }) =>
    request<CheckoutResult>('/store/checkout', {
      method: 'POST',
      body: JSON.stringify(data),
    }),

  createStoreDraftOrder: (data: { region_code?: string; currency?: string; line_items: { batch_id: string; quantity: number }[]; billing_address?: Record<string, unknown>; shipping_address?: Record<string, unknown> }) =>
    request<{ order_id: string; grand_total_cents: number; currency: string }>('/store/draft-orders', {
      method: 'POST',
      body: JSON.stringify(data),
    }, 'customer'),

  createStorePayment: (data: { order_id: string; provider?: string }) =>
    request<PaymentIntentResponse>('/store/payments/create', {
      method: 'POST',
      body: JSON.stringify(data),
    }, 'customer'),

  queryStorePayment: (paymentId: string) =>
    request<PaymentStatusResponse>(`/store/payments/${encodeURIComponent(paymentId)}`, {}, 'customer'),

  lookupOrder: (token: string) =>
    request<Order>(`/store/orders/lookup?token=${encodeURIComponent(token)}`),

  // ── Storefront: 顾客账号 ───────────────────────────────────

  customerRegister: (data: {
    email?: string;
    password: string;
    phone?: string;
    name?: string;
    privacy_consent: boolean;
    terms_consent: boolean;
    consent_version: string;
  }) =>
    request<CustomerTokenResponse>('/store/customers/register', {
      method: 'POST',
      body: JSON.stringify(data),
    }),

  customerLogin: (account: string, password: string) =>
    request<CustomerTokenResponse>('/store/customers/login', {
      method: 'POST',
      body: JSON.stringify({ account, password }),
    }),

  customerMe: () =>
    request<Customer>('/store/customers/me', {}, 'customer'),

  customerUpdateMe: (data: { email?: string; phone?: string; name?: string }) =>
    request<Customer>('/store/customers/me', {
      method: 'PUT',
      body: JSON.stringify(data),
    }, 'customer'),

  customerMyOrders: () =>
    request<Order[]>('/store/customers/me/orders', {}, 'customer'),

  customerCancelOrder: (orderId: string, reason?: string) =>
    request<{ status: string; order: Order }>(`/store/orders/${orderId}/cancel`, {
      method: 'POST',
      body: JSON.stringify({ reason: reason || '顾客取消' }),
    }, 'customer'),

  customerWeighSettlements: (orderId: string) =>
    request<{ items: Array<{
      id: string; order_id: string; order_line_item_id: string;
      weight_grams: number; estimated_weight_grams: number | null;
      estimated_amount_cents: number; actual_amount_cents: number;
      diff_cents: number; status: string; product_title?: string;
    }> }>(`/store/orders/${orderId}/weigh-settlements`, {}, 'customer'),

  customerConfirmWeigh: (orderId: string, settlementId: string, accept: boolean, note?: string) =>
    request<{ settlement: unknown }>(`/store/orders/${orderId}/weigh-settlements/${settlementId}/confirm`, {
      method: 'POST',
      body: JSON.stringify({ accept, note: note || '' }),
    }, 'customer'),

  customerMyPreorders: () =>
    request<CustomerPreorder[]>('/store/customers/me/preorders', {}, 'customer'),

  customerMyAddresses: () =>
    request<CustomerAddress[]>('/store/customers/me/addresses', {}, 'customer'),

  customerAddAddress: (data: Address & { is_default?: boolean }) =>
    request<CustomerAddress[]>('/store/customers/me/addresses', {
      method: 'POST',
      body: JSON.stringify(data),
    }, 'customer'),

  customerUpdateAddress: (addressId: string, data: Partial<Address> & { is_default?: boolean }) =>
    request<CustomerAddress[]>(`/store/customers/me/addresses/${addressId}`, {
      method: 'PUT',
      body: JSON.stringify(data),
    }, 'customer'),

  customerDeleteAddress: (addressId: string) =>
    request<{ ok: boolean }>(`/store/customers/me/addresses/${addressId}`, {
      method: 'DELETE',
    }, 'customer'),

  // ── 仓主试点：推荐 / 券 / 点货 / 邀请礼 / 传货 ──

  getMyReferral: () =>
    request<MyReferral>('/store/customers/me/referral', {}, 'customer'),

  listMyVouchers: () =>
    request<VoucherList>('/store/vouchers', {}, 'customer'),

  createPurchaseRequest: (data: {
    product_name: string;
    brand?: string;
    spec_packaging?: string;
    price_min_cents?: number;
    price_max_cents?: number;
    expected_qty?: number;
    willing_preorder?: boolean;
  }) =>
    request<{ request_id: string; status: string }>('/store/purchase-requests', {
      method: 'POST',
      body: JSON.stringify(data),
    }, 'customer'),

  listMyPurchaseRequests: () =>
    request<PurchaseRequest[]>('/store/purchase-requests/mine', {}, 'customer'),

  getInviteGiftStatus: () =>
    request<InviteGiftStatus>('/store/invite-gift/status', {}, 'customer'),

  // ── v2：双券钱包 / 注册三重礼 ──

  getMyV2Wallet: () =>
    request<V2Wallet>('/store/customers/me/v2-wallet', {}, 'customer'),

  getSignupGiftStatus: () =>
    request<SignupGiftStatus>('/store/signup-gift/status', {}, 'customer'),

  claimSignupGift: (giftKind: string) =>
    request<{ claim_id: string; gift_kind: string; status: string }>('/store/signup-gift/claim', {
      method: 'POST',
      body: JSON.stringify({ gift_kind: giftKind }),
    }, 'customer'),

  claimInviteGift: (giftKind: string) =>
    request<{ claim_id: string; gift_kind: string; status: string }>('/store/invite-gift/claim', {
      method: 'POST',
      body: JSON.stringify({ gift_kind: giftKind }),
    }, 'customer'),

  uploadMyProduct: async (form: FormData): Promise<IngestResult> => {
    const headers: Record<string, string> = {};
    const csrf = await ensureCsrfToken();
    if (csrf) headers[CSRF_HEADER_NAME] = csrf;
    const res = await fetchWithSession(
      '/store/ingest',
      { method: 'POST', body: form, headers, credentials: 'include' },
      'customer',
    );
    if (!res.ok) {
      const body = await res.json().catch(() => ({ detail: res.statusText }));
      throw new Error(errorMessage(body, res.status));
    }
    const data = await res.json();
    assertNotBusinessFailure(data);
    return data as IngestResult;
  },

  // ── 商家预订：常购清单 + 整单预订（仅商家账号，非商家后端 403） ──

  merchantReserveList: () =>
    request<{ items: MerchantReserveItem[] }>('/store/merchant/reserve-list', {}, 'customer'),

  merchantReserveUpsert: (data: { variant_id: string; default_qty: number }) =>
    request<MerchantReserveItem>('/store/merchant/reserve-list', {
      method: 'POST',
      body: JSON.stringify(data),
    }, 'customer'),

  merchantReserveDelete: (itemId: string) =>
    request<{ ok: boolean }>(`/store/merchant/reserve-list/${itemId}`, {
      method: 'DELETE',
    }, 'customer'),

  merchantReserveOrder: (items: { variant_id: string; quantity: number }[]) =>
    request<MerchantReserveOrderResult>('/store/merchant/reserve-order', {
      method: 'POST',
      body: JSON.stringify({ items }),
    }, 'customer'),
  merchantWeighSettlements: (status?: string) =>
    request<{ items: MerchantWeighRow[] }>(
      `/store/merchant/weigh-settlements${status ? `?status=${encodeURIComponent(status)}` : ''}`,
      {},
      'customer',
    ),

  merchantRecordWeigh: (orderLineItemId: string, weightGrams: number, note?: string) =>
    request<{ settlement: MerchantWeighSettlement }>('/store/merchant/weigh-settlements', {
      method: 'POST',
      body: JSON.stringify({
        order_line_item_id: orderLineItemId,
        weight_grams: weightGrams,
        note: note || '',
      }),
    }, 'customer'),

  merchantWeighSlip: (settlementId: string) =>
    request<{ settlement: MerchantWeighSettlement; slip_text: string }>(
      `/store/merchant/weigh-settlements/${settlementId}/slip`,
      {},
      'customer',
    ),

  merchantConfirmWeighCharge: (settlementId: string, note?: string) =>
    request<{ settlement: MerchantWeighSettlement }>(
      `/store/merchant/weigh-settlements/${settlementId}/confirm-charge`,
      { method: 'POST', body: JSON.stringify({ note: note || '' }) },
      'customer',
    ),

  // ── 柜台称重试点：照片格 + 单据 + 模拟器（仅商家账号） ─────────────

  counterProducts: () =>
    request<{ products: CounterProduct[] }>('/store/counter/products', {}, 'customer'),

  counterCreateTicket: (data: { tote_id?: string; note?: string; customer_id?: string }) =>
    request<CounterTicket>('/store/counter/tickets', {
      method: 'POST',
      body: JSON.stringify(data),
    }, 'customer'),

  counterListTickets: () =>
    request<{ tickets: CounterTicket[] }>('/store/counter/tickets', {}, 'customer'),

  counterGetTicket: (ticketId: string) =>
    request<{ ticket: CounterTicket; lines: CounterWeighLine[] }>(
      `/store/counter/tickets/${ticketId}`, {}, 'customer',
    ),

  counterAddLine: (ticketId: string, data: {
    batch_id?: string; variant_id?: string; weight_grams?: number;
    source?: string; weigh_message_id?: string;
  }) =>
    request<{ line: CounterWeighLine; ticket_id: string; total_cents: number }>(
      `/store/counter/tickets/${ticketId}/lines`, {
        method: 'POST',
        body: JSON.stringify(data),
      }, 'customer',
    ),

  counterLatestWeight: (params: { ticket_id?: string; tote_id?: string }) =>
    request<CounterWeighLine | { weight_grams: null }>(
      `/store/counter/latest-weight?${new URLSearchParams(
        Object.fromEntries(Object.entries(params).filter(([, v]) => v != null)),
      ).toString()}`, {}, 'customer',
    ),

  counterSimulateWeigh: (data: {
    weight_grams: number; ticket_id?: string; tote_id?: string;
    batch_id?: string; variant_id?: string;
  }) =>
    request<CounterWeighLine & { simulator: boolean }>('/store/counter/simulate-weigh', {
      method: 'POST',
      body: JSON.stringify(data),
    }, 'customer'),

  counterMarkPendingSettlement: (ticketId: string) =>
    request<CounterTicket & { payment: null; note: string }>(
      `/store/counter/tickets/${ticketId}/pending-settlement`, {
        method: 'POST',
      }, 'customer',
    ),

  counterVoidTicket: (ticketId: string) =>
    request<CounterTicket>(`/store/counter/tickets/${ticketId}/void`, {
      method: 'POST',
    }, 'customer'),

  counterSettleTicket: (ticketId: string, data: {
    method: string;
    amount_received_cents?: number;
  }) =>
    request<CounterTicket & {
      settlement: CounterSettlement;
      order?: CounterOrder | null;
      points_accrual?: CounterPointsAccrual | null;
      stored_value?: CounterStoredValueSpend | null;
    }>(
      `/store/counter/tickets/${ticketId}/settle`,
      {
        method: 'POST',
        body: JSON.stringify(data),
      },
      'customer',
    ),

  /** 柜台识别一帧：multipart（file + weight_grams + ticket_id），无模型时 200 空候选 */
  counterRecognize: (file: File, weightGrams: number, ticketId?: string) => {
    const form = new FormData();
    form.append('file', file);
    form.append('weight_grams', String(weightGrams));
    if (ticketId) form.append('ticket_id', ticketId);
    return requestForm<CounterRecognizeResult>('/store/counter/recognize', form, 'customer');
  },

  /** 商家查某顾客会员总览（等级/积分/储值余额），不存在 404 */
  counterCustomerMembership: (customerId: string) =>
    request<CounterMembershipSummary>(`/store/customers/${customerId}/membership`, {}, 'customer'),

  counterOpenShift: (data: { opening_float_cents: number; note?: string }) =>
    request<{ shift: CounterShift }>('/store/counter/shifts', {
      method: 'POST',
      body: JSON.stringify(data),
    }, 'customer'),

  counterListShifts: () =>
    request<{ shifts: CounterShift[] }>('/store/counter/shifts', {}, 'customer'),

  counterCloseShift: (shiftId: string, data: {
    counted_cash_cents: number;
    handover_to?: string;
    note?: string;
  }) =>
    request<{ shift: CounterShift }>(`/store/counter/shifts/${shiftId}/close`, {
      method: 'POST',
      body: JSON.stringify(data),
    }, 'customer'),

  counterDailyReport: (date: string) =>
    request<CounterDailyReport>(`/store/counter/daily-report?date=${date}`, {}, 'customer'),

  // ── 后台：商家标记 + 预订配货 ─────────────────────────────────

  adminSetCustomerMerchant: (customerId: string, isMerchant: boolean) =>
    request<Customer>(`/admin/customers/${customerId}/merchant`, {
      method: 'PATCH',
      body: JSON.stringify({ is_merchant: isMerchant }),
    }, true),

  adminListPreorders: () =>
    request<AdminPreorder[]>('/admin/preorders', {}, true),

  adminAllocatePreorder: (lineId: string) =>
    request<{ allocated: number; preorder_qty_left: number }>(`/admin/preorders/${lineId}/allocate`, {
      method: 'POST',
    }, true),

  // ── 后台：批次质检 ─────────────────────────────────────────

  adminListBatches: (inspectionStatus?: string) =>
    request<InventoryBatch[]>(
      `/inventory/batches${inspectionStatus ? `?inspection_status=${encodeURIComponent(inspectionStatus)}` : ''}`,
      {},
      true,
    ),

  updateBatchInspection: (batchId: string, inspectionStatus: 'passed' | 'failed' | 'pending') =>
    request<{ id: string; inspection_status: string }>(`/inventory/batches/${batchId}/inspection`, {
      method: 'PATCH',
      body: JSON.stringify({ inspection_status: inspectionStatus }),
    }),

  adminLossCategories: () =>
    request<Record<string, string>>(`/inventory/loss/categories`, {}, true),

  adminListLosses: (params?: {
    date_from?: string;
    date_to?: string;
    category?: string;
    product_id?: string;
    limit?: number;
    offset?: number;
  }) => {
    const q = new URLSearchParams();
    if (params?.date_from) q.set('date_from', params.date_from);
    if (params?.date_to) q.set('date_to', params.date_to);
    if (params?.category) q.set('category', params.category);
    if (params?.product_id) q.set('product_id', params.product_id);
    if (params?.limit != null) q.set('limit', String(params.limit));
    if (params?.offset != null) q.set('offset', String(params.offset));
    const qs = q.toString();
    return request<StockLossListResponse>(
      `/inventory/loss${qs ? `?${qs}` : ''}`,
      {},
      true,
    );
  },

  adminRecordLoss: (body: {
    batch_id: string;
    quantity: number;
    category: string;
    note?: string;
  }) =>
    request<StockLossRecord>(`/inventory/loss`, {
      method: 'POST',
      body: JSON.stringify(body),
    }, true),

  adminCreateStocktake: (body: { note?: string }) =>
    request<StocktakeSession>(`/inventory/stocktakes`, {
      method: 'POST',
      body: JSON.stringify(body),
    }, true),

  adminListStocktakes: () =>
    request<StocktakeListResponse>(`/inventory/stocktakes`, {}, true),

  adminGetStocktake: (sessionId: string) =>
    request<StocktakeDetail>(`/inventory/stocktakes/${sessionId}`, {}, true),

  adminSetStocktakeCounts: (
    sessionId: string,
    counts: { batch_id: string; counted_qty: number }[],
  ) =>
    request<StocktakeDetail>(`/inventory/stocktakes/${sessionId}/counts`, {
      method: 'PUT',
      body: JSON.stringify({ counts }),
    }, true),

  adminConfirmStocktake: (sessionId: string) =>
    request<StocktakeDetail>(`/inventory/stocktakes/${sessionId}/confirm`, {
      method: 'POST',
      body: JSON.stringify({}),
    }, true),

  adminCancelStocktake: (sessionId: string) =>
    request<StocktakeDetail>(`/inventory/stocktakes/${sessionId}/cancel`, {
      method: 'POST',
      body: JSON.stringify({}),
    }, true),

  adminExpiryBoard: () =>
    request<ExpiryBoardResponse>(`/admin/expiry/board`, {}, true),

  // ── 售后：RMA 客诉自助报案 ──────────────────────────────────

  customerSubmitClaim: (data: { order_id: string; batch_id: string; evidence_image_url: string }) =>
    request<SubmitClaimResult>('/store/customers/me/claims', {
      method: 'POST',
      body: JSON.stringify(data),
    }, 'customer'),

  customerMyClaims: () =>
    request<RmaClaim[]>('/store/customers/me/claims', {}, 'customer'),

  // ── Region ──────────────────────────────────────────────────

  createRegion: (data: { code: string; name: string; currency: string; payment_provider_names?: string[] }) =>
    request<OmodulResult>('/settings/create_region', {
      method: 'POST',
      body: JSON.stringify(data),
    }, true),

  // ── Stock Location ──────────────────────────────────────────

  createStockLocation: (data: { name: string; region_code: string; channel_tags?: string[] }) =>
    request<OmodulResult>('/inventory/create_stock_location', {
      method: 'POST',
      body: JSON.stringify(data),
    }, true),

  // ── Settings: Region / Tax ──────────────────────────────────

  updateRegion: (data: { code: string; name?: string; currency?: string; payment_provider_names?: string[]; status?: string }) =>
    omodul('settings', 'update_region', data),

  deleteRegion: (data: { code: string }) =>
    omodul('settings', 'delete_region', data),

  createTaxRate: (data: { region_code: string; name: string; rate_percent: number }) =>
    omodul('settings', 'create_tax_rate', data),

  updateTaxRate: (data: { tax_rate_id: string; name?: string; rate_percent?: number; status?: string }) =>
    omodul('settings', 'update_tax_rate', data),

  deleteTaxRate: (data: { tax_rate_id: string }) =>
    omodul('settings', 'delete_tax_rate', data),

  // ── Customers: accounts / addresses / groups ────────────────

  createUser: (data: { email: string; password: string; name?: string }) =>
    omodul('customers', 'create_user', data, false),

  updateUser: (data: { user_id: string; email?: string; password?: string; name?: string; status?: string }) =>
    omodul('customers', 'update_user', data),

  resetUserPassword: (data: { user_id: string; notification_provider_name?: string }) =>
    omodul('customers', 'reset_user_password', data),

  createCustomer: (data: { email: string; phone?: string; name?: string }) =>
    omodul('customers', 'create_customer', data, false),

  updateCustomer: (data: { customer_id: string; email?: string; phone?: string; name?: string; status?: string }) =>
    omodul('customers', 'update_customer', data),

  addCustomerAddress: (data: { customer_id: string } & Address & { is_default?: boolean }) =>
    omodul('customers', 'add_customer_address', data),

  updateCustomerAddress: (data: { address_id: string } & Partial<Address> & { is_default?: boolean }) =>
    omodul('customers', 'update_customer_address', data),

  deleteCustomerAddress: (data: { address_id: string }) =>
    omodul('customers', 'delete_customer_address', data),

  createCustomerGroup: (data: { name: string }) =>
    omodul('customers', 'create_customer_group', data),

  assignCustomerToGroup: (data: { customer_id: string; group_id: string }) =>
    omodul('customers', 'assign_customer_to_group', data),

  // ── Catalog: variants / options / categories / collections ──

  updateProductVariant: (data: { variant_id: string; sku_code?: string; option_values?: Record<string, string>; reference_price_cents?: number; status?: string }) =>
    omodul('catalog', 'update_product_variant', data),

  deleteProductVariant: (data: { variant_id: string }) =>
    omodul('catalog', 'delete_product_variant', data),

  createProductOption: (data: { product_id: string; name: string }) =>
    omodul('catalog', 'create_product_option', data),

  updateProductOption: (data: { option_id: string; name: string }) =>
    omodul('catalog', 'update_product_option', data),

  deleteProductOption: (data: { option_id: string }) =>
    omodul('catalog', 'delete_product_option', data),

  createProductCategory: (data: { name: string; slug: string; parent_id?: string | null }) =>
    omodul('catalog', 'create_product_category', data),

  updateProductCategory: (data: { category_id: string; name?: string; slug?: string; parent_id?: string | null; status?: string }) =>
    omodul('catalog', 'update_product_category', data),

  deleteProductCategory: (data: { category_id: string }) =>
    omodul('catalog', 'delete_product_category', data),

  createProductCollection: (data: { name: string; slug: string }) =>
    omodul('catalog', 'create_product_collection', data),

  updateProductCollection: (data: { collection_id: string; name?: string; slug?: string; status?: string }) =>
    omodul('catalog', 'update_product_collection', data),

  deleteProductCollection: (data: { collection_id: string }) =>
    omodul('catalog', 'delete_product_collection', data),

  // ── Inventory: price lists / locations / channels ───────────

  createPriceList: (data: { name: string; currency?: string; starts_at?: string | null; ends_at?: string | null }) =>
    omodul('inventory', 'create_price_list', data),

  updatePriceList: (data: { price_list_id: string; name?: string; currency?: string; starts_at?: string | null; ends_at?: string | null; status?: string }) =>
    omodul('inventory', 'update_price_list', data),

  deletePriceList: (data: { price_list_id: string }) =>
    omodul('inventory', 'delete_price_list', data),

  addPricesToList: (data: { price_list_id: string; items: { variant_id: string; price_cents: number }[] }) =>
    omodul('inventory', 'add_prices_to_list', data),

  removePricesFromList: (data: { price_list_id: string; variant_ids: string[] }) =>
    omodul('inventory', 'remove_prices_from_list', data),

  updateStockLocation: (data: { location_id: string; name?: string; region_code?: string; lat?: number; lng?: number; channel_tags?: string[]; status?: string }) =>
    omodul('inventory', 'update_stock_location', data),

  deleteStockLocation: (data: { location_id: string }) =>
    omodul('inventory', 'delete_stock_location', data),

  adjustInventoryLevel: (data: { batch_id: string; delta: number; reason: string }) =>
    omodul('inventory', 'adjust_inventory_level', data),

  createSalesChannel: (data: { name: string }) =>
    omodul('inventory', 'create_sales_channel', data),

  updateSalesChannel: (data: { channel_id: string; name?: string; status?: string }) =>
    omodul('inventory', 'update_sales_channel', data),

  deleteSalesChannel: (data: { channel_id: string }) =>
    omodul('inventory', 'delete_sales_channel', data),

  publishProductsToChannel: (data: { channel_id: string; product_ids: string[] }) =>
    omodul('inventory', 'publish_products_to_channel', data),

  unpublishProductsFromChannel: (data: { channel_id: string; product_ids: string[] }) =>
    omodul('inventory', 'unpublish_products_from_channel', data),

  // ── Marketing: discounts / gift cards ───────────────────────

  createDiscount: (data: { code: string }) =>
    omodul('marketing', 'create_discount', data),

  updateDiscount: (data: { discount_id: string; status: string }) =>
    omodul('marketing', 'update_discount', data),

  deleteDiscount: (data: { discount_id: string }) =>
    omodul('marketing', 'delete_discount', data),

  createDiscountRule: (data: { discount_id: string; rule_type: string; amount_cents?: number; percent?: number; min_subtotal_cents?: number; region_codes?: string[]; valid_from?: string; valid_until?: string; max_uses?: number }) =>
    omodul('marketing', 'create_discount_rule', data),

  updateDiscountRule: (data: { rule_id: string; amount_cents?: number; percent?: number; min_subtotal_cents?: number; region_codes?: string[]; valid_from?: string; valid_until?: string; max_uses?: number }) =>
    omodul('marketing', 'update_discount_rule', data),

  createDiscountCondition: (data: { discount_id: string; condition_type: string; target_id?: string }) =>
    omodul('marketing', 'create_discount_condition', data),

  deleteDiscountCondition: (data: { condition_id: string }) =>
    omodul('marketing', 'delete_discount_condition', data),

  createGiftCard: (data: { code: string; initial_balance_cents: number; currency?: string; expires_at?: string | null }) =>
    omodul('marketing', 'create_gift_card', data),

  updateGiftCard: (data: { gift_card_id: string; status?: string; expires_at?: string | null }) =>
    omodul('marketing', 'update_gift_card', data),

  deleteGiftCard: (data: { gift_card_id: string }) =>
    omodul('marketing', 'delete_gift_card', data),

  // ── Cart: raw omodul writes (admin-authenticated) ───────────
  // 顾客侧购物车流程走上面的 /store/* 封装；这些是底层 omodul 直连端点。

  updateCartStatus: (data: { cart_id: string; status?: string; customer_id?: string; currency?: string }) =>
    omodul('cart', 'update_cart', data),

  setCartRegion: (data: { cart_id: string; region_code: string; currency: string }) =>
    omodul('cart', 'set_cart_region', data),

  applyDiscountToCart: (data: { cart_id: string; code: string }) =>
    omodul('cart', 'apply_discount_to_cart', data),

  removeDiscountFromCart: (data: { cart_id: string; discount_id: string }) =>
    omodul('cart', 'remove_discount_from_cart', data),

  applyGiftCardToCart: (data: { cart_id: string; code: string }) =>
    omodul('cart', 'apply_gift_card_to_cart', data),

  removeGiftCardFromCart: (data: { cart_id: string; gift_card_id: string }) =>
    omodul('cart', 'remove_gift_card_from_cart', data),

  addShippingMethodToCart: (data: { cart_id: string; method_name: string; price_cents: number }) =>
    omodul('cart', 'add_shipping_method_to_cart', data),

  createPaymentSessions: (data: { cart_id: string; provider_names: string[] }) =>
    omodul('cart', 'create_payment_sessions', data),

  updatePaymentSessions: (data: { cart_id: string }) =>
    omodul('cart', 'update_payment_sessions', data),

  setPaymentSession: (data: { cart_id: string; provider_name: string }) =>
    omodul('cart', 'set_payment_session', data),

  // ── Checkout: orders ─────────────────────────────────────────

  authorizePaymentForCart: (data: { cart_id: string }) =>
    omodul('checkout', 'authorize_payment_for_cart', data),

  completeCheckoutRaw: (data: { cart_id: string }) =>
    omodul('checkout', 'complete_checkout', data),

  updateOrder: (data: { order_id: string; status?: string; shipping_address?: Record<string, unknown> }) =>
    omodul('checkout', 'update_order', data),

  cancelOrder: (data: { order_id: string }) =>
    omodul('checkout', 'cancel_order', data),

  archiveOrder: (data: { order_id: string }) =>
    omodul('checkout', 'archive_order', data),

  createDraftOrder: (data: { customer_id?: string; region_code?: string; currency?: string; line_items: { batch_id: string; quantity: number }[]; billing_address?: Record<string, unknown>; shipping_address?: Record<string, unknown> }) =>
    omodul('checkout', 'create_draft_order', data),

  updateDraftOrder: (data: { order_id: string; customer_id?: string; billing_address?: Record<string, unknown>; shipping_address?: Record<string, unknown> }) =>
    omodul('checkout', 'update_draft_order', data),

  deleteDraftOrder: (data: { order_id: string }) =>
    omodul('checkout', 'delete_draft_order', data),

  markDraftOrderPaid: (data: { order_id: string; payment_provider_name?: string; payment_intent_id?: string }) =>
    omodul('checkout', 'mark_draft_order_paid', data),

  // ── Fulfillment ──────────────────────────────────────────────

  createFulfillment: (data: { order_id: string; items: { order_line_item_id: string; quantity: number }[] }) =>
    omodul('fulfillment', 'create_fulfillment', data),

  cancelFulfillment: (data: { fulfillment_id: string }) =>
    omodul('fulfillment', 'cancel_fulfillment', data),

  shipFulfillment: (data: { fulfillment_id: string; provider_name: string; shipment_info: Record<string, unknown> }) =>
    omodul('fulfillment', 'ship_fulfillment', data),

  // ── Aftersales: payment / returns / swaps / claims ──────────

  capturePayment: (data: { order_id: string }) =>
    omodul('aftersales', 'capture_payment', data),

  refundPayment: (data: { order_id: string; amount_cents: number }) =>
    omodul('aftersales', 'refund_payment', data),

  createReturnRequest: (data: { order_id: string; items: { order_line_item_id: string; quantity: number; reason?: string }[] }) =>
    omodul('aftersales', 'create_return_request', data),

  receiveReturn: (data: { return_request_id: string }) =>
    omodul('aftersales', 'receive_return', data),

  cancelReturn: (data: { return_request_id: string }) =>
    omodul('aftersales', 'cancel_return', data),

  createSwap: (data: { order_id: string; return_items: { order_line_item_id: string; quantity: number }[]; new_items: { batch_id: string; quantity: number }[] }) =>
    omodul('aftersales', 'create_swap', data),

  cancelSwap: (data: { swap_id: string }) =>
    omodul('aftersales', 'cancel_swap', data),

  fulfillSwap: (data: { swap_id: string }) =>
    omodul('aftersales', 'fulfill_swap', data),

  processSwapPayment: (data: { swap_id: string }) =>
    omodul('aftersales', 'process_swap_payment', data),

  createClaim: (data: { order_id: string; claim_type?: string; items: { order_line_item_id: string; quantity: number; reason?: string }[]; new_items?: { batch_id: string; quantity: number }[] }) =>
    omodul('aftersales', 'create_claim', data),

  cancelClaim: (data: { claim_id: string }) =>
    omodul('aftersales', 'cancel_claim', data),

  fulfillClaim: (data: { claim_id: string }) =>
    omodul('aftersales', 'fulfill_claim', data),

  // ── Aftersales: 退款状态机 (POST /aftersales/refunds*) ───────

  /** 顾客发起售后申请（金额不超过可退额度，超了后端 400）。 */
  createRefund: (data: RefundCreateBody) =>
    request<RefundRequest>('/aftersales/refunds', {
      method: 'POST',
      body: JSON.stringify(data),
    }, 'customer'),

  /** 顾客查看自己的售后申请。 */
  customerMyRefunds: (params?: { limit?: number; offset?: number }) => {
    const qs = new URLSearchParams();
    if (params?.limit) qs.set('limit', String(params.limit));
    if (params?.offset) qs.set('offset', String(params.offset));
    return request<RefundRequest[]>(`/aftersales/refunds/my?${qs}`, {}, 'customer');
  },

  /** 后台列出售后（status/order_id 过滤）。 */
  adminListRefunds: (params?: { status?: string; order_id?: string; limit?: number; offset?: number }) => {
    const qs = new URLSearchParams();
    if (params?.status) qs.set('status', params.status);
    if (params?.order_id) qs.set('order_id', params.order_id);
    if (params?.limit) qs.set('limit', String(params.limit));
    if (params?.offset) qs.set('offset', String(params.offset));
    return request<RefundRequest[]>(`/aftersales/refunds?${qs}`, {}, true);
  },

  /** 后台审核通过 → 自动触发网关退款（approved_amount 缺省=申请金额）。 */
  adminApproveRefund: (refundId: string, data?: { approved_amount?: number }) =>
    request<RefundRequest>(`/aftersales/refunds/${encodeURIComponent(refundId)}/approve`, {
      method: 'POST',
      body: JSON.stringify(data ?? {}),
    }, true),

  /** 后台驳回售后申请（必须给驳回理由）。 */
  adminRejectRefund: (refundId: string, reject_reason: string) =>
    request<RefundRequest>(`/aftersales/refunds/${encodeURIComponent(refundId)}/reject`, {
      method: 'POST',
      body: JSON.stringify({ reject_reason }),
    }, true),

  /** 后台重试 failed 状态的网关退款。 */
  adminRetryRefund: (refundId: string) =>
    request<RefundRequest>(`/aftersales/refunds/${encodeURIComponent(refundId)}/retry`, {
      method: 'POST',
      body: JSON.stringify({}),
    }, true),

  /** 后台确认收到退货 → 回补库存（幂等）。 */
  adminReturnReceivedRefund: (refundId: string, data: { tracking_no: string; quantity?: number }) =>
    request<RefundRequest>(`/aftersales/refunds/${encodeURIComponent(refundId)}/return-received`, {
      method: 'POST',
      body: JSON.stringify(data),
    }, true),

  /** 后台确认线下人工退款已实际完成；manual 退款只有此操作会变成 succeeded。 */
  adminConfirmManualRefund: (refundId: string) =>
    request<RefundRequest>(`/aftersales/refunds/${encodeURIComponent(refundId)}/confirm-manual`, {
      method: 'POST',
      body: JSON.stringify({}),
    }, true),

  /** 后台查看售后审计日志（状态流转轨迹）。 */
  adminRefundAudit: (refundId: string) =>
    request<RefundAuditEntry[]>(`/aftersales/refunds/${encodeURIComponent(refundId)}/audit`, {}, true),

  // ── Batch jobs ───────────────────────────────────────────────

  createBatchJob: (data: { job_type: string; payload?: Record<string, unknown> }) =>
    omodul('batch', 'create_batch_job', data),

  cancelBatchJob: (data: { batch_job_id: string }) =>
    omodul('batch', 'cancel_batch_job', data),

  // ── hemall 扩展域 (供应链 / 交易锁单 / 物理流转 / 分润结算) ──
  // 鉴权边界见 app/ext/registry.py 的 ADMIN_OPS：仓管/结算侧需要 admin
  // token (omodul 第四参传 true)，顾客自助侧 (加车/结账/集单等) 公开 (传 false)。
  // 统一改造收尾：域名不带独立扩展前缀 (见 app/ext/registry.py 的 DOMAINS
  // 映射说明)；JS 函数名统一以 hemall 为前缀，与后端域名字符串解耦——后端
  // 认的是 omodul('domain', 'name', ...) 的域名字符串，函数名只是前端封装。

  hemallCreateInventoryBatch: (data: { variant_id: string; location_id: string; video_url: string; stock_qty: number; cost_price: number; retail_price: number; expiration_time?: string; supplier_id?: string }) =>
    omodul('supply-chain', 'create_inventory_batch', data, true),

  hemallMarkBatchForDisposal: (data: { batch_id: string; reason?: string }) =>
    omodul('supply-chain', 'mark_batch_for_disposal', data, true),

  hemallBatchSettlement: (data: { batch_id: string; supplier_account: string }) =>
    omodul('supply-chain', 'batch_settlement', data, true),

  hemallCreateCrowdIntent: (data: { variant_id: string; customer_ref: string; prepaid_amount: number }) =>
    omodul('community', 'create_crowd_intent', data, false),

  // 加车/运费/结账统一改造后直接走共享的 addLineItem / storeAddShippingMethod /
  // checkout（见上面 Storefront 分组）——扩展域旧版的 add_line_item_to_cart /
  // cart_shipping_method_set / complete_checkout 已删除，不再有独立的 cart/* 端点。

  hemallProcessSubscription: (data: { customer_ref: string; plan_fee_cents: number; duration_days?: number }) =>
    omodul('membership', 'process_subscription', data, false),

  hemallConfirmBatchPick: (data: { order_line_item_id: string; worker_id: string }) =>
    omodul('fulfillment', 'confirm_batch_pick', data, true),

  hemallToteDepositAndRefund: (data: { tote_id: string; action: 'charge' | 'refund' }) =>
    omodul('aftersales', 'tote_deposit_and_refund', data, false),

  hemallProcessDropReturn: (data: { order_line_item_id: string; reason?: string }) =>
    omodul('aftersales', 'process_drop_return', data, false),

  hemallCommissionNewLocation: (data: { host_id: string; address: string; lat: number; lon: number }) =>
    omodul('inventory', 'commission_new_location', data, true),

  hemallDispatchLaborPayment: (data: { worker_id: string; payout_account: string }) =>
    omodul('settlement', 'dispatch_labor_payment', data, true),

  hemallDispatchHostDividend: (data: { host_id: string; location_id: string; payout_account: string; tote_count: number }) =>
    omodul('settlement', 'dispatch_host_dividend', data, true),

  hemallExecuteAmbientReplenishment: (data: { customer_ref: string; variant_id: string; qty: number; family_size: number; purchase_history: { purchased_at: string; quantity: number }[]; customer_lat: number; customer_lon: number }) =>
    omodul('inventory', 'execute_ambient_replenishment', data, false),

  // ── hemall 扩展 v2.0: 供应商治理 / 全自动仲裁 / 裂变 ──────────────
  // 同样的鉴权约定：仓管/处罚/仲裁执行侧 admin token，供应商/顾客/邻居这类
  // "外部人自助操作" 公开。见 app/ext/registry.py 的 ADMIN_OPS 注释。

  hemallClaimOrigin: (data: { wallet_account: string; spatial_polygon: { type: string; coordinates: number[][][] }; polygon_name?: string }) =>
    omodul('supply-chain', 'claim_origin_workflow', data, false),

  // 小型供应商门户：查询自己的入驻状态。供应商目前没有真正的登录体系，
  // wallet_account 是唯一的"准身份"标识，见后端 app/routers.py 的注释。
  supplierLookup: (walletAccount: string) =>
    request<SupplierStatus>(`/supply-chain/suppliers/lookup?wallet_account=${encodeURIComponent(walletAccount)}`, {}, false),

  hemallExecuteSlashing: (data: { supplier_id: string; order_id: string; penalty_base_amount: number; new_trust_score: number; reason: string }) =>
    omodul('supply-chain', 'execute_slashing_workflow', data, true),

  hemallReportPhantomStock: (data: { order_line_item_id: string; worker_id: string; reason?: string }) =>
    omodul('fulfillment', 'report_phantom_stock_workflow', data, true),

  hemallExecutePeerDelivery: (data: { order_id: string; tote_id: string; neighbor_id: string; bounty_amount: number }) =>
    omodul('fulfillment', 'execute_peer_delivery_workflow', data, false),

  hemallProcessCreditGatedRma: (data: { order_id: string; batch_id: string; user_id: string; user_trust_score: number; batch_anomaly_rate?: number; route_risk?: number }) =>
    omodul('aftersales', 'process_credit_gated_rma_workflow', data, false),

  hemallExecuteLiabilityRouting: (data: { order_id: string; batch_id: string; user_id: string; evidence_image_url: string; vlm_damage_type: string; vlm_severity: number; fraud_probability: number; credibility_decision: 'instant' | 'honeypot' }) =>
    omodul('aftersales', 'execute_liability_routing_workflow', data, true),

  hemallGenerateCrushingOffer: (data: { customer_ref: string; receipt_items: { item: string; qty?: number; price: number }[] }) =>
    omodul('marketing', 'generate_crushing_offer_workflow', data, false),

  // 手写端点 (不是裸 omodul)：execute_ambient_intake_workflow 的 video_stream
  // 是 bytes，HTTP 契约简化成纯文本字段，由后端路由做 str->bytes 转换。
  hemallExecuteAmbientIntake: (data: { video_stream_text: string }) =>
    request<OmodulResult>('/supply-chain/execute_ambient_intake_workflow', {
      method: 'POST',
      body: JSON.stringify(data),
    }, true),

  // 手写端点：不是 omodul，是拉起 autonomous_triage_engine 的信号入口——
  // 公开 (顾客自助报案)，2 秒内跑完 VLM 判损 + 信誉裁决 + 退款/责任方扣款全链路。
  hemallSubmitRmaClaim: (data: { order_id: string; batch_id: string; user_id: string; evidence_image_url: string; user_trust_score: number; route_risk?: number }) =>
    request<OmodulResult>('/aftersales/submit_rma_claim', {
      method: 'POST',
      body: JSON.stringify(data),
    }, false),

  // ── hemall 扩展 v4.0: 微信视频号社交播报 ──────────────────────────
  // 需要 admin token——发一条视频号是运营/引擎的动作，不是顾客自助操作。

  hemallExecuteChannelBroadcast: (data: { batch_id: string; broadcast_type: 'fresh_arrival' | 'clearance'; market_price: number; access_token: string }) =>
    omodul('marketing', 'execute_channel_broadcast_workflow', data, true),

  // ── hemall 扩展 v2.0/v4.0: 只读列表 (运营巡查用) ────────────────────

  adminListHemallSuppliers: () =>
    request<Array<{ id: string; wallet_account: string; spatial_polygon: unknown; trust_score: number; escrow_balance: number; status: string }>>('/admin/supply-chain/suppliers', {}, true),

  adminListHemallRmaClaims: () =>
    request<Array<{ id: string; order_id: string; batch_id: string; user_id: string; evidence_image_url: string | null; vlm_damage_type: string | null; vlm_severity: number | null; decision: string | null; liable_party: string | null; created_at: string }>>('/admin/aftersales/rma-claims', {}, true),

  adminListHemallBroadcastLogs: () =>
    request<Array<{ id: string; batch_id: string; broadcast_type: string; llm_copywriting: string; wechat_feed_id: string | null; mini_program_path: string; status: string; error_message: string | null; created_at: string; published_at: string | null }>>('/admin/marketing/broadcast-logs', {}, true),

  // ── hemall 扩展 v5.0: 全局定价与冷启动预言机 ───────────────────────
  // 众包核销 (顾客上传小票) 和反向竞标 (供应商申报报价) 都是"外部人自助
  // 操作"，跟 claim_origin_workflow / process_credit_gated_rma_workflow 同类，公开无需 admin token。

  // 手写端点：receipt_image 是 bytes，HTTP 契约简化成纯文本字段，由后端
  // 路由做 str->bytes 转换 (跟 hemallExecuteAmbientIntake 同一个套路)。
  // customer_id (不是 user_id)：统一改造后奖励余额落在真实 customer.system_
  // balance 上，需要一个真实 customer.id，不再是自由字符串。
  hemallRewardCrowdsourcedBenchmark: (data: { customer_id: string; receipt_image_text: string }) =>
    request<OmodulResult>('/marketing/reward_crowdsourced_benchmark_workflow', {
      method: 'POST',
      body: JSON.stringify(data),
    }, false),

  hemallSubmitSupplierReverseAuction: (data: { batch_id: string; supplier_bid_price_per_gram: number; batch_cost_price: number }) =>
    omodul('supply-chain', 'submit_supplier_reverse_auction_workflow', data, false),

  // ── hemall 扩展 v5.0: 只读列表 (运营巡查用) ──────────────────────────

  adminListHemallPriceBenchmarks: () =>
    request<Array<{ id: string; variant_id: string | null; raw_item_name: string | null; source_type: string; competitor_name: string | null; raw_price_cents: number; raw_unit: string; normalized_price_per_unit: number | null; captured_at: string }>>('/admin/marketing/price-benchmarks', {}, true),

  adminListHemallProbeLogs: () =>
    request<Array<{ id: string; batch_id: string; probe_price_cents: number; traffic_exposure: number; observed_sales_velocity: number | null; status: string; created_at: string; resolved_at: string | null }>>('/admin/marketing/probe-logs', {}, true),

  // ── hemall 扩展 v6.0: 抖音拓客与数字领主 ───────────────────────────
  // 云加盟认领是"外部人自助操作" (跟 claim_origin_workflow 同类)，公开无需
  // admin token；领主契约册封 ("500 单点火"阈值由运营后台自行核实) 和转化
  // 落账 (公开的话任何人都能编造推荐关系骗分润) 都需要 admin token。

  hemallProcessCloudFranchiseClaim: (data: { douyin_uid: string; address: string; lat: number; lon: number }) =>
    omodul('growth', 'process_cloud_franchise_claim_workflow', data, false),

  hemallBindDigitalLordContract: (data: { douyin_uid: string; location_id: string }) =>
    omodul('growth', 'bind_digital_lord_contract_workflow', data, true),

  hemallRecordDouyinConversion: (data: { order_id: string; douyin_uid?: string }) =>
    omodul('growth', 'record_douyin_conversion_workflow', data, true),

  // ── hemall 扩展 v6.0: 只读列表 (运营巡查用) ──────────────────────────

  adminListHemallAffiliateContracts: () =>
    request<Array<{ id: string; douyin_uid: string; contract_type: string; bound_entity_id: string; commission_logic: unknown; status: string; created_at: string }>>('/admin/growth/affiliate-contracts', {}, true),

  adminListHemallConversionLogs: () =>
    request<Array<{ id: string; order_id: string; douyin_uid: string; contract_id: string | null; dividend_amount_cents: number; settlement_status: string; created_at: string }>>('/admin/growth/conversion-logs', {}, true),

  // ── 补天计划 Task 2.1/3.1: 位置 Feed + 零号探针 ──────────────────────

  // 位置 Feed 流 v9.0 (公开，零登录)：按当前坐标找最近 active 微仓，BFF
  // 层把做市属性 (tag_type/benchmark/velocity) 量化成标量字段；带
  // X-Device-Id 设备指纹，后端按购买轨迹把关联商品 (boosted=true) 插队。
  getNearbyFeed: (lat: number, lon: number, opts?: { limit?: number; customerId?: string }) => {
    const qs = new URLSearchParams({ lat: String(lat), lon: String(lon) });
    if (opts?.limit) qs.set('limit', String(opts.limit));
    if (opts?.customerId) qs.set('customer_id', opts.customerId);
    return request<NearbyFeedResponse>(
      `/store/nearby-feed?${qs}`,
      { method: 'GET', headers: { 'X-Device-Id': deviceId() } },
      false,
    );
  },

  // Phase 9: 薛定谔购物车 TTL 锁 (乐观 UI 锁) —— 点击"抢！"瞬间调用
  lockCartItem: (batchId: string, quantity: number = 1) =>
    request<CartLockResponse>('/store/cart/lock', {
      method: 'POST',
      body: JSON.stringify({ batch_id: batchId, device_id: deviceId(), quantity }),
    }, false),

  // Phase 9: 弱网离线核销提货码 (支付成功后签发加密 JWT)
  issuePickupTicket: (orderId: string) =>
    request<PickupTicket>('/store/pickup-ticket', {
      method: 'POST',
      body: JSON.stringify({ order_id: orderId }),
    }, 'customer'),

  // 零号探针触发器 (Admin Ops)：运营在批次上架时手动激活试探单做市。
  triggerInitialProbe: (data: { batch_id: string; initial_price: number }) =>
    omodul('marketing', 'trigger_initial_probe_workflow', data, true),

  // ── Phase 9.5: 智能体网关 (Agent Gateway) ──────────────────────
  // 手机指挥台 / Hermes/Cindy 等智能体接管系统的标准协议。

  agentListTools: () =>
    request<{ count: number; tools: AgentTool[] }>('/agent/tools', {}, true),

  agentCommand: (text: string) =>
    request<AgentCommandResult>('/agent/command', { method: 'POST', body: JSON.stringify({ text }) }, true),

  agentExecute: (tool: string, args: Record<string, unknown>) =>
    request<AgentCommandResult>('/agent/execute', { method: 'POST', body: JSON.stringify({ tool, args }) }, true),

  // ── Admin: 门店运营（每日报表/进销存/称重/自提/打印） ────────────

  storeOpsDailyReport: (date?: string) =>
    request<{ date: string; kpis: Record<string, number>; top_skus: Array<{ title: string; qty: number; unit: string; amount_cents: number }>; journal: unknown[] }>(
      `/admin/store-ops/daily-report${date ? `?date=${encodeURIComponent(date)}` : ''}`, {}, true),

  storeOpsJournal: (date?: string) =>
    request<{ date: string; rows: Array<Record<string, number | string | null>>; entries: Array<Record<string, string | number | null>> }>(
      `/admin/store-ops/journal${date ? `?date=${encodeURIComponent(date)}` : ''}`, {}, true),

  storeOpsJournalIn: (data: { variant_id: string; qty: number; unit_cost_cents?: number; supplier?: string; note?: string }) =>
    request<{ status: string; stock_qty: number; unit: string }>('/admin/store-ops/journal/in', {
      method: 'POST', body: JSON.stringify(data),
    }, true),

  storeOpsJournalLoss: (data: { variant_id: string; qty: number; reason: string; note?: string }) =>
    request<{ status: string; stock_qty: number; unit: string }>('/admin/store-ops/journal/loss', {
      method: 'POST', body: JSON.stringify(data),
    }, true),

  storeOpsOrderSummary: (orderId: string, paper: '58' | 'a4' = 'a4') =>
    request<Record<string, unknown>>(`/admin/store-ops/orders/${orderId}/print?paper=${paper}`, {}, true),

  storeOpsWeigh: (orderId: string, orderLineItemId: string, weightGrams: number, note?: string) =>
    request<{ settlement: unknown }>(`/admin/store-ops/orders/${orderId}/weigh`, {
      method: 'POST',
      body: JSON.stringify({ order_line_item_id: orderLineItemId, weight_grams: weightGrams, note: note || '' }),
    }, true),

  storeOpsVerifyPickup: (orderId: string) =>
    request<{ status: string; order_status: string }>(`/admin/store-ops/orders/${orderId}/verify-pickup`, {
      method: 'POST', body: JSON.stringify({}),
    }, true),

  // 已有批次直接改价（后台留痕）
  updateBatchPrice: (batchId: string, retailPriceCents: number, reason = '') =>
    request<{
      batch_id: string; batch_no: string; currency?: string;
      old_price_cents: number; new_price_cents: number; changed: boolean;
      change_id?: string; created_at?: string; operator?: string;
    }>(`/admin/store-ops/batches/${batchId}/price`, {
      method: 'PATCH',
      body: JSON.stringify({ retail_price_cents: retailPriceCents, reason }),
    }, true),

  batchPriceHistory: (batchId: string) =>
    request<{
      batch_id: string;
      changes: Array<{
        id: string; old_price_cents: number; new_price_cents: number;
        operator_id: string; operator_name: string; reason: string; created_at: string;
      }>;
    }>(`/admin/store-ops/batches/${batchId}/price-history`, {}, true),

  // 今日待办 + 新订单提醒轮询
  storeOpsToday: () =>
    request<{
      generated_at: string;
      total: number;
      groups: Array<{
        key: string; label: string; count: number;
        tasks: Array<{
          order_id: string; status: string; customer: string;
          grand_total_cents: number; currency: string;
          shipping_method_code: string | null; weigh_status: string | null;
          line_count: number; created_at: string; deadline: string | null;
          pickup_arrived_at: string | null;
        }>;
      }>;
    }>('/admin/store-ops/today', {}, true),

  storeOpsAlerts: (after?: string) =>
    request<{
      server_time: string; after: string;
      events: Array<{ type: string; at: string; order_id: string; title: string; detail: string; status: string }>;
    }>(`/admin/store-ops/alerts${after ? `?after=${encodeURIComponent(after)}` : ''}`, {}, true),

  customerPickupArrived: (orderId: string) =>
    request<{ status: string; pickup_arrived_at: string }>(`/store/orders/${orderId}/pickup-arrived`, {
      method: 'POST', body: JSON.stringify({}),
    }, 'customer'),

  // 视频/图片传货: multipart 上传, 自动上架
  agentIngest: async (
    file: File,
    opts?: {
      retailPriceCents?: number;
      stockQty?: number;
      categorySlug?: string;
      targetProductId?: string;
      targetSku?: string;
    },
  ) => {
    const form = new FormData();
    form.append('file', file);
    if (opts?.retailPriceCents) form.append('retail_price_cents', String(opts.retailPriceCents));
    if (opts?.stockQty) form.append('stock_qty', String(opts.stockQty));
    if (opts?.categorySlug) form.append('category_slug', opts.categorySlug);
    if (opts?.targetProductId) form.append('target_product_id', opts.targetProductId);
    if (opts?.targetSku) form.append('target_sku', opts.targetSku);
    // 走 BFF 反代：cookie 自动附带，不能设 Content-Type（boundary 由浏览器生成）。
    const res = await fetchWithSession('/agent/ingest', {
      method: 'POST',
      body: form,
      credentials: 'include',
    }, true);
    if (!res.ok) {
      const body = await res.json().catch(() => ({ detail: res.statusText }));
      throw new Error(errorMessage(body, res.status));
    }
    const data: AgentIngestResult = await res.json();
    assertNotBusinessFailure(data);
    return data;
  },

  // ── 店员拍照换商品图 / 拍照上新（core3）──────────────────────────
  photoReference: (params?: { scope?: 'all' | 'store'; filter?: 'all' | 'no_image' | 'reference' | 'needs'; search?: string; limit?: number; offset?: number }) => {
    const qs = new URLSearchParams();
    if (params?.scope) qs.set('scope', params.scope);
    if (params?.filter) qs.set('filter', params.filter);
    if (params?.search) qs.set('search', params.search);
    if (params?.limit) qs.set('limit', String(params.limit));
    if (params?.offset !== undefined) qs.set('offset', String(params.offset));
    return request<PhotoReferenceResponse>(`/admin/photo-ops/reference?${qs}`, {}, true);
  },

  productPhotos: (productId: string) =>
    request<{ items: ProductPhoto[] }>(`/admin/photo-ops/products/${productId}/photos`, {}, true),

  uploadProductPhoto: (productId: string, file: File, opts?: { variantId?: string; makePrimary?: boolean }) => {
    const form = new FormData();
    form.append('file', file);
    if (opts?.variantId) form.append('variant_id', opts.variantId);
    form.append('make_primary', opts?.makePrimary === false ? 'false' : 'true');
    return requestForm<ProductPhoto>(`/admin/photo-ops/products/${productId}/photos`, form);
  },

  setPhotoPrimary: (productId: string, photoId: string) =>
    request<ProductPhoto>(`/admin/photo-ops/products/${productId}/photos/${photoId}/primary`, {
      method: 'POST', body: JSON.stringify({}),
    }, true),

  restorePhoto: (productId: string, photoId: string) =>
    request<ProductPhoto>(`/admin/photo-ops/products/${productId}/photos/${photoId}/restore`, {
      method: 'POST', body: JSON.stringify({}),
    }, true),

  deletePhoto: (productId: string, photoId: string) =>
    request<ProductPhoto>(`/admin/photo-ops/products/${productId}/photos/${photoId}`, {
      method: 'DELETE',
    }, true),

  reorderPhotos: (productId: string, photoIds: string[]) =>
    request<{ items: ProductPhoto[] }>(`/admin/photo-ops/products/${productId}/photos/order`, {
      method: 'POST', body: JSON.stringify({ photo_ids: photoIds }),
    }, true),

  photoCategories: () =>
    request<Array<{ id: string; name: string; slug: string }>>('/admin/photo-ops/categories', {}, true),

  createPhotoProduct: (form: FormData) =>
    requestForm<PhotoDraftResult>('/admin/photo-ops/products', form),

  myCapabilities: () =>
    request<{ can_ingest: boolean; is_staff: boolean }>('/store/my-capabilities', {}, 'customer'),

  // ── Scale / POS / Pick Weigh ─────────────────────────────────────

  /** 秤设备列表 */
  scaleListDevices: () =>
    request<ScaleDevice[]>('/admin/scale/devices', {}, true),

  /** 创建秤设备 */
  scaleCreateDevice: (data: Omit<ScaleDevice, 'id' | 'created_at' | 'updated_at' | 'status'>) =>
    request<ScaleDevice>('/admin/scale/devices', {
      method: 'POST',
      body: JSON.stringify(data),
    }, true),

  /** 更新秤设备 */
  scaleUpdateDevice: (deviceId: string, data: Partial<ScaleDevice>) =>
    request<ScaleDevice>(`/admin/scale/devices/${deviceId}`, {
      method: 'PATCH',
      body: JSON.stringify(data),
    }, true),

  /** 删除秤设备 */
  scaleDeleteDevice: (deviceId: string) =>
    request<{ ok: boolean }>(`/admin/scale/devices/${deviceId}`, {
      method: 'DELETE',
    }, true),

  /** 解析秤数据行 */
  scaleParseLine: (line: string, deviceId: string) =>
    request<ScaleParseResponse>('/admin/scale/parse', {
      method: 'POST',
      body: JSON.stringify({ line, device_id: deviceId }),
    }, true),

  /** POS 收银模式识别 */
  scaleRecognize: (file: File, weightGrams: number) => {
    const form = new FormData();
    form.append('file', file);
    form.append('weight_grams', String(weightGrams));
    return requestForm<RecognizeResponse>('/admin/scale/recognize', form);
  },

  /** 拣货称重模式识别 */
  scaleRecognizePick: (file: File, weightGrams: number, expectedVariantId: string) => {
    const form = new FormData();
    form.append('file', file);
    form.append('weight_grams', String(weightGrams));
    form.append('expected_variant_id', expectedVariantId);
    return requestForm<RecognizeResponse>('/admin/scale/recognize-pick', form);
  },

  /** 搜索商品（手工搜索） */
  scaleSearchProduct: (query: string) =>
    request<SearchProductResponse>(`/admin/scale/search-product?q=${encodeURIComponent(query)}`, {}, true),

  /** 收银结算 */
  scaleSettle: (data: SettleRequest) =>
    request<SettleResponse>('/admin/scale/settle', {
      method: 'POST',
      body: JSON.stringify(data),
    }, true),

  /** 秤称重待结算池（自动入账列表） */
  scaleListPendingLines: () =>
    request<ScalePendingLinesResponse>('/admin/scale/pending-lines', {}, true),

  /** 扫码添加包装品入待结算池（按条码查商品、按件×1、系统价入账） */
  scaleAddPendingByBarcode: (barcode: string, transactionId: string) =>
    request<ScalePendingLine>('/admin/scale/pending-lines/by-barcode', {
      method: 'POST',
      body: JSON.stringify({ barcode, transaction_id: transactionId }),
    }, true),

  /** 线上待确认收款订单（柜台待结算池页同屏） */
  scaleListOnlineOrders: () =>
    request<OnlineDraftOrdersResponse>('/admin/scale/online-orders', {}, true),

  /** 柜台确认线上单已收款（draft → confirmed，幂等） */
  scaleConfirmOnlineOrderPaid: (orderId: string, paymentMethod: string) =>
    request<{ order_id: string; status: string; grand_total_cents: number; already_confirmed: boolean }>(
      `/admin/scale/online-orders/${orderId}/confirm-paid`,
      { method: 'POST', body: JSON.stringify({ payment_method: paymentMethod }) },
      true,
    ),

  scalePrepackBoard: (day?: string) =>
    request<PrepackBoardResponse>(
      `/admin/scale/prepack-board${day ? `?day=${day}` : ''}`,
      {},
      true,
    ),

  /** 秤与外设状态（待结算池/桥活性推断/设备清单/识别状态） */
  getScaleStatus: () =>
    request<ScaleStatusResponse>('/admin/scale/status', {}, true),

  /** 收银台会员识别（按手机号查会员与双券余额） */
  // ── 会员认领称重记录（自助结算 Phase A，顾客侧）──

  scaleClaimsScan: (barcode: string) =>
    request<ScaleScanResponse>('/store/scale-claims/scan', {
      method: 'POST',
      body: JSON.stringify({ barcode }),
    }, 'customer'),

  scaleClaimsCart: () =>
    request<ScaleCartResponse>('/store/scale-claims/cart', {}, 'customer'),

  scaleSetCartQty: (itemId: string, quantity: number) =>
    request<{ id: string; quantity: number } | { removed: boolean }>(
      `/store/scale-claims/cart/items/${itemId}/quantity`,
      { method: 'POST', body: JSON.stringify({ quantity }) },
      'customer',
    ),

  scaleRemoveCartItem: (itemId: string) =>
    request<{ removed: boolean }>(`/store/scale-claims/cart/items/${itemId}/remove`, {
      method: 'POST',
    }, 'customer'),

  scaleClaimsRecent: () =>
    request<{ lines: ScaleClaimLine[] }>('/store/scale-claims/recent', {}, 'customer'),

  scaleClaimsMine: () =>
    request<ScaleClaimsMineResponse>('/store/scale-claims/mine', {}, 'customer'),

  scaleClaimById: (lineId: string) =>
    request<{ line: ScaleClaimLine }>(`/store/scale-claims/${lineId}/claim`, {
      method: 'POST',
    }, 'customer'),

  scaleReleaseClaim: (lineId: string) =>
    request<{ line: ScaleClaimLine }>(`/store/scale-claims/${lineId}/release`, {
      method: 'POST',
    }, 'customer'),

  // ── 注册抽奖（顾客侧）──

  lotteryStatus: () =>
    request<LotteryStatus>('/store/lottery/status', {}, 'customer'),

  lotteryDraw: () =>
    request<{ draw: LotteryDraw }>('/store/lottery/draw', {
      method: 'POST',
    }, 'customer'),

  // ── 抽奖管理（员工侧）──

  lotteryAdminDraws: (redemptionStatus?: string) =>
    request<{ draws: LotteryDraw[] }>(
      `/admin/lottery/draws${redemptionStatus ? `?redemption_status=${redemptionStatus}` : ''}`,
      {},
      true,
    ),

  lotteryAdminRedeem: (drawId: string) =>
    request<{ redeemed: boolean; draw_id: string }>(`/admin/lottery/draws/${drawId}/redeem`, {
      method: 'POST',
    }, true),

  lotteryAdminPrizes: () =>
    request<LotteryAdminState>('/admin/lottery/prizes', {}, true),

  lotteryAdminUpdatePrize: (
    prizeId: string,
    body: { stock_remaining?: number | null; probability_bp?: number; active?: boolean },
  ) =>
    request<{ prize: LotteryPrize }>(`/admin/lottery/prizes/${prizeId}`, {
      method: 'PUT',
      body: JSON.stringify(body),
    }, true),

  lotteryAdminUpdateConfig: (body: { enabled?: boolean; starts_at?: string; ends_at?: string; recurring_enabled?: boolean; recurring_from?: string }) =>
    request<{ config: LotteryAdminState['config'] }>('/admin/lottery/config', {
      method: 'PUT',
      body: JSON.stringify(body),
    }, true),

  lotteryAdminGrant: (body: { phone?: string; customer_id?: string; count: number }) =>
    request<{ granted: number; customer_id: string }>('/admin/lottery/grant', {
      method: 'POST',
      body: JSON.stringify(body),
    }, true),

  // ── 会员日特价（员工侧，周六会员特价购）──

  memberDayPriceList: () =>
    request<{ is_member_day: boolean; items: MemberDayPriceItem[] }>(
      '/admin/v2/member-day-price',
      {},
      true,
    ),

  memberDayPriceSearch: (q: string) =>
    request<{ items: MemberDayPriceItem[] }>(
      `/admin/v2/member-day-price/search?q=${encodeURIComponent(q)}`,
      {},
      true,
    ),

  /** 设置/清除会员日特价：priceCents=null 清除（分，与标价同口径） */
  memberDayPriceSet: (variantId: string, priceCents: number | null) =>
    request<{
      variant_id: string;
      unit_price_cents: number | null;
      effective_unit_price_cents: number | null;
      member_day_price_cents: number | null;
    }>('/admin/v2/member-day-price', {
      method: 'POST',
      body: JSON.stringify({ variant_id: variantId, price_cents: priceCents }),
    }, true),

  // ── 注册礼包（员工侧，柜台售卖/鲜米与花生油核销）──

  regpackAdminStatus: (phone: string) =>
    request<RegpackStatus>('/admin/v2/regpack/status', {
      method: 'POST',
      body: JSON.stringify({ customer_phone: phone }),
    }, true),

  regpackAdminSell: (phone: string, paymentMethod: string) =>
    request<RegpackStatus>('/admin/v2/regpack/sell', {
      method: 'POST',
      body: JSON.stringify({ customer_phone: phone, payment_method: paymentMethod }),
    }, true),

  regpackAdminClaimRice: (phone: string) =>
    request<RegpackStatus>('/admin/v2/regpack/claim-rice', {
      method: 'POST',
      body: JSON.stringify({ customer_phone: phone }),
    }, true),

  regpackAdminClaimOil: (phone: string) =>
    request<RegpackStatus>('/admin/v2/regpack/claim-oil', {
      method: 'POST',
      body: JSON.stringify({ customer_phone: phone }),
    }, true),

  scaleLookupMember: (phone: string) =>
    request<ScaleMemberLookupResponse>(
      `/admin/scale/member-by-phone?phone=${encodeURIComponent(phone)}`,
      {},
      true,
    ),

  /** 待结算池汇总收银（勾选多笔一次结算；可挂会员、选支付方式） */
  scaleSettlePending: (data: {
    line_ids: string[];
    cash_received_cents: number;
    customer_id?: string;
    customer_phone?: string;
    payment_method?: string;
  }) =>
    request<ScalePendingSettleResponse>('/admin/scale/pending-lines/settle', {
      method: 'POST',
      body: JSON.stringify(data),
    }, true),

  /** 结算小票数据（落库渲染；auth=true 员工令牌 / 'customer' 商家顾客令牌） */
  getOrderReceipt: (orderId: string, auth: boolean | 'customer' = true) =>
    request<OrderReceipt>(`/admin/orders/${orderId}/receipt`, {}, auth),

  /** 作废一笔待结算行 */
  scaleVoidPendingLine: (lineId: string) =>
    request<ScalePendingLine>(`/admin/scale/pending-lines/${lineId}/void`, {
      method: 'POST',
      body: JSON.stringify({}),
    }, true),

  /** 标记/取消预包装待售 */
  scaleMarkPrepackaged: (lineId: string, isPrepackaged: boolean) =>
    request<ScalePendingLine>(`/admin/scale/pending-lines/${lineId}/prepackaged`, {
      method: 'POST',
      body: JSON.stringify({ is_prepackaged: isPrepackaged }),
    }, true),

  /** 预包装模式开关（开着时秤上新称重自动进预包装区） */
  scaleGetPrepackMode: () =>
    request<{ enabled: boolean }>('/admin/scale/prepack-mode', {}, true),
  scaleSetPrepackMode: (enabled: boolean) =>
    request<{ enabled: boolean }>('/admin/scale/prepack-mode', {
      method: 'POST',
      body: JSON.stringify({ enabled }),
    }, true),

  /** 获取拣货订单列表 */
  scalePickOrders: () =>
    request<PickOrdersResponse>('/admin/scale/pick-orders', {}, true),

  /** 记录拣货实称重量 */
  scaleRecordPickWeight: (data: RecordPickWeightRequest) =>
    request<{ ok: boolean }>('/admin/scale/record-pick-weight', {
      method: 'POST',
      body: JSON.stringify(data),
    }, true),

  /** 跳过拣货行 */
  scaleSkipPickLine: (data: SkipPickLineRequest) =>
    request<{ ok: boolean }>('/admin/scale/skip-pick-line', {
      method: 'POST',
      body: JSON.stringify(data),
    }, true),
};
