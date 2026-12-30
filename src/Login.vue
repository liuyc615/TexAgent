<script setup>
import { computed, onMounted, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { home, request, roles, setSession, submit } from './session.js'

const router = useRouter()
const route = useRoute()
const username = ref('')
const password = ref('')
const demo = ref(false)
const recruiterDemo = ref(false)
// These values select the demo route. They are never used as account credentials.
const demoPreset = { username: 'demo:agent', password: 'demo-agent' }
const usingPreset = computed(() => (demo.value || recruiterDemo.value) &&
  username.value.trim() === demoPreset.username && password.value === demoPreset.password)
const loading = ref('')
const error = ref(route.query.expired ? '登录已过期，请重新登录。' : '')

onMounted(async () => {
  try {
    const options = await request('/auth/options')
    demo.value = options.demo_enabled
    recruiterDemo.value = options.recruiter_demo
    if ((demo.value || recruiterDemo.value) && !username.value && !password.value) {
      username.value = demoPreset.username
      password.value = demoPreset.password
    }
  } catch { error.value = '无法连接工作台，请检查后端服务后刷新。' }
})

function editUsername(event) {
  if (usingPreset.value && event.target.value !== demoPreset.username) password.value = ''
  username.value = event.target.value
}

async function login(role) {
  if (loading.value) return
  loading.value = role || 'account'
  error.value = ''
  try {
    const me = role
      ? await submit('/auth/demo', { role })
      : await submit('/auth/login', { username: username.value.trim(), password: password.value })
    setSession(me, true)
    await router.replace({ name: home() })
  } catch (err) {
    error.value = err.message
    if (!usingPreset.value) password.value = ''
  } finally { loading.value = '' }
}
</script>

<template>
  <main class="sign-in">
    <aside class="brand-panel">
      <div class="brand-lockup"><div class="brand-mark"><span></span><span></span><span></span></div>
        <div><div class="brand-name">TexAgent</div><div class="brand-subtitle">AI SERVICE WORKBENCH</div></div>
      </div>
      <div class="brand-intro">
        <div class="brand-kicker">TEXTILE CUSTOMER SERVICE</div>
        <h1>纺织智能客服工作台</h1>
        <p>在同一处处理客户咨询、查阅面料资料，跟进每一张工单。</p>
      </div>
      <svg class="weave" viewBox="0 0 660 430" aria-hidden="true" preserveAspectRatio="xMidYMid slice">
        <defs>
          <linearGradient id="thread"><stop stop-color="#88d2c5"/><stop offset=".65" stop-color="#468486"/><stop offset="1" stop-color="#a1dbd1"/></linearGradient>
          <linearGradient id="warp"><stop stop-color="#ae5635"/><stop offset=".55" stop-color="#ffb978"/><stop offset="1" stop-color="#d97545"/></linearGradient>
        </defs>
        <g fill="none" stroke="url(#thread)" stroke-width="1.4">
          <path v-for="i in 82" :key="i" :d="'M-20 '+(60+i*3.6)+' C 220 '+(410+i*1.6)+' 390 '+(390-i*3.8)+' 710 '+(30+i*3.4)" />
        </g>
        <g fill="none" stroke="url(#warp)" stroke-width="1.5">
          <path v-for="i in 49" :key="i" :d="'M-20 '+(315+i*3.5)+' C 275 '+(60+i*1.8)+' 440 '+(170+i*5.2)+' 690 '+(395+i*2.1)" />
        </g>
      </svg>
    </aside>
    <section class="login-side">
      <div class="login-content">
        <h2>登录工作台</h2>
        <p>{{ usingPreset ? '已填入演示客服账号，点击登录即可体验。' : '使用管理员为你创建的账号登录' }}</p>
        <form class="auth-form" @submit.prevent="login(usingPreset ? 'agent' : undefined)">
          <label>用户名<input :value="username" @input="editUsername" autocomplete="username" maxlength="64" placeholder="请输入用户名" required /></label>
          <label>密码<input v-model="password" type="password" autocomplete="current-password" maxlength="128" placeholder="请输入密码" required /></label>
          <p v-if="error" class="form-error" role="alert">{{ error }}</p>
          <button class="button button-primary" :disabled="!!loading">{{ loading === 'account' ? '登录中…' : '登录' }}</button>
        </form>
        <div v-if="demo || recruiterDemo" class="demo-logins">
          <h3>快捷登录</h3>
          <p v-if="recruiterDemo">使用模拟数据体验不同角色。管理层可查看配置和评测，无法修改配置或调用付费模型。</p>
          <div class="demo-choices">
            <button v-for="(label, role) in roles" :key="role" :disabled="!!loading" @click="login(role)">
              <span>{{ loading === role ? '进入中…' : label }}</span><span aria-hidden="true">↗</span>
            </button>
          </div>
        </div>
      </div>
    </section>
  </main>
</template>

<style scoped>
.sign-in { min-height: 100vh; display: grid; grid-template-columns: 48% 1fr; background: white }
.brand-panel { position: relative; overflow:hidden; background:#172b34; padding: 7vh 5vw; color:white; display:flex; flex-direction:column }
.brand-lockup { padding:0 }
.brand-name { font-size:20px }
.brand-subtitle { color:#b2c4c8 }
.brand-intro { margin: clamp(62px,16vh,172px) 0 275px; position:relative; z-index:1 }
.brand-kicker { color:#99cabe; font: 11px monospace; letter-spacing:.16em }
h1 { margin:18px 0 14px; font-size:clamp(27px,3vw,50px); letter-spacing:.03em }
.brand-intro p { font-size:14px; line-height:1.9; margin:0; color:#c1d2d7 }
.weave { position:absolute; bottom:-3%; left:0; width:100%; height:48%; opacity:.88 }
.login-side { display:grid; place-items:center; padding:46px 28px }
.login-content { width:min(395px,100%) }
h2 { font-size:28px; margin:0 }
.login-content > p { color:#687886; font-size:14px; margin:10px 0 33px }
.auth-form .button { height:46px; font-size:15px; border-radius:7px; background:#ca5620 }
.auth-form .button:hover { background:#b54918 }
.demo-logins { border-top:1px solid var(--line); margin-top:34px; padding-top:24px }
.demo-logins p { margin:0 0 14px; color:#536678; font-size:13px; line-height:1.6 }
h3 { margin:0 0 14px; font-size:14px; font-weight:600 }
.demo-choices { display:grid; grid-template-columns:repeat(6,1fr); gap:9px }
.demo-choices button { display:flex; justify-content:space-between; align-items:center; background:white; color:#344957; border:1px solid #dbe2e6; border-radius:6px; padding:12px; grid-column:span 2; font-size:13px }
.demo-choices button:nth-child(-n+2) { grid-column:span 3 }
.demo-choices button:hover { background:#eff8f6; border-color:#86b9ad }
.demo-choices button span:last-child { color:#438679 }
small { display:block; color:#70818b; margin-top:16px; font-size:12px }
@media(max-width:780px) {
  .sign-in { display:block }
  .brand-panel { padding:24px 7vw }
  .brand-intro { margin:32px 0 0 }
  .brand-kicker,.brand-intro p { display:none }
  .weave { width:46%; left:auto; right:-12%; height:100%; opacity:.45 }
  h1 { font-size:23px; margin:0 }
  .login-side { padding:32px 6vw }
  .demo-choices button { padding:10px 6px; font-size:12px }
}
</style>
