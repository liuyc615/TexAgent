import { shallowRef } from 'vue'

const apiBase = import.meta.env?.VITE_API_BASE_URL || '/api/v1'
export const viewer = shallowRef(null)
export const roles = {
  agent: '客服人员', manager: '管理层', quality: '技术和质检', sales: '销售人员', planner: '生产计划',
}
export const pages = {
  overview: 'analytics:read', inbox: 'conversation:read', tickets: 'ticket:read',
  knowledge: 'knowledge:read', customers: 'conversation:read', analytics: 'analytics:read',
  ai: 'config:read', evaluations: 'config:read', users: 'user:manage', settings: 'ticket:read',
}
export const can = (permission) => viewer.value?.permissions.includes(permission) === true
export const home = () => viewer.value?.role === 'manager' ? 'analytics'
  : can('conversation:read') ? 'inbox' : 'tickets'
export function permittedPage(name) {
  if (!viewer.value) return name === 'login' ? true : { name: 'login', replace: true }
  if (name === 'login' || !can(pages[name])) return { name: home(), replace: true }
  return true
}

let timeout
const changes = typeof window !== 'undefined' && typeof BroadcastChannel === 'function' ? new BroadcastChannel('texagent-login') : null
if (changes) changes.onmessage = () => location.reload()

export function setSession(me, announce = false) {
  clearTimeout(timeout)
  viewer.value = me
  if (me) {
    timeout = setTimeout(() => expire(), Math.max(0, Date.parse(me.expires_at) - Date.now()))
  }
  if (announce) changes?.postMessage('changed')
}

function expire() {
  setSession(null)
  window.dispatchEvent(new Event('login-required'))
}

export async function request(path, options = {}) {
  const session = viewer.value
  const isMultipart = typeof FormData !== 'undefined' && options.body instanceof FormData
  const response = await fetch(apiBase + path, {
    ...options, credentials: 'same-origin', cache: 'no-store',
    headers: {
      ...(!isMultipart ? { 'Content-Type': 'application/json' } : {}), 'X-TexAgent': '1',
      ...(session ? { 'X-CSRF-Token': session.csrf_token } : {}),
      ...options.headers,
    },
  })
  const data = await response.json().catch(() => null)
  if (!response.ok || !data) {
    const error = new Error(data?.error?.message || '无法连接工作台服务，请检查后端是否已启动')
    error.status = response.status
    error.payload = data
    if (response.status === 401 && session && viewer.value === session) expire()
    if (response.status === 403) window.dispatchEvent(new CustomEvent('access-denied', { detail: error.message }))
    throw error
  }
  return data
}

export const submit = (path, data, method = 'POST') => request(path, { method, body: JSON.stringify(data) })
