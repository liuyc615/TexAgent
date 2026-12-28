<script setup>
import KnowledgeDocumentDetail from './KnowledgeDocumentDetail.vue'
import { computed, onMounted, ref, reactive } from 'vue'
import { Target, Settings2 } from '@lucide/vue'
import { can, request } from './session.js'
import { sourceLocation } from './tracePresentation.js'
import { useKnowledgeSearch } from './useKnowledgeSearch.js'

const props = defineProps({ batchId: String, conversations: Array, documents: Array })
const {
  messages, messageId, query, scope, topK, product, color, mode, minCosine, minLexical,
  rerank, busy, error, result, canSearch, search,
} = useKnowledgeSearch(props)
const config = ref(null)
const available = computed(() => !!config.value?.vector)
const preview = ref(null)
const panel = ref(null)
const previewPanel = ref(null)
const copied = ref('')
const draft = reactive({})
const values = { mode, minCosine, minLexical, topK, rerank, product, color }
function defaults() {
  const c = config.value
  Object.assign(draft, { mode: c.mode, minCosine: c.min_cosine,
    minLexical: c.min_lexical, topK: c.top_k, rerank: c.rerank, product: '', color: '' })
}
function configure() {
  for (const [key, field] of Object.entries(values)) draft[key] = field.value
  panel.value.showModal()
}
function apply() {
  for (const [key, field] of Object.entries(values)) field.value = draft[key]
  panel.value.close()
}
function highlight(text) {
  const terms = query.value.toLowerCase().match(/[a-z0-9][a-z0-9-]*|[一-龥]{2,}/g) || []
  const words = terms.flatMap(t => /^[一-龥]{3,}$/.test(t) ? Array.from(t.slice(1), (_,i) => t.slice(i,i+2)) : [t])
  const keys = [...new Set(words)].slice(0,100)
  return keys.length ? text.split(new RegExp('(' + keys.join('|') + ')','ig')) : [text]
}
const resultLabel = computed(() => ({
  vector: '向量检索', hybrid: '混合检索', keyword: '全文检索', mock_keyword: '全文检索',
}[result.value?.search_mode] || '检索'))
const modeOptions = [
  { value: 'vector', title: '向量检索', description: '按语义相似度匹配，适合自然语言、近义词与模糊提问。' },
  { value: 'keyword', title: '全文检索', description: '按关键词匹配，适合型号、色号、成分和规格参数。' },
  { value: 'hybrid', title: '混合检索', description: '融合语义召回与关键词匹配，推荐用于日常业务问题。' },
]
const labels = { applied: '已重排', fallback: '重排失败，已恢复融合顺序', skipped: '未重排' }
function scoreLabel(item) {
  if (item.score_type === 'cosine') return '相似度 ' + Number(item.cosine_score ?? item.score).toFixed(3)
  if (item.score_type === 'rrf') return '融合分 ' + Number(item.score).toFixed(4)
  return '关键词匹配 ' + Number(item.lexical_score ?? item.score).toFixed(3)
}
function open(hit) {
  const doc = props.documents.find(d => d.document_id === hit.document_id && d.version === hit.version)
  if (!doc) { error.value = '文档已变更，请刷新知识库。'; return }
  preview.value = { doc, hit }
  previewPanel.value.showModal()
}
async function copy(hit) {
  try {
    await navigator.clipboard.writeText(hit.snippet)
    copied.value = hit.chunk_id
    setTimeout(() => { copied.value = '' }, 1800)
  } catch { error.value = '浏览器未允许复制，请手动选择内容。' }
}
async function loadOptions() {
  error.value = ''
  try {
    config.value = await request('/batches/' + encodeURIComponent(props.batchId) + '/knowledge/search-options')
    defaults()
    apply()
  } catch (e) { error.value = e.message }
}
onMounted(loadOptions)
</script>

<template>
  <section class="hit-studio" :aria-busy="busy">
    <header class="hit-heading">
      <div><p>测试用户提问与知识片段的匹配效果。测试不会生成或发送回复。</p></div>
    </header>
    <div class="hit-results" aria-live="polite">
      <div v-if="!config && !error" class="hit-empty">正在读取检索配置…</div>
      <div v-else-if="busy" class="hit-empty"><span class="hit-spinner"></span><strong>正在检索知识</strong><small>{{ modeOptions.find(item => item.value === mode)?.title }} · 请稍候</small></div>
      <div v-else-if="error" class="hit-empty" role="alert"><strong>测试未完成</strong><small>{{ error }}</small><button v-if="!config" @click="loadOptions">重试</button></div>
      <div v-else-if="result?.items.length" class="hit-list">
        <div class="hit-summary">{{ result.items.length }} 个命中片段 <span>·</span> {{ result.elapsed_ms }} ms <span>·</span> {{ resultLabel }} <span>·</span> TOP {{ result.effective_top_k }}
          <span v-if="result.product_id || result.color_code">· {{ result.product_id }} {{ result.color_code }}</span>
          <span v-if="result.rerank_status === 'applied'">· {{ labels.applied }} {{ result.candidate_count }} 段，耗时 {{ result.rerank_ms }} ms</span>
          <span v-if="rerank && mode === 'hybrid' && result.rerank_status === 'skipped'">· 候选不足 2 段，未重排</span>
          <span v-if="result.rerank_status === 'fallback'">· {{ labels.fallback }}（{{ result.error_code === 'RERANKER_TIMEOUT' ? '超时' : result.error_code }}，{{ result.rerank_ms }} ms）</span>
        </div>
        <article v-for="hit in result.items" :key="hit.chunk_id" class="hit-card">
          <header><strong>#{{ hit.rank }}　{{ hit.title }}</strong><span class="hit-score"><template v-if="hit.rerank_score != null">第 {{ hit.rrf_rank }} → {{ hit.rank }} 名 · 重排分 {{ hit.rerank_score.toFixed(4) }}</template><template v-else>{{ scoreLabel(hit) }}</template></span></header>
          <p><template v-for="(part,i) in highlight(hit.snippet)" :key="i"><mark v-if="i % 2">{{ part }}</mark><template v-else>{{ part }}</template></template></p>
          <div class="hit-tags"><span>{{ hit.purpose === 'customer' ? '对客可见' : '仅内部' }}</span><span>{{ hit.product_id || '通用' }}</span><span v-if="hit.color_code">{{ hit.color_code }}</span><span v-if="hit.section_path">{{ hit.section_path }}</span></div>
          <footer><span>{{ hit.reference }}<template v-if="hit.source_spans?.length"> · {{ sourceLocation(hit.source_spans[0]) }}</template></span>
            <span><button class="text-button" @click="copy(hit)">{{ copied === hit.chunk_id ? '已复制' : '复制内容' }}</button><button class="text-button" @click="open(hit)">查看原文</button></span>
          </footer>
          <details class="hit-technical"><summary>检索详情</summary><span>向量相似度 {{ hit.cosine_score == null ? '—' : Number(hit.cosine_score).toFixed(4) }} · 关键词匹配 {{ Number(hit.lexical_score).toFixed(3) }}<template v-if="hit.rerank_score != null"> · 融合分 {{ hit.score.toFixed(4) }}</template></span></details>
        </article>
      </div>
      <div v-else-if="result" class="hit-empty"><strong>没有命中知识片段</strong><small>{{ resultLabel }} · {{ result.elapsed_ms }} ms · TOP {{ result.effective_top_k }}</small><small>可以调整问题关键词、型号或检索模式，再试一次。</small></div>
      <div v-else class="hit-empty"><Target class="hit-empty-icon" :size="54" :stroke-width="1.4" /><strong>测试结果将在这里显示</strong><small>选择检索范围并输入一个客户问题开始测试。</small></div>
    </div>

    <div class="hit-toolbar">
      <button class="hit-settings-button" :disabled="!config" @click="configure"><Settings2 :size="15"/>参数设置 <small>{{ modeOptions.find(item => item.value === mode)?.title }} · TOP {{ topK }}</small></button>
      <label>检索范围<select v-model="scope"><option value="public">公开知识</option><option v-if="can('knowledge:internal')" value="internal">内部知识</option></select></label>
      <label>关联会话<select v-model="messageId"><option value="">独立测试</option><option v-for="message in messages" :key="message.id" :value="message.id">{{ message.conversation }} · {{ message.company }} · {{ message.text.slice(0, 48) }}</option></select></label>
    </div>
    <form class="hit-composer" @submit.prevent="search">
      <div v-if="product || color" class="hit-filters">{{ product }} {{ color }}</div>
      <textarea v-model="query" required maxlength="2000" rows="2" aria-label="测试问题" placeholder="请输入需要测试的问题，例如 JX-220 的成分和克重是多少？"></textarea>
      <button class="button button-primary" :disabled="!config || !canSearch">{{ busy ? '检索中…' : '开始测试' }}</button>
    </form>

    <dialog ref="previewPanel" class="hit-preview" @close="preview = null">
      <KnowledgeDocumentDetail v-if="preview" :document="preview.doc" :focus-chunk="preview.hit.chunk_id" @close="previewPanel.close()" />
    </dialog>
    <dialog ref="panel" class="hit-settings" aria-label="命中测试参数">
      <form @submit.prevent="apply">
        <header><strong>检索参数</strong><button type="button" aria-label="关闭" @click="panel.close()">×</button></header>
        <fieldset><legend>检索模式</legend>
          <label v-for="option in modeOptions" :key="option.value" class="hit-mode-option" :class="{ selected: draft.mode === option.value, unavailable: option.value !== 'keyword' && !available }">
            <input v-model="draft.mode" type="radio" name="retrieval-mode" :value="option.value" :disabled="option.value !== 'keyword' && !available" />
            <span><strong>{{ option.title }}</strong><small>{{ option.description }}</small></span>
          </label>
          <p v-if="!available" class="hit-note">向量模式暂不可用，请检查本地模型和知识向量索引。</p>
        </fieldset>
        <div class="hit-numbers"><label v-if="draft.mode !== 'keyword'">相似度阈值<input required v-model.number="draft.minCosine" type="number" min="-1" max="1" step="0.001" /></label>
          <label v-if="draft.mode !== 'vector'">全文匹配阈值<input required v-model.number="draft.minLexical" type="number" min="0" max="1" step="0.001" /></label>
          <label>引用分段数 TOP K<input required v-model.number="draft.topK" type="number" min="1" max="10" step="1" /></label>
        </div>
        <details class="hit-advanced"><summary>高级设置</summary>
          <div class="hit-filters"><input v-model.trim="draft.product" aria-label="适用型号" placeholder="型号，可选" maxlength="100" /><input v-model.trim="draft.color" aria-label="适用色号" placeholder="色号，可选" maxlength="100" /></div><label><input v-model="draft.rerank" type="checkbox" :disabled="draft.mode !== 'hybrid' || !config?.rerank_available" /> 混合检索后运行本地重排序 {{ config?.rerank_available ? '' : '（未配置）' }}</label><small v-if="draft.mode === 'hybrid' && config?.rerank_available">最多 {{ config.reranker_top_n }} 个候选 · 超时 {{ config.reranker_timeout_ms }} ms · 仅用于本次测试</small></details>
        <footer><button type="button" class="text-button" style="margin-right:auto" @click="defaults">恢复默认</button><button type="button" class="button button-secondary" @click="panel.close()">取消</button><button class="button button-primary">确定</button></footer>
      </form>
    </dialog>
  </section>
</template>

<style scoped>
.hit-studio {display:flex;flex-direction:column;min-height:min(680px,calc(100vh - 175px));gap:12px;color:#354c53}
.hit-heading h2 {margin:0;font-size:18px}.hit-heading p {margin:5px 0 0;color:#87969a;font-size:13px}
.hit-results {flex:1;min-height:310px;max-height:calc(100vh - 380px);overflow:auto;background:white;border:1px solid #e3e9ea;border-radius:9px;padding:16px;box-shadow:0 2px 7px #1a30400a}
.hit-empty {height:100%;min-height:270px;display:flex;flex-direction:column;justify-content:center;align-items:center;gap:9px;text-align:center;color:#778b90}
.hit-empty-icon {font-size:52px;color:#bdcacc}.hit-empty strong {font-size:14px}.hit-empty small {max-width:520px;font-size:12px;line-height:1.6;color:#91a0a3}
.hit-spinner {width:26px;height:26px;border:3px solid #d8ece8;border-top-color:#20897f;border-radius:50%;animation:hitspin 1s linear infinite}@keyframes hitspin{to{transform:rotate(360deg)}}
.hit-list {display:grid;gap:10px}.hit-summary {font-size:12px;color:#708589;padding:2px 1px 5px}.hit-summary span {padding:0 3px;color:#b1bdbe}
.hit-card {border:1px solid #e5ebeb;border-radius:8px;padding:13px 15px;background:#fff}.hit-card header,.hit-card footer {display:flex;justify-content:space-between;align-items:flex-start;gap:12px}.hit-card header strong {font-size:14px;line-height:1.5;color:#304d53}.hit-score {white-space:nowrap;color:#168277;font-size:12px;font-variant-numeric:tabular-nums}.hit-card p {margin:10px 0;color:#53686e;font-size:13px;line-height:1.75;white-space:pre-wrap;overflow-wrap:anywhere}
.hit-tags {display:flex;flex-wrap:wrap;gap:6px}.hit-tags span {padding:3px 7px;border-radius:12px;background:#f0f7f6;color:#557c77;font-size:10px}.hit-card footer {align-items:center;margin-top:10px;border-top:1px solid #f0f3f3;padding-top:9px;color:#8b999b;font-size:10px;gap:8px;flex-wrap:wrap}.hit-card footer span:last-child {display:flex;gap:8px}.hit-card .text-button {font-size:11px}
.hit-technical {margin-top:7px;color:#829294;font-size:11px}.hit-technical summary {cursor:pointer}.hit-technical > span {display:block;margin-top:5px}
.hit-toolbar {display:flex;align-items:center;gap:10px;flex-wrap:wrap}.hit-toolbar label {display:flex;align-items:center;gap:6px;color:#7c8d91;font-size:11px}.hit-toolbar select,.hit-filters input,.hit-settings input:not([type=radio]):not([type=checkbox]),.hit-numbers input {min-width:0;border:1px solid #dce5e5;border-radius:6px;background:white;padding:8px 10px;font:inherit;color:#455d63}.hit-toolbar select {max-width:290px}.hit-settings-button {display:flex;align-items:center;gap:9px;border:1px solid #dce7e6;border-radius:7px;background:white;color:#237b73;padding:8px 11px;font-size:12px}.hit-settings-button small {color:#819293;font-size:11px}
.hit-composer {position:relative;display:grid;grid-template-columns:minmax(0,1fr) auto;gap:9px;padding:11px;border:1px solid #dce6e5;border-radius:9px;background:white;box-shadow:0 2px 8px #1a30400a}.hit-composer textarea {min-height:50px;resize:vertical;border:0;outline:0;padding:7px 6px;color:#344c52;font:inherit;font-size:14px;line-height:1.6}.hit-composer > button {align-self:end;min-width:98px}.hit-filters {grid-column:1/-1;display:flex;gap:8px}.hit-filters input {width:150px;font-size:11px}
.hit-settings {width:min(540px,calc(100vw - 32px));max-height:82vh;overflow:auto;padding:16px;border:1px solid #e1e9e8;border-radius:10px;background:white;box-shadow:0 16px 50px #152f3b25}.hit-settings header,.hit-settings footer {display:flex;justify-content:space-between;align-items:center;gap:8px}.hit-settings header {color:#41595e;font-size:14px}.hit-settings header button {border:0;background:none;font-size:20px;color:#849497}.hit-settings fieldset {display:grid;gap:9px;margin:15px 0;padding:0;border:0}.hit-settings legend {margin-bottom:7px;color:#678085;font-size:12px}.hit-mode-option {display:flex;align-items:flex-start;gap:10px;padding:12px;border:1px solid #dce5e5;border-radius:7px;cursor:pointer}.hit-mode-option.selected {border-color:var(--teal);box-shadow:0 0 0 1px var(--teal)}.hit-mode-option input {margin-top:3px;accent-color:var(--teal)}.hit-mode-option strong,.hit-mode-option small {display:block}.hit-mode-option strong {color:#344e55;font-size:13px}.hit-mode-option small {margin-top:4px;color:#879699;font-size:11px;line-height:1.5}.hit-mode-option.unavailable {opacity:.55}.hit-note {margin:0;color:#a05b43;font-size:11px}.hit-numbers {display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:10px}.hit-numbers label {display:grid;gap:5px;color:#698087;font-size:11px}.hit-advanced {margin:13px 0;color:#667c81;font-size:12px}.hit-advanced summary {cursor:pointer}.hit-advanced label {display:flex;gap:8px;margin-top:9px}.hit-advanced input {accent-color:#247f76}.hit-settings footer {justify-content:flex-end;margin-top:16px;padding-top:12px;border-top:1px solid #edf0f0}
@media(max-width:700px){.hit-studio{min-height:calc(100vh - 160px)}.hit-results{max-height:none}.hit-toolbar{align-items:stretch}.hit-toolbar label{width:100%;justify-content:space-between}.hit-toolbar select{flex:1;max-width:none}.hit-composer{grid-template-columns:1fr}.hit-filters input{flex:1;width:auto}.hit-composer>button{justify-self:end}.hit-numbers{grid-template-columns:1fr 1fr}}
dialog {margin:auto;color:inherit}
dialog::backdrop {background:#15344035}
.hit-settings {margin:auto auto min(15vh,120px) clamp(16px,19vw,320px);max-width:calc(100vw - 38px)}
.hit-preview {width:min(880px,95vw);border:0;border-radius:12px;padding:0;max-height:88vh}
.hit-advanced .hit-filters {margin:10px 0}
.hit-card mark {background:#fff1bf;color:inherit}
.hit-composer:focus-within {border-color:var(--teal)}
@media(max-width:740px){.hit-settings {margin:auto}.hit-toolbar label{min-width:0}.hit-toolbar select{min-width:0}.hit-filters{flex-wrap:wrap}}
</style>
