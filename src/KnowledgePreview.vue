<script setup>
import { computed, onMounted, ref } from 'vue'
import { X, ExternalLink } from '@lucide/vue'
import { backendApi } from './backendApi.js'
import { request } from './session.js'
import { referenceText, snapshotNotice } from './knowledgeReference.js'

const props = defineProps({ item: Object, current: Object })
defineEmits(['close'])
const dialog = ref(null)
const data = ref(null)
const loading = ref(true)
const failure = ref('')
const item = props.item
const snapshot = ref(item.searchResult ? null : item.quote)
const snapshotFailed = ref(false)
const passage = computed(() => referenceText(item, loading.value ? null : data.value, snapshot.value))
const notice = computed(() => snapshotNotice(item, passage.value, snapshot.value, snapshotFailed.value))
const latest = computed(() => data.value ? data.value.current_version : props.current?.version)
const stale = computed(() => item.quote?.reusable === false || latest.value !== item.version)
const detail = (version, chunk) => ({ name:'knowledge', query:{ document:item.document, version, chunk } })

async function loadSnapshot() {
  if (!item.quote?.runId || item.quote.body) return
  const path = '/batches/' + backendApi.ensureBatch() + '/runs/' + encodeURIComponent(item.quote.runId)
  const result = await request(path + '/knowledge-citations')
  const record = result.items.find(c => c.reference === item.reference)
  if (record) snapshot.value = record.quote
}

async function loadDocument() {
  try {
    const result = await backendApi.getKnowledgeDocument(item.document, item.version)
    if (result.version !== item.version || result.document_id !== item.document) throw new Error()
    data.value = result
  } catch (error) {
    failure.value = [403,404].includes(error.status) ? '该版本已不可用或无权查看全文。' : '暂时无法读取指定版本，请稍后重试。'
  }
}
onMounted(async () => {
  dialog.value.showModal()
  await Promise.all([loadDocument(), loadSnapshot().catch(() => {
    snapshotFailed.value = true
  })])
  loading.value = false
})
</script>

<template>
  <Teleport to="body">
    <dialog ref="dialog" class="knowledge-preview" aria-labelledby="preview-title" @close="$emit('close')" @click.self="dialog.close()">
      <section>
        <header><strong>知识依据</strong><button type="button" aria-label="关闭知识依据" @click="dialog.close()"><X :size="19"/></button></header>
        <main>
          <h2 id="preview-title">{{ snapshot?.title || data?.title || item.title }}</h2>
          <small>{{ item.reference }} · V{{ item.version }}<template v-if="!loading && data && !stale"> · 当前生效</template></small>
          <p class="usage">{{ item.usage }}<template v-if="data"> · {{ data.visibility === 'internal' ? '仅内部' : '对客公开' }}</template></p>
          <p v-if="loading" role="status">正在核对引用版本…</p>
          <p v-if="failure" class="notice">{{ failure }}</p>
          <aside v-if="!loading && stale && (data || latest || item.quote?.reusable === false)" class="notice">
            <template v-if="latest && latest !== item.version">此处为 V{{ item.version }}，当前生效版本为 V{{ latest }}。请核实后使用。
              <RouterLink :to="detail(latest)" target="_blank" rel="noopener">查看生效版本 ↗</RouterLink>
            </template>
            <template v-else>该依据当前不可复用，请重新核实。</template>
          </aside>
          <p v-if="passage.changed" class="notice">文档内容与当时的摘录不一致，以下保留原始摘录。</p>
          <p v-else-if="notice" class="notice" role="status">{{ notice }}</p>
          <h3 v-if="passage.text">{{ snapshot?.body ? '当时的原文' : item.chunk ? '文档片段' : '文档原文' }}</h3>
          <blockquote v-if="passage.text">{{ passage.text }}</blockquote>
          <p v-else-if="!loading && data">未找到原引用片段，请核对完整文档。</p>
          <details v-if="passage.before || passage.after">
            <summary>查看上下文</summary>
            <p v-if="passage.before">上一段</p><div>{{ passage.before }}</div>
            <p v-if="passage.after">下一段</p><div>{{ passage.after }}</div>
          </details>
        </main>
        <footer v-if="data && !loading"><RouterLink :to="detail(item.version, item.chunk)" target="_blank" rel="noopener">{{ passage.changed ? '查看修改后的文档' : '查看完整文档' }} <ExternalLink :size="14"/></RouterLink></footer>
      </section>
    </dialog>
  </Teleport>
</template>

<style scoped>
.knowledge-preview { position:fixed; inset:0 0 0 auto; margin:0; width:min(460px,100vw); max-width:100%; height:100dvh;
  max-height:100%; border:0; padding:0; background:white; color:#233b41; box-shadow:-10px 0 36px #132f3b18 }
.knowledge-preview::backdrop { background:#10263542 }
section { height:100%; display:flex; flex-direction:column; font-size:14px; line-height:1.75; overflow-wrap:anywhere }
header, footer { display:flex; align-items:center; justify-content:space-between; padding:16px 24px; border-bottom:1px solid #e2ebeb }
footer { border-top:1px solid #e2ebeb; justify-content:flex-end }
button { display:grid; padding:7px; border:none; background:#f0f5f5; border-radius:7px; cursor:pointer }
main { padding:24px; flex:1; overflow:auto; overscroll-behavior:contain }
h2 { margin:0; font-size:19px; line-height:1.45 }
small,.usage,details p { color:#61767c; font-size:13px }
h3 { font-size:14px; margin:24px 0 8px }
blockquote,.notice { margin:12px 0; padding:14px; border-radius:6px; background:#eff8f6; border-left:3px solid #288774 }
blockquote,details div { white-space:pre-wrap }
.notice { background:#fff7e5; color:#845309; border-color:#dfaa48 }
summary,a { color:#087669; cursor:pointer; font-weight:600 }
a { display:inline-flex; align-items:center; gap:6px }
</style>
