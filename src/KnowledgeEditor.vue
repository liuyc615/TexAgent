<script setup>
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
const error = ref('')
const busy = ref(false)
const reason = ref('')
const prepared = ref(null)
const approvedFields = ref(Object.keys(original.facts || {}))
const names = { composition: '成分', weight_gsm: '克重', width_cm: '门幅', abrasion_cycles: '耐磨次数' }
const base = '/batches/' + props.batchId + '/knowledge/documents'
const versions = base + '/' + encodeURIComponent(original.id) + '/versions'
const version = versions + '/' + original.version
const titles = { create: '创建知识草稿', edit: '编辑知识草稿', revise: '创建新版草稿', publish: '审核发布', disable: '停用版本' }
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
  const revision = { expected_row_version: original.row_version }
  try {
    if (props.mode === 'publish') {
      if (!prepared.value) {
        prepared.value = await write(version + ':prepare', { ...revision, visibility: form.visibility, approved_fields: approvedFields.value })
        emit('saved', false)
        return
      }
      const { row_version, prepared_hash, expected_published_version } = prepared.value
      await write(version + ':publish', { expected_row_version: row_version, prepared_hash,
        expected_published_version, reason: reason.value.trim() })
    } else if (props.mode === 'disable') {
      await write(version + ':disable', { ...revision, reason: reason.value.trim() })
    } else {
      const data = { ...form, product_id: form.product_id.trim() || null, color_code: form.color_code.trim() || null,
        valid_from: form.valid_from || null, valid_to: form.valid_to || null }
      if (props.mode === 'create') await write(base, data)
      if (props.mode === 'edit') await write(version, { ...data, ...revision }, 'PATCH')
      if (props.mode === 'revise') await write(versions, { ...data, ...revision, base_version: original.version })
    }
    emit('saved', true)
  } catch (e) { error.value = e.message }
  finally { busy.value = false }
}
</script>
<template>
  <div class="modal-backdrop">
    <form class="modal kb-edit" role="dialog" aria-modal="true" @submit.prevent="submit">
      <header class="modal-header"><h2>{{ titles[mode] }}</h2><button type="button" class="icon-button" aria-label="关闭" :disabled="busy" @click="emit('close')">×</button></header>
      <div class="modal-body">
        <p v-if="original.id">{{ original.id }} · 第 {{ original.version }} 版 · 修订号 {{ original.row_version }}</p>
        <template v-if="mode === 'publish' || mode === 'disable'">
          <strong>{{ original.title }}</strong>
          <p>{{ original.product_id || '通用' }} · {{ original.color_code || '不限色号' }} · {{ original.valid_from }} 至 {{ original.valid_to || '长期' }}</p>
          <blockquote>{{ original.body }}</blockquote>
          <label v-if="mode === 'publish' && original.imported">发布范围<select v-model="form.visibility" :disabled="!!prepared"><option value="public">公开</option><option value="internal">内部</option></select></label>
          <p v-else>{{ form.visibility === 'internal' ? '仅内部参考' : '对客公开' }}</p>
          <fieldset v-if="mode === 'publish' && original.trust_level !== 'reference' && Object.keys(original.proposed_facts || {}).length">
            <legend>逐项核准规格 · 未选字段不能用于规格结论</legend>
            <label v-for="(fact, field) in original.proposed_facts" :key="field" class="fact">
              <input v-model="approvedFields" type="checkbox" :value="field" :disabled="!!prepared" />
              {{ names[field] }} · {{ fact.quote }}（原文 {{ fact.span.join('–') }}）
            </label>
          </fieldset>
          <p v-if="prepared">{{ prepared.index_profile }} 索引就绪 · {{ prepared.chunk_count }} 段 · {{ prepared.expected_published_version ? '将替换第 ' + prepared.expected_published_version + ' 版' : '当前无在用版本' }}</p>
          <label v-if="prepared || mode === 'disable'">{{ prepared ? '审核说明' : '停用原因' }}<textarea v-model="reason" required maxlength="500" rows="2" /></label>
        </template>
        <template v-else>
          <label>标题<input v-model.trim="form.title" required maxlength="180"></label>
          <div class="pair">
            <label>分类<input v-model.trim="form.category" required maxlength="50"></label>
            <label>可信等级<select v-model="form.trust_level"><option value="guidance">流程指导</option><option value="reference">内部参考</option><option value="authoritative">权威资料</option></select></label>
            <label>适用型号<input v-model="form.product_id" placeholder="留空表示通用"></label>
            <label>适用色号<input v-model="form.color_code" placeholder="留空不限"></label>
            <label>生效时间（含时区）<input v-model="form.valid_from" placeholder="默认批次时钟"></label>
            <label>失效时间（含时区）<input v-model="form.valid_to" placeholder="留空长期有效"></label>
          </div>
          <label>可见范围<select v-model="form.visibility"><option value="internal">内部</option><option value="public">对客公开</option></select></label>
          <label v-if="form.visibility === 'internal'"><input type="checkbox" v-model="form.allowed_roles" value="agent" /> 允许客服查阅（管理层始终可查阅）</label>
          <label>正文<textarea v-model="form.body" rows="6" required maxlength="30000" /></label>
          <small>保存后进入草稿。审核发布前，原版本继续生效。</small>
        </template>
        <p role="alert" v-if="error">{{ error }}</p>
      </div>
      <footer class="modal-footer"><button class="button button-secondary" type="button" :disabled="busy" @click="emit('close')">取消</button>
        <button class="button button-primary" :disabled="busy">{{ busy ? '处理中…' : mode === 'publish' ? prepared ? '确认发布' : '校验并准备索引' : mode === 'disable' ? '确认停用' : '保存草稿' }}</button>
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
