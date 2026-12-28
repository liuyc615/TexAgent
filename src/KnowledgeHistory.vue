<script setup>
import { formatDateTime } from './dateTime.js'
import { ref, computed, watch } from 'vue'
import { can, request } from './session.js'

const newAction = () => crypto.randomUUID()
const props = defineProps(['batchId', 'documents'])
defineEmits(['open'])
const base = '/batches/' + props.batchId + '/knowledge/'
const documents = ref(props.documents)
const documentId = ref('')
const versions = ref([])
const version = ref('')
const compare = ref('')
const start = ref('')
const end = ref('')
const references = ref(null)
const error = ref('')
const notes = ref({})
const busy = ref(false)
const labels = { draft: '草稿', published: '已发布', disabled: '已停用', expired: '已过期' }
const selected = computed(() => versions.value.find(v => v.version === version.value))
const prior = computed(() => versions.value.find(v => v.version === compare.value))
const path = computed(() => base + 'documents/' + encodeURIComponent(documentId.value))
let sequence = 0
async function archive(event) {
  if (!event.target.open || !can('knowledge:publish')) return
  try { documents.value = (await request(base + 'archive')).items }
  catch (e) { error.value = e.message }
}
watch(documentId, async id => {
  const token = ++sequence
  versions.value = []
  references.value = null
  error.value = ''
  if (!id) return
  try {
    const data = await request(path.value + '/versions')
    if (token !== sequence) return
    versions.value = data.items
    compare.value = data.items[1]?.version || ''
    version.value = data.items[0]?.version || ''
    await load(1)
  } catch (e) { if (token === sequence) error.value = e.message }
})
async function load(page) {
  if (!can('conversation:read') || !selected.value) return
  const token = ++sequence
  error.value = ''
  references.value = null
  const params = new URLSearchParams({ page, page_size: 5, version: version.value })
  if (start.value) params.set('from', start.value)
  if (end.value) params.set('to', end.value)
  try {
    const result = await request(path.value + '/references?' + params)
    if (token === sequence) references.value = result
  } catch (e) { if (token === sequence) error.value = e.message }
}
async function feedback(row) {
  if (busy.value) return
  const note = notes.value[row.citation_id]
  busy.value = true
  error.value = ''
  try {
    await request(base + 'citations/' + row.citation_id + ':feedback', {
      method: 'POST', headers: { 'Idempotency-Key': note.action_id },
      body: JSON.stringify({ action_id: note.action_id, rating: note.rating, note: note.text }),
    })
    note.saved = true
  } catch (e) { error.value = e.message }
  finally { busy.value = false }
}
function lines(row, other) {
  const split = text => text.split(/(?<=[。！？])|\n/u).filter(Boolean)
  const same = new Set(split(other?.body || ''))
  return split(row.body).map(text => ({ text, changed: !!other && !same.has(text) }))
}
</script>
<template>
  <details class="panel module-card history" @toggle.self="archive">
    <summary>版本对比与引用记录</summary>
    <div class="controls">
      <select v-model="documentId" aria-label="知识文档"><option value="">选择知识文档</option>
        <option v-for="d in documents" :key="d.id" :value="d.id">{{ d.title }} · {{ d.id }}</option>
      </select>
      <select v-if="versions.length" v-model="version" aria-label="查看版本" @change="load(1)">
        <option v-for="v in versions" :key="v.version" :value="v.version">第 {{ v.version }} 版 · {{ labels[v.status] }}</option>
      </select>
      <select v-if="versions.length > 1" v-model="compare" aria-label="对比版本">
        <option value="">不对比</option><option v-for="v in versions" :key="v.version" :value="v.version">对比第 {{ v.version }} 版</option>
      </select>
    </div>
    <p v-if="error" role="alert">{{ error }}</p>
    <div v-if="selected" class="columns">
      <article v-for="row in [selected, prior !== selected && prior].filter(Boolean)" :key="row.version">
        <strong>{{ row.title }} 第 {{ row.version }} 版 · {{ labels[row.status] }} · {{ row.visibility === 'public' ? '公开' : '内部' }}</strong>
        <p>有效期 {{ formatDateTime(row.valid_from) }} 至 {{ formatDateTime(row.valid_to) || '长期' }}</p>
        <span v-for="(l, i) in lines(row, row === selected ? prior : selected)" :key="i" :class="{ changed: l.changed }">{{ l.text }}</span>
      </article>
    </div>
    <template v-if="selected && can('conversation:read')">
      <div class="controls">本版成功发送记录
        <input type="date" aria-label="起始日期" v-model="start" @change="load(1)" />
        <input type="date" aria-label="结束日期" v-model="end" @change="load(1)" />
        <button class="text-button primary" @click="load(1)">刷新</button>
      </div>
      <template v-if="references">
        <p>授权范围内共 {{ references.total }} 条片段引用</p>
        <article v-for="r in references.items" :key="r.message_id + r.citation_id">
          <strong>{{ r.reference }} · {{ formatDateTime(r.sent_at) }} · {{ r.confirmed_by }}</strong>
          <p>{{ r.content }}</p>
          <button class="text-button primary" @click="$emit('open', r.conversation_id)">打开会话</button>
          <button v-if="!notes[r.citation_id]" class="text-button" @click="notes[r.citation_id] = { rating: 'helpful', action_id: newAction() }">评价引用</button>
          <template v-else-if="notes[r.citation_id].saved">反馈已记录</template>
          <form v-else class="controls" @submit.prevent="feedback(r)">
            <select v-model="notes[r.citation_id].rating" aria-label="引用评价"><option value="helpful">有帮助</option><option value="insufficient">依据不足</option><option value="incorrect">错误</option><option value="outdated">过时</option></select>
            <input v-model="notes[r.citation_id].text" maxlength="1000" placeholder="补充说明（可选）" />
            <button class="text-button primary" :disabled="busy">提交反馈</button>
          </form>
        </article>
        <button class="text-button" :disabled="references.page === 1" @click="load(references.page - 1)">上一页</button>
        <button class="text-button" :disabled="references.page * 5 >= references.total" @click="load(references.page + 1)">下一页</button>
      </template>
    </template>
  </details>
</template>
<style scoped>
.history { font-size: 13px; color: #425470; line-height: 1.65; }
summary { cursor:pointer; font-size:16px; font-weight:600; }
.controls { display:flex; flex-wrap:wrap; align-items:center; gap:10px; margin:14px 0; }
select,input { padding:8px; border:1px solid #d3dce5; border-radius:6px; background:white; max-width:100%; }
.columns { display:grid; grid-template-columns:repeat(auto-fit,minmax(min(100%,300px),1fr)); gap:14px; }
article { padding:14px; background:#f6f8fc; margin:6px 0; overflow-wrap:anywhere; max-height:340px; overflow:auto; }
.changed { background:#fff0c2; }
</style>
