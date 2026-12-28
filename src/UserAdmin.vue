<script setup>
import { formatDateTime } from './dateTime.js'
import { onMounted, ref } from 'vue'
import { request, roles, submit, viewer } from './session.js'

const accounts = ref([])
const draft = ref(null)
const saving = ref(false)
const error = ref('')
const feedback = ref('')
const changes = ref([])

async function reload() {
  try {
    const [users, audit] = await Promise.all([
      request('/users'), request('/batches/' + viewer.value.batch_id + '/audit-logs?resource_type=account&page_size=10'),
    ])
    accounts.value = users.items
    changes.value = audit.items
  } catch (err) { error.value = err.message }
}

function edit(account) {
  feedback.value = error.value = ''
  draft.value = account ? { ...account } : {
    username: '', display_name: '', password: '', role: 'agent', system_access: false, active: true,
  }
}

async function save() {
  if (saving.value) return
  saving.value = true
  error.value = ''
  const { account_id, role, system_access, active } = draft.value
  const access = { role, system_access: role === 'manager' && system_access, active }
  try {
    if (account_id) await submit('/users/' + account_id, access, 'PATCH')
    else await submit('/users', { ...draft.value, ...access })
    feedback.value = account_id ? '权限已更新，该账号需要重新登录。' : '账号已创建。'
    draft.value = null
    await reload()
  } catch (err) {
    error.value = err.status === 422 ? '请检查用户名、显示名称和密码长度。' : err.message
  } finally { saving.value = false }
}
const names = { account_created: '创建账号', account_updated: '变更账号权限或状态', password_changed: '修改密码' }
onMounted(reload)
</script>

<template>
  <section class="panel module-card">
    <header class="panel-header"><div><h2>工作台账号</h2><span class="subtle-text">管理本批次的业务角色和账号状态</span></div>
      <button class="button button-primary" @click="edit()">＋ 创建账号</button>
    </header>
    <p v-if="feedback" role="status">{{ feedback }}</p>
    <p v-if="error && !draft" class="form-error" role="alert">{{ error }}</p>
    <div class="directory">
      <table>
        <thead><tr><th>姓名 / 用户名</th><th>业务角色</th><th>系统管理</th><th>上次登录</th><th>状态</th><th>操作</th></tr></thead>
        <tbody>
          <tr v-for="row in accounts" :key="row.account_id">
            <td><strong>{{ row.display_name }}</strong><small>{{ row.username }}</small></td>
            <td>{{ roles[row.role] }}</td><td>{{ row.system_access ? '已授权' : '—' }}</td>
            <td>{{ row.last_login_at ? formatDateTime(row.last_login_at) : '从未登录' }}</td>
            <td><span class="status-chip" :class="row.active ? 'success' : 'warning'">{{ row.active ? '已启用' : '已停用' }}</span></td>
            <td><span v-if="row.account_id === viewer.account_id">本人</span><button v-else class="button button-secondary" @click="edit(row)">编辑权限</button></td>
          </tr>
        </tbody>
      </table>
    </div>
  </section>
  <section class="panel module-card">
    <header class="panel-header"><h2>最近的账号操作</h2></header>
    <p v-if="!changes.length" class="subtle-text">暂无操作记录</p>
    <div v-for="entry in changes" :key="entry.audit_id" class="module-row">
      <span>{{ formatDateTime(entry.created_at) }}</span>
      <span>{{ accounts.find(a => a.user_id === entry.actor_id)?.display_name || entry.actor_id }} · {{ names[entry.action_type] }}</span>
      <span>{{ accounts.find(a => a.account_id === entry.resource_id)?.username }}</span>
    </div>
  </section>
  <div v-if="draft" class="modal-backdrop open">
    <form class="modal auth-form" role="dialog" aria-modal="true" @submit.prevent="save">
      <header class="modal-header"><h2>{{ draft.account_id ? '编辑权限 · ' + draft.display_name : '创建账号' }}</h2>
        <button type="button" class="icon-button" :disabled="saving" @click="draft = null">×</button>
      </header>
      <div class="modal-body">
        <template v-if="!draft.account_id">
          <label>用户名<input v-model.trim="draft.username" placeholder="3 至 64 位字母、数字、点、下划线或短横线" pattern="[a-zA-Z0-9_.\-]{3,64}" autocomplete="off" required /></label>
          <label>显示名称<input v-model.trim="draft.display_name" maxlength="50" required /></label>
          <label>初始密码<input v-model="draft.password" type="password" autocomplete="new-password" minlength="12" maxlength="128" placeholder="12 至 128 个字符" required /></label>
        </template>
        <label>业务角色<select v-model="draft.role" @change="draft.system_access = false">
          <option v-for="(name, role) in roles" :key="role" :value="role">{{ name }}</option>
        </select></label>
        <label v-if="draft.role === 'manager'" class="check"><input v-model="draft.system_access" type="checkbox" />授予系统管理权限，可管理其他账号</label>
        <label class="check"><input v-model="draft.active" type="checkbox" />启用账号</label>
        <small v-if="draft.account_id">保存后该账号的所有登录会话将失效。</small>
        <p v-if="error" class="form-error" role="alert">{{ error }}</p>
      </div>
      <footer class="modal-footer"><button type="button" class="button button-secondary" :disabled="saving" @click="draft = null">取消</button>
        <button class="button button-primary" :disabled="saving">{{ saving ? '正在保存…' : '保存' }}</button>
      </footer>
    </form>
  </div>
</template>

<style scoped>
.directory { overflow-x:auto }
table { width:100%; text-align:left; border-collapse:collapse; white-space:nowrap }
th,td { padding:14px 10px; font-size:13px; border-bottom:1px solid var(--line) }
th { font-weight:500; color:#627481; background:#f6f8fa }
small { display:block; color:#617181; margin-top:4px }
.module-row { padding:14px 0; font-size:12px; display:flex; gap:20px }
</style>
