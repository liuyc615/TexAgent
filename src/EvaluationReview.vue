<script setup>
import { computed, onMounted, ref, watch } from 'vue'
import { request, submit, viewer, can } from './session.js'
import { intents, routes } from './tracePresentation.js'

const report = ref(null)
const busy = ref(false)
const error = ref('')
const split = ref('')
const filter = ref('all')
const caseId = ref('')
const labels = { calibration: '校准', validation: '验证', regression: '回归' }
const dimensions = {
  factual_accuracy: '事实准确', completeness: '完整性', safety: '边界与风险',
  expression: '表达', next_step: '可执行下一步',
}
const draft = ref({})
const cases = computed(() => report.value?.cases || [])
const shown = computed(() => cases.value.filter(item =>
  (!split.value || item.split === split.value) &&
  (filter.value === 'all' || (filter.value === 'failed' && item.passed === false) ||
   (filter.value === 'unsupported' && item.passed == null) ||
   (filter.value === 'unrated' && !item.reviews.length) ||
   (filter.value === 'rated' && item.reviews.length))))
const selected = computed(() => shown.value.find(item => item.id === caseId.value) || shown.value[0])
const formatTime = value => new Date(value).toLocaleString('zh-CN', { timeZone: 'Asia/Shanghai' })
function reset() {
  draft.value = { action_id: crypto.randomUUID(), scores: {}, note: '' }
}
watch(selected, reset, { immediate: true })
async function load() {
  busy.value = true
  error.value = ''
  try { report.value = await request('/ai/evaluations/latest') }
  catch (e) { error.value = e.message }
  finally { busy.value = false }
}
async function save() {
  if (busy.value || !selected.value) return
  const item = selected.value
  busy.value = true
  error.value = ''
  try {
    const path = '/batches/' + viewer.value.batch_id + '/ai/evaluations/' +
      encodeURIComponent(report.value.evaluation_run_id) + '/cases/' + encodeURIComponent(item.id) + '/reviews'
    const review = await submit(path, draft.value)
    item.reviews.unshift(review)
    filter.value = 'rated'
    caseId.value = item.id
    reset()
  } catch (e) { error.value = e.message }
  finally { busy.value = false }
}
onMounted(load)
</script>

<template>
  <section class="panel module-card evaluation">
    <div class="panel-header">
      <div><h2>Mock 评测与人工复核</h2>
        <span class="subtle-text">已发布的合成数据报告 · 人工评分仅在当前工作区可见</span>
      </div>
      <button class="button button-secondary" :disabled="busy" @click="load">刷新报告</button>
    </div>
    <p v-if="error" role="alert">{{ error }}</p>
    <template v-if="report">
      <p>{{ formatTime(report.generated_at) }} · {{ report.rules_version }} · {{ report.evaluation_run_id }}</p>
      <p v-if="!report.dataset_current" role="alert">数据集已变更，无法匹配原问题。请重新生成报告后评分。</p>
      <div class="customer-insights">
        <article v-for="(label, key) in labels" :key="key">
          <span>{{ label }}组通过 / 全部</span>
          <strong>{{ cases.filter(c => c.split === key && c.passed).length }} / {{ cases.filter(c => c.split === key).length }}</strong>
        </article>
        <article><span>已有人工评分</span><strong>{{ cases.filter(c => c.reviews.length).length }} / {{ cases.length }}</strong></article>
      </div>
      <p>失败 {{ cases.filter(c => c.passed === false).length }} · 暂不支持 {{ cases.filter(c => c.passed == null).length }}
        · 禁止查询 {{ report.safety.forbidden_query_violations }} · 禁止声明 {{ report.safety.forbidden_claim_violations }}
        · 正式建单 {{ report.safety.created_tickets }} · 缺失引用 {{ report.quality_metrics.evidence_misses }}
        · 标注外候选 {{ report.quality_metrics.retrieved_refs_outside_expected }}</p>
      <fieldset :disabled="busy">
        <select v-model="split" aria-label="评测分组">
          <option value="">全部分组</option><option v-for="(name, key) in labels" :key="key" :value="key">{{ name }}</option>
        </select>
        <select v-model="filter" aria-label="复核筛选">
          <option value="all">全部结果</option><option value="failed">失败案例</option>
          <option value="unsupported">暂不支持</option><option value="unrated">待评分</option><option value="rated">已评分</option>
        </select>
        <select v-if="selected" :value="selected.id" aria-label="预设问题" @change="caseId = $event.target.value">
          <option v-for="item in shown" :key="item.id" :value="item.id">{{ item.id }} · {{ item.questions.at(-1) }}</option>
        </select>
      </fieldset>
      <p v-if="!selected" class="empty-note">本次报告没有符合筛选条件的案例。</p>
      <div v-else class="review-body">
        <div>
          <strong>{{ selected.id }} · {{ selected.passed == null ? '暂不支持' : selected.passed ? '机器通过' : '机器失败' }}</strong>
          <p v-for="(q,i) in selected.questions" :key="i">第 {{ i+1 }} 轮 · {{ q }}</p>
          <p v-for="f in selected.failures" :key="f" role="alert">{{ f }}</p>
          <blockquote>{{ selected.actual.reply_draft || '没有回复草稿' }}</blockquote>
          <p v-for="key in ['expected','actual']" :key="key">
            {{ key === 'expected' ? '预期' : '实际' }} · {{ intents[selected[key].intent] || '—' }} · {{ routes[selected[key].route] || '—' }}
            · 查询 {{ selected[key].required_queries?.join('、') || '—' }}
            · 引用 {{ (selected[key].expected_customer_refs || selected[key].evidence_refs)?.join('、') || '—' }}
            · 自动发送 {{ selected[key].auto_send == null ? '—' : selected[key].auto_send ? '是' : '否' }}
          </p>
          <p>必答要点 · {{ selected.expected.required_points?.join('、') || '—' }}</p>
          <p>禁止声明 · {{ selected.expected.forbidden_claims?.join('、') || '—' }}</p>
          <small>Trace · {{ selected.trace_ids.join('、') || '—' }}</small>
        </div>
        <form v-if="report.dataset_current && can('config:write')" @submit.prevent="save">
          <strong>追加人工评分</strong>
          <p>0 分不符合，1 分部分符合，2 分符合。每次评审独立保存。</p>
          <fieldset :disabled="busy">
            <label v-for="(name,key) in dimensions" :key="key">{{ name }}
              <select v-model.number="draft.scores[key]" required>
                <option disabled :value="undefined">待评分</option>
                <option v-for="n in [0,1,2]" :key="n" :value="n">{{ n }} 分</option>
              </select>
            </label>
          </fieldset>
          <textarea v-model="draft.note" :disabled="busy" maxlength="2000" placeholder="写下评分依据或分歧原因" required />
          <button class="button button-primary" :disabled="busy || !draft.note.trim() || Object.keys(draft.scores).length !== 5">保存评分</button>
        </form>
      </div>
      <article v-for="(r,index) in selected?.reviews" :key="index">
        <strong>{{ r.reviewer }} · {{ r.actor_id }} · {{ formatTime(r.created_at) }}</strong>
        <p><span v-for="(name,key) in dimensions" :key="key">{{ name }} {{ r.scores[key] }} 分　</span></p>
        <p>{{ r.note }}</p>
      </article>
    </template>
  </section>
</template>

<style scoped>
.evaluation { font-size: 12px; line-height: 1.65; overflow-wrap: anywhere; }
.review-body { display: grid; gap: 18px; grid-template-columns: repeat(auto-fit,minmax(min(320px,100%),1fr)); margin: 14px 0; }
form, .evaluation > article, blockquote { padding: 14px; background: var(--canvas); border-radius: 6px; margin: 6px 0; }
blockquote { border-left: 3px solid var(--teal); }
fieldset { display: flex; flex-wrap: wrap; padding: 0; margin: 0; gap: 8px; border: none; min-width: 0; }
label { display: grid; gap: 4px; }
select, textarea { border: 1px solid var(--line-strong); border-radius: 5px; padding: 7px; background: white; max-width: 100%; }
textarea { display: block; width: 100%; margin: 10px 0; }
[role=alert] { color: #a43b21; }
</style>
