<script setup>
import { computed, onMounted, ref, watch } from 'vue'
import { request } from './session.js'

const props = defineProps({ documents: Array, batchId: String, fixed: String })
const emit = defineEmits(['close', 'saved'])
const dialog = ref(null)
const operation = ref(props.fixed || 'add_tags')
const confirmation = ref('')
const reviewing = ref(false)
const destructive = computed(() => ['delete', 'purge'].includes(operation.value))
const needsReason = computed(() => ['delete', 'disable'].includes(operation.value))
const tagsText = ref('')
const reason = ref('')
const busy = ref(false)
const error = ref('')
// Preserve the exact document revisions reviewed when the dialog opened.
const selection = props.documents.slice()
const labels = { add_tags: '添加标签', remove_tags: '移除标签', disable: '停用', enable: '重新启用', reindex: '重建索引', delete: '删除文档' }
const title = computed(() => ({ restore: '恢复文档', purge: '永久删除', ...labels })[operation.value])
const tags = computed(() => [...new Set(tagsText.value.split(/[,，]/).map(t => t.trim()).filter(Boolean))])
const tagging = computed(() => operation.value.endsWith('_tags'))
const targets = computed(() => selection.filter(doc => {
  switch (operation.value) {
    case 'delete':
    case 'restore':
    case 'purge': return true
    case 'disable': return doc.status === 'published'
    case 'enable': return doc.status === 'disabled' && doc.index_state === 'ready'
    case 'reindex': return ['published', 'disabled'].includes(doc.status) && !['queued', 'running'].includes(doc.index_state)
    case 'add_tags': return tags.value.some(t => !doc.tags?.includes(t))
    case 'remove_tags': return tags.value.some(t => doc.tags?.includes(t))
  }
}))
const hints = {
  delete: '移入回收站后，客服和 AI 无法再检索这些文档。历史引用保留，可从回收站恢复。',
  restore: '按删除前的状态和可见范围恢复。已停用的文档仍保持停用，未审核草稿不会自动启用。',
  purge: '将永久移除文档、分段和索引，无法恢复。已有历史引用的文档受保护。',
  add_tags: '保留原标签，自动忽略重复项。每篇最多 20 个标签。',
  remove_tags: '仅移除完全匹配的标签，其他标签保留。',
  disable: '仅停用已启用的文档。停用后客服和 AI 将无法再检索这些内容。',
  enable: '仅恢复索引就绪的已停用文档，沿用原可见范围。草稿仍需审核。',
  reindex: '跳过草稿和正在索引的文档。重建期间检索结果可能暂时变化。'
}
const invalid = computed(() => !targets.value.length || targets.value.length > 100 ||
  (needsReason.value && !reason.value.trim()) ||
  (operation.value === 'purge' && (confirmation.value !== '永久删除' || selection.some(doc => doc.cited))) || (tagging.value && tags.value.length > 20))
onMounted(() => dialog.value.showModal())
watch([operation, tagsText, reason], () => { error.value = '' })
let lastPayload, actionId
async function save() {
  if (busy.value || invalid.value) return
  if (operation.value === 'delete' && !reviewing.value) {
    reviewing.value = true
    return
  }
  const data = {
    operation: operation.value,
    documents: targets.value.map(d => ({ document_id: d.document_id, version: d.version, expected_row_version: d.row_version })),
    tags: tagging.value ? tags.value : [],
    confirmation: confirmation.value,
    reason: needsReason.value ? reason.value.trim() : ''
  }
  const payload = JSON.stringify(data)
  if (lastPayload !== payload) {
    actionId = crypto.randomUUID()
    lastPayload = payload
  }
  busy.value = true
  error.value = ''
  try {
    const result = await request('/batches/' + props.batchId + '/knowledge/documents/bulk', {
      method: 'POST', headers: { 'Idempotency-Key': actionId },
      body: JSON.stringify({ ...data, action_id: actionId })
    })
    const verb = { delete: '已移入回收站', restore: '已恢复', purge: '已永久删除' }[operation.value]
    const message = verb ? verb + ' ' + result.changed + ' 篇文档' : result.job_ids.length ? '已创建 ' + result.job_ids.length + ' 个索引任务' : '已更新 ' + result.changed + ' 篇文档'
    emit('saved', message + (result.queue_failed ? '，其中 ' + result.queue_failed + ' 个入队失败，请在索引任务中重试' : ''))
  } catch (e) { error.value = e.message }
  finally { busy.value = false }
}
</script>

<template>
  <dialog ref="dialog" class="modal bulk" aria-labelledby="bulk-title" @cancel.prevent="!busy && emit('close')">
    <form @submit.prevent="save">
      <header class="modal-header">
        <h2 id="bulk-title">批量设置 · 已选 {{ selection.length }} 篇</h2>
        <button type="button" class="icon-button" aria-label="关闭" :disabled="busy" @click="emit('close')">×</button>
      </header>
      <div class="modal-body">
        <label v-if="!fixed && !reviewing">操作<select v-model="operation" :disabled="busy">
          <option v-for="(label,key) in labels" :key="key" :value="key">{{ label }}</option>
        </select></label>
        <label v-if="tagging">标签<input v-model="tagsText" :disabled="busy" placeholder="多个标签用逗号分隔" required /></label>
        <label v-if="needsReason">{{ operation === 'delete' ? '删除原因' : '停用原因' }}<input v-model="reason" :disabled="busy || reviewing" required maxlength="200" /></label>
        <label v-if="operation === 'purge'">请输入“永久删除”以确认<input v-model.trim="confirmation" :disabled="busy" required maxlength="20" autocomplete="off" /></label>
        <span :class="{ danger: destructive }">{{ hints[operation] }}</span>
        <details v-if="!tagging || tags.length" open>
          <summary>将处理 {{ targets.length }} 篇 · 跳过 {{ selection.length - targets.length }} 篇</summary>
          <ul><li v-for="doc in targets" :key="doc.document_id">{{ doc.title }} · {{ doc.document_id }} · {{ doc.visibility === 'public' ? '对客可见' : '仅内部' }}</li></ul>
        </details>
        <span v-if="targets.length > 100" role="alert">每次最多处理 100 篇，请减少选择。</span>
        <span v-if="tagging && tags.length > 20" role="alert">每次最多填写 20 个标签。</span>
        <span v-if="error" role="alert">{{ error }}</span>
      </div>
      <footer class="modal-footer">
        <button type="button" class="button button-secondary" :disabled="busy" @click="emit('close')">取消</button>
        <button v-if="reviewing" type="button" class="button button-secondary" :disabled="busy" @click="reviewing = false">返回</button>
        <button class="button button-primary" :class="{ danger: destructive }" :disabled="busy || invalid">{{ busy ? '提交中…' : reviewing ? '确认移入回收站' : operation === 'delete' ? '下一步' : '确认' + title }}</button>
      </footer>
    </form>
  </dialog>
</template>

<style scoped>
.bulk { margin:auto; padding:0; border:0; border-radius:12px; width:min(460px,94vw); color:#31454e }
.bulk::backdrop { background:#172e4977 }
.bulk form { display:flex; flex-direction:column; max-height:90vh }
.bulk .modal-body { overflow:auto; font-size:13px; color:#57707a; line-height:1.6 }
.bulk .modal-body :is(label,input,select) { font-size:13px; min-width:0 }
summary { cursor:pointer; color:#17675e; font-weight:600 }
ul { max-height:22vh; overflow:auto; margin:6px 0 0; padding:6px 10px; background:#f5f8f8; list-style:none; overflow-wrap:anywhere }
[role=alert] { color:#9b4120 }
.bulk .danger {color:#ad3535}
.bulk button.danger {background:#b73a36;border-color:#b73a36;color:white}
.bulk button:disabled {opacity:.5;cursor:not-allowed}
</style>
