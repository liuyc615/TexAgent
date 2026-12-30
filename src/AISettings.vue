<script setup>
import { computed, nextTick, ref, watch } from 'vue'
import { onBeforeRouteLeave } from 'vue-router'
import { request, submit, can, viewer } from './session.js'
import { amount, blockers, changes, copy, labels, modeOf, modes } from './aiPolicy.js'
import { formatDateTime } from './dateTime.js'
import { intents } from './tracePresentation.js'
import ModelLibrary from './ModelLibrary.vue'
import EvaluationReview from './EvaluationReview.vue'
import AIDebug from './AIDebug.vue'

const library = ref(), models = ref([])
const props = defineProps({ config: Object, batchId: String })
const emit = defineEmits(['notice', 'refresh'])
const tabs = ['模型配置', '回复策略', '提示词', '知识检索', '调试', '评测', '版本记录']
const tab = ref(tabs[0])
const base = ref({}), draft = ref({}), version = ref(null)
const busy = ref(false), probe = ref(null), error = ref(''), stale = ref(false)
const pending = computed(() => changes(base.value, draft.value))
const dirty = computed(() => Object.keys(pending.value).length > 0)
const draftKey = 'texagent:ai:' + props.batchId + ':' + viewer.value.user_id
const saved = ref(null)
try { saved.value = JSON.parse(sessionStorage.getItem(draftKey)) } catch { /* Storage may be disabled. */ }
function clearSaved() {
  saved.value = null
  try { sessionStorage.removeItem(draftKey) } catch { /* No storage available. */ }
}
function saveDraft() {
  try {
    const snapshot = { version: version.value, options: copy(draft.value) }
    sessionStorage.setItem(draftKey, JSON.stringify(snapshot))
    saved.value = snapshot
    emit('notice', '草稿已保存在当前标签页')
  } catch { error.value = '浏览器不允许保存草稿' }
}
const testingRank = ref(false)
const rankMessage = ref('')
async function testRank() {
  testingRank.value = true
  rankMessage.value = ''
  try {
    const data = await submit('/ai/reranker-test', {})
    rankMessage.value = (data.matched ? '测试通过，规格片段排名第一' : '模型已响应，示例排序未达预期') + ' · ' + data.elapsed_ms + ' ms'
  } catch (e) { rankMessage.value = e.message }
  finally { testingRank.value = false }
}
const form = ref(null)
async function validate() {
  const field = form.value.querySelector('input:invalid')
  if (!field) return true
  const section = field.closest('section')
  tab.value = tabs[[...form.value.querySelectorAll('fieldset > section')].indexOf(section)]
  await nextTick()
  field.reportValidity()
  return false
}
const issues = computed(() => blockers(props.config))
const mode = computed({
  get: () => modeOf(draft.value),
  set(value) {
    draft.value.auto_paused = value === 'paused'
    draft.value.suggest_only = value === 'suggest'
  },
})
const routes = [
  ['greeting','问候','固定话术'], ['stock','库存查询','型号、色号齐全且库存有效'],
  ['spec','产品规格','仅限有充分依据的规则回复'], ['order','订单进度','有订单号时始终人工审核'],
]
const prompts = [
  ['reply_instructions', '回复生成', '客户消息、意图、处理路由和公开依据', '例如，先直接回答问题，再用一句话说明需要客户补充的信息。'],
  ['intent_instructions', '意图识别', '客户消息和规则识别的实体', '例如，关注面料缩水、水洗后尺寸变化等质量反馈。'],
]
function reset() {
  if (!props.config?.options) return
  base.value = copy(props.config.options)
  draft.value = copy(base.value)
  version.value = props.config.policy_version
  error.value = ''
  stale.value = false
}
watch(() => props.config, c => {
  if (!dirty.value) reset()
  else if (c?.policy_version !== version.value) stale.value = true
}, { immediate: true })
watch(tab, () => { error.value = '' })
onBeforeRouteLeave(() => !viewer.value || !dirty.value ||
  (saved.value?.options && !Object.keys(changes(saved.value.options, draft.value)).length) || window.confirm('离开将放弃未发布的 AI 配置，确认离开？'))
function restore(entry) {
  if (dirty.value && !window.confirm('用此版本覆盖当前未发布的修改？')) return
  draft.value = { ...copy(base.value), ...copy(entry.options) }
  tab.value = '回复策略'
  emit('notice', '已载入 v' + entry.version + '，确认发布后生效')
}
const trialDatasets = ref([]), trialDataset = ref(''), trialMessage = ref('')
const releaseRoot = () => '/batches/'+props.batchId+'/ai/evaluations'
const releaseBody = () => ({version:version.value, options:pending.value})
watch(pending, () => { trialMessage.value = '' })
function checkText(result) {
  return [result.decision, result.dataset, ...(result.reasons || []),
    result.unsupported?.length ? '未覆盖 '+result.unsupported.map(k => labels[k] || k).join('、') : '',
    result.run_id?.slice(0,8)].filter(Boolean).join(' · ')
}
async function trial() {
  busy.value = true
  try {
    if (!trialDataset.value) {
      const response = await request(releaseRoot()+'/datasets')
      trialDatasets.value = response.items.filter(d=>d.splits.validation && d.splits.regression)
      trialDataset.value = trialDatasets.value[0]?.id || ''
      trialMessage.value = trialDataset.value ? '选择题集后运行草稿验收' : '请先在评测中台载入内置题集'
      return
    }
    const result = await submit(releaseRoot()+'/release/trial', { ...releaseBody(), action_id:crypto.randomUUID(), dataset_id:trialDataset.value })
    trialMessage.value = 'Mock 验收已启动 · '+result.id.slice(0,8)+' · 不会修改当前配置'
  } catch (e) { trialMessage.value = e.message }
  finally { busy.value = false }
}
async function checkRelease() {
  busy.value = true
  try { trialMessage.value = checkText(await submit(releaseRoot()+'/release/check',releaseBody())) }
  catch (e) { trialMessage.value = '验收信息不可用 · '+e.message }
  finally { busy.value = false }
}
async function publish() {
  if (busy.value || !dirty.value || stale.value || !(await validate())) return
  const snapshot = JSON.stringify(releaseBody())
  await checkRelease()
  if (snapshot !== JSON.stringify(releaseBody()) || stale.value) return
  const fields = Object.keys(pending.value).map(k => labels[k]).join('、')
  const warning = pending.value.auto_paused ? '暂停会使所有待审核回复草稿失效，当前约 ' + props.config.pending_drafts + ' 条。' : ''
  if (!window.confirm('发布前检查 · '+trialMessage.value+'\n此检查仅提供建议，继续将发布配置。\n将向当前批次发布以下修改：' + fields + '。' + warning + '确认发布？')) return
  busy.value = true
  error.value = ''
  try {
    const result = await submit('/batches/' + props.batchId + '/workspace', {
      action_id: crypto.randomUUID(), expected_version: version.value, ...pending.value,
    })
    clearSaved()
    version.value = result.workspace.version
    base.value = copy(draft.value)
    emit('notice', '已发布 v' + version.value + (result.invalidated_reply_drafts ? '，已作废 ' + result.invalidated_reply_drafts + ' 条草稿' : ''))
    emit('refresh')
  } catch (e) {
    error.value = e.message
    if (e.status === 409) { stale.value = true; emit('refresh') }
  } finally { busy.value = false }
}
function describe(key, value) {
  if (key === 'stock_max_age_minutes' || key === 'context_ttl_minutes') return value + ' 分钟'
  if (Array.isArray(value)) return value.map(v => intents[v] || v).join('、') || '全部审核'
  if (typeof value === 'boolean') return value ? '开启' : '关闭'
  return value === '' ? '使用基础提示词' : value
}
</script>

<template>
  <section v-if="!config?.options" class="panel module-card">未读取到完整配置，请检查后端版本后重试。<button class="text-button" @click="emit('refresh')">刷新</button></section>
  <div v-else class="ai-settings">
    <div class="ai-summary panel">
      <div><small>当前模型</small><strong>{{ config.model || '本地规则' }}</strong></div>
      <div><small>模型调用</small><strong :class="{ warn: issues.length || probe?.error_code }">{{ issues.length ? '暂不可用' : probe?.error_code ? '测试失败' : probe ? '测试通过' : '待测试' }}</strong></div>
      <div><small>已发布策略 · v{{ version }}</small><strong>{{ modes[modeOf(base)] }}</strong></div>
      <div><small>近 30 天预算占用</small><strong>{{ config.rolling_budget_used_cny == null ? '暂不可用' : amount(config.rolling_budget_used_cny) }}{{ config.rolling_budget_cny ? ' / '+amount(config.rolling_budget_cny) : '' }}</strong></div>
    </div>
    <nav class="ai-tabs" aria-label="AI 配置分区">
      <button v-for="t in tabs" :key="t" :aria-pressed="tab === t" @click="tab = t">{{ t }}</button>
    </nav>
    <p v-if="stale" class="ai-warning">策略已变更。请先复制需要保留的内容，再<button type="button" @click="reset">载入最新配置</button>。</p>
    <p v-if="error" class="ai-warning" role="alert">{{ error }}</p>
    <div v-if="saved?.options" class="ai-actions">
      <small>本标签页的草稿基于 v{{ saved.version }}{{ saved.version !== version ? '，版本已变化，请核对差异' : '' }}</small>
      <button class="text-button primary" @click="restore(saved)">载入草稿</button>
      <button class="text-button" @click="clearSaved">移除草稿</button>
    </div>
    <form ref="form" novalidate @submit.prevent="publish">
      <fieldset :disabled="busy || !can('config:write')">
        <section v-show="tab === '模型配置'">
          <ModelLibrary ref="library" :config="config" :issues="issues" @items="models=$event"
            @refresh="emit('refresh')" @notice="emit('notice',$event)" @probe="probe=$event"/>
        </section>
        <section v-show="tab === '回复策略'" class="ai-columns">
          <article class="panel ai-card">
            <h2>模型运行参数</h2>
            <p>模型生成的回复草稿始终需要客服审核。关闭模型生成后按规则处理。</p>
            <label class="ai-switch"><input type="checkbox" v-model="draft.generation_enabled">模型生成回复草稿</label>
            <label class="ai-switch"><input type="checkbox" v-model="draft.understanding_enabled">模型识别客户意图</label>
            <label class="ai-switch"><input type="checkbox" v-model="draft.planning_enabled">模型规划多步查询</label>
            <small>库存、订单和规格组合查询可由模型安排顺序与依赖，单独计入模型预算。关闭时按规则安排。多步结果均需人工审核。</small>
            <div class="ai-grid">
              <label>意图最低置信度<input type="number" min="0.8" max="1" step="any" required :disabled="!draft.understanding_enabled" v-model.number="draft.intent_confidence"><small>{{ draft.understanding_enabled ? '0.8–1，低于阈值转审核' : '开启模型意图识别后生效' }}</small></label>
              <label>生成温度<input type="number" min="0" max="2" step="any" required v-model.number="draft.temperature"><small>0–2，越低越稳定</small></label>
              <label>最大输出 Token<input type="number" min="64" max="4096" required v-model.number="draft.max_tokens"><small>64–4096</small></label>
              <label>单轮超时（秒）<input type="number" min="0.001" max="120" step="any" required v-model.number="draft.timeout_seconds"><small>大于 0，最多 120 秒</small></label>
            </div>
            <label class="ai-switch"><input type="checkbox" v-model="draft.retry_enabled">可恢复的调用失败时，在剩余时间和预算内重试一次</label>
          </article>
          <article class="panel ai-card">
          <h2>全局回复模式</h2>
          <div class="ai-options"><label v-for="(label,key) in modes" :key="key"><input type="radio" v-model="mode" :value="key" name="reply-mode">{{ label }}</label></div>
          <p>{{ mode === 'paused' ? '启用暂停将作废待审核回复草稿，新消息进入人工审核。' : mode === 'suggest' ? '保留待审核草稿，新消息只生成建议。' : '仅允许以下勾选的低风险规则回复或追问自动发送。' }}</p>
          <div v-for="row in routes" :key="row[0]" class="ai-route">
            <strong>{{ row[1] }}</strong><span>{{ row[2] }}</span>
            <label><input type="checkbox" v-model="draft.auto_intents" :disabled="mode !== 'auto'" :value="row[0]">{{ row[0] === 'order' ? '允许追问订单号' : '允许自动回复' }}</label>
          </div>
          <div class="ai-route"><strong>质量、认证、售后、交期</strong><span>包含赔偿诉求和多意图风险</span><b>强制人工审核</b></div>
          <label class="ai-stock">会话记忆有效期（分钟）<input v-model.number="draft.context_ttl_minutes" type="number" min="5" max="120" required><small>5–120，对新建立的待补信息和库存查询生效</small></label>
          <label class="ai-stock">库存有效期（分钟）<input v-model.number="draft.stock_max_age_minutes" type="number" min="1" max="30" required><small>1–30，库存过期后转人工核实</small></label>
          </article>
        </section>
        <section v-show="tab === '提示词'" class="ai-columns">
          <article v-for="[key,title,inputs,example] in prompts" :key="key" class="panel ai-card">
            <h2>{{ title }} · 补充要求</h2><p>系统自动提供{{ inputs }}。留空沿用基础指令。</p>
            <textarea :aria-label="title + '提示词'" v-model="draft[key]" rows="9" maxlength="1000" :placeholder="example"></textarea>
            <small>{{ draft[key]?.length || 0 }} / 1000 · 不要填写密码、密钥或客户隐私</small>
            <p>基础版本 {{ config.prompt_version }}。事实校验、数据权限和人工审核限制始终生效。</p>
          </article>
        </section>
        <section v-show="tab === '知识检索'" class="panel ai-card">
          <h2>检索模型</h2>
          <div class="ai-grid">
            <label v-for="(label,kind) in {embedding:'向量模型',reranker:'重排序模型'}" :key="kind">{{ label }}
              <select :value="models.find(m=>m.kind===kind && m.default)?.id" @change="library.switchModel($event)">
                <option v-for="m in models.filter(m=>m.kind===kind && (m.default || m.enabled))" :key="m.id" :value="m.id" :disabled="!m.enabled">{{ m.name }}{{ m.enabled?'':'（未启用）' }}</option>
              </select>
            </label>
          </div>
          <p>模型切换确认后立即生效。<button type="button" class="text-button" @click="tab='模型配置'">管理模型</button></p>
          <h2>知识召回</h2><p>用于客户问答和人工辅助。未找到充分依据时交由人工审核。</p>
          <label class="ai-switch"><input type="checkbox" v-model="draft.query_rewrite_enabled">启用知识查询意图扩展词</label>
          <small>开启时在原问题后追加规则术语，辅助知识召回；关闭时直接使用原问题。型号和色号筛选不受影响，不额外调用模型。</small>
          <div class="ai-grid">
            <label>默认检索模式<select v-model="draft.retrieval_mode">
              <option value="keyword">全文检索</option>
              <option value="vector" :disabled="config.embedding_mode !== 'local'">向量检索</option>
              <option value="hybrid" :disabled="config.embedding_mode !== 'local'">混合检索</option>
            </select></label>
            <label>最终返回条数（Top K）<input type="number" min="1" max="10" required v-model.number="draft.knowledge_top_k"><small>1–10，公开与内部知识分别检索</small></label>
            <label v-show="draft.retrieval_mode !== 'keyword'">向量相似度阈值<input type="number" min="-1" max="1" step="any" required v-model.number="draft.knowledge_min_cosine"></label>
            <label v-show="draft.retrieval_mode !== 'vector'">关键词最低覆盖率<input type="number" min="0.000001" max="1" step="any" required v-model.number="draft.knowledge_min_lexical_score"></label>
          </div>
          <div class="rank-row">
            <label><input type="checkbox" v-model="draft.rerank_enabled" :disabled="!config.rerank_available || draft.retrieval_mode !== 'hybrid'"> 启用本地重排序</label>

            <button type="button" class="button button-secondary" :disabled="testingRank || !config.rerank_available" @click="testRank">{{ testingRank ? '测试中…' : '测试模型' }}</button>
          </div>
          <p v-if="rankMessage" role="status">{{ rankMessage }}</p>
          <div class="ai-grid" v-show="draft.retrieval_mode === 'hybrid'">
            <label>融合候选片段数<input type="number" min="10" max="40" required v-model.number="draft.reranker_top_n"><small>10–40，候选越多，处理时间越长</small></label>
            <label>重排序超时（毫秒）<input type="number" min="100" max="30000" required v-model.number="draft.reranker_timeout_ms"><small>100–30000，超时保留融合排序</small></label>
          </div>
          <p>重排序仅在混合检索至少召回两个候选片段时执行。规则调试只使用关键词检索。</p>
        </section>
      </fieldset>
      <div v-if="dirty" class="panel ai-publish" style="position:static">
        <span>发布前检查 · {{ trialMessage || '使用合成数据检查当前草稿的规则配置' }}</span>
        <select v-if="trialDatasets.length" v-model="trialDataset" aria-label="草稿验收题集">
          <option v-for="d in trialDatasets" :key="d.id" :value="d.id">{{ d.name }} · {{ d.digest.slice(0,8) }}</option>
        </select>
        <button type="button" class="button button-secondary" :disabled="busy || stale" @click="trial">{{ trialDataset ? '运行 Mock 验收' : '选择验收题集' }}</button>
        <button type="button" class="button button-secondary" :disabled="busy" @click="checkRelease">查看验收建议</button>
      </div>
      <div v-if="dirty" class="panel ai-publish">
        <span>未发布 · {{ Object.keys(pending).map(k => labels[k]).join('、') }}</span>
        <button type="button" class="button button-secondary" :disabled="busy" @click="reset">放弃修改</button>
        <button type="button" class="button button-secondary" :disabled="busy" @click="saveDraft">保存草稿</button>
        <button v-if="tab !== '调试'" type="button" class="button button-secondary" :disabled="busy" @click="tab = '调试'">试用修改</button>
        <button class="button button-primary" :disabled="busy || stale">发布配置</button>
      </div>
    </form>
    <AIDebug v-if="tab === '调试'" :options="pending" :version="version" :blocked="!!issues.length || stale" @refresh="emit('refresh')" />
    <template v-if="tab === '评测'">
      <RouterLink class="button button-primary" :to="{ name: 'evaluations', query: { policy: 'workspace' } }">进入评测中台 · 使用当前策略</RouterLink>
      <EvaluationReview />
    </template>
    <article v-if="tab === '版本记录'" class="panel ai-card">
      <h2>配置版本</h2><p>显示当前配置与历史版本的差异，最多保留 20 个版本。载入后可调试，发布时生成新版本。</p>
      <p v-if="!config.history.length">尚未发布过配置变更。</p>
      <details v-for="item in config.history" :key="item.version">
        <summary>v{{ item.version }} · {{ item.at ? formatDateTime(item.at) + ' · ' + item.actor : '首次修改前的配置' }}</summary>
        <p v-if="!Object.keys(changes(base,item.options)).length">与当前配置一致</p>
        <dl v-else><template v-for="(val,k) in changes(base,item.options)" :key="k"><dt>{{ labels[k] }}</dt><dd>{{ describe(k,base[k]) }} → {{ describe(k,val) }}</dd></template></dl>
        <button class="button button-secondary" :disabled="busy || !Object.keys(changes(base,item.options)).length" @click="restore(item)">载入此版本</button>
      </details>
    </article>
  </div>
</template>

<style scoped>
.ai-settings{display:grid;gap:16px;color:#263f45;font-size:13px;min-width:0}
.ai-summary{display:grid;grid-template-columns:repeat(4,1fr);padding:20px 0}
.ai-summary div{padding:0 22px;display:grid;gap:8px;border-right:1px solid #e2e9e7}
.ai-summary div:last-child{border:0}
.ai-summary strong{font-size:17px;overflow-wrap:anywhere}
.ai-settings small,.ai-card p,.ai-card dt{font-size:12px;color:#64777b;line-height:1.7}
.ai-settings .warn{color:#ab5b16}
.ai-tabs,.ai-actions,.ai-options,.ai-publish{display:flex;gap:12px;align-items:center;flex-wrap:wrap}
.ai-tabs{border-bottom:1px solid #dbe5e3;gap:22px}
.ai-tabs button{font:inherit;background:none;border:0;color:#53666b;border-bottom:3px solid transparent;padding:8px 2px 12px;cursor:pointer}
.ai-tabs button[aria-pressed=true]{border-color:#167962;color:#126f59;font-weight:700}
.ai-settings fieldset{padding:0;border:0;min-width:0;margin:0}
.ai-columns,.ai-grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:16px}
.ai-card{padding:22px;display:flex;flex-direction:column;gap:15px;min-width:0}
.ai-card h2,.ai-card p{margin:0}
.ai-card h2{font-size:16px}
.ai-grid label,.ai-stock{display:grid;gap:7px}
.ai-stock{max-width:310px}
.rank-row{display:flex;gap:14px;align-items:center;flex-wrap:wrap;margin:20px 0 14px;border-top:1px solid var(--line);padding-top:16px}
.rank-row button{margin-left:auto}
.ai-card select,.ai-card input[type=number],.ai-card textarea{box-sizing:border-box;width:100%;border:1px solid #d6e2de;border-radius:7px;padding:10px;font:inherit;color:inherit;background:white}
.ai-card input:disabled{background:#f0f4f3;color:#8b9b9e}
.ai-card input,.ai-card progress{accent-color:#147d67}
.ai-card progress{width:100%}
.ai-switch,.ai-options label,.ai-route label{display:flex;gap:7px;align-items:center}
.ai-route{display:grid;grid-template-columns:1fr 2fr 155px;gap:10px;padding:14px 0;border-top:1px solid #edf0ef}
.ai-card dl{display:grid;grid-template-columns:auto minmax(0,1fr);margin:0;gap:12px}
.ai-card dd{margin:0;text-align:right;white-space:pre-wrap;overflow-wrap:anywhere}
.ai-warning{background:#fff5e7;color:#87490c;padding:12px;border-radius:7px;line-height:1.7}
.ai-actions{margin-top:auto}
.ai-publish{margin-top:16px;padding:14px;position:sticky;bottom:8px;box-shadow:0 4px 18px #173c3212}
.ai-publish span{flex:1;min-width:135px}
.ai-settings button:disabled{opacity:.55;cursor:not-allowed}
.ai-card summary{cursor:pointer;padding:12px 0;border-top:1px solid #e2e9e7}
.ai-card details dl{margin:8px 0 14px}
@media(max-width:1050px){.ai-columns{grid-template-columns:1fr}.ai-summary{grid-template-columns:1fr 1fr;row-gap:16px}}
@media(max-width:680px){.ai-tabs{gap:10px}.ai-summary div{padding:0 12px}.ai-summary strong{font-size:14px}.ai-grid,.ai-route{grid-template-columns:1fr}.ai-card{padding:15px}}
</style>
