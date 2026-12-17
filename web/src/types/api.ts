/** hemall 前端 — 后端 API 类型定义 */

export interface TokenResponse {
  access_token: string;
  token_type: string;
  user_id: string;
  email: string;
}

export interface AuthUser {
  id: string;
  email: string;
}

// ── Auth: TOTP 两步登录 / 首次绑定 ──────────────────────────────────────

/** POST /auth/login「密码正确但需 TOTP 第二步」分支（BFF 已剥 access_token）。 */
export interface TotpLoginChallenge {
  requires_totp: true;
  user_id: string;
  email: string;
  totp_token: string | null;
  message: string;
}

/** POST /auth/login「生产环境特权账号尚未绑定 TOTP」分支。 */
export interface TotpSetupChallenge {
  requires_totp_setup: true;
  user_id: string;
  email: string;
  setup_token: string | null;
  message: string;
}

/** login() 的判别联合结果：成功建会话 / 需验证码 / 需先绑定。 */
export type LoginOutcome =
  | { kind: 'ok'; user: AuthUser }
  | { kind: 'totp'; challenge: TotpLoginChallenge }
  | { kind: 'setup'; challenge: TotpSetupChallenge };

/** GET /auth/totp/setup：一次性绑定信息（secret 仅此时下发，恢复码在 bind 后返回）。 */
export interface TotpSetupInfo {
  otpauth_uri: string;
  secret: string;
  recovery_codes?: string[];
}

/** POST /auth/totp/bind 成功确认。recovery_codes 仅此一次可见。 */
export interface TotpBindConfirm {
  message: string;
  recovery_codes: string[];
}

// ── Customer auth（顾客侧经 BFF，同样剥 access_token）─────────────────

export interface CustomerTokenResponse {
  access_token: string;
  token_type: string;
  customer_id: string;
  email: string;
}

export interface Health {
  status: string;
  version: string;
  database: 'up' | 'down';
}

export interface OmodulResult {
  status: 'completed' | 'failed' | 'cancelled';
  error?: { type: string; message: string } | null;
  [key: string]: unknown;
}

// ── Product types ───────────────────────────────────────────────

export interface InventoryBatch {
  id: string;
  batch_no: string;
  stock_qty: number;
  reserved_qty: number;
  available_qty: number;
  retail_price_cents: number;
  cost_price_cents: number;
  currency: string;
  location_id: string;
  status: string;
  inspection_status?: 'pending' | 'passed' | 'failed' | string;
  expiration_time?: string | null;
  origin_region?: string | null;
  storage_condition?: string | null;
  shelf_life_days?: number | null;
  quality_certificate_url?: string | null;
  is_test_batch?: boolean;
  shelf_image_url?: string | null;
  media_assets?: string[] | null;
}

export interface GroceryCategory {
  id: string;
  name: string;
  slug: string;
  icon: string;
  count: number;
}

export interface ProductVariant {
  id: string;
  sku_code: string;
  option_values: Record<string, string>;
  reference_price_cents: number | null;
  pricing_mode?: 'piece' | 'weight';
  /** 按重量计价时的元/斤价格（分/斤），按件商品为 null */
  unit_price_cents?: number | null;
  /** 会员日（周六）特价（分，与标价同口径：称重品分/斤、按件品分/件），null=未设 */
  member_day_price_cents?: number | null;
  price_basis_grams?: number;
  weight_options?: { label: string; grams: number }[];
  /** 无库存时仍可用于展示的图片（后端取任一有效批次首图） */
  image_url?: string | null;
  status: string;
  batches: InventoryBatch[];
  total_stock: number;
  min_price_cents: number | null;
}

export interface ProductOption {
  id: string;
  name: string;
}

export interface Product {
  id: string;
  title: string;
  slug: string;
  description: string | null;
  category_id: string | null;
  status: string;
  is_test?: boolean;
  needs_data?: boolean;
  created_at: string;
  updated_at: string | null;
  options: ProductOption[];
  variants: ProductVariant[];
  total_stock: number;
  min_price_cents: number | null;
}

// ── Order types ─────────────────────────────────────────────────

export interface OrderLineItem {
  id: string;
  batch_id: string | null;
  quantity: number;
  /** 该行中待配货的预订量（>0 表示部分/全部为缺货预订，到货后配货） */
  preorder_qty: number;
  unit_price_cents: number;
  line_total_cents: number;
  pricing_mode?: 'piece' | 'weight';
  unit_price_cents_per_jin?: number | null;
  estimated_weight_grams?: number | null;
  actual_weight_grams?: number | null;
  estimated_amount_cents?: number | null;
  actual_amount_cents?: number | null;
  weight_diff_cents?: number | null;
  settlement_status?: string;
  product_title: string | null;
  variant_sku: string | null;
  option_values: Record<string, string> | null;
}

// ── RMA 客诉自助报案 ───────────────────────────────────────────────

export interface RmaClaim {
  id: string;
  order_id: string;
  batch_id: string | null;
  evidence_image_url: string | null;
  vlm_damage_type: string | null;
  vlm_severity: number | null;
  decision: 'instant_refund' | 'drop_to_bin' | 'rejected' | null;
  liable_party: string | null;
  refund_amount_cents: number | null;
  created_at: string;
}

export interface SubmitClaimResult {
  claim_id: string;
  decision: 'instant_refund' | 'drop_to_bin' | 'rejected';
  liable_party: string | null;
  refund_amount_cents: number | null;
}

// ── 小型供应商门户 ─────────────────────────────────────────────────

export interface SupplierStatus {
  id: string;
  wallet_account: string;
  polygon_name: string | null;
  trust_score: number;
  escrow_balance: number;
  status: string;
  created_at: string;
}

export interface Address {
  recipient_name: string;
  phone: string;
  address_line1: string;
  address_line2?: string;
  city: string;
  region_code?: string;
  postal_code: string;
}

export interface Order {
  id: string;
  cart_id: string;
  customer_id: string | null;
  region_code: string | null;
  currency: string;
  status: string;
  subtotal_cents: number;
  discount_cents: number;
  tax_cents: number;
  shipping_cents: number;
  grand_total_cents: number;
  payment_provider_name: string | null;
  payment_intent_id?: string | null;
  payment_status?: string | null;
  payment_verified_at?: string | null;
  billing_address: Address | null;
  shipping_address: Address | null;
  created_at: string;
  updated_at: string | null;
  promised_delivery_at: string | null;
  sla_compensated_at: string | null;
  /** delivery / pickup / standard / express / next_day（历史订单可能为空） */
  shipping_method_code?: string | null;
  /** 称重差额状态：pending_customer / charge_pending / settled / ... */
  weigh_status?: string | null;
  /** 自提顾客点“我已到店”的时间 */
  pickup_arrived_at?: string | null;
  line_items: OrderLineItem[];
}

// ── Customer types ──────────────────────────────────────────────

export interface Customer {
  id: string;
  email: string;
  phone: string | null;
  name: string | null;
  customer_group_id: string | null;
  status: string;
  created_at: string;
  order_count: number;
  total_spent_cents: number;
  /** 商家账号标记：商家可用专属「商家预订」常购清单快速下单 */
  is_merchant?: boolean;
  /** 测试/停用账号：从报表与顾客统计排除 */
  excluded_from_reports?: boolean;
  /** 员工标记：用于门店工作台权限判断 */
  is_staff?: boolean;
}

// ── Cart types ──────────────────────────────────────────────────

export interface CartLineItem {
  id: string;
  batch_id: string | null;
  variant_id: string | null;
  quantity: number;
  unit_price_cents: number;
  line_total_cents: number;
  pricing_mode?: 'piece' | 'weight';
  unit_price_cents_per_jin?: number | null;
  price_basis_grams?: number;
  estimated_weight_grams?: number | null;
  weight_step_grams?: number | null;
  weight_option_label?: string | null;
  product_title: string | null;
  variant_sku: string | null;
  option_values: Record<string, string> | null;
  available_qty: number;
  /** 本行中超出可用库存的预订量预览（= max(0, quantity - available_qty)） */
  preorder_qty_preview: number;
}

export interface CartDiscount {
  id: string;
  discount_id: string;
  code: string;
  applied_amount_cents: number;
}

export interface CartGiftCard {
  id: string;
  gift_card_id: string;
  code: string;
  applied_amount_cents: number;
}

export interface Cart {
  id: string;
  customer_id: string | null;
  region_code: string | null;
  currency: string;
  status: string;
  subtotal_cents: number;
  discount_cents: number;
  tax_cents: number;
  shipping_cents: number;
  grand_total_cents: number;
  shipping_method_code?: string | null;
  billing_address: Address | null;
  shipping_address: Address | null;
  created_at: string;
  line_items: CartLineItem[];
  discounts: CartDiscount[];
  gift_cards: CartGiftCard[];
  /** 会员价 98 折优惠额（合资格金额的 2%），仅预览 */
  member_discount_cents?: number;
  /** 会员日特价优惠额（周六会员），仅预览 */
  member_day_discount_cents?: number;
  /** none / member / night / voucher / applied */
  preview_discount_kind?: string;
  preview_discount_cents?: number;
  preview_grand_total_cents?: number;
}

// ── 客户预订 ────────────────────────────────────────────────────

/** 我的预订一行：某订单行中尚未配齐的预订量 */
export interface CustomerPreorder {
  order_id: string;
  order_status: string;
  line_id: string;
  product_id: string;
  title: string;
  image_url: string | null;
  quantity: number;
  preorder_qty: number;
  created_at: string;
}

/** 商家常购清单一行 */
export interface MerchantReserveItem {
  id: string;
  variant_id: string;
  product_id: string;
  title: string;
  image_url: string | null;
  price_cents: number;
  available_qty: number;
  default_qty: number;
}

export interface MerchantReserveOrderLine {
  variant_id: string;
  title: string;
  quantity: number;
  reserved_qty: number;
  preorder_qty: number;
}

export interface MerchantReserveOrderResult {
  order_id: string;
  grand_total_cents: number;
  lines: MerchantReserveOrderLine[];
}

/** 柜台称重：照片格一行（后端已筛掉无价/无计价基准的商品） */
export interface CounterProduct {
  batch_id: string;
  variant_id: string;
  product_id: string;
  title: string;
  image_url: string | null;
  unit_price_cents: number;
  price_basis_grams: number;
  available_qty: number;
  night_clearance: boolean;
  night_price_cents: number | null;
}

/** 称重行项（hardware_event event_type='weigh'，title 仅详情接口带） */
export interface CounterWeighLine {
  message_id: string;
  event_type: string;
  status: string;
  settlement_status: string | null;
  weight_grams: number | null;
  unit_price_cents: number | null;
  price_basis_grams: number | null;
  amount_cents: number | null;
  source: string | null;
  batch_id: string | null;
  ticket_id: string | null;
  tote_id: string | null;
  node_id: string | null;
  title?: string | null;
  created_at: string | null;
  night_clearance?: boolean | null;
  night_price_cents?: number | null;
}

/** 柜台单据头（行项在详情接口里，合计为已计价行项金额之和） */
export interface CounterTicket {
  ticket_id: string;
  status: string;
  tote_id: string | null;
  customer_id: string | null;
  created_by: string;
  note: string;
  total_cents: number;
  created_at: string | null;
  updated_at: string | null;
}

/**
 * 柜台收尾件：现金结算记录（一单一结算，金额单位分）
 */
export interface CounterSettlement {
  settlement_id: string;
  ticket_id: string;
  cashier_id: string;
  method: string;
  amount_due_cents: number;
  amount_received_cents: number;
  change_cents: number;
  settled_at: string | null;
}

/** 柜台识别一帧的返回：前 3 候选 {variant_id, score}，分数原样取自服务端，绝不现编 */
export interface CounterRecognizeCandidate {
  variant_id: string;
  score: number;
}

export interface CounterRecognizeResult {
  recognition_id: string;
  frame_id: string;
  candidates: CounterRecognizeCandidate[];
  weight_grams: number;
  model_configured: boolean;
}

/** 柜台会员总览（GET /store/customers/{id}/membership，商家可查） */
export interface CounterMembershipSummary {
  customer_id: string;
  member_tier: string;
  member_tier_label: string;
  points_balance: number;
  stored_value_balance_cents: number;
  lifetime_eligible_cents: number;
}

/** 柜台结算自动计积分的返回（accrue_points_conn 原样） */
export interface CounterPointsAccrual {
  accrued: boolean;
  reason?: string;
  base_cents?: number;
  points?: number;
  points_balance?: number;
  lifetime_eligible_cents?: number;
  member_tier?: string;
}

/** 柜台结算储值扣款的返回（spend_stored_value_conn 原样） */
export interface CounterStoredValueSpend {
  spent: boolean;
  reason?: string;
  entry_id?: string;
  amount_cents?: number;
  stored_value_balance_cents?: number;
}

/** 柜台结算建的订单（只取前端展示用的字段） */
export interface CounterOrder {
  order_id: string;
  order_no: string | null;
  status: string;
  grand_total_cents: number;
  points_accrual?: CounterPointsAccrual | null;
}

/** 柜台收尾件：交接班（差异正负如实记，不抹平） */
export interface CounterShift {
  shift_id: string;
  cashier_id: string;
  status: string;
  opening_float_cents: number;
  opened_at: string | null;
  closed_at: string | null;
  counted_cash_cents: number | null;
  expected_cash_cents: number | null;
  variance_cents: number | null;
  handover_to: string | null;
  note: string;
}

/** 柜台收尾件：日结报表（毛利口径见 margin_basis） */
export interface CounterDailyReport {
  date: string;
  settled_tickets: number;
  total_sales_cents: number;
  by_method: { method: string; tickets: number; total_cents: number }[];
  margin_revenue_cents: number;
  margin_cost_cents: number;
  margin_cents: number;
  margin_costed_lines: number;
  margin_excluded_lines: number;
  margin_basis: string;
  shifts_closed: number;
  cash_variance_total_cents: number;
}

/** 库存批次（后台质检列表一行） */
export interface InventoryBatch {
  id: string;
  batch_no: string;
  product_id: string;
  product_title: string;
  variant_id: string;
  sku_code: string | null;
  location_id: string;
  location_name: string | null;
  stock_qty: number;
  reserved_qty: number;
  available_qty: number;
  status: string;
  inspection_status?: 'pending' | 'passed' | 'failed' | string;
  category_slug?: string | null;
  product_is_test?: boolean;
  expiration_time?: string | null;
  origin_region?: string | null;
  storage_condition?: string | null;
  shelf_life_days?: number | null;
  quality_certificate_url?: string | null;
  is_test_batch?: boolean;
  needs_data?: boolean;
  created_at: string;
}

/** 后台待配货预订一行 */
export interface AdminPreorder {
  line_id: string;
  order_id: string;
  customer_id: string;
  customer_name: string;
  product_id: string;
  title: string;
  quantity: number;
  preorder_qty: number;
  available_qty_now: number;
  created_at: string;
}

// ── Dashboard KPI ───────────────────────────────────────────────

export interface DashboardKPIs {
  total_orders: number;
  total_revenue_cents: number;
  pending_orders: number;
  revenue_30d_cents: number;
  total_products: number;
  published_products: number;
  total_customers: number;
}

// ── Storefront types ────────────────────────────────────────────

export interface StorefrontProduct {
  id: string;
  title: string;
  slug: string;
  description: string | null;
  category_id: string | null;
  category_name?: string | null;
  category_slug?: string | null;
  variants: ProductVariant[];
  total_stock: number;
  sold_out?: boolean;
  min_price_cents: number | null;
  /** 今天是否为会员日（周六，北京时间，后端判定）：特价当天生效，非当天为预告 */
  member_day_active?: boolean;
}

/** 会员日特价管理行（GET /admin/v2/member-day-price[/search]） */
export interface MemberDayPriceItem {
  variant_id: string;
  product_id: string;
  title: string;
  sku_code: string;
  barcode: string | null;
  product_status: string;
  pricing_mode: string;
  unit_price_cents: number | null;
  /** 有效标价（分）：unit_price 为空时回退批次零售价/参考价 */
  effective_unit_price_cents: number | null;
  member_day_price_cents: number | null;
  voucher_excluded: boolean;
  night_clearance: boolean;
}

export interface Region {
  code: string;
  name: string;
  currency: string;
}

export interface RecommendedProduct {
  product_id: string;
  name: string;
  main_image_url: string | null;
  selling_price_cents: number | null;
  rating_avg: number;
  sold_count: number;
  reason: string | null;
}

export interface RecommendationResult {
  products: RecommendedProduct[];
  algorithm: string;
  total: number;
  personalized: boolean;
  refresh_time: string;
}

export interface CheckoutResult {
  order_id: string;
  grand_total_cents: number;
  currency?: string;
  receipt_token: string;
  payment: PaymentIntentResponse;
}

export interface PaymentIntentResponse {
  payment_id: string;
  order_id: string;
  amount: string;
  amount_cents: number;
  currency: string;
  provider: string;
  status: string;
  qr_code?: string | null;
  code_url?: string | null;
  client_secret?: string | null;
  provider_result?: Record<string, unknown> | null;
}

export interface PaymentStatusResponse {
  payment_id: string;
  order_id: string;
  amount_cents: number;
  amount: string;
  currency: string;
  provider: string;
  status: string;
  provider_trade_no?: string | null;
}

// ── Phase 9: BFF v9.0 做市量化 Feed 契约 ──────────────────────
// 前端绝不拉取多余富文本详情；后端把做市属性量化成标量字段，前端
// 根据 tag_type 在流 (HeroCard) 和网格 (GridItem) 之间切换渲染引擎。

export type FeedTagType = 'clearance' | 'fresh' | 'standard';

export interface FeedItem {
  batch_id: string;
  sku_name: string;
  tag_type: FeedTagType;
  retail_price: number;      // 现价 (分)
  benchmark_price: number;   // 爬虫基准价 (分) → 划线价
  stock_qty: number;         // 真实物理库存 (可用量)
  observed_velocity: number; // 过去一小时流速
  media_url: string | null;  // 实景视频或图片
  affinity_boosted: boolean; // 行为算法强制插队
}

export interface NearbyFeedResponse {
  location_context: {
    node_id: string | null;
    node_name: string | null;
    distance_meters: number | null;
    user_system_balance: number; // 分 (15元 → 1500)
  };
  feed_items: FeedItem[];
}

export interface CartLockResponse {
  status: 'locked' | 'failed';
  batch_id: string;
  reason?: 'oversold' | 'insufficient';
  available_qty?: number;
  qty?: number;
  locked_until?: string; // ISO timestamp
  ttl_seconds?: number;
}

// 薛定谔购物车项 (前端状态机)
export interface OptimisticCartItem {
  batch_id: string;
  sku_name: string;
  retail_price: number;
  qty: number;
  locked_until: number; // Unix 毫秒
  status: 'locking' | 'locked' | 'failed' | 'expired';
}

// 弱网离线核销凭证 (PWA Service Worker 硬缓存)
export interface PickupTicket {
  order_id: string;
  pickup_code: string;      // 加密 JWT 提货码
  node_name: string;
  grand_total_cents: number;
  issued_at: string;
  expires_at: string;
}

// ── Marketing ───────────────────────────────────────────────────

export interface DiscountRule {
  id: string;
  rule_type: string;
  amount_cents: number | null;
  percent: number | null;
  min_subtotal_cents: number | null;
  region_codes: string[] | null;
  valid_from: string | null;
  valid_until: string | null;
  max_uses: number | null;
  uses_count: number;
}

export interface DiscountCondition {
  id: string;
  condition_type: string;
  target_id: string | null;
}

export interface Discount {
  id: string;
  code: string;
  status: string;
  created_at: string;
  updated_at: string | null;
  rule: DiscountRule | null;
  conditions: DiscountCondition[];
}

export interface GiftCard {
  id: string;
  code: string;
  initial_balance_cents: number;
  balance_cents: number;
  currency: string;
  status: string;
  expires_at: string | null;
  created_at: string;
  updated_at: string | null;
}

// ── Aftersales ──────────────────────────────────────────────────

export interface ReturnRequest {
  id: string;
  order_id: string;
  status: string;
  items: { order_line_item_id: string; quantity: number; reason?: string }[];
  refund_amount_cents: number | null;
  created_at: string;
  updated_at: string | null;
}

export interface Swap {
  id: string;
  order_id: string;
  status: string;
  return_items: { order_line_item_id: string; quantity: number }[];
  new_items: { batch_id: string; quantity: number }[];
  price_difference_cents: number;
  payment_status: string;
  fulfillment_id: string | null;
  created_at: string;
  updated_at: string | null;
}

export interface Claim {
  id: string;
  order_id: string;
  status: string;
  claim_type: string;
  items: { order_line_item_id: string; quantity: number; reason?: string }[];
  refund_amount_cents: number | null;
  new_items: { batch_id: string; quantity: number }[] | null;
  fulfillment_id: string | null;
  created_at: string;
  updated_at: string | null;
}

export interface Fulfillment {
  id: string;
  order_id: string;
  status: string;
  items: { order_line_item_id: string; quantity: number }[];
  provider_name: string | null;
  tracking_number: string | null;
  carrier: string | null;
  created_at: string;
  updated_at: string | null;
}

// ── Inventory settings ─────────────────────────────────────────

export interface PriceListItem {
  id: string;
  variant_id: string;
  price_cents: number;
  sku_code: string | null;
}

export interface PriceList {
  id: string;
  name: string;
  currency: string;
  starts_at: string | null;
  ends_at: string | null;
  status: string;
  created_at: string;
  items: PriceListItem[];
}

export interface StockLocation {
  id: string;
  name: string;
  region_code: string;
  lat: number | null;
  lng: number | null;
  channel_tags: string[];
  status: string;
  created_at: string;
}

export interface SalesChannel {
  id: string;
  name: string;
  status: string;
  created_at: string;
  product_count: number;
}

// ── Settings ────────────────────────────────────────────────────

export interface AdminRegion {
  code: string;
  name: string;
  currency: string;
  payment_provider_names: string[];
  status: string;
  created_at: string;
}

export interface TaxRate {
  id: string;
  region_code: string;
  name: string;
  rate_percent: number;
  status: string;
  created_at: string;
}

// ── Catalog taxonomy ────────────────────────────────────────────

export interface ProductCategory {
  id: string;
  name: string;
  slug: string;
  parent_id: string | null;
  parent_name: string | null;
  status: string;
  created_at: string;
}

export interface ProductCollection {
  id: string;
  name: string;
  slug: string;
  status: string;
  created_at: string;
  product_count: number;
}

// ── Customers: groups / addresses ────────────────────────────────

export interface CustomerGroup {
  id: string;
  name: string;
  created_at: string;
  member_count: number;
}


export interface MyReferral {
  customer_id: string;
  referral_code: string;
  invited_by: string | null;
  voucher_balance_cents: number;
  referred_count: number;
}

export interface V2Wallet {
  shopping_voucher_balance_cents: number;
  cash_voucher_balance_cents: number;
  cash_voucher_total_accrued_cents: number;
  is_owner: boolean;
  owner_status: string | null;
  referred_count: number;
}

export interface SignupGiftStatus {
  voucher_cents: number;
  gift_claim: { id: string; gift_kind: string; status: string; created_at: string } | null;
  gift_eligible: boolean;
}

export interface VoucherLedgerEntry {
  id: string;
  kind: string;
  status: string;
  order_id: string | null;
  ref_id: string | null;
  amount_cents: number;
  base_cents: number | null;
  balance_after_cents: number;
  idempotency_key: string;
  created_at: string;
}

export interface VoucherList {
  voucher_balance_cents: number;
  entries: VoucherLedgerEntry[];
}

export interface PurchaseRequest {
  id: string;
  customer_id: string;
  product_name: string;
  brand: string;
  spec_packaging: string;
  price_min_cents: number | null;
  price_max_cents: number | null;
  expected_qty: number;
  willing_preorder: boolean;
  status: string;
  admin_note: string;
  failure_reason: string;
  created_at: string;
  updated_at: string;
}

export interface InviteGiftClaim {
  id: string;
  order_id: string;
  gift_kind: string;
  status: string;
  cost_cap_cents: number;
  created_at: string;
}

export interface InviteGiftStatus {
  claim: InviteGiftClaim | null;
  eligible: boolean;
  order_id?: string | null;
  net_paid_cents?: number;
  threshold_cents?: number;
  reason?: string | null;
}

export interface IngestResult {
  status: string;
  title: string;
  product_id: string;
  variant_id: string;
  batch_id: string;
  retail_price_cents: number;
  cost_price_cents: number;
  stock_qty: number;
  media_url: string;
  media_type: string;
  matched: boolean;
  match_via?: string | null;
  batch_action?: string;
  updated_fields?: string[];
  hint?: string;
}

export interface CustomerAddress extends Address {
  id: string;
  customer_id: string;
  is_default: boolean;
  created_at: string;
}

// ── Admin accounts ──────────────────────────────────────────────

export interface AppUser {
  id: string;
  email: string;
  name: string | null;
  status: string;
  totp_enabled: boolean;
  created_at: string;
  updated_at: string | null;
}

// ── Batch jobs ───────────────────────────────────────────────────

export interface BatchJob {
  id: string;
  job_type: string;
  status: string;
  payload: Record<string, unknown> | null;
  result: Record<string, unknown> | null;
  created_at: string;
  updated_at: string | null;
}

// ── Agent gateway (Phase 9.5) ─────────────────────────────────────

export interface AgentTool {
  tool: string;
  domain: string;
  name: string;
  path: string;
  require_auth: boolean;
  parameters: Record<string, unknown>;
}

/** /agent/command 响应（规则意图路由 + 执行结果）；input 为客户端附加的原始指令。 */
export interface AgentCommandResult {
  status?: string;
  text?: string;
  matched_keyword?: string | null;
  kind?: string | null;
  tool?: string;
  result?: unknown;
  hint?: string;
  error?: string;
  engine?: string;
  input?: string;
  [key: string]: unknown;
}

/** /agent/ingest 响应：手机实拍视频/图片 → 自动上架。 */
export interface AgentIngestResult {
  status?: string;
  title?: string;
  product_id?: string;
  variant_id?: string;
  location_id?: string;
  retail_price_cents?: number;
  cost_price_cents?: number;
  stock_qty?: number;
  media_url?: string;
  media_type?: string;
  saved_path?: string;
  hint?: string;
  input?: string;
  [key: string]: unknown;
}

// ── Aftersales: 退款状态机 ──────────────────────────────────────────────

export type RefundStatus =
  | 'submitted'
  | 'approved'
  | 'refunding'
  | 'succeeded'
  | 'failed'
  | 'rejected';

export type RefundType = 'refund_only' | 'return_refund';

export type RefundReason =
  | 'buyer_remorse'
  | 'product_issue'
  | 'not_as_described'
  | 'shipping_delay'
  | 'other';

/** GET /aftersales/refunds 与 /my 的单条记录（_refund_to_dict）。 */
export interface RefundRequest {
  id: string;
  order_id: string;
  order_line_id: string | null;
  customer_id: string;
  type: RefundType;
  reason: RefundReason;
  reason_detail: string | null;
  status: RefundStatus;
  requested_amount: number;
  approved_amount: number | null;
  actual_refunded_amount: number | null;
  provider: string | null;
  provider_trade_no: string | null;
  provider_refund_no: string | null;
  return_tracking_no: string | null;
  return_batch_id: string | null;
  reviewer_id: string | null;
  reject_reason: string | null;
  metadata: Record<string, unknown>;
  created_at: string;
  updated_at: string;
  processed_at: string | null;
}

/** GET /aftersales/refunds/{id}/audit 单条。 */
export interface RefundAuditEntry {
  id: string;
  refund_id: string;
  from_status: RefundStatus | null;
  to_status: RefundStatus;
  operator_id: string | null;
  operator_type: string;
  reason: string | null;
  metadata: Record<string, unknown>;
  created_at: string;
}

export interface RefundCreateBody {
  order_id: string;
  order_line_id?: string | null;
  type?: RefundType;
  reason?: RefundReason;
  reason_detail?: string | null;
  requested_amount: number;
}

// ── 线上称重结算 ─────────────────────────────────────────────────

export interface MerchantWeighSettlement {
  id: string;
  order_id: string;
  order_line_item_id: string;
  weight_grams: number;
  unit_price_cents_per_jin: number;
  price_basis_grams: number;
  estimated_weight_grams: number | null;
  estimated_amount_cents: number;
  actual_amount_cents: number;
  diff_cents: number;
  tolerance_percent: number;
  within_tolerance: boolean;
  status: string;
  refund_id: string | null;
  note: string;
  created_at: string | null;
  settled_at: string | null;
}

export interface MerchantWeighRow {
  order_line_item_id: string;
  order_id: string;
  order_status: string;
  customer_id: string | null;
  product_title: string | null;
  sku_code: string | null;
  quantity: number;
  unit_price_cents_per_jin: number | null;
  price_basis_grams: number;
  estimated_weight_grams: number | null;
  estimated_amount_cents: number;
  actual_weight_grams: number | null;
  actual_amount_cents: number | null;
  weight_diff_cents: number | null;
  line_status: string;
  settlement_id: string | null;
  settlement_status: string | null;
  settlement_note: string | null;
}

// ── 店员拍照（core3）────────────────────────────────────────────────

export interface ProductPhoto {
  id: string;
  product_id: string;
  variant_id: string | null;
  url: string;
  thumb_url: string | null;
  sha256: string;
  width: number | null;
  height: number | null;
  bytes: number | null;
  original_filename: string;
  source: string;
  is_primary: boolean;
  position: number;
  status: 'active' | 'replaced' | 'deleted' | string;
  previous_images: Record<string, string | null>;
  created_by: string;
  created_at: string;
  updated_at: string | null;
  deleted_at: string | null;
}

export interface PhotoReferenceItem {
  id: string;
  title: string;
  slug: string;
  category_name: string | null;
  sku_code?: string | null;
  batch_id: string | null;
  batch_no: string | null;
  shelf_image_url: string | null;
  image_url: string | null;
  is_reference: boolean;
  is_no_image?: boolean;
}

export type PhotoListFilter = 'all' | 'no_image' | 'reference' | 'needs';

export interface PhotoReferenceResponse {
  scope: 'all' | 'store';
  filter?: PhotoListFilter;
  /** 当前筛选（filter+search）总数，分页用 */
  total?: number;
  counts?: { all: number; no_image: number; reference: number; needs: number };
  items: PhotoReferenceItem[];
  progress: {
    replaced: number;
    total: number;
    needs_photo_remaining?: number;
    no_image_remaining?: number;
    reference_remaining: number;
    published_total?: number;
    store_replaced: number;
    store_total: number;
  };
}

export interface PhotoDraftResult {
  product_id: string;
  variant_id: string;
  batch_id: string;
  title: string;
  status: string;
  category: string;
  price_cents: number;
  pricing_mode: 'piece' | 'weight';
  photo: ProductPhoto;
}

// ── Scale / POS / Pick Weigh types ─────────────────────────────────

export interface ScaleDevice {
  id: string;
  name: string;
  port_path: string;
  baud_rate: number;
  protocol: string;
  parser_config: Record<string, unknown>;
  stable_count: number;
  stable_threshold_g: number;
  tare_enabled: boolean;
  zero_enabled: boolean;
  bridge_enabled: boolean;
  bridge_ws_port: number | null;
  location_id: string | null;
  note: string;
  status: string;
  created_at: string;
  updated_at: string | null;
}

export interface ScaleReading {
  weight_grams: number;
  unit: 'g' | 'kg';
  raw: string;
  stable: boolean;
  timestamp: number;
}

export interface ScaleParseResponse {
  reading: ScaleReading | null;
}

export interface RecognitionCandidate {
  variant_id: string;
  score: number;
  name: string;
  sku: string;
  price_cents: number;
  pricing_mode: 'piece' | 'weight';
  image_url?: string;
  matched?: boolean;
}

export interface RecognizeResponse {
  candidates: RecognitionCandidate[];
  model_configured: boolean;
  matched?: boolean;
}

export interface ProductSearchResult {
  variant_id: string;
  name: string;
  sku: string;
  price_cents: number;
  pricing_mode: 'piece' | 'weight';
  image_url?: string;
}

export interface SearchProductResponse {
  products: ProductSearchResult[];
}

export interface ScaleClaimLine {
  id: string;
  transaction_id?: string;
  plu?: string;
  sku_code: string;
  name: string;
  pricing_mode: string;
  weight_grams?: number | null;
  quantity?: number | null;
  unit_price_cents?: number;
  amount_cents: number;
  scale_total_cents?: number;
  price_match?: boolean;
  status?: string;
  claimed_by?: string | null;
  claimed_at?: string | null;
  created_at?: string;
}

export interface ScaleClaimQuote {
  subtotal_cents: number;
  member_discount_cents: number;
  /** 会员日特价优惠额（周六会员） */
  member_day_cents?: number;
  voucher_cents: number;
  cash_voucher_cents: number;
  discount_cents: number;
  payable_cents: number;
  estimate: boolean;
}

export interface ScalePieceItem {
  id: string;
  variant_id: string;
  sku_code: string;
  name: string;
  unit_price_cents: number;
  quantity: number;
  amount_cents: number;
}

export interface ScaleCartResponse {
  weigh_lines: ScaleClaimLine[];
  piece_items: ScalePieceItem[];
  quote: ScaleClaimQuote;
}

export interface ScaleScanResponse {
  kind: 'weigh' | 'piece';
  line?: ScaleClaimLine;
  item?: ScalePieceItem;
}

export interface ScaleClaimsMineResponse {
  lines: ScaleClaimLine[];
  quote: ScaleClaimQuote;
}

export interface ScalePendingLine {
  id: string;
  transaction_id: string;
  plu: string;
  sku_code: string;
  variant_id: string;
  name: string;
  pricing_mode: 'piece' | 'weight';
  weight_grams: number | null;
  quantity: number | null;
  unit_price_cents: number;
  price_basis_grams: number;
  amount_cents: number;
  scale_total_cents: number;
  price_match: boolean;
  is_prepackaged: boolean;
  /** 预包装保鲜袋费（分），已并入 amount_cents，小票不单列 */
  bag_fee_cents: number;
  scan_action?: 'matched' | 'created';
  status: string;
  order_id: string | null;
  ticket_id: string | null;
  created_at: string;
  settled_at: string | null;
}

export interface ScalePendingLinesResponse {
  lines: ScalePendingLine[];
  total_cents: number | null;
}

/** 线上待确认收款订单（商城/小程序下单，人工确认收款，status=draft） */
export interface OnlineDraftOrder {
  id: string;
  customer_id: string | null;
  customer_name: string | null;
  customer_phone: string | null;
  status: string;
  grand_total_cents: number;
  weigh_status: string | null;
  shipping_method_code: string | null;
  confirmable: boolean;
  line_items: { product_title: string | null; quantity: number; line_total_cents: number }[];
  created_at: string;
}

export interface OnlineDraftOrdersResponse {
  orders: OnlineDraftOrder[];
  total_cents: number;
}

export interface ScalePendingSettleResponse {
  order_id: string;
  order_no: string | null;
  ticket_id: string;
  total_cents: number;
  payable_cents: number;
  discount_cents: number;
  payment_method: string;
  customer_id: string | null;
  lines: string[];
}

export interface ScaleMemberLookupResponse {
  found: boolean;
  customer_id?: string;
  name?: string | null;
  phone?: string | null;
  voucher_balance_cents?: number;
  cash_voucher_balance_cents?: number;
}

export interface TicketLine {
  id: string;
  variant_id: string;
  name: string;
  sku: string;
  weight_grams: number;
  unit_price_cents: number;
  price_basis_grams: number;
  amount_cents: number;
  pricing_mode: 'piece' | 'weight';
}

export interface SettleRequest {
  lines: {
    variant_id: string;
    weight_grams: number;
    unit_price_cents: number;
    price_basis_grams: number;
    amount_cents: number;
    pricing_mode: 'piece' | 'weight';
  }[];
  customer_id: string | null;
  customer_phone?: string | null;
  payment_method: 'cash' | 'wechat' | 'alipay';
  cash_received: number;
}

export interface SettleResponse {
  order_no: string;
  order_id?: string;
  ticket_id?: string;
  total_cents?: number;
  payable_cents?: number;
  discount_cents?: number;
  payment_method?: string;
  lines: Array<{
    name: string;
    quantity: number;
    amount_cents: number;
  }>;
}

export interface PickOrderLine {
  id: string;
  variant_id: string;
  name: string;
  sku: string;
  quantity: number;
  unit: string;
  price_cents: number;
  pricing_mode: 'piece' | 'weight';
  estimated_weight_grams?: number;
  actual_weight_grams?: number;
  estimated_amount_cents: number;
  actual_amount_cents?: number;
  diff_cents?: number;
  settled: boolean;
}

export interface PickOrder {
  id: string;
  order_no: string;
  customer_name: string;
  customer_phone: string;
  status: string;
  lines: PickOrderLine[];
  created_at: string;
}

export interface PickOrdersResponse {
  orders: PickOrder[];
}

export interface RecordPickWeightRequest {
  order_id: string;
  line_id: string;
  weight_grams: number;
  confirmed_variant_id: string;
}

export interface SkipPickLineRequest {
  order_id: string;
  line_id: string;
  reason: string;
}


// ── 注册抽奖（v2_lottery）──

export interface LotteryPrize {
  id: string;
  tier: number;
  name: string;
  kind: 'shopping_voucher' | 'physical';
  amount_cents: number;
  probability_bp: number;
  active: boolean;
  stock_remaining?: number | null;
}

export interface LotteryDraw {
  id: string;
  customer_id: string;
  prize_id: string;
  prize_tier?: number;
  prize_name?: string;
  prize_kind?: string;
  prize_amount_cents?: number;
  substituted_from_prize_id?: string | null;
  redemption_status: 'not_applicable' | 'pending' | 'redeemed';
  created_at: string;
  redeemed_at?: string | null;
  customer_email?: string;
  customer_phone?: string;
  customer_name?: string;
}

export interface LotteryCampaign {
  enabled: boolean;
  starts_at: string | null;
  ends_at: string | null;
  open_now?: boolean;
  recurring_enabled?: boolean;
  recurring_from?: string | null;
  recurring_open_today?: boolean;
}

export interface LotteryStatus {
  campaign: LotteryCampaign;
  chances_left: number;
  prizes: LotteryPrize[];
  draws: LotteryDraw[];
}

export interface LotteryAdminState {
  prizes: LotteryPrize[];
  config: LotteryCampaign;
}

export interface RegpackStatus {
  purchased: boolean;
  customer_id: string;
  pack_id?: string;
  price_cents?: number;
  payment_method?: string;
  rice_status?: 'pending' | 'claimed' | null;
  claimed_at?: string | null;
  /** v4：花生油（5 升）领取状态，与鲜米独立核销 */
  oil_status?: 'pending' | 'claimed' | null;
  oil_claimed_at?: string | null;
  created_at?: string | null;
  /** 仅售卖接口返回：本次发放的购物券金额（分） */
  voucher_cents?: number;
}

export interface StockLossRecord {
  id: string;
  batch_id: string;
  batch_no?: string | null;
  product_id: string;
  product_title?: string | null;
  sku_code?: string | null;
  variant_id?: string | null;
  location_id: string;
  quantity: number;
  category: string;
  category_label?: string;
  cost_price_cents: number | null;
  loss_value_cents: number | null;
  note?: string | null;
  operator_id?: string | null;
  created_at: string;
}

export interface StockLossListResponse {
  items: StockLossRecord[];
  summary: {
    record_count: number;
    total_qty: number;
    total_value_cents: number;
    valued_count: number;
  };
}

export interface ExpiryBoardItem {
  batch_id: string;
  batch_no: string;
  title: string;
  sku_code?: string | null;
  available_qty: number;
  expiration_time: string;
  days_remaining: number;
  bucket: string;
  bucket_label: string;
  current_price_cents: number;
  discount_label?: string | null;
  cost_price_cents: number | null;
  stock_value_cents: number | null;
}

export interface ExpiryBucketAgg {
  count: number;
  total_qty: number;
  total_value_cents: number;
  unvalued_count: number;
}

export interface ExpiryBoardResponse {
  now: string;
  bucket_labels: Record<string, string>;
  buckets: Record<string, ExpiryBucketAgg>;
  items: ExpiryBoardItem[];
}

export interface SoldoutItem {
  product_id: string;
  title: string | null;
  slug: string | null;
  soldout_date: string;
  operator_id: string | null;
  created_at: string | null;
}

export interface SoldoutListResponse {
  date: string;
  items: SoldoutItem[];
}

export interface PrepackGroup {
  sku_code: string;
  name: string;
  pricing_mode: string;
  packs: number;
  pending: number;
  settled: number;
  void: number;
  weight_grams: number;
  quantity: number;
  pending_amount_cents: number;
  settled_amount_cents: number;
  sell_through: number | null;
}

export interface PrepackBoardResponse {
  date: string;
  totals: {
    packs: number;
    pending: number;
    settled: number;
    void: number;
    pending_amount_cents: number;
    settled_amount_cents: number;
  };
  groups: PrepackGroup[];
  pending_lines: ScalePendingLine[];
}

export interface StocktakeSession {
  id: string;
  status: 'draft' | 'confirmed' | 'cancelled' | string;
  note?: string | null;
  operator_id?: string | null;
  created_at: string;
  confirmed_at?: string | null;
  confirmed_by?: string | null;
  line_count?: number;
  counted_count?: number;
}

export interface StocktakeCountLine {
  session_id: string;
  batch_id: string;
  batch_no?: string | null;
  product_id: string;
  product_title?: string | null;
  sku_code?: string | null;
  variant_id?: string | null;
  location_id: string;
  book_qty: number;
  reserved_qty: number;
  cost_price_cents: number | null;
  counted_qty: number | null;
  variance: number | null;
  variance_value_cents: number | null;
}

export interface StocktakeDetail extends StocktakeSession {
  items: StocktakeCountLine[];
  summary: {
    line_count: number;
    counted_count: number;
    total_variance_qty: number;
    total_variance_value_cents: number;
    valued_count: number;
  };
}

export interface StocktakeListResponse {
  items: StocktakeSession[];
}
export interface ScaleDeviceConfig {
  id: string;
  name: string;
  port_path: string;
  baud_rate: number;
  protocol: string;
  parser_config: Record<string, unknown> | string;
  stable_count: number;
  stable_threshold_g: number;
  tare_enabled: boolean;
  zero_enabled: boolean;
  bridge_enabled: boolean;
  bridge_ws_port: number | null;
  status: string;
  location_id: string | null;
  note: string;
  created_by: string;
  created_at: string;
  updated_at: string;
}

export interface ScaleStatusResponse {
  date: string;
  pending: {
    pending_total: number;
    today: { pending: number; settled: number; void: number };
    last_pending_at: string | null;
  };
  bridge_hint: {
    note: string;
    minutes_ago: number | null;
  };
  devices: ScaleDeviceConfig[];
  recognition?: {
    loaded: boolean;
    index_size: number | null;
  };
}

export interface OrderReceiptLine {
  title: string;
  sku_code: string | null;
  pricing_mode: string;
  quantity: number;
  weight_grams: number | null;
  price_basis_grams: number;
  unit_price_cents: number;
  unit_price_per_jin_cents: number;
  line_total_cents: number;
}

export interface OrderReceiptPayment {
  method: string;
  method_label: string;
  amount_due_cents: number;
  amount_received_cents: number;
  change_cents: number;
}

/** 结算小票（GET /admin/orders/{id}/receipt，落库渲染、可补打）。 */
export interface OrderReceipt {
  order_id: string;
  order_no: string | null;
  channel: string | null;
  status: string;
  store_name: string;
  created_at: string;
  settled_at: string | null;
  cashier_id: string | null;
  customer_phone_masked: string | null;
  lines: OrderReceiptLine[];
  subtotal_cents: number;
  member_discount_cents: number;
  voucher_redeemed_cents: number;
  cash_voucher_redeemed_cents: number;
  discount_cents: number;
  discount_kind: string | null;
  grand_total_cents: number;
  payment: OrderReceiptPayment | null;
}
