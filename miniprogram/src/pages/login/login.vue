<script setup lang="ts">
import { ref, onMounted } from 'vue'
import { authApi } from '@/utils/api'
import { wxLogin, saveToken } from '@/utils/request'
import {
    clearPendingReferralCode,
    getPendingReferralCode,
    normalizeReferralCode,
    parseReferralScene,
    savePendingReferralCode,
} from '@/utils/referral'

const loading = ref(false)
const agreeing = ref(true)
const redirectUrl = ref('')
const phoneLoginLoading = ref(false)
// 推荐码（选填）：扫园主码进来的启动时已存本地，这里预填；也可手填
const referralCodeInput = ref('')

// 取本次登录要带的推荐码：手填优先，其次本地待绑码。
// 手填了但格式不对返回 null（调用方中止登录并提示，可清空后重试）。
function resolveReferralForLogin(): string | null {
    const raw = referralCodeInput.value.trim()
    if (!raw) return getPendingReferralCode()
    const code = normalizeReferralCode(raw)
    if (!code) {
        uni.showToast({ title: '推荐码格式不对（HM开头共8位），可清空后登录', icon: 'none' })
        return null
    }
    return code
}

async function handleWeChatLogin() {
    if (!agreeing.value) {
        uni.showToast({ title: '请先阅读并同意用户协议和隐私政策', icon: 'none' })
        return
    }

    const referralCode = resolveReferralForLogin()
    if (referralCode === null) return

    loading.value = true
    try {
        const { code } = await wxLogin()
        const res = await authApi.wechatLogin(code, referralCode || undefined)
        saveToken(res)
        if (referralCode) savePendingReferralCode(referralCode)
        uni.showToast({ title: '登录成功', icon: 'success' })

        // 跳转回原页面或首页
        setTimeout(() => {
            if (redirectUrl.value) {
                uni.redirectTo({ url: redirectUrl.value })
            } else {
                uni.switchTab({ url: '/pages/index/index' })
            }
        }, 500)
    } catch (e: any) {
        uni.showToast({ title: e.message || '登录失败', icon: 'none' })
    } finally {
        loading.value = false
    }
}

// 手机号登录处理：通过 button open-type="getPhoneNumber" 触发
async function onGetPhoneNumber(e: any) {
    if (!agreeing.value) {
        uni.showToast({ title: '请先阅读并同意用户协议和隐私政策', icon: 'none' })
        return
    }

    const detail = e.detail
    if (detail.errMsg !== 'getPhoneNumber:ok') {
        uni.showToast({ title: detail.errMsg || '获取手机号失败', icon: 'none' })
        return
    }

    const referralCode = resolveReferralForLogin()
    if (referralCode === null) return

    phoneLoginLoading.value = true
    try {
        const phoneCode = detail.code
        const res = await authApi.wechatPhoneLogin(phoneCode, referralCode || undefined)
        saveToken(res)
        clearPendingReferralCode()
        uni.showToast({ title: '登录成功', icon: 'success' })

        setTimeout(() => {
            if (redirectUrl.value) {
                uni.redirectTo({ url: redirectUrl.value })
            } else {
                uni.switchTab({ url: '/pages/index/index' })
            }
        }, 500)
    } catch (err: any) {
        uni.showToast({ title: err.message || '手机号登录失败', icon: 'none' })
    } finally {
        phoneLoginLoading.value = false
    }
}

function goAgreement(type: 'user' | 'privacy') {
    uni.showModal({
        title: type === 'user' ? '用户协议' : '隐私政策',
        content: '这里是' + (type === 'user' ? '用户协议' : '隐私政策') + '的详细内容...',
        showCancel: false
    })
}

onMounted(() => {
    // 预填推荐码：本地待绑码（扫园主码进来时已存）优先
    referralCodeInput.value = getPendingReferralCode()

    // 获取重定向参数；页面直达带 scene/推荐码时也认（并存本地待绑）
    const pages = getCurrentPages()
    if (pages.length > 0) {
        const options = pages[pages.length - 1].$page?.options || {}
        if (options.redirect) {
            redirectUrl.value = '/' + decodeURIComponent(options.redirect)
        }
        const fromPage =
            parseReferralScene(options.scene) ||
            normalizeReferralCode(options.referral_code) ||
            normalizeReferralCode(options.referralCode)
        if (fromPage) {
            referralCodeInput.value = fromPage
            savePendingReferralCode(fromPage)
        }
    }
})
</script>

<template>
    <view class="page">
        <view class="login-container">
            <!-- Logo -->
            <view class="logo-section">
                <image class="logo" src="/static/logo.png" mode="aspectFit" />
                <text class="brand-name">小宋菜园</text>
                <text class="brand-slogan">新鲜到家，品质生活</text>
            </view>

            <!-- 推荐码（选填）：扫园主码已自动填好，没有可不填 -->
            <view class="referral-row">
                <text class="referral-label">推荐码（选填）</text>
                <input
                    class="referral-input"
                    v-model="referralCodeInput"
                    placeholder="如 HMXXXXXX，没有可不填"
                    maxlength="8"
                    confirm-type="done"
                />
                <text class="referral-hint">填园主推荐码，注册即绑定推荐关系</text>
            </view>

            <!-- 微信登录按钮 -->
            <button class="btn-wechat" @tap="handleWeChatLogin" :disabled="loading" open-type="getUserInfo" lang="zh_CN">
                <view class="btn-content" v-if="!loading">
                    <image class="wechat-icon" src="/static/icons/wechat.png" mode="aspectFit" />
                    <text>微信一键登录</text>
                </view>
                <view class="btn-content" v-else>
                    <uni-loading-icon size="20" color="#FFFFFF" />
                    <text>登录中...</text>
                </view>
            </button>

            <!-- 协议勾选 -->
            <view class="agreement-row">
                <checkbox class="agreement-checkbox" :checked="agreeing" @change="agreeing = $event.detail.value" />
                <view class="agreement-text">
                    我已阅读并同意
                    <text class="agreement-link" @tap="goAgreement('user')">《用户协议》</text>
                    和
                    <text class="agreement-link" @tap="goAgreement('privacy')">《隐私政策》</text>
                </view>
            </view>

            <!-- 其他登录方式 -->
            <view class="divider-row">
                <view class="divider-line" />
                <text class="divider-text">其他方式登录</text>
                <view class="divider-line" />
            </view>

            <view class="other-login">
                <button class="btn-phone" @getphonenumber="onGetPhoneNumber" :disabled="phoneLoginLoading" open-type="getPhoneNumber" lang="zh_CN">
                    <view class="btn-content" v-if="!phoneLoginLoading">
                        <text class="phone-icon">📱</text>
                        <text>手机号一键登录</text>
                    </view>
                    <view class="btn-content" v-else>
                        <uni-loading-icon size="20" color="#616161" />
                        <text>登录中...</text>
                    </view>
                </button>
            </view>

            <!-- 版本信息 -->
            <text class="version">版本 1.0.0</text>
        </view>
    </view>
</template>

<style scoped>
.page {
    background: #F5F5F5;
    height: 100vh;
    display: flex;
    align-items: center;
    justify-content: center;
    padding: 24px;
}

.login-container {
    width: 100%;
    max-width: 360px;
}

.logo-section {
    text-align: center;
    margin-bottom: 48px;
}

.logo {
    width: 100px;
    height: 100px;
    border-radius: 20px;
    margin-bottom: 16px;
}

.brand-name {
    display: block;
    font-size: 28px;
    font-weight: 700;
    color: #1A1A1A;
    margin-bottom: 8px;
}

.brand-slogan {
    font-size: 14px;
    color: #9E9E9E;
}

.referral-row {
    margin-bottom: 20px;
}

.referral-label {
    display: block;
    font-size: 13px;
    color: #616161;
    margin-bottom: 8px;
}

.referral-input {
    width: 100%;
    height: 48px;
    padding: 0 16px;
    border: 1px solid #E0E0E0;
    border-radius: 12px;
    background: #FFFFFF;
    font-size: 15px;
    color: #1A1A1A;
    box-sizing: border-box;
}

.referral-hint {
    display: block;
    font-size: 12px;
    color: #9E9E9E;
    margin-top: 6px;
}

.btn-wechat {
    width: 100%;
    height: 52px;
    background: #07C160;
    border: none;
    border-radius: 12px;
    display: flex;
    align-items: center;
    justify-content: center;
    gap: 10px;
    margin-bottom: 20px;
}

.btn-wechat:disabled {
    background: #81D8A0;
}

.btn-content {
    display: flex;
    align-items: center;
    gap: 10px;
    color: #FFFFFF;
    font-size: 17px;
    font-weight: 600;
}

.wechat-icon {
    width: 24px;
    height: 24px;
}

.agreement-row {
    display: flex;
    align-items: flex-start;
    margin-bottom: 24px;
}

.agreement-checkbox {
    margin-top: 4px;
    margin-right: 8px;
}

.agreement-text {
    font-size: 12px;
    color: #9E9E9E;
    line-height: 1.5;
}

.agreement-link {
    color: #2E7D32;
}

.divider-row {
    display: flex;
    align-items: center;
    margin-bottom: 20px;
}

.divider-line {
    flex: 1;
    height: 1px;
    background: #E0E0E0;
}

.divider-text {
    padding: 0 16px;
    font-size: 13px;
    color: #9E9E9E;
}

.other-login {
    margin-bottom: 40px;
}

.btn-phone {
    width: 100%;
    height: 48px;
    background: #FFFFFF;
    border: 1px solid #E0E0E0;
    border-radius: 12px;
    display: flex;
    align-items: center;
    justify-content: center;
    gap: 10px;
    color: #616161;
    font-size: 15px;
}

.phone-icon {
    font-size: 18px;
}

.version {
    text-align: center;
    font-size: 12px;
    color: #9E9E9E;
}
</style>