<script setup>
import KnowledgeLink from './KnowledgeLink.vue'
import { onMounted, ref } from 'vue'
import { request } from './session.js'

const props = defineProps(['batchId', 'item', 'unchanged', 'manual'])
const selected = defineModel({ required: true })
const emit = defineEmits(['ready'])
const path = '/batches/' + props.batchId
const rows = ref([])
const results = ref([])
const query = ref('')
const error = ref('')
const busy = ref(false)
const loaded = ref(false)

async function perform(operation) {
  if (busy.value) return
  error.value = ''
  busy.value = true
  emit('ready', false)
  try { await operation() }
  catch (e) { error.value = e.message }
  finally { busy.value = false; emit('ready', loaded.value) }
}
function load() {
  perform(async () => {
    if (!props.manual) {
      const data = await request(path + '/runs/' + props.item.runId + '/knowledge-citations')
      rows.value = data.items.filter(c => c.purpose === 'customer')
      selected.value = rows.value.filter(c => c.draft_used && props.unchanged).map(c => c.citation_id)
    }
    loaded.value = true
  })
}
onMounted(load)
function search() {
  const text = query.value.trim()
  if (!text) return
  perform(async () => {
    results.value = []
    const data = await request(path + '/knowledge/search', {
      method: 'POST', body: JSON.stringify({ query: text, message_id: props.item.messageId, scope: 'public' }),
    })
    results.value = data.items.filter(hit => hit.usable).map(hit => ({ ...hit, query: text }))
    if (!results.value.length) error.value = '未找到可用的公开片段'
  })
}
function choose(hit) {
  perform(async () => {
    let row = rows.value.find(c => c.reference === hit.reference)
    if (!row) {
      row = await request(path + '/messages/' + props.item.messageId + '/knowledge-citations', {
        method: 'POST', body: JSON.stringify({ reference: hit.reference, query: hit.query,
          conversation_version: props.item.currentMessageVersion }),
      })
      rows.value.push(row)
    }
    if (row.reusable && !selected.value.includes(row.citation_id)) selected.value.push(row.citation_id)
    results.value = []
  })
}
</script>

<template>
  <section class="reply-refs">
    <strong>确认对客依据 · 已选 {{ selected.length }} 段</strong>
    <small>修改后请重新勾选实际采用的公开原文。澄清或待核实回复可不选。</small>
    <div v-for="c in rows" :key="c.citation_id">
      <input type="checkbox" :aria-label="'选用' + c.quote.title" v-model="selected" :value="c.citation_id" :disabled="!c.reusable || busy" />
      <KnowledgeLink :reference="c.reference" :quote="{ ...c.quote, reusable:c.reusable }" :usage="c.draft_used ? '原稿引用' : '备选依据'" /> {{ c.reusable ? c.draft_used ? '（原稿引用）' : '' : '（已失效）' }}
      <small>{{ c.quote.body }}</small>
    </div>
    <form v-if="loaded && item.messageId" @submit.prevent="search">
      <input v-model="query" class="module-search" aria-label="搜索本轮公开知识" placeholder="搜索本轮公开知识" maxlength="2000" />
      <button class="text-button primary" :disabled="busy || !query.trim()">搜索</button>
    </form>
    <div v-for="hit in results" :key="hit.reference">
      <KnowledgeLink :reference="hit.reference" :quote="hit" usage="搜索结果" search-result />
      <button type="button" class="text-button primary" :disabled="busy" @click="choose(hit)">选用</button>
      <small>{{ hit.snippet }}</small>
    </div>
    <p v-if="error" role="alert">{{ error }} <button v-if="!loaded" @click="load">重试</button></p>
  </section>
</template>

<style scoped>
.reply-refs { display:grid; gap:10px; max-height:38vh; overflow:auto; font-size:13px; overflow-wrap:anywhere }
.reply-refs small { display:block; white-space:pre-wrap; line-height:1.6; color:#526577; text-align:left }
.reply-refs form { display:flex; gap:8px; align-items:center }
.reply-refs form input { flex:1; min-width:0 }
.reply-refs button { white-space:normal; text-align:left }
</style>
