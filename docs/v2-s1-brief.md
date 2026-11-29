# S1 任务简报：v2 奖励地基（毛利率分档 + 代金券账本）

仓库：本 worktree（/data/soffy/wt/hemal-v2，分支 feat/v2-yuanzhu，基线=线上 commit 9ed6704）。
背景规则（已定版，不要改口径）：小宋菜园会员/园主规则 v2——返券按商品档案毛利率分档：
毛利率 <5% 返 0；5%–不足10% 返 1%；10%–不足15% 返 3%；≥15% 返 8%。
园主推广收益发「代金券」（1 元抵 1 元、无门槛、12 个月有效），与现有购物券（app/cangzhu.py 的 voucher_ledger）是两种券，必须独立账本、独立余额列，绝不复用 voucher_balance_cents 或 system_balance。

## 只做以下内容（不要碰 checkout、storefront、cangzhu.py 的现有逻辑）

新建 `app/v2_rewards.py`：
1. 纯函数（用 Decimal、ROUND_HALF_UP，与 cangzhu._round_cents 同口径）：
   - `margin_rate(price_cents, cost_cents) -> Decimal | None`：cost 为 None 或 price<=0 返回 None；否则 (price-cost)/price。
   - `tier_rate(margin: Decimal | None) -> Decimal`：None→0；<0.05→0；<0.10→Decimal("0.01")；<0.15→Decimal("0.03")；否则 Decimal("0.08")。
   - `line_reward_cents(line_net_cents, price_cents, cost_cents) -> int`：line_net × tier_rate(margin_rate(...))，四舍五入到分。
2. 幂等 DDL 与 `ensure_v2_schema(pool)`（仿 ensure_cangzhu_schema 写法）：
   - `ALTER TABLE product ADD COLUMN IF NOT EXISTS cost_price_cents INT;`
   - `ALTER TABLE customer ADD COLUMN IF NOT EXISTS cash_voucher_balance_cents INT NOT NULL DEFAULT 0;`
   - 新表 `cash_voucher_ledger`：列与 voucher_ledger 对齐（id UUID PK、customer_id、kind IN ('accrual','reversal','redemption')、status IN ('held','posted','released','frozen','void')、order_id、ref_id、amount_cents、base_cents、balance_after_cents、idempotency_key UNIQUE、metadata JSONB、created_at、updated_at），另加 `expires_at TIMESTAMZ`（accrual 行必填，发放时 +12 个月）。
   - 索引仿 voucher_ledger（customer、order）。
3. 账本函数（与 voucher_ledger 同事务模式：插入行同时维护 customer.cash_voucher_balance_cents 并回填 balance_after_cents；幂等键冲突时不重复记账、返回已记账结果）：
   - `accrue_cash_voucher(conn, *, customer_id, order_id, amount_cents, base_cents, idempotency_key) -> dict`（status=posted，expires_at=+12 月）
   - `reverse_cash_voucher(conn, *, customer_id, order_id, amount_cents, idempotency_key) -> dict`（kind=reversal，金额为负向冲回；余额可为负，与试点口径一致）
   - `get_cash_voucher_balance(conn, customer_id) -> int`

新建 `tests/test_v2_rewards.py`：
- 覆盖档位边界：毛利率 4.99%→0、5%→1%、9.99%→1%、10%→3%、14.99%→3%、15%→8%、cost=None→0、price=0→0。
- line_reward_cents 的舍入用例至少 3 个（手算期望值写死在测试里）。
- DDL 字符串包含上述表/列名断言。

## 验收
- `python -m pytest tests/test_v2_rewards.py tests/test_cangzhu.py -q` 全绿。
- 不修改任何现有文件（除新建两文件外 git status 应干净）。
- 完成后在日志里输出：改动文件清单 + 测试结果摘要。
