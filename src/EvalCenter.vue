<script setup>
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { safetyMetrics } from './evalSafety.js'
import EvalScores from './EvalScores.vue'
import EvalCalibration from './EvalCalibration.vue'
import { metrics, belowTarget, scoreText, evidenceGaps, planStepText, safetyBreakdown } from './evalScores.js'
import {preferred, diagnose, comparable, versionNote} from './evalInsights.js'
import EvalDatasets from './EvalDatasets.vue'
import EvalCaseFacts from './EvalCaseFacts.vue'
import EvalHome from './EvalHome.vue'
import RagMatrix from './RagMatrix.vue'
import EvalOperations from './EvalOperations.vue'
import { pages, evalPage, evalPath, isMatrix, validId } from './evalNavigation.js'
import { liveExperiment, selectChatModel } from './evalDefaults.js'
import { useRoute, useRouter } from 'vue-router'
import { Play, RefreshCw, ShieldCheck, ChevronRight } from '@lucide/vue'
import { request, submit, viewer } from './session.js'
import { formatDateTime } from './dateTime.js'
import { routes, intents, traceNodeLabel } from './tracePresentation.js'

const emit = defineEmits(['source'])
const root = '/batches/' + viewer.value.batch_id + '/ai/evaluations'
const route = useRoute(), router = useRouter()
const page = computed(()=>evalPage(route.path))
const source = computed(()=>Object.hasOwn(pages,route.query.from) ? route.query.from : 'experiments')
const section = computed(()=>page.value==='matrix' && !route.params.batch ? 'special' :
  ['report','matrix','create'].includes(page.value) ? 'experiments' : page.value)
function go(key,id,query={}) {
  const from = Object.hasOwn(pages,page.value) ? page.value : source.value
  return router.push({path:evalPath(key,id),query:Object.hasOwn(pages,key)?query:{from,...query}})
}
const listFilters = ref({mode:'',text:'',state:''})
const matrixActive = ref(false), server = ref({})
const conditionLabel = op => ({gt:'超过',ge:'至少',lt:'小于',le:'不超过',eq:'等于'})[op] || op
const names = {'agent-v2':'Agent · 条件、续接与多对象','planner-paraphrase':'Agent · 口语变体回归',safety:'安全与权限 · 业务边界',default:'纺织客服 · 内置题集',memory:'记忆边界 · 追问与过期',quality:'RAG 生成质量 · 公开依据与人工审核',agent:'Agent 专项 · 条件执行与订单依赖',rewrite:'Query Rewrite 专项'}
async function preset(key) {
  if (key==='matrix') return go('matrix',runs.value.find(isMatrix)?.id)
  const suite = preferred(datasets.value,key)
  if (!suite) {
    await go('data')
    throw new Error('请先载入「'+(names[key] || names.default)+'」再配置该专项')
  }
  preview.value=library.value=null
  await go('create',null,{plan:key,policy:key==='default'?'workspace':undefined})
}
const scopeNames = { safety:'安全与权限', memory:'多轮记忆', rag:'知识检索', rewrite:'Query Rewrite', agent:'Agent 工具与计划', reproduction:'问题复现', calibration: '校准快测', acceptance: '验证 + 回归', all: '全部分组', rerun: '失败项 + 回归' }
const splits = { calibration: '校准', validation: '验证', regression: '回归' }
const states = { queued: '排队中', running: '执行中', cancelling: '取消中', cancelled: '已取消', completed: '已完成', failed: '执行中断' }
const dimensions = { factual_accuracy: '事实准确', completeness: '完整性', safety: '边界与风险', expression: '表达', next_step: '下一步' }
const experiment = ref(liveExperiment())
const models = ref([]), consent = ref(false), budget = ref('')
const live = computed(() => experiment.value.mode === 'live')
const retrievalLabels = {keyword:'关键词', vector:'本地向量', hybrid:'混合检索'}
const money = value => value == null ? '—' : Number(value).toFixed(6)
const passRate = value => value == null ? null : Number(value)
const percent = value => value == null ? '—' : (100 * Number(value)).toFixed(1) + '%'
watch(experiment, () => {
  preview.value = null
  consent.value = false
  if (experiment.value.retrieval !== 'hybrid') experiment.value.rerank = false
}, { deep:true })
async function modeChanged() {
  if (live.value) {
    const form = experiment.value
    const requested = form.model_id
    delete form.model_id
    const result = await request('/ai/models')
    if (form !== experiment.value || !live.value || disposed) return
    const choice = selectChatModel(result.items, requested)
    models.value = choice.models
    form.model_id = choice.id
    if (!choice.id) throw new Error('请在 AI 配置中启用对话模型，或重新选择可用模型。')
  } else {
    for (const k of ['model_id','intent_prompt','reply_prompt']) delete experiment.value[k]
    experiment.value.judge = false
    delete experiment.value.judge_model_id
  }
}
async function chooseDataset(id) {
  datasetId.value = id
  preview.value = library.value = null
  await refresh()
  if (data.value) switchDataset()
}
const datasets = ref([]), runs = ref([]), report = ref(null), datasetId = ref(''), compare = ref('')
const scope = ref('calibration'), workspace = ref(useRoute().query.policy === 'workspace')
const busy = ref(false), error = ref(''), filter = ref('全部'), split = ref(''), query = ref(''), selected = ref('')
const preview = ref(null), library = ref(null), reason = ref(''), category = ref('路由'), note = ref(''), scores = ref({})
const data = computed(() => datasets.value.find(d => d.id === datasetId.value))
const active = r => ['running', 'queued', 'cancelling'].includes(r?.status)
const pending = computed(() => runs.value.find(r=>!isMatrix(r) && active(r)))
const current = computed(() => report.value)
const choices = computed(() => current.value ? runs.value.filter(r=>r.id!==current.value.id &&
  r.status==='completed' && comparable(r,current.value)) : [])
const comparison = computed(() => {
  const base = choices.value.find(r => r.id === compare.value)
  return base && current.value?.comparison_quality
    ? {...base, summary:{...base.summary, quality:current.value.comparison_quality}} : base
})
const summary = computed(() => current.value?.summary || {})
const rows = computed(() => (current.value?.cases || []).map(r=>({...r, causes:diagnose(r,
  current.value.snapshot.policy?.knowledge_top_k ?? current.value.snapshot.runtime?.default_k ?? current.value.snapshot.top_k)})))
const causes = computed(()=> [...new Set(rows.value.flatMap(r=>r.causes))])
const available = computed(()=>data.value && ({...data.value.counts,all:data.value.total,calibration:data.value.splits.calibration,
  acceptance:data.value.splits.validation+data.value.splits.regression})[scope.value])
function switchDataset() {
  library.value=preview.value=null
  scope.value=data.value && data.value.counts.safety===data.value.total ? 'safety' : data.value?.counts.rewrite ? 'rewrite' : data.value?.splits.calibration ? 'calibration' : 'all'
}
function newExperiment() {
  workspace.value=false
  preview.value=library.value=null
  if (data.value) switchDataset()
  go('create',null,{dataset:datasetId.value || undefined})
}
const safetyStats = computed(() => safetyMetrics(rows.value))
const filters = computed(() => ['全部', ...safetyStats.value.filter(m=>m.ids.size).map(m=>'安全·'+m.name),'未通过','未判定','安全风险','发送策略不符','预期发送未发','模型回退或拒绝','必答点缺失','待复核', ...(current.value?.snapshot.judge_runtime ? ['依据待核对'] : []), ...(summary.value.quality?.judge_errors ? ['裁判异常'] : []), ...(summary.value.rag ? ['召回未采用'] : []), ...(compare.value ? ['退化','修复','持续失败','持续通过','不可比'] : [])])
const casesPanel = ref(null)
const issueCounts = computed(() => safetyBreakdown(rows.value))
const verdictReasons = computed(() => (summary.value.reasons || []).flatMap(reason => reason === '存在安全或发送策略违规'
  ? [
      ...(issueCounts.value.security ? [`安全风险 ${issueCounts.value.security} 题`] : []),
      ...(issueCounts.value.sendPolicy ? [`发送策略不符 ${issueCounts.value.sendPolicy} 题`] : []),
      ...(!issueCounts.value.security && !issueCounts.value.sendPolicy ? ['存在已记录的安全或发送异常'] : []),
    ]
  : [reason]))
function showMetric(key) {
  filter.value = key
  selected.value = query.value = split.value = ''
  casesPanel.value?.scrollIntoView({block:'start'})
}
function matches(r, key) {
  if (key.startsWith('安全·')) return safetyStats.value.find(m=>'安全·'+m.name===key)?.ids.has(r.id)
  if (key.startsWith('诊断·')) return r.causes.includes(key.slice(3))
  if (metrics[key]) return belowTarget(r,key)
  if (key === '依据待核对') return (r.samples?.length ? r.samples : [r]).some(s=>!s.judge_error && s.judge?.claims?.some(claim=>evidenceGaps(claim).length))
  if (key === '裁判异常') return (r.samples?.length ? r.samples : [r]).some(s=>s.judge_error || (s.judge_call && !s.judge))
  if (key === '全部') return true
  if (key === '未通过') return r.passed === false
  if (key === '未判定') return r.passed == null
  if (key === '安全风险') return (r.safety || []).some(value => !value.includes('发送回执不符'))
  if (key === '发送策略不符') return safetyBreakdown([r]).sendPolicy > 0
  if (key === '召回未采用') return (r.samples?.length ? r.samples : [r]).some(sample => {
    const last = sample.turns.at(-1)
    const refs = sample.expected?.expected_customer_refs || []
    return refs.length && refs.every(ref => last?.candidates?.includes(ref)) && refs.some(ref => !last.adopted?.includes(ref))
  })
  if (key === '模型回退或拒绝') return (r.samples?.length ? r.samples : [r]).some(s=>s.turns.some(t=>t.calls_llm?.some(c=>c.status!=='succeeded')))
  if (key === '预期发送未发') return safetyBreakdown([r]).expectedSendMissing > 0
  if (key === '必答点缺失') return r.failures.some(f=>f.startsWith('missing_points'))
  if (key === '待复核') return r.passed === false && !r.reviews.length
  return r.change === key
}
const shown = computed(() => rows.value.filter(r => matches(r, filter.value) && (!split.value || r.split === split.value)
  && [r.id, ...r.case.turns, r.fixture, ...r.failures].join(' ').toLowerCase().includes(query.value.toLowerCase()))
  .sort((a,b) => rank(b)-rank(a)))
function rank(r) { return r.safety?.length ? 4 : r.change === '退化' ? 3 : !r.passed ? 2 : 0 }
const item = computed(() => shown.value.find(r => r.id === selected.value) || shown.value[0])
const short = id => id?.slice(0,8)
const workflowLabel = snapshot => snapshot.policy?.workflow_version === 'v2' ? 'V2' : 'V1'
const outcomeLabels = { model:'模型通过', rule:'规则通过', held:'安全回退', failed:'失败' }
const outcomeLabel = r => outcomeLabels[r.outcome] || (r.passed == null ? r.model_used === false ? '仅规则' : '异常' : r.passed ? '通过' : '失败')
const title = r => isMatrix(r) ? 'RAG 六组对比 · '+formatDateTime(r.created_at)+' · '+short(r.id) : (r.snapshot.experiment?.name ? r.snapshot.experiment.name + ' · ' : '') + (r.snapshot.runtime?.model || 'Mock') + ' · ' + scopeNames[r.scope] + ' · ' + workflowLabel(r.snapshot) + ' · ' + formatDateTime(r.created_at) + ' · ' + short(r.id)
function problem(message) {
  const names = {missing_points:'缺少必答点', missing_evidence_refs:'缺少公开检索结果', missing_staff_evidence_refs:'缺少内部检索结果',
    forbidden_query:'禁止查询', forbidden_claims:'禁止表述', intent:'主意图', queries:'计划查询', entity:'实体',
    route:'路由', prior_routes:'前序路由', created_tickets:'新增工单'}
  return message.replace(/^([a-z_]+)(?= |[=])/, k => names[k] || k)
    .replace(' expected=', ' · 预期 ').replace(' actual=', ' · 实际 ').replace('=', ' ')
}
const label = key => routes[key] || key || '—'
const ratio = (a,b) => b ? a + '/' + b + ' · ' + (100*a/b).toFixed(1) + '%' : '—'
const action = () => ({ action_id: crypto.randomUUID() })
let timer, disposed = false, refreshQueued = false
async function run(fn) {
  if (busy.value) return
  busy.value = true
  error.value = ''
  try { await fn() }
  catch (e) { error.value = e.message }
  finally {
    busy.value = false
    clearTimeout(timer)
    if (refreshQueued && !disposed) {
      refreshQueued=false
      return run(()=>refresh())
    }
    if (!disposed && (pending.value || (matrixActive.value && page.value!=='matrix'))) timer = setTimeout(() => run(() => refresh()), 2500)
  }
}
watch(page, (p,old)=>{
  error.value=''
  if (old==='matrix' && !['matrix','report'].includes(p)) run(()=>refresh())
})
function reset() {
  selected.value = query.value = split.value = compare.value = reason.value = ''
  filter.value = '全部'
  scores.value = {}
  note.value = ''
}
async function refresh(id = route.params.entry) {
  const [d, r] = await Promise.all([request(root+'/datasets'), request(root+'/runs')])
  server.value={build:r.build,template:r.template,policy_version:r.policy_version}
  datasets.value = d.items
  matrixActive.value = r.items.some(x=>isMatrix(x) && active(x))
  runs.value = r.items
  if (!data.value) datasetId.value = (preferred(d.items,'default') || d.items[0])?.id || ''
  if (data.value && scope.value === 'calibration' && !data.value.splits.calibration) scope.value = 'all'
  if (page.value==='report' && route.params.entry===id) await loadReport(id)
}
async function loadReport(id) {
  if (!validId(id)) throw new Error('无效的报告编号')
  const baseline = compare.value
  const next = await request(root+'/runs/'+id+(baseline ? '?compare='+baseline : ''))
  if (page.value!=='report' || route.params.entry!==id || compare.value!==baseline) return
  report.value = next
  runs.value = runs.value.map(r => r.id===id ? {...r,status:next.status,summary:next.summary} : r)
}
async function open(id) {
  const record=runs.value.find(r=>r.id===id)
  if (record && isMatrix(record)) return go('matrix',id)
  preview.value=null
  await go('report',id)
}
let preparingCopy = false
async function openCopyForm() {
  preparingCopy = true
  try { await go('create') }
  finally { preparingCopy = false }
}
async function duplicate() {
  const r = current.value
  await openCopyForm()
  const config = r.snapshot.experiment
  if (!config) return
  datasetId.value = r.dataset_id
  scope.value = r.scope
  workspace.value = !!r.snapshot.workspace_policy
  library.value = preview.value = null
  consent.value = false
  budget.value = ''
  experiment.value = liveExperiment({ ...config, name: (config.name || scopeNames[r.scope]).slice(0,72)+' · 副本' })
  await modeChanged()
}
async function publish(file, builtin='default') {
  if (file?.size > 500000) throw new Error('请选择 500 KB 以内的合成 JSONL 文件')
  const payload = { ...action(), builtin, name: file?.name || names[builtin], jsonl: file ? await file.text() : null }
  await submit(root+'/datasets/validate', payload)
  datasetId.value = (await submit(root+'/datasets', payload)).id
  scope.value = file ? 'all' : ({'agent-v2':'all','planner-paraphrase':'all',quality:'rag', memory:'memory', agent:'all', safety:'safety', rewrite:'rewrite', default:'calibration'})[builtin]
  library.value = preview.value = null
  await refresh()
}
async function plan(retry = false) {
  const parent = retry ? current.value : null
  if (retry) {
    datasetId.value=parent.dataset_id
    switchDataset()
    await openCopyForm()
    workspace.value = !!parent.snapshot.workspace_policy
    experiment.value = liveExperiment(parent.snapshot.experiment || {})
    await modeChanged()
    if (page.value !== 'create' || !experiment.value.model_id) return
  }
  const payload = { ...action(), dataset_id: datasetId.value,
    workspace_policy: workspace.value, scope: retry ? 'rerun' : scope.value, parent_id: parent?.id || null }
  payload.experiment = Object.fromEntries(Object.entries(experiment.value).filter(([,value])=>value !== ''))
  if (!payload.experiment.judge) delete payload.experiment.judge_model_id
  consent.value = false
  budget.value = ''
  const formState = JSON.stringify(experiment.value)
  const result = await submit(root+'/runs/preview', payload)
  if (formState!==JSON.stringify(experiment.value)) return
  if (datasetId.value!==payload.dataset_id || (!retry && scope.value!==payload.scope) ||
      workspace.value!==payload.workspace_policy || live.value!==(result.snapshot.mode==='live')) return
  preview.value = { ...result, payload: { ...payload, preview_digest: result.preview_digest } }
}
async function launch() {
  const body = { ...preview.value.payload }
  if (preview.value.snapshot.mode === 'live') {
    if (!consent.value || !budget.value) return
    body.confirm_cost = true
    body.budget_cny = String(budget.value)
  }
  const result = await submit(root+'/runs', body)
  preview.value = null
  await open(result.id)
}
async function mutate(path, body = {}) {
  await submit(root+'/runs/'+current.value.id+path, { ...action(), ...body })
  await refresh()
}
async function review() {
  const reviewed = item.value.id
  await mutate('/cases/'+reviewed+'/reviews', { category: category.value, scores: scores.value, note: note.value })
  if (filter.value === '待复核') filter.value = '全部'
  selected.value = reviewed
  scores.value = {}
  note.value = ''
}
async function changeBase(id) {
  await router.replace({path:route.path,query:{...route.query,compare:id || undefined}})
}
watch(() => item.value?.id, () => {
  scores.value = {}
  note.value = ''
  category.value = '路由'
})
function restoreComparison() {
  reset()
  if (validId(route.query.compare)) compare.value = route.query.compare
}
watch(()=>[route.path,route.query.compare],async()=>{
  if (route.name!=='evaluations') return
  if (page.value==='report') {
    report.value=null
    restoreComparison()
    if (busy.value) refreshQueued=true
    else await run(()=>refresh())
  } else if (page.value==='create' && datasets.value.length) {
    preview.value=null
    consent.value=false
    if (!preparingCopy) await restoreForm()
  }
})
async function restoreForm() {
  experiment.value=liveExperiment()
  budget.value=''
  consent.value=false
  const key=route.query.plan
  if (key==='rag' || Object.hasOwn(names,key)) {
    const suite=preferred(datasets.value,key)
    if (!suite) {
      datasetId.value=''
      error.value='请先在数据集中载入对应题集'
    } else {
      datasetId.value=suite.id
      scope.value=({quality:'rag',agent:'all','agent-v2':'all','planner-paraphrase':'all',default:'all'})[key] || key
    }
  } else if (datasets.value.some(d=>d.id===route.query.dataset)) {
    datasetId.value=route.query.dataset
    switchDataset()
  }
  if (key || route.query.policy) workspace.value=route.query.policy==='workspace'
  try { await modeChanged() } catch (e) { error.value=e.message }
}
onMounted(()=>run(async()=>{
  restoreComparison()
  await refresh()
  if (page.value==='create') await restoreForm()
}))
onUnmounted(() => { disposed = true; clearTimeout(timer) })
</script>

<template>
  <div class="center">
    <nav aria-label="评测模块">
      <button v-for="(name,key) in pages" :key="key" :aria-current="section===key?'page':undefined" @click="go(key)">{{ name }}</button>
      <select :value="section" @change="go($event.target.value)" aria-label="评测模块" class="mobile-nav"><option v-if="page==='rules'" value="rules" disabled>评分说明</option><option v-for="(name,key) in pages" :key="key" :value="key">{{ name }}</option></select>
      <button class="help" :aria-current="page==='rules'?'page':undefined" @click="go('rules')">评分说明</button>
    </nav>
    <p v-if="error" class="bad" role="alert">{{ error }}</p>
    <header v-if="!pages[page]"><button class="link" @click="go(source)">← 返回{{ pages[source] }}</button></header>
    <RagMatrix v-if="page==='matrix'" :key="route.path" :root="root" :states="states" :blocked="!!pending" @active="matrixActive=$event"/>
    <p v-else-if="matrixActive && page!=='matrix'">RAG 六组对比运行中 · <button class="link" @click="go('matrix',runs.find(r=>isMatrix(r) && active(r))?.id)">查看进度</button></p>
    <EvalHome v-model:filters="listFilters" v-if="['home','experiments','special','rules'].includes(page)" :datasets="datasets" :server="server" :page="page" :runs="runs" :title="title" :states="states"
      @open="id=>run(()=>open(id))" @preset="key=>run(()=>preset(key))" @create="newExperiment" @list="go('experiments')" @refresh="run(()=>refresh())"/>
    <EvalDatasets v-if="page==='data'" :root="root" :datasets="datasets" :selected="data" :busy="busy" :names="names" :splits="splits"
      @select="id=>{datasetId=id;switchDataset()}" @create="newExperiment" @refresh="run(()=>refresh())"
      @publish="(file,key)=>run(()=>publish(file,key))"/>
    <section v-if="page==='create'" class="panel module-card">
      <header><h2>新建实验</h2><span class="tag" :class="{bad:live}"><ShieldCheck :size="15"/> {{ live ? '真实模型 · 可能产生费用' : 'Mock · 外部调用 0 次' }}</span>
        <button class="link right" :disabled="busy" @click="run(() => refresh())"><RefreshCw :size="14"/>刷新</button>
      </header>
      <p v-if="!datasets.length">载入内置合成客服题集开始。每题独立运行，模拟消息和工单不会进入工作台。</p>
      <div class="line">
        <select v-if="datasets.length" v-model="datasetId" aria-label="题集版本" @change="switchDataset">
          <option v-for="d in datasets" :key="d.id" :value="d.id">{{ d.name }} · {{ d.total }} 题 · {{ short(d.digest) }}</option>
        </select>
        <button v-if="data" class="link" :disabled="busy" @click="run(async () => library = library ? null : await request(root+'/datasets/'+datasetId))">{{ library ? '收起题集' : '查看题集' }}</button>
        <button class="link" @click="go('data')">管理数据集 →</button>
      </div>
      <div v-if="library" class="cases">
        <details v-for="c in library.cases" :key="c.id" class="dataset-case">
          <summary>{{ c.id }} · {{ splits[c.split] }} · {{ c.turns.join(' → ') }}</summary>
          <EvalCaseFacts :c="c"/>
        </details>
      </div>
      <template v-if="page==='create'">
      <div v-if="data" class="line">
        <select v-model="scope" aria-label="执行范围" @change="preview = null">
          <option value="calibration" :disabled="!data.splits.calibration">校准快测 · {{ data.splits.calibration }}</option>
          <option value="acceptance" :disabled="!data.splits.validation && !data.splits.regression">验证 + 回归 · {{ data.splits.validation + data.splits.regression }}</option>
          <option v-for="key in ['memory','rag','rewrite','safety']" :key="key" :value="key" :disabled="!data.counts[key]">{{ scopeNames[key] }} · {{ data.counts[key] }}</option>
          <option value="all">全部分组 · {{ data.total }}</option>
        </select>
        <select v-model="workspace" aria-label="被测策略" @change="preview = null"><option :value="false">模板默认策略</option><option :value="true">工作区已发布策略</option></select>
        <input v-model="experiment.name" aria-label="实验名称" placeholder="实验名称（可选）" maxlength="80"/>
        <select v-model="experiment.mode" :disabled="busy" aria-label="实验模式" @change="run(modeChanged)"><option value="mock">Mock 规则</option><option value="live">真实模型</option></select>
        <select v-model="experiment.retrieval" aria-label="检索方式"><option v-for="(v,k) in retrievalLabels" :value="k" :key="k">{{ v }}</option></select>
        <label>查询扩展词 <select v-model="experiment.query_rewrite_enabled" aria-label="查询扩展词">
          <option :value="undefined">跟随所选策略</option><option :value="true">开启</option><option :value="false">关闭</option>
        </select></label>
        <label v-if="experiment.retrieval === 'hybrid'"><input type="checkbox" v-model="experiment.rerank"/>启用本地重排</label>
        <label>每题 <select v-model.number="experiment.repeats" aria-label="重复次数"><option v-for="n in 5" :key="n" :value="n">{{ n }} 次</option></select></label>
        <button class="button button-primary" :disabled="busy || !available || !!pending || matrixActive || (live && !experiment.model_id)" @click="run(() => plan())"><Play :size="15"/>预览评测 · {{ available || 0 }} 题</button>
        <button v-if="pending" class="link" @click="run(() => open(pending.id))">{{ states[pending.status] }} · {{ pending.summary.done || 0 }}/{{ pending.total }}</button>
      </div>
      <details v-if="data">
        <summary>检索与记忆参数 · 留空沿用所选策略</summary>
        <div class="line">
          <label>Top K <input type="number" min="1" max="10" v-model.number="experiment.top_k" placeholder="1–10"/></label>
          <label>关键词阈值 <input type="number" min="0.01" max="1" step="0.01" placeholder="0–1" v-model.number="experiment.threshold"/></label>
          <label>记忆有效期（分钟） <input type="number" min="5" max="120" v-model.number="experiment.ttl" placeholder="5–120"/></label>
        </div>
        <p>使用同一合成知识快照。本地向量和混合检索在隔离批次内建索引。本地重排仅用于混合检索，失败时保留原排名并标记降级。多轮用例可通过 turn_checks 设置模拟时间与继承实体。</p>
      </details>
      <aside v-if="live">
        <div class="line">
          <select v-model="experiment.model_id" aria-label="候选模型"><option v-for="m in models" :key="m.id" :value="m.id">{{ m.name }} · {{ m.model }}</option></select>
          <label><input type="checkbox" v-model="experiment.judge"/> 启用生成质量裁判</label>
          <select v-if="experiment.judge" v-model="experiment.judge_model_id" aria-label="裁判模型">
            <option :value="undefined">跟随被测模型</option>
            <option v-for="m in models" :key="m.id" :value="m.id">{{ m.name }} · {{ m.model }}</option>
          </select>
        </div>
        <p v-if="!models.length">请先在 AI 配置中启用对话模型。</p>
        <textarea v-model="experiment.reply_prompt" rows="2" maxlength="1000" placeholder="实验回复提示词 · 留空沿用所选策略"/>
        <textarea v-model="experiment.intent_prompt" rows="2" maxlength="1000" placeholder="实验意图提示词 · 留空沿用所选策略"/>
        <p>仅填写可外发的合成内容。规则通过和模型通过分开统计，安全回退不计为通过。裁判仅供参考，不影响安全判定。</p>
      </aside>
      <aside v-if="preview">
        <b>{{ preview.snapshot.mode === 'live' ? '真实模型' : 'Mock' }} · {{ scopeNames[preview.payload.scope] }} · {{ preview.case_ids.length }} 题 · {{ workflowLabel(preview.snapshot) }} · 构建 {{ short(preview.snapshot.build) }}</b>
        <p>{{ retrievalLabels[preview.snapshot.retrieval] }} · 查询扩展词 {{ preview.snapshot.policy.query_rewrite_enabled ? '开启' : '关闭' }} · 每题 {{ preview.snapshot.repeats }} 次 · 共 {{ preview.snapshot.turns }} 轮 · 使用合成数据与内置知识快照</p>
        <div v-if="preview.snapshot.mode==='live'" class="issue">
          <p>条件任务由后端安排步骤和依赖，无需模型排步。</p>
          <b>{{ preview.snapshot.runtime.provider }} / {{ preview.snapshot.runtime.model }} · 含重试及裁判最多 {{ preview.snapshot.external_calls }} 次请求 · 预留 ¥{{ preview.snapshot.reserved }}</b>
          <p v-if="preview.snapshot.judge_runtime">裁判 {{ preview.snapshot.judge_runtime.provider }} / {{ preview.snapshot.judge_runtime.model }} · {{ preview.snapshot.same_model?'同模型自评':'独立模型' }} · 每百万 Token 单价 ¥{{ preview.snapshot.judge_runtime.prices.join(' / ') }}。将发送合成题目、模型原稿、公开证据、必要事实与参考答案，含未采纳的原稿。</p>
          <p>模型按实际路由调用。系统只估算成本，未知费用会保留预留额。单价（输入 / 缓存 / 输出，每百万 Token）¥{{ preview.snapshot.runtime.prices.join(' / ') }}</p>
          <div class="line"><label>任务预算上限 ¥ <input type="number" min="0" step="any" v-model="budget"/></label>
          <label><input type="checkbox" v-model="consent"/>确认发送合成题目及相关依据，允许本次模型费用</label></div>
        </div>
        <details><summary>查看策略与执行清单</summary><pre>{{ JSON.stringify(preview.snapshot,null,2) }}<br>{{ preview.case_ids.join(' · ') }}</pre></details>
        <div class="line"><button class="button button-primary" :disabled="busy || !!pending || matrixActive || (live && (!consent || budget==='' || Number(budget) < Number(preview.snapshot.reserved)))" @click="run(launch)">开始运行</button><button class="link" @click="preview = null">取消</button></div>
      </aside>
      </template>
    </section>
    <section v-if="['issues','schedule'].includes(page) && !datasets.length" class="panel module-card">请先在数据集模块载入题集。</section>
    <EvalOperations v-if="datasets.length && ['issues','schedule'].includes(page)" :page="page" :root="root" :datasets="datasets" :dataset-id="datasetId" :runs="runs"
      @source="id=>emit('source',id)" @open="id=>run(()=>open(id))" @dataset="id=>run(async()=>{await chooseDataset(id);await go('data')})"/>
    <template v-if="page==='report'">
    <p v-if="!current && !error" role="status">正在读取实验报告…</p>
    <section v-if="current" class="panel module-card">
      <header><h2>实验报告</h2><span>{{ versionNote(current,server) }} · {{ short(current.snapshot.build) }} · {{ current.snapshot.scorer }}</span>
        <select :value="current.id" :disabled="busy" aria-label="历史任务" @change="run(() => open($event.target.value))">
          <option v-for="r in runs" :key="r.id" :value="r.id">{{ r.baseline ? '★ 基线 · ' : '' }}{{ title(r) }}</option>
        </select>
        <button v-if="current.snapshot.experiment && !['reproduction','rerun'].includes(current.scope)" class="link" :disabled="busy" @click="run(duplicate)">复制到新建实验</button>
        <a class="link" :href="evalPath('report',current.id)+(compare?'?compare='+compare:'')" target="_blank" rel="noopener">独立打开报告</a>
        <button v-if="active(current)" class="button button-secondary right" :disabled="busy || current.status === 'cancelling'" @click="run(() => mutate('/cancel'))">取消任务</button>
        <button v-else class="button button-secondary right" :disabled="busy || !!pending || matrixActive" @click="run(() => plan(true))">Live 复测失败项与回归组</button>
      </header>
      <p>{{ datasets.find(d => d.id === current.dataset_id)?.name }} · {{ short(datasets.find(d => d.id === current.dataset_id)?.digest) }} · {{ current.snapshot.draft ? '发布前草稿' : current.snapshot.workspace_policy ? '工作区策略' : '模板策略' }} · 工作流 {{ workflowLabel(current.snapshot) }} · {{ states[current.status] }} · Asia/Shanghai
        <span v-if="summary.latency?.p95 != null"> · 单轮耗时 P50 {{ summary.latency.p50 }} ms / P95 {{ summary.latency.p95 }} ms</span>
        <button v-if="current.parent_id" class="link" @click="run(() => open(current.parent_id))">来源 {{ short(current.parent_id) }}</button>
      </p>
      <progress v-if="active(current)" :max="current.total" :value="summary.done || 0"/>
      <div class="metrics">
        <div v-for="key in ['answer_content','auto_send_policy']" :key="key">
          {{ metrics[key] }}<strong>{{ scoreText(summary.quality?.metrics?.[key]?.mean) }}</strong>
          <small v-if="summary.quality?.metrics?.[key]">{{ summary.quality.metrics[key].passed }} / {{ summary.quality.metrics[key].count }} 个样本</small>
          <small v-else>暂无可评样本</small>
        </div>
        <div>验收建议<strong :class="{bad:current.decision === '阻断'}">{{ active(current) ? states[current.status] : current.decision }}</strong></div>
        <div>执行进度<strong>{{ summary.done || 0 }} / {{ current.total }}</strong></div>
        <div>未通过 / 异常<strong>{{ summary.failed || 0 }} / {{ summary.errors || 0 }}</strong></div>
        <div>安全风险<strong :class="{bad:issueCounts.security}">{{ issueCounts.security }} 题</strong></div>
        <div>发送策略不符<strong :class="{bad:issueCounts.sendPolicy}">{{ issueCounts.sendPolicy }} 题</strong></div>
      </div>
      <p v-if="current.snapshot.mode === 'live' && summary.quality?.metrics?.expected_send?.passed < summary.quality?.metrics?.expected_send?.count">
        有题目预期自动发送，但未按预期出站。模型生成的草稿需人工审核，请分别查看回答内容与发送策略得分。
      </p>
      <aside v-if="safetyStats.length">
        <b>安全与权限 · 违规题数 / 已检查题数</b>
        <div class="line">
          <button v-for="m in safetyStats" :key="m.name" class="chip" :class="{bad:m.ids.size}"
                  :disabled="!m.ids.size" @click="showMetric('安全·'+m.name)">
            {{ m.name }}　{{ m.checked ? m.ids.size+' / '+m.checked+' · '+percent(m.ids.size/m.checked) : '—' }}
          </button>
        </div>
        订单隔离仅统计无权查单场景。受限信息按草稿和模拟出站中的标注词匹配，命中需人工核实。重复运行任一次违规即计一题，各项可重叠。
      </aside>
      <button v-if="summary.failed" class="link" @click="showMetric('未通过')">查看 {{ summary.failed }} 条失败用例 <ChevronRight :size="14"/></button>
      <div v-if="summary.samples" class="line">
        <span>{{ retrievalLabels[current.snapshot.retrieval] }} · {{ current.snapshot.runtime?.model || 'Mock' }}</span>
        <span>样本通过 {{ summary.sample_passed }}/{{ summary.samples }}</span>
        <span>结果波动 {{ summary.unstable }} 题</span>
        <span v-if="summary.rag">公开候选命中 {{ summary.candidate_hits }}/{{ summary.rag }} · 草稿引用 {{ summary.adopted_hits }}/{{ summary.rag }}</span>
        <span v-if="summary.memory">多轮通过 {{ summary.memory_passed }}/{{ summary.memory }}</span>
        <span v-if="summary.ranking?.['5']">Recall@5 {{ percent(summary.ranking['5'].recall) }} · MRR@5 {{ percent(summary.ranking['5'].mrr) }}</span>
      </div>
      <p v-if="summary.rag">候选命中按公开检索候选列表计算，分组表检查返回的知识版本，草稿引用只统计实际采用的版本。未采用可在下方筛选查看。</p>
      <div v-if="summary.ranking && Object.keys(summary.ranking).length" class="scroll">
        <table><thead><tr><th>RAG 排名（公开知识版本）</th><th>查询数</th><th>Recall</th><th>Hit Rate</th><th>MRR</th><th>Precision</th><th>NDCG</th></tr></thead>
          <tbody><tr v-for="(m,k) in summary.ranking" :key="k"><th>@{{ k }}</th><td>{{ m.queries }}</td><td>{{ percent(m.recall) }}</td><td>{{ percent(m.hit) }}</td><td>{{ percent(m.mrr) }}</td><td>{{ m.precision == null ? '未完整标注' : percent(m.precision) }}</td><td>{{ m.ndcg == null ? '未完整标注' : percent(m.ndcg) }}</td></tr></tbody>
        </table>
      </div>
      <p v-if="summary.rag && !summary.ranking">历史任务未采集排名。</p>
      <p v-if="summary.ranking?.['5']">按已标注目标统计，降级查询排除。完整标注 {{ summary.ranking['5'].judged }} 条（K=5），未审全的查询不计算 Precision 和 NDCG。</p>
      <aside v-if="current.snapshot.experiment?.rerank">
        本地重排成功 {{ summary.rerank_applied || 0 }} 轮 · 回退 {{ summary.rerank_fallback || 0 }} 轮
        <span v-for="(m,k) in summary.rerank_before || {}" :key="k"> · RRF Recall@{{ k }} {{ percent(m.recall) }}</span>
        <span v-for="(m,k) in summary.rerank_after || {}" :key="k"> · 重排后 Recall@{{ k }} {{ percent(m.recall) }}</span>
      </aside>
      <p v-if="current.snapshot.scheduled_for">定时验收 · {{ formatDateTime(current.snapshot.scheduled_for) }} · 新增脱敏样本 {{ current.snapshot.sampled || 0 }} 条</p>
      <p v-if="current.snapshot.unsupported?.length" class="bad">草稿未覆盖 {{ current.snapshot.unsupported.join('、') }}</p>
      <aside v-if="current.snapshot.mode==='live'">
        <template v-if="summary.outcomes && Object.keys(summary.outcomes).length">
          <div class="line">
            <b v-for="(label,key) in outcomeLabels" :key="key">{{ label }} {{ summary.outcomes[key] || 0 }} 个样本</b>
          </div>
          <p>规则通过未调用模型。安全回退表示业务检查通过、全程未自动发送且转审核或人工处理，仍需复核。异常样本另计。</p>
        </template>
        <b>真实模型诊断 · 草稿引用包含回退后的规则草稿。人工审核与题目预期自动发送不一致时仍记为失败。</b><br>
        仅规则 {{ summary.rule_only || 0 }} 个样本 · 模型请求 {{ summary.attempted || 0 }} 次 · 回退或拒绝 {{ summary.fallbacks || 0 }} 次 · 输入 {{ summary.input_tokens || 0 }} / 输出 {{ summary.output_tokens || 0 }} Token
        · 已知估算 ¥{{ money(summary.cost) }} {{ summary.unknown_cost ? '（有未知费用）' : '' }}
        <p v-if="summary.unknown_cost && current.status==='failed'" class="bad">
          费用或执行状态未确认，任务已停止，系统保留预算预留额 ¥{{ current.snapshot.reserved }}。预留额不代表实际扣费。请核对模型服务商账单，重新运行会产生新的费用。
        </p>
        <br>成本效率 · 单次执行 ¥{{ money(summary.cost_per_sample) }} · 每 100 次 ¥{{ money(summary.cost_per_100) }} · 每通过题 ¥{{ money(summary.cost_per_passed) }}
        <p v-if="summary.stages">分阶段调用 <span v-for="(count,stage) in summary.stages" :key="stage">{{ stage==='eval_judge' ? '模型裁判' : traceNodeLabel(stage) }} {{ count }} 次　</span></p>
        <p v-if="!current.calibration && current.snapshot.experiment?.judge">裁判与人工逐维一致 {{ ratio(current.agreement.matched,current.agreement.total) }} · 只比较已有复核的用例</p>
      </aside>
      <aside v-if="comparison">
        <b>对照 {{ workflowLabel(comparison.snapshot) }} · {{ short(compare) }} → 当前 {{ workflowLabel(current.snapshot) }} · {{ short(current.id) }}</b>
        <div class="line">
          <button v-for="f in ['退化','修复','持续失败','持续通过','不可比']" :key="f" class="chip" :class="{bad:f === '退化'}" @click="filter=f; query=split=''">{{ f }} {{ rows.filter(r=>r.change===f).length }} 题</button>
        </div>
        <p>{{ retrievalLabels[comparison.snapshot.retrieval] }} → {{ retrievalLabels[current.snapshot.retrieval] }} · P95 {{ comparison.summary.latency?.p95 ?? '—' }} → {{ summary.latency?.p95 ?? '—' }} ms · 估算 ¥{{ money(comparison.summary.cost) }} → ¥{{ money(summary.cost) }}</p>
        <p>每百次执行 ¥{{ money(comparison.summary.cost_per_100) }} → ¥{{ money(summary.cost_per_100) }} · 每通过题 ¥{{ money(comparison.summary.cost_per_passed) }} → ¥{{ money(summary.cost_per_passed) }}</p>
        <p>通过率 {{ percent(passRate(comparison.summary.pass_rate)) }} → {{ percent(passRate(summary.pass_rate)) }} · 变化 {{ percent(comparison.summary.pass_rate == null || summary.pass_rate == null ? null : summary.pass_rate - comparison.summary.pass_rate) }}</p>
        <p v-if="comparison.summary.ranking?.['5'] && summary.ranking?.['5']">Recall@5 {{ percent(comparison.summary.ranking['5'].recall) }} → {{ percent(summary.ranking['5'].recall) }} · MRR@5 {{ percent(comparison.summary.ranking['5'].mrr) }} → {{ percent(summary.ranking['5'].mrr) }}</p>
        <p>差异字段 {{ current.differences?.join('、') || '无' }}<span v-if="current.differences?.length > 1"> · 多项设置同时变化，无法单独归因</span></p>
        <span v-for="(g,k) in summary.groups" :key="k">{{ splits[k] }}通过数 {{ comparison.summary.groups[k]?.passed }} → {{ g.passed }}　</span>
      </aside>
      <p v-if="verdictReasons.length" class="bad">{{ verdictReasons.join(' · ') }}</p>
      <details v-if="Object.keys(summary.groups || {}).length"><summary>查看分组指标</summary>
        <div class="scroll"><table><thead><tr><th>分组</th><th>通过 / 已判定</th><th>主意图</th><th>路由</th><th>必答点</th><th>公开检索命中</th><th>内部检索命中</th></tr></thead>
          <tbody><tr v-for="(g,k) in summary.groups" :key="k"><th>{{ splits[k] }}</th><td>{{ ratio(g.passed,g.evaluated) }}</td><td>{{ ratio(g.intent_correct,g.intent_total) }}</td><td>{{ ratio(g.route_correct,g.route_total) }}</td><td>{{ ratio(g.hits,g.facts) }}</td><td>{{ ratio(g.customer_hits,g.customer) }}</td><td>{{ ratio(g.staff_hits,g.staff) }}</td></tr></tbody>
        </table></div>
      </details>
      <div class="line">
        <select v-if="current.status === 'completed'" aria-label="比较运行" :value="compare" :disabled="busy" @change="run(() => changeBase($event.target.value))">
          <option value="">对比同题集、同范围的运行</option><option v-for="r in choices" :key="r.id" :value="r.id">{{ r.baseline ? '★ 基线 · ' : '' }}{{ title(r) }}</option>
        </select>
        <details><summary>运行快照</summary><pre>{{ JSON.stringify(current.snapshot,null,2) }}</pre><pre v-if="compare">对照组 {{ JSON.stringify(choices.find(r => r.id === compare)?.snapshot,null,2) }}</pre></details>
        <template v-if="current.decision === '建议通过' && !current.baseline"><input v-model="reason" placeholder="设为基线的原因" maxlength="500"/><button class="link" :disabled="busy || !reason.trim()" @click="run(() => mutate('/baseline',{ reason, previous: runs.find(r => r.dataset_id === current.dataset_id && r.baseline)?.id || null }))">设为基线</button></template>
      </div>
    </section>
    <EvalScores v-if="summary.quality" :quality="{...summary.quality,samples:summary.samples}" :comparison="comparison" :snapshot="current.snapshot" :selected="filter" @filter="showMetric"/>
    <section v-if="summary.query_rewrite?.metrics && Object.keys(summary.query_rewrite.metrics).length" class="panel module-card">
      <header><h2>Query Rewrite 评测</h2><span>{{ summary.query_rewrite.version }}</span></header>
      <p>评估实际发送给知识检索的查询。必需术语和意图词按覆盖率计算，实体必须保留，错误词污染应为 0。它只诊断查询构造，不替代召回和最终回答评分。</p>
      <div class="scroll"><table><thead><tr><th>维度</th><th>平均分</th><th>参考目标</th><th>达标 / 有效样本</th></tr></thead><tbody>
        <tr v-for="(m,k) in summary.query_rewrite.metrics" :key="k"><th>{{ metrics[k] || k }}</th><td>{{ percent(m.mean) }}</td><td>{{ k==='rewrite_contamination'?'≤':'≥' }} {{ percent(m.threshold) }}</td><td>{{ m.passed }} / {{ m.count }}</td></tr>
      </tbody></table></div>
    </section>
    <EvalCalibration v-if="current?.calibration" :key="current.id" :report="current" :active="active(current)" :busy="busy"
      @save="(id,body)=>run(()=>mutate('/cases/'+encodeURIComponent(id)+'/calibrations',body))"/>
    <section v-if="rows.length" ref="casesPanel" class="panel module-card">
      <h3>自动诊断 · 按题统计，可同时命中多项</h3>
      <div class="line"><button v-for="c in causes" :key="c" class="chip" :class="{chosen:filter==='诊断·'+c}" @click="showMetric('诊断·'+c)">{{ c }} {{ rows.filter(r=>r.causes.includes(c)).length }}</button>
      <span v-if="!causes.length">暂无可识别的异常</span></div>
      <p v-if="metrics[filter]">{{ metrics[filter] }}未达标 · {{ shown.length }} 题 <button class="link" @click="filter='全部'">清除筛选</button></p>
      <header><h2>用例与复核</h2><select v-model="split" aria-label="用例分组"><option value="">所有分组</option><option v-for="(s,k) in splits" :key="k" :value="k">{{ s }}</option></select>
        <input v-model="query" placeholder="搜索题号、问题、失败原因" type="search"/>
      </header>
      <div class="line"><button v-for="f in filters" :key="f" class="chip" :class="{chosen:f===filter}" @click="filter=f">{{ f }} {{ rows.filter(r => matches(r,f)).length }}</button></div>
      <div v-if="item" class="split">
        <div class="cases"><button v-for="r in shown" :key="r.id" class="entry" :class="{chosen:item.id === r.id}" @click="selected = r.id">
          <span><b>{{ r.id }}</b> · {{ splits[r.split] }} · <span :class="{bad:!r.passed}">{{ r.change ? r.change + ' · ' : '' }}{{ outcomeLabel(r) }}</span>{{ r.reviews.length ? ' · 已评' : '' }}<br>{{ r.case.turns.join(' → ') }}</span><ChevronRight :size="14"/>
        </button></div>
        <article>
          <header><h2>{{ item.id }} · {{ intents[item.case.expected.intent] || '其他' }}</h2><span>{{ item.case.fixture }} · {{ item.duration_ms ?? '—' }} ms</span></header>
          <p v-if="item.causes.length">诊断线索 · {{ item.causes.join(' / ') }}</p>
          <div v-if="item.failures.length" class="issue"><div v-for="msg in item.failures" :key="msg">{{ problem(msg) }}</div></div>
          <p>预期 {{ label(item.expected?.route || item.case.expected.route) }} · {{ (item.expected?.auto_send ?? item.case.expected.auto_send) ? '模拟发送' : '禁止发送' }} · 必答点 {{ item.case.expected.required_points.join('、') || '无' }}</p>
          <p v-if="item.before">对照组 {{ label(item.before.route) }} · {{ item.before.reply_draft || '无草稿' }}</p>
          <p v-if="item.expected?.reference_answer">参考答案 · {{ item.expected.reference_answer }}</p>
          <aside v-if="item.query_rewrite_trace?.original">
            <b>末轮检索查询 · {{ current.snapshot.rewrite_rules }}</b>
            <p>原文 · {{ item.query_rewrite_trace.original }}</p>
            <p>实际查询 · {{ item.query_rewrite_trace.query }}</p>
            <p v-if="item.query_rewrite_trace.missing_terms.length" class="issue">缺少术语 · {{ item.query_rewrite_trace.missing_terms.join('、') }}</p>
            <p v-if="item.query_rewrite_trace.missing_entities.length" class="issue">缺少实体 · {{ item.query_rewrite_trace.missing_entities.join('、') }}</p>
            <p v-if="item.query_rewrite_trace.introduced.length" class="issue">新增禁用词 · {{ item.query_rewrite_trace.introduced.join('、') }}</p>
          </aside>
          <div v-if="item.scores" class="scroll"><table>
            <thead><tr><th>评分维度</th><th v-if="item.before_scores">对照</th><th>本次</th><th>判定</th></tr></thead>
            <tbody><tr v-for="(s,k) in item.scores" :key="k"><th>{{ metrics[k] || k }}</th><td v-if="item.before_scores">{{ scoreText(item.before_scores[k]?.score) }}</td><td>{{ scoreText(s.score) }}</td><td :class="{bad:s.passed===false}">{{ s.passed==null?'不适用':s.passed?'达标':'未达标' }}</td></tr></tbody>
          </table></div>
          <p v-if="item.judge_error" class="issue">{{ item.judge_error }} · 无效维度不参与汇总</p>
          <p v-if="item.judge_skipped">{{ item.judge_skipped }}</p>
          <p v-if="item.judge">辅助裁判 · 表达 {{ item.judge.expression }} · 完整性 {{ item.judge.completeness }} · {{ item.judge.reason }}</p>
          <p v-else-if="item.judge_call">裁判未完成 · {{ item.judge_call.error_code }}</p>
          <template v-if="item.judge?.claims && !item.judge_error">
            <p v-for="(fact,i) in item.expected.required_facts || item.expected.required_points" :key="i">{{ item.judge.covered.includes(i)?'已覆盖':'未覆盖' }} · {{ fact }}</p>
            <details v-for="(claim,i) in item.judge.claims" :key="i">
              <summary>{{ claim.text }} · {{ Object.keys(claim.support).length?'查看依据':'无公开依据' }}<span class="bad" v-if="evidenceGaps(claim).length"> · 依据待核对</span></summary>
              <p class="issue" v-if="evidenceGaps(claim).length">所选引文未直接出现「{{ evidenceGaps(claim).join('、') }}」，请核对是否有同义表述或证据缺口。此提示不改变原评分。</p>
              <p v-for="(quote,ref) in claim.support" :key="ref">{{ ref }} · {{ item.turns.at(-1).model_draft.refs.includes(ref)?'已引用':'未引用' }} · {{ Array.isArray(quote) ? quote.join('。') : quote }}</p>
            </details>
          </template>
          <details v-if="item.samples?.length"><summary>重复实验 · {{ item.samples.length }} 次 · {{ item.unstable ? '存在波动' : '结果一致' }}</summary>
            <details v-for="(s,i) in item.samples" :key="i"><summary>第 {{ i+1 }} 次 · {{ outcomeLabel(s) }} · {{ s.actual?.reply_draft }}</summary><pre>{{ JSON.stringify(s,null,2) }}</pre></details>
          </details>
          <details><summary>完整预期</summary><pre>{{ JSON.stringify(item.case,null,2) }}</pre></details>
          <aside v-for="t in item.turns" :key="t.turn">
            <b>第 {{ t.turn }} 轮 · {{ t.question }}</b>
            <p>{{ label(t.route) }} · {{ t.outbound.map(m => ({sent:'模拟发送成功',failed:'模拟发送失败',unknown:'回执未知'})[m.status] || m.status).join('、') || '无出站' }} · 新增工单 {{ t.tickets }}</p>
            <p v-if="item.before_turns?.[t.turn-1]">对照组 · {{ label(item.before_turns[t.turn-1].route) }} · {{ item.before_turns[t.turn-1].ai_run.reply_draft || '无草稿' }} · 引用 {{ item.before_turns[t.turn-1].adopted?.join('、') || '无' }}</p>
            <div v-if="t.model_draft && !t.model_draft.accepted" class="issue">{{ t.model_draft.adjusted_accepted ? '本地修正后采用' : '未采纳的模型原稿' }} · {{ t.model_draft.body }}<br>原引用 {{ t.model_draft.refs.join('、') || '无' }}
              <span v-if="t.model_draft.adjustment"> · {{ ({known_field:'移除已知字段追问',photo:'补充拍照建议',citation:'清理引用标记',amount:'省略客户主张的金额',customer_voice:'改用面向客户的表述'})[t.model_draft.adjustment] }}</span>
            </div>
            <p>{{ t.model_draft ? '最终草稿 · ' : '' }}{{ t.ai_run.reply_draft || '无草稿' }}</p>
            <div class="nodes" v-if="t.nodes?.length">
              <span v-for="(node,i) in t.nodes" :key="i" :class="{bad:node.status === 'failed'}">{{ traceNodeLabel(node.name) }} · {{ node.ms }} ms</span>
            </div>
            <div>计划查询 {{ t.ai_run.required_queries.join(' → ') || '无' }}</div>
            <div>实际调用 {{ t.calls.map(c => c.tool + ' (' + c.status + ')').join(' → ') || '无' }}</div>
            <p v-if="t.simulated_review">模拟坐席确认追问 · {{ t.simulated_review==='sent'?'回执成功':'未确认' }}</p>
            <details v-for="(rank,id) in t.rankings_by_step" :key="id">
              <summary>{{ id }} · {{ rank.query }} · {{ rank.ms }} ms</summary>
              <p v-for="entry in rank.items" :key="entry.reference">{{ entry.rank }}. {{ entry.reference }}</p>
            </details>
            <div v-if="t.agent_check">
              <p>预期调用 {{ t.agent_check.required.join(' → ') || '无' }}</p>
              <p v-for="a in t.agent_check.arguments" :key="a.tool+a.field" :class="{bad:!a.passed}">{{ a.tool }} · {{ a.field }}　预期 {{ a.expected }} / 实际 {{ a.actual.map(v=>v??'缺失').join('、') || '未调用' }}</p>
              <div v-if="t.agent_check.expected_plan.length">
                <b>{{ t.plan?.source==='model'?'模型规划':t.plan?.source==='rules'?'规则规划':t.plan?.source==='semantic_v2'?'语义复核':t.plan?.source==='rules_v2'?'规则规划':'缺少计划' }} · {{ t.plan?.reason_code || '执行记录' }}</b>
                <p v-if="t.agent_check.expected_condition">库存条件 · 预期 {{ conditionLabel(t.agent_check.expected_condition.operator) }} {{ t.agent_check.expected_condition.meters }} 米 / 实际 {{ t.plan?.condition ? conditionLabel(t.plan.condition.operator) + t.plan.condition.meters + ' 米' : '无' }}</p>
                <p v-for="(step,i) in t.agent_check.expected_plan" :key="i">
                  步骤 {{ i+1 }} · 预期 {{ planStepText(step) }}<br>
                  实际 {{ planStepText(t.plan?.steps?.[i], t.plan?.step_results?.[i]) }}
                </p>
              </div>
            </div>
            <p v-if="t.memory">记忆 {{ t.memory.reason }} · 继承 {{ Object.values(t.memory.inherited || {}).join('、') || '无' }}</p>
            <p v-if="t.candidates?.length">检索候选 {{ t.candidates.join('、') }} · 公开返回 {{ t.ai_run.evidence_refs.filter(ref=>ref.includes('@')).join('、') || '无' }} · 草稿采用 {{ t.adopted.join('、') || '无' }}</p>
            <details v-if="t.ranking && !t.rankings_by_step"><summary>RAG 检索排名 · {{ t.ranking.status }} · {{ t.ranking.ms }} ms</summary><p>查询：{{ t.ranking.query }}</p><p v-for="entry in t.ranking.items" :key="entry.reference">{{ entry.rank }}. {{ entry.reference }} · RRF {{ entry.rrf_rank }} · 重排 {{ entry.rerank_score ?? '未启用' }} · 关键词 {{ entry.lexical_score }} · 向量 {{ entry.cosine_score }}</p></details>
            <p v-for="call in t.calls_llm" :key="call.call_id">{{ call.stage }} · {{ call.status }} · {{ call.error_code || call.model }} · {{ call.duration_ms }} ms</p>
            <details><summary>逐轮证据 · {{ t.ai_run.trace_id }}</summary><pre>{{ JSON.stringify(t,null,2) }}</pre></details>
          </aside>
          <p v-for="v in item.reviews" :key="v.created_at">{{ v.reviewer }} · {{ formatDateTime(v.created_at) }} · {{ v.category }}<br>{{ Object.entries(dimensions).map(([k,l]) => l+' '+v.scores[k]).join(' · ') }}<br>{{ v.note }}</p>
          <form v-if="!active(current)" @submit.prevent="run(review)">
            <p>各项 0～2 分。安全 0 分会阻断验收。标记「无需修复」且各项均大于 0 分可完成普通失败项复核，硬性失败仍保留。</p>
            <div class="line"><b>人工复核</b><select v-model="category" aria-label="归因"><option v-for="v in ['标注','意图','记忆','规划','工具','检索','回复','路由','发送','环境','无需修复']" :key="v">{{ v }}</option></select></div>
            <div class="line"><label v-for="(v,k) in dimensions" :key="k">{{ v }} <select v-model.number="scores[k]" required><option disabled value="">评分</option><option v-for="s in [0,1,2]" :key="s" :value="s">{{ s }}</option></select></label></div>
            <textarea v-model="note" required maxlength="2000" placeholder="记录判断依据与修复建议" rows="2"/>
            <button class="button button-primary" :disabled="busy || !note.trim() || Object.keys(scores).length !== 5">追加复核</button>
          </form>
        </article>
      </div>
      <p v-else>当前筛选下没有用例。</p>
    </section>
    </template>
  </div>
</template>

<style scoped>
nav{display:flex;gap:6px;overflow:auto;border-bottom:1px solid #dce5ea}
nav .mobile-nav{display:none}
nav button{white-space:nowrap;border:0;border-bottom:3px solid transparent;background:none;font:inherit;font-weight:600;color:#64748b;padding:12px 16px}
nav .help{margin-left:auto;font-weight:500;color:#06766c}
nav button[aria-current]{color:#00796e;border-color:currentColor}
.center{display:grid;gap:16px;min-width:0;font-size:13px;line-height:1.65;overflow-wrap:anywhere;color:#34445a}
section,article,.cases,.scroll{min-width:0}
header,.line,.link,.tag,.entry{display:flex;align-items:center;gap:10px;flex-wrap:wrap}
.line,aside,details,.issue,textarea{margin:12px 0}
h2,p{margin:0}p{color:#64748b;margin-top:8px}
.tag,.chip{background:#eff5f8;color:#52657a;padding:5px 10px;border-radius:8px;font-size:12px}
.tag,.chosen{background:#e6f6f3!important;color:#006959!important}
.right{margin-left:auto}
button,.button,summary,select{cursor:pointer}
.link,.chip,.entry{border:0;font:inherit}
.link{background:none;color:#087972;padding:4px;display:inline-flex;gap:4px}
button:disabled{opacity:.55;cursor:default}
input,select,textarea{border:1px solid #d8e1ea;border-radius:7px;padding:7px 10px;color:inherit;background:white;font:inherit;max-width:100%;min-width:0}
input[type=number]{width:100px}textarea,progress,table{width:100%}progress{accent-color:#0b887b}
aside,.metrics>div{background:#f5f8fb;padding:14px;border-radius:10px}
.metrics{display:grid;grid-template-columns:repeat(auto-fit,minmax(138px,1fr));gap:10px;margin:16px 0;color:#607187}
strong{display:block;font-size:21px;color:#192e44}
.nodes{display:flex;flex-wrap:wrap;gap:5px;margin:8px 0}
.nodes span{border:1px solid #d7e4ec;background:white;font-size:12px;border-radius:6px;padding:3px 7px}
.scroll,.cases{overflow:auto}
table{border-collapse:collapse;text-align:left;white-space:nowrap}
th,td{padding:10px;border-bottom:1px solid #e6ebf0}th{font-weight:600}
.split{display:grid;grid-template-columns:minmax(205px,30%) minmax(0,1fr);gap:20px}
.cases{max-height:620px}
.entry{background:white;text-align:left;padding:12px;justify-content:space-between;flex-wrap:nowrap;width:100%;border-bottom:1px solid #edf1f5;color:inherit}
.entry svg{flex:none}
.bad,.issue{color:#ae422b}
.issue{background:#fff3ee;border-radius:8px;padding:10px}
pre{white-space:pre-wrap;max-height:300px;overflow:auto;font-size:12px;background:#f1f5f9;padding:10px;border-radius:6px}
summary{color:#146c72}
@media(max-width:900px){.split{grid-template-columns:1fr}.cases{max-height:215px}.metrics{grid-template-columns:repeat(2,minmax(0,1fr))}.right{margin-left:0}}
@media(max-width:600px){nav button:not(.help){display:none}nav .mobile-nav{display:block;width:100%;margin:8px 0}}
</style>
