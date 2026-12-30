<script setup>
import { computed, onMounted, ref } from 'vue'
import { request, submit } from './session.js'
import { formatDateTime } from './dateTime.js'
import { fullSuite } from './evalInsights.js'
import { intents, routes } from './tracePresentation.js'

const props = defineProps({ page:String, root:String, datasets:Array, datasetId:String, runs:Array })
const emit = defineEmits(['open', 'dataset', 'source'])
const schedule = ref(null), selectedDataset = ref(''), time = ref('09:00')
const autoLimit = ref(0), autoCategory = ref('review')
const day = ref(-1), enabled = ref(false), category = ref('review'), limit = ref(5)
const issues = ref([]), selected = ref(''), annotation = ref(''), confirmed = ref(false)
const notice = ref(''), error = ref(''), busy = ref(false), verification = ref('')
const issue = computed(() => issues.value.find(i => i.id === selected.value))
const eligible = computed(() => props.datasets.filter(d => d.splits.validation && d.splits.regression)
  .sort((a,b)=>Number(fullSuite(b))-Number(fullSuite(a)) || b.total-a.total))
const completed = computed(() => props.runs.filter(r => r.status==='completed' &&
  r.dataset_id===issue.value?.dataset_id && r.snapshot.mode==='mock'))
const labels = { review:'人工审核', handoff:'转人工', fallback:'模型回退', failed:'执行失败' }
const post = (url, body) => submit(props.root+url, {action_id:crypto.randomUUID(), ...body})
async function perform(fn) {
  if (busy.value) return
  busy.value = true
  notice.value = error.value = ''
  try { await fn() } catch (e) { error.value = e.message }
  finally { busy.value = false }
}
async function loadSchedule() {
  const s = schedule.value = await request(props.root+'/schedule')
  selectedDataset.value = s.dataset_id || eligible.value.find(fullSuite)?.id || ''
  enabled.value = s.enabled
  autoLimit.value = s.sample_limit || 0
  autoCategory.value = s.sample_category || 'review'
  day.value = s.weekday ?? -1
  time.value = [Math.floor(s.minute/60),s.minute%60].map(n=>String(n).padStart(2,'0')).join(':')
}
async function save() {
  const [h,m] = time.value.split(':').map(Number)
  await post('/schedule', { revision:schedule.value.revision, dataset_id:selectedDataset.value, minute:h*60+m,
    weekday:day.value < 0 ? null : day.value, enabled:enabled.value, sample_limit:autoLimit.value, sample_category:autoCategory.value })
  await loadSchedule()
  notice.value = enabled.value ? '定时验收已启用' : '定时验收已停用'
}
function selectIssue(id) {
  selected.value = id
  annotation.value = JSON.stringify(issue.value?.annotation, null, 2)
  confirmed.value = false
  verification.value = ''
}
async function loadIssues() {
  issues.value = (await request(props.root+'/issues')).items
  selectIssue(issue.value?.id || issues.value[0]?.id || '')
}
async function sample() {
  const result = await post('/issues/sample', {category:category.value, limit:limit.value})
  selected.value = ''
  await loadIssues()
  notice.value = '已新增 '+(result.count ?? 0)+' 条脱敏样本'
}
async function replay() {
  const result = await post('/issues/'+selected.value+'/replay', {annotation:annotation.value, synthetic_confirmed:confirmed.value})
  await loadIssues()
  emit('open',result.id)
  notice.value = '已提交独立复现，完成后刷新样本查看结果'
}
async function promote() {
  const result = await post('/issues/'+selected.value+'/promote', {dataset_id:props.datasetId, replay_id:issue.value.replay_id})
  emit('dataset', result.id)
  await loadIssues()
  notice.value = '已发布新题集，原题集和原有排期保持不变'
}
async function verify() {
  await post('/issues/'+selected.value+'/verify', {run_id:verification.value})
  await loadIssues()
  notice.value = '已关联通过的复测记录'
}
onMounted(()=>perform(async()=>{ await loadSchedule(); await loadIssues() }))
</script>
<template>
  <section class="panel module-card ops">
    <details v-show="page==='schedule'" open>
      <summary>定时验收　<span>{{ schedule?.enabled ? '下次 '+formatDateTime(schedule.next_at) : '未启用' }} · Asia/Shanghai</span></summary>
      <p>仅执行 Mock 验证组与回归组，使用任务启动时已发布的策略。服务恢复后，错过的时段合并补跑一次。</p>
      <form v-if="schedule" @submit.prevent="perform(save)">
        <select aria-label="定时题集" v-model="selectedDataset" required>
          <option value="" disabled>选择验证与回归题集</option>
          <option v-for="d in eligible" :key="d.id" :value="d.id">{{ d.name }} · {{ d.digest.slice(0,8) }}</option>
        </select>
        <select aria-label="执行频率" v-model.number="day"><option :value="-1">每天</option>
          <option v-for="(v,i) in '一二三四五六日'" :key="v" :value="i">每周{{ v }}</option>
        </select>
        <input type="time" required aria-label="执行时间" v-model="time"/>
        <label>同步脱敏采样 <input type="number" min="0" max="50" required v-model.number="autoLimit"/> 条（0 关闭）</label>
        <select v-if="autoLimit" aria-label="自动采样类别" v-model="autoCategory"><option v-for="(v,k) in labels" :key="k" :value="k">{{ v }}</option></select>
        <label><input type="checkbox" v-model="enabled"/>启用</label>
        <button class="button button-primary" :disabled="busy || !selectedDataset">保存排期</button>
        <button type="button" class="button button-secondary" @click="perform(loadSchedule)">刷新排期</button>
        <button type="button" v-if="schedule.last_run" class="button button-secondary" @click="emit('open',schedule.last_run)">上次运行</button>
      </form>
    </details>
    <details v-show="page==='issues'" open>
      <summary>问题回流　<span>已采样 {{ issues.length }} 条 · 合成复现与回归入库</span></summary>
      <p>仅从本工作区授权范围内抽取近期记录，跳过已采样项。保留来源编号和分类，原始消息、草稿及客户身份不进入题集。</p>
      <form @submit.prevent="perform(sample)">
        <select aria-label="问题类别" v-model="category"><option v-for="(v,k) in labels" :key="k" :value="k">{{ v }}</option></select>
        <label>最多 <input type="number" min="1" max="50" required v-model.number="limit"/> 条</label>
        <button class="button button-primary" :disabled="busy">抽取脱敏样本</button>
        <button type="button" class="button button-secondary" @click="perform(loadIssues)">刷新样本</button>
      </form>
      <template v-if="issue">
        <select aria-label="脱敏样本" :value="selected" @change="selectIssue($event.target.value)">
          <option v-for="i in issues" :value="i.id" :key="i.id">{{ i.verified_id ? '已验证' : i.dataset_id ? '已入库' : i.reproduced ? '已复现' : '待核对' }} · {{ intents[i.sample.intent] }} · {{ routes[i.sample.route] }} · {{ i.source_id }}</option>
        </select>
        <p>来源 {{ issue.source_id }} · {{ labels[issue.sample.category] }} · {{ issue.sample.edited ? '草稿经编辑' : '草稿未修改' }}</p>
        <button class="button button-secondary" @click="emit('source',issue.conversation_id)">查看授权会话</button>
        <button v-if="issue.replay_id" class="button button-secondary" @click="emit('open',issue.replay_id)">查看复现 {{ issue.replay_id.slice(0,8) }}</button>
        <template v-if="!issue.dataset_id">
          <p>以下是按意图推荐的合成样例。请改写问题、预期和场景来复现缺陷，禁止粘贴真实信息。题号和回归分组由系统指定。</p>
          <textarea aria-label="合成用例标注" rows="12" v-model="annotation" @input="confirmed=false" maxlength="16000"/>
          <div class="row">
            <label><input type="checkbox" v-model="confirmed"/>已核对为合成数据</label>
            <button class="button button-primary" :disabled="busy || !confirmed" @click="perform(replay)">运行 Mock 复现</button>
            <button v-if="issue.reproduced" class="button button-secondary" :disabled="busy || !datasetId || annotation!==JSON.stringify(issue.annotation,null,2)" @click="perform(promote)">追加到所选题集并生成新版本</button>
          </div>
        </template>
        <div v-else class="row">
          <button class="button button-secondary" @click="emit('dataset',issue.dataset_id)">选中入库版本</button>
          <button v-if="issue.verified_id" class="button button-secondary" @click="emit('open',issue.verified_id)">查看修复验证</button>
          <template v-else>
            <select aria-label="修复验证运行" v-model="verification"><option disabled value="">选择入库版本的复测</option>
              <option v-for="r in completed" :key="r.id" :value="r.id">{{ formatDateTime(r.created_at) }} · {{ r.id.slice(0,8) }}</option>
            </select>
            <button class="button button-primary" :disabled="!verification || busy" @click="perform(verify)">验证修复</button>
          </template>
        </div>
      </template>
    </details>
    <p v-if="error" role="alert">{{ error }}</p><p v-if="notice" role="status">{{ notice }}</p>
  </section>
</template>
<style scoped>
.ops{font-size:13px;min-width:0}
details+details{border-top:1px solid #e4ebf0;padding-top:12px;margin-top:12px}
summary{cursor:pointer;font-weight:600;color:#1a4050}
summary span,p{font-weight:400;color:#65788d}
form,.row{display:flex;flex-wrap:wrap;gap:10px;align-items:center;margin:12px 0}
input:not([type=checkbox]),select,textarea{padding:7px 9px;border-radius:7px;max-width:100%;border:1px solid #d8e1ea;background:white;color:inherit}
textarea{width:100%;font:12px/1.6 monospace}p[role=alert]{color:#b74428}
</style>
