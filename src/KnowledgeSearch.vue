<script setup>
import { can } from './session.js'
import { sourceLocation } from './tracePresentation.js'
import { useKnowledgeSearch } from './useKnowledgeSearch.js'

const props = defineProps({ batchId: String, conversations: Array, currentId: String, documents: Array })
const { messages, messageId, query, scope, topK, product, color, busy, error, result, canSearch, search } =
  useKnowledgeSearch(props)
const rerankLabels = { applied: '已重排', fallback: '重排失败，已恢复融合顺序', skipped: '未重排' }
</script>

<template>
  <section class="panel module-card trial" :aria-busy="busy">
    <div class="panel-header">
      <div>
        <h2>知识试搜</h2>
        <span class="subtle-text">试搜不会生成或发送回复。未填写型号和色号时，沿用关联消息已确认的信息。</span>
      </div>
    </div>
    <p v-if="!messages.length" class="empty-note">收到客户消息后即可试搜。</p>
    <form v-else @submit.prevent="search">
      <label class="wide">关联客户消息
        <select v-model="messageId">
          <option v-for="m in messages" :key="m.id" :value="m.id">
            {{ m.conversation }} · {{ m.company }} · {{ m.text.slice(0, 60) }}
          </option>
        </select>
      </label>
      <label>型号<input v-model="product" placeholder="如 JX-220" maxlength="100" /></label>
      <label>色号<input v-model="color" placeholder="如 19-4024" maxlength="100" /></label>
      <label class="wide">检索内容
        <input v-model="query" type="search" required maxlength="2000" placeholder="输入要检索的问题" />
      </label>
      <label>检索范围
        <select v-model="scope">
          <option value="public">公开知识</option>
          <option v-if="can('knowledge:internal')" value="internal">内部知识</option>
        </select>
      </label>
      <label>本次 Top K
        <select v-model="topK">
          <option value="">服务端默认</option>
          <option v-for="n in 10" :key="n" :value="n">{{ n }} 条</option>
        </select>
      </label>
      <button class="button button-primary" :disabled="!canSearch">{{ busy ? '检索中…' : '试搜' }}</button>
    </form>
    <p v-if="error" class="form-error" role="alert">{{ error }}</p>
    <template v-if="result">
      <div class="summary" role="status">
        <b>{{ scope === 'public' ? '公开知识' : '内部知识 · 仅供参考' }}</b>
        <span>{{ result.search_mode === 'hybrid' ? '混合检索' : '词项检索' }} · {{ rerankLabels[result.rerank_status] }}</span>
        <span>返回 {{ result.items.length }} 条 · Top K {{ result.effective_top_k }}</span>
        <span v-if="result.degraded" class="status-chip warning">检索降级 · 需人工审核</span>
      </div>
      <p v-if="!result.items.length" class="empty-note">没有找到符合条件的片段，请核对型号、色号和检索范围。</p>
      <ol v-else aria-label="试搜结果">
        <li v-for="hit in result.items" :key="hit.chunk_id">
          <div class="line">
            <strong>{{ hit.rank }}. {{ hit.title }}</strong>
            <span>{{ hit.score_type === 'rrf' ? '融合分' : '匹配分' }} {{ hit.score.toFixed(3) }}
              <template v-if="hit.rerank_score != null"> · 重排分 {{ hit.rerank_score.toFixed(3) }} · 融合第 {{ hit.rrf_rank }} 名</template>
            </span>
          </div>
          <small>{{ hit.reference }}{{ hit.section_path ? ' · ' + hit.section_path : '' }}</small>
          <p>{{ hit.snippet }}</p>
          <details v-if="hit.source_spans.length">
            <summary>{{ sourceLocation(hit.source_spans[0]) }} · {{ hit.source_spans.length }} 处来源</summary>
            <div v-for="s in hit.source_spans" :key="s.body_span[0]">{{ sourceLocation(s) }} · 正文区间 [{{ s.body_span.join(', ') }})</div>
          </details>
        </li>
      </ol>
    </template>
  </section>
</template>

<style scoped>
.trial { min-width:0; color:#51646d; overflow-wrap:anywhere; line-height:1.55 }
.trial, .trial .subtle-text, .trial .button, small { font-size:12px }
form { display:grid; grid-template-columns:minmax(0,1fr) repeat(2,minmax(112px,16%)) auto; align-items:end; gap:10px }
form > button { grid-area:1/4/3/5; height:36px }
label { min-width:0; display:grid; gap:4px }
input,select { width:100%; min-width:0; height:36px; border:1px solid #d5dfe2; padding:7px; color:var(--ink); background:white; border-radius:5px }
.summary,.line { display:flex; flex-wrap:wrap; align-items:center; gap:5px 14px }
.summary,.form-error { margin-top:14px }
.line { justify-content:space-between }
strong { font-size:13px; color:var(--ink) }
ol { margin:10px 0 0; padding:0; list-style:none; max-height:50vh; overflow:auto }
li { padding:10px 8px 10px 0; border-top:1px solid var(--line) }
li p { margin:6px 0; font-size:13px; white-space:pre-wrap }
summary { color:#236f65; cursor:pointer }
button:disabled { opacity:.55; cursor:not-allowed }
@media (max-width:760px) {
  form { grid-template-columns:repeat(2,minmax(0,1fr)) }
  .wide,form > button { grid-area:auto / 1 / auto / -1 }
}
</style>
