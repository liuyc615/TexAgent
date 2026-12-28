<script setup>
import { timeZone } from './dateTime.js'
import { reactive, ref } from 'vue'
import { request } from './session.js'

const props = defineProps(['batchId', 'clock', 'source', 'mode'])
const emit = defineEmits(['close', 'saved'])
const original = props.source || {}
const form = reactive({
  title: original.title || '', category: original.category || 'general', body: original.body || '',
  visibility: original.visibility || 'internal', trust_level: original.trust_level || 'guidance',
  product_id: original.product_id || '', color_code: original.color_code || '',
  valid_from: original.valid_from || props.clock, valid_to: original.valid_to || '',
  allowed_roles: original.allowed_roles || ['agent', 'manager'],
})
const tagsText = ref((original.tags || []).join(', '))
const error = ref('')
const busy = ref(false)
const base = '/batches/' + props.batchId + '/knowledge/documents'
const version = base + '/' + encodeURIComponent(original.document_id) + '/versions/' + original.version
const titles = { create: '创建知识文档', edit: '编辑知识文档' }
let previous = ''
let actionId
async function write(url, data, method = 'POST') {
  const payload = JSON.stringify([url, data])
  if (previous !== payload) { actionId = crypto.randomUUID(); previous = payload }
  return request(url, { method, headers: { 'Idempotency-Key': actionId },
    body: JSON.stringify({ action_id: actionId, ...data }) })
}
async function submit() {
  if (busy.value) return
  busy.value = true
  error.value = ''
  try {
      const data = { ...form, tags: [...new Set(tagsText.value.split(/[,，]/).map(tag => tag.trim()).filter(Boolean))], product_id: form.product_id.trim() || null, color_code: form.color_code.trim() || null,
        valid_from: form.valid_from || null, valid_to: form.valid_to || null }
      if (props.mode === 'create') await write(base, data)
      if (props.mode === 'edit') await write(version, { ...data, expected_row_version: original.row_version }, 'PATCH')
    emit('saved')
  } catch (e) { error.value = e.message }
  finally { busy.value = false }
}
</script>
<template>
  <div class="modal-backdrop">
    <form class="modal kb-edit" role="dialog" aria-modal="true" @submit.prevent="submit">
      <header class="modal-header"><h2>{{ titles[mode] }}</h2><button type="button" class="icon-button" aria-label="关闭" :disabled="busy" @click="emit('close')">×</button></header>
      <div class="modal-body">
          <label>标题<input v-model.trim="form.title" required maxlength="180"></label>
          <div class="pair">
            <label>分类<input v-model.trim="form.category" required maxlength="50"></label>
            <label>可信等级<select v-model="form.trust_level"><option value="guidance">流程指导</option><option value="reference">内部参考</option><option value="authoritative">权威资料</option></select></label>
            <label>适用型号<input v-model="form.product_id" placeholder="留空表示通用"></label>
            <label>适用色号<input v-model="form.color_code" placeholder="留空不限"></label>
            <label>生效时间（默认 {{ timeZone }}）<input v-model="form.valid_from" placeholder="默认批次时钟"></label>
            <label>失效时间（默认 {{ timeZone }}）<input v-model="form.valid_to" placeholder="留空长期有效"></label>
          </div>
          <label>可见范围<select v-model="form.visibility"><option value="internal">内部</option><option value="public">对客公开</option></select></label>
          <label>标签<input v-model="tagsText" placeholder="例如：产品规格, 维护说明" maxlength="200" /><small>使用逗号分隔多个标签</small></label>
          <label v-if="form.visibility === 'internal'"><input type="checkbox" v-model="form.allowed_roles" value="agent" /> 允许客服查阅（管理层始终可查阅）</label>
          <label>正文<textarea v-model="form.body" rows="6" required maxlength="30000" /></label>
          <small>保存后立即更新知识文档。请确认可见范围。</small>
        <p role="alert" v-if="error">{{ error }}</p>
      </div>
      <footer class="modal-footer"><button class="button button-secondary" type="button" :disabled="busy" @click="emit('close')">取消</button>
        <button class="button button-primary" :disabled="busy">{{ busy ? '处理中…' : mode === 'edit' ? '保存修改' : '创建并启用' }}</button>
      </footer>
    </form>
  </div>
</template>
<style scoped>
.modal-backdrop { position:fixed; inset:0; z-index:90; display:grid; place-items:center; background:#172e4977 }
.kb-edit { width:min(640px,94vw); max-height:92vh; display:flex; flex-direction:column; background:white; border-radius:14px }
.modal-body { display:grid; gap:10px; overflow:auto; font-size:14px }
.pair { display:grid; grid-template-columns:repeat(auto-fit,minmax(200px,1fr)); gap:10px }
label { display:grid; gap:5px; font-size:13px; color:#43566e }
input,select,textarea { border:1px solid #c9d5df; border-radius:7px; padding:8px; min-width:0; font:inherit }
.fact { display:flex; align-items:center; gap:6px; margin:6px 0 }
input[type=checkbox] { justify-self:start }
blockquote { margin:0; white-space:pre-wrap; max-height:32vh; overflow:auto; overflow-wrap:anywhere }
[role=alert] { color:#9b4120 }
</style>
