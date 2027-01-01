<script setup>
import { computed, onMounted, ref } from 'vue'
import { backendApi } from './backendApi.js'
import { sourceLocation } from './tracePresentation.js'
import { formatDateTime } from './dateTime.js'

const props = defineProps({ document: Object, editable: Boolean, focusChunk: String, revision: Number })
const emit = defineEmits(['close', 'edit', 'delete'])
const data = ref(null)
const document = computed(() => props.revision != null ? (data.value || {}) : props.document)
const failure = ref('')
const busy = ref(true)
const query = ref('')
const shortBody = computed(() => data.value?.body?.length <= 500)
const singleBody = computed(() => shortBody.value && data.value.chunks.length === 1 &&
  data.value.chunks[0].text === data.value.body)
const visibleChunks = computed(() => {
  const value = query.value.trim().toLowerCase()
  if (!value) return data.value?.chunks || []
  return (data.value?.chunks || []).filter(chunk =>
    `${chunk.section_path || ''} ${chunk.text}`.toLowerCase().includes(value))
})

onMounted(async () => {
  try {
    const result = await backendApi.getKnowledgeDocument(props.document.document_id, props.revision)
    if (props.revision != null && (result.version !== props.revision || result.document_id !== props.document.document_id)) {
      throw new Error('无法核实引用版本')
    }
    data.value = result
  } catch (error) {
    failure.value = error.message
  } finally {
    busy.value = false
  }
})
</script>

<template>

    <section class="panel module-card knowledge-detail" :aria-label="(document.title || '') + ' 文档详情'">
      <header class="kb-actions">
        <h2>{{ document.title || '文档详情' }}<template v-if="revision && data"> · V{{ data.version }}</template></h2>
        <button v-if="editable" class="text-button" style="color:#af3835" @click="emit('delete')">删除文档</button>
        <button v-if="editable && document.source_type === 'manual' && document.status === 'published'" class="button button-secondary" @click="emit('edit', document)">编辑文档</button>
        <button class="button button-secondary" @click="emit('close')">{{ focusChunk && !revision ? '关闭原文' : '← 返回列表' }}</button>
      </header>
      <div class="knowledge-detail-body">
        <p v-if="revision && data && data.current_version !== revision" class="form-error">
          此版本当前未生效。<RouterLink v-if="data.current_version" :to="{ name:'knowledge', query:{ document:data.document_id, version:data.current_version } }">查看生效版本 V{{ data.current_version }}</RouterLink>
        </p>
        <div v-if="document.visibility" class="subtle-text">{{ document.visibility === 'internal' ? '仅内部' : '对客可见' }} · {{ document.product_id || '通用' }} · {{ document.color_code || '不限色号' }}</div>
        <p v-if="busy" class="empty-note">正在读取文档分段…</p>
        <p v-else-if="failure" class="form-error" role="alert">{{ failure }}</p>
        <template v-else>
          <details v-if="!singleBody" class="knowledge-full-text" :open="shortBody">
            <summary>{{ shortBody ? '文档正文' : '查看完整正文' }}</summary>
            <pre>{{ data.body }}</pre>
          </details>
          <div class="knowledge-detail-toolbar">
            <div><strong>{{ data.chunks.length }}</strong><span>个分段</span><span class="status-chip" :class="data.index_state === 'ready' ? 'success' : 'info'">{{ data.index_state === 'ready' ? '索引就绪' : ['failed','partial'].includes(data.index_state) ? '索引失败' : '索引处理中' }}</span></div>
            <input v-if="!singleBody" v-model="query" type="search" aria-label="搜索分段" placeholder="搜索分段内容" />
          </div>
          <div class="knowledge-chunk-list">
            <article v-for="chunk in visibleChunks" :key="chunk.id" class="knowledge-chunk" :class="{ focused: focusChunk && (chunk.id === focusChunk || (revision == null && data.chunks.length === 1)) }"
              :ref="el => { if (el && focusChunk && chunk.id === focusChunk) el.scrollIntoView({ block: 'center' }) }">
              <div><strong>{{ singleBody ? '文档正文' : '分段 ' + (chunk.ordinal + 1) }}</strong><span v-if="!singleBody || (chunk.section_path && chunk.section_path !== '正文')">{{ chunk.section_path || '正文' }}</span><small>字符 {{ chunk.start_char }}–{{ chunk.end_char }}</small></div>
              <p>{{ chunk.text }}</p>
              <details v-if="chunk.source_spans?.length"><summary>原文位置 · {{ chunk.source_spans.length }} 处</summary><ul><li v-for="(source, i) in chunk.source_spans" :key="i">{{ sourceLocation(source) }} · 区间 {{ source.body_span?.join('–') }}</li></ul></details>
            </article>
            <p v-if="!visibleChunks.length" class="empty-note">没有匹配的分段。</p>
          </div>
        </template>
      </div>
      <details v-if="revision == null" class="knowledge-full-text">
        <summary>更多文档信息</summary>
        <div class="knowledge-detail-meta">
          <div><small>文档编号</small><span>{{ document.document_id || document.id }}</span></div>
          <div><small>标签</small><span><b v-for="tag in document.tags || []" :key="tag" class="knowledge-tag">{{ tag }}</b><span v-if="!(document.tags || []).length">—</span></span></div>
          <div><small>创建者</small><span>{{ document.creator_name || '系统' }}</span></div>
          <div><small>创建时间</small><span>{{ formatDateTime(document.created_at) }}</span></div>
          <div><small>更新时间</small><span>{{ formatDateTime(document.updated_at) }}</span></div>
        </div>
      </details>
    </section>
</template>

<style scoped>
.knowledge-detail { display:flex; flex-direction:column; min-width:0; gap:14px; }
.knowledge-detail-body { min-height:0; display:grid; gap:12px; padding:0; overflow:auto; }
.knowledge-detail-meta { display:grid; grid-template-columns:repeat(auto-fit,minmax(150px,1fr)); gap:8px; padding:11px 12px; border:1px solid var(--line); border-radius:7px; background:#f8fbfa; }
.knowledge-detail-meta > div { min-width:0; display:grid; align-content:start; gap:5px; overflow-wrap:anywhere; color:#455961; font-size:11px; }
.knowledge-detail-meta small { color:var(--muted); }
.knowledge-detail-toolbar, .knowledge-detail-toolbar > div { display:flex; flex-wrap:wrap; align-items:center; gap:9px; }
.knowledge-detail-toolbar { justify-content:space-between; }
.knowledge-detail-toolbar > div { color:var(--muted); font-size:12px; }
.knowledge-detail-toolbar strong { color:var(--ink); font-size:18px; }
.knowledge-detail-toolbar input { width:min(280px,100%); padding:8px 10px; border:1px solid var(--line-strong); border-radius:6px; }
.knowledge-full-text, .knowledge-chunk { border:1px solid var(--line); border-radius:7px; background:#fff; }
.knowledge-full-text summary { padding:10px 12px; color:#286c60; font-size:12px; cursor:pointer; }
.knowledge-full-text pre { max-height:240px; margin:0; padding:12px; overflow:auto; border-top:1px solid var(--line); color:#51636a; font-family:inherit; font-size:12px; line-height:1.7; white-space:pre-wrap; overflow-wrap:anywhere; }
.knowledge-chunk-list { display:grid; gap:8px; }
.knowledge-chunk { padding:12px; }
.knowledge-chunk > div { display:flex; flex-wrap:wrap; align-items:center; gap:9px; color:var(--muted); font-size:11px; }
.knowledge-chunk > div strong { color:#286c60; font-size:12px; }
.knowledge-chunk > div small { margin-left:auto; }
.knowledge-chunk p { margin:9px 0; color:#40535b; font-size:14px; line-height:1.75; white-space:pre-wrap; overflow-wrap:anywhere; }
.knowledge-chunk details { color:var(--muted); font-size:10px; }
.knowledge-chunk details summary { cursor:pointer; }
.knowledge-chunk details ul { margin:6px 0 0; padding-left:18px; }
@media(max-width:640px) { .knowledge-detail-meta { grid-template-columns:repeat(2,minmax(0,1fr)); } }
.knowledge-chunk.focused {background:#f0faf8;border-color:var(--teal)}
</style>
