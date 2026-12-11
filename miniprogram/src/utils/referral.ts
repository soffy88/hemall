// 推荐码（园主专属码）客户端接线
// 扫小程序码进来：启动参数 query.scene 即推荐码（如 HMXMML4P），
// 先存本地待绑，登录（静默/微信一键/手机号）时带 referral_code 给后端；
// 后端只在新建账号时 bind_referral，老用户/已绑定直接忽略，重复带码无副作用。
// 手机号账号是主身份：待绑码保留到手机号登录成功才清除，
// 避免静默登录先绑了 openid 占位账号、手机号主账号反而没绑上。

import { REFERRAL_CODE_KEY } from '../config'

// 待绑推荐码有效期：扫码后 30 天内完成登录绑定都算数
const PENDING_TTL_MS = 30 * 24 * 60 * 60 * 1000

// 推荐码格式与后端一致：HM + 6 位大写字母/数字，共 8 位
export function isValidReferralCode(code: string): boolean {
    return /^HM[A-Z0-9]{6}$/.test(code)
}

// 规范化用户输入/场景参数：去空白、转大写；格式不对返回空串
export function normalizeReferralCode(raw: unknown): string {
    if (typeof raw !== 'string') return ''
    const code = raw.trim().toUpperCase()
    return isValidReferralCode(code) ? code : ''
}

// 解析 scene 参数：支持裸码「HMXMML4P」，也兼容「referral_code=HMXMML4P」
// 这类键值串（生成小程序码时 scene 写法变化也不用改客户端）。
export function parseReferralScene(scene: unknown): string {
    if (typeof scene !== 'string' || !scene) return ''
    let decoded = scene
    try {
        decoded = decodeURIComponent(scene)
    } catch {
        // 已是明文或含非法转义时按原样解析
    }
    const bare = normalizeReferralCode(decoded)
    if (bare) return bare
    for (const pair of decoded.split('&')) {
        const eq = pair.indexOf('=')
        if (eq <= 0) continue
        const key = pair.slice(0, eq).trim().toLowerCase()
        if (key === 'referral_code' || key === 'referralcode' || key === 'code' || key === 'r') {
            const code = normalizeReferralCode(pair.slice(eq + 1))
            if (code) return code
        }
    }
    return ''
}

// 从启动/切前台参数里提取推荐码：
// 微信扫码进小程序时 scene 字符串在 query.scene（options.scene 是数字场景值）；
// 也兼容 query.referral_code / referralCode 直传。
export function extractReferralFromLaunch(options: any): string {
    if (!options || typeof options !== 'object') return ''
    const query = options.query && typeof options.query === 'object' ? options.query : {}
    return (
        parseReferralScene(query.scene) ||
        normalizeReferralCode(query.referral_code) ||
        normalizeReferralCode(query.referralCode) ||
        parseReferralScene(options.scene)
    )
}

interface PendingReferral {
    code: string
    saved_at: number
}

export function savePendingReferralCode(code: string): void {
    const normalized = normalizeReferralCode(code)
    if (!normalized) return
    const pending: PendingReferral = { code: normalized, saved_at: Date.now() }
    uni.setStorageSync(REFERRAL_CODE_KEY, pending)
}

// 读取待绑推荐码：过期或格式不对则清除并返回空串
export function getPendingReferralCode(): string {
    const pending = uni.getStorageSync(REFERRAL_CODE_KEY) as PendingReferral | string | null
    if (!pending) return ''
    // 兼容只存了裸码字符串的旧写法
    if (typeof pending === 'string') return normalizeReferralCode(pending)
    const code = normalizeReferralCode(pending.code)
    if (!code || !pending.saved_at || Date.now() - pending.saved_at > PENDING_TTL_MS) {
        clearPendingReferralCode()
        return ''
    }
    return code
}

export function clearPendingReferralCode(): void {
    uni.removeStorageSync(REFERRAL_CODE_KEY)
}

// 启动/切前台时捕获推荐码并存本地（最新一次扫码为准）；返回捕获到的码
export function captureReferralFromLaunch(options: any): string {
    const code = extractReferralFromLaunch(options)
    if (code) savePendingReferralCode(code)
    return code
}
