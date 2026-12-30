<script setup>
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { request, submit, can } from './session.js'
import { formatDateTime } from './dateTime.js'
import { evalPath } from './evalNavigation.js'
import { useRoute, useRouter } from 'vue-router'
import { variants, columns, delta, change, explainRank, pairedEffects } from './ragMatrix.js'

const props = defineProps({root:String, states:Object, blocked:Boolean})
const emit = defineEmits(['active'])
const route = useRoute(), router = useRouter()
const data = ref({history:[], cases:[]}), error = ref(''), busy = ref(false)
const current = computed(()=>data.value.current)
const stats = computed(()=>current.value?.summary || {})
const active = computed(()=>data.value.history.some(r=>['queued','running','cancelling'].includes(r.status)))
const k = ref('5'), base = ref('C'), target = ref('F'), filter = ref('全部'), query = ref('')
const picked = ref('')
const rows = computed(()=>data.value.cases.map(r=>({...r, change:change(r,base.value,target.value,k.value)}))
  .filter(r=>(filter.value==='全部'||filter.value===r.change) && (r.id+r.question).toLowerCase().includes(query.value.trim().toLowerCase())))
const effects = computed(()=>stats.value.groups ? pairedEffects(stats.value.groups,k.value) : [])
function inspectPair(pair) {
  base.value=pair.from
  target.value=pair.to
  filter.value='全部'
  query.value=picked.value=''
}
const distribution = computed(()=>{
  const counts={改善:0,退化:0,持平:0}
  for (const r of data.value.cases) {
    const label=change(r,base.value,target.value,k.value)
    if (label in counts) counts[label]++
  }
  return counts
})
const selected = computed(()=>rows.value.find(r=>r.id===picked.value) || rows.value[0])
const metric = (id,m)=>stats.value.groups?.[id]?.ranking[k.value]?.[m]
const best = m=>Math.max(...Object.keys(variants).map(id=>metric(id,m)??-1))
const pct = v=>v==null?'—':(v*100).toFixed(1)+'%'
const score = v=>v==null?'—':v.toFixed(3)
watch([base,target,k],()=>{filter.value='全部'})
let timer, disposed = false
let requestedId = route.params.batch || null
function selectBatch(id,replace=false) {
  const target={path:evalPath('matrix',id),query:route.query}
  return replace ? router.replace(target) : router.push(target)
}
async function load(id, action) {
  if (busy.value) return
  clearTimeout(timer)
  busy.value = true
  error.value = ''
  try {
    if (action) {
      const cancel = action==='cancel'
      const path = cancel ? '/runs/'+id+'/cancel' : '/matrix'
      const body = {action_id:crypto.randomUUID()}
      if (action==='retry') body.retry=id
      id = (await submit(props.root+path,body)).id
    }
    if (disposed) return
    if (id && id!==route.params.batch) return selectBatch(id)
    requestedId = id
    const res = await request(props.root+'/matrix'+(id?'?key='+id:''))
    if (disposed) return
    requestedId = res.current?.id
    if (requestedId && requestedId!==route.params.batch) return selectBatch(requestedId,true)
    if (current.value?.id!==res.current?.id) {
      query.value=picked.value=''
      filter.value='全部'
    }
    data.value=res
    emit('active',active.value)
  } catch(e) { error.value=e.message }
  finally {
    busy.value=false
    if (!disposed && active.value) timer=setTimeout(()=>load(requestedId),2000)
  }
}
onMounted(()=>load(requestedId))
onUnmounted(()=>{disposed=true; clearTimeout(timer)})
</script>

<template>
<section class="panel module-card matrix">
  <header>
    <h2>RAG 检索 · 六组对比</h2>
    <button class="text-button" :disabled="busy" @click="load(requestedId)">刷新</button>
    <button v-if="error" :disabled="busy" @click="load()">查看最新批次</button>
    <button v-if="can('config:write')" class="button button-primary" :disabled="blocked||busy||active||!!error" @click="load(null,'start')">一键运行六组</button>
  </header>
  <p><template v-if="current">{{ current.total }} 题 × 6 组 · {{ Object.keys(current.snapshot.documents).length }} 个知识版本 · </template>本地向量与重排 · 不调用生成模型。固定标注意图，在全部公开有效知识中检索，不按型号预筛。改写使用规则扩展词。</p>
  <p v-if="error" role="alert">{{ error }}</p>
  <p v-if="blocked">其他评测正在运行，完成后可新建对比。</p>
  <p v-if="!current && !error" role="status">{{ busy ? '正在读取工作区记录…' : can('config:write') ? '当前工作区暂无对比记录。点击「一键运行六组」开始评测。' : '当前工作区暂无对比记录。' }}</p>
  <template v-if="current">
  <div class="tools">
    <select aria-label="对比批次" :value="current.id" :disabled="busy" @change="load($event.target.value)">
      <option v-for="r in data.history" :key="r.id" :value="r.id">{{ formatDateTime(r.created_at) }} · {{ states[r.status] }} · {{ r.id.slice(0,6) }}</option>
    </select>
    <b>{{ stats.done || 0 }} / {{ current.total }} 题</b>
    <a :href="evalPath('matrix',current.id)" target="_blank" rel="noopener">独立打开</a>
    <progress :max="current.total" :value="stats.done || 0" aria-label="对比进度"/>
    <template v-if="can('config:write')">
      <button v-if="['queued','running'].includes(current.status)" :disabled="busy" @click="load(current.id,'cancel')">取消任务</button>
      <button v-else-if="!active && (stats.errors || current.status!=='completed')" :disabled="busy||blocked" @click="load(current.id,'retry')">重试异常与未完成题</button>
    </template>
  </div>
  <p v-if="stats.reasons?.length" role="alert">{{ stats.reasons.join('、') }}</p>
  <p v-if="stats.done < current.total">以下指标仅统计已完成的题目，未覆盖的指标显示为「—」。</p>
  <div class="tools">
    <label>截断位置 <select v-model="k"><option v-for="n in ['1','3','5']" :key="n" :value="n">Top {{ n }}</option></select></label>
    <label>基线 <select v-model="base"><option v-for="(v,id) in variants" :value="id" :key="id">{{ id }} · {{ v }}</option></select></label>
  </div>
  <div class="scroll">
    <table>
      <thead><tr><th>检索方案</th><th v-for="(name,m) in columns" :key="m">{{ name }}@{{ k }}</th><th>空返回</th><th>P50 / P95 ms</th><th>候选超过 K</th><th>重排次数</th><th>重试 / 异常</th></tr></thead>
      <tbody><tr v-for="(name,id) in variants" :key="id" :class="{baseline:id===base}">
        <th>{{ id }} · {{ name }}</th>
        <td v-for="(_,m) in columns" :key="m" :class="{best:metric(id,m)===best(m)}">{{ pct(metric(id,m)) }}
          <div v-if="metric(id,m)!=null" class="track"><i :style="{width:pct(metric(id,m))}"></i></div>
          <small v-if="metric(id,m)!=null">{{ id===base?'基线':delta(metric(id,m),metric(base,m)) }}</small>
        </td>
        <template v-if="stats.groups">
          <td>{{ stats.negatives ? stats.groups[id].empty + ' / ' + stats.negatives : '—' }}</td>
          <td>{{ stats.groups[id].latency[50] ?? '—' }} / {{ stats.groups[id].latency[95] ?? '—' }}</td>
          <td>{{ stats.groups[id].competitive?.[k] ?? '—' }}</td>
          <td>{{ stats.groups[id].applied }}</td>
          <td>{{ stats.groups[id].retries }} / {{ stats.groups[id].errors }}</td>
        </template>
        <td v-else colspan="5">等待运行</td>
      </tr></tbody>
    </table>
  </div>
  <p>绿色为列最优，下方数字为相对基线的百分点变化。{{ stats.queries ?? 0 }} 道有答案题计算排名，{{ stats.negatives ?? 0 }} 道无答案题单列空返回。耗时含检索和重排，不含建索引。任一组异常时整题排除，已排除 {{ stats.errors || 0 }} 题。</p>
  <p v-if="current.snapshot.scorer==='retrieval-2'">包含 100 条试单干扰资料。主要依据计 3 分，辅助依据计 1 分，二者均计入召回。只有候选超过 K 时，重排才可能改变 Top K 入选集合。</p>
  <details><summary>实验快照 · Asia/Shanghai</summary>
    <p>题集 {{ current.snapshot.selection.slice(0,10) }} · 模板 {{ current.snapshot.template.slice(0,10) }} · 构建 {{ current.snapshot.build.slice(0,10) }} · {{ current.snapshot.runtime.embedding }} · 向量阈值 {{ current.snapshot.runtime.cosine }} · 关键词阈值 {{ current.snapshot.runtime.default_threshold }} · 重排池 {{ current.snapshot.runtime.pool }}</p>
  </details>
  <template v-if="data.cases.length">
    <template v-if="current.status==='completed' && stats.queries">
      <h3>策略收益 · Top {{ k }}</h3>
      <p>召回率和排序质量显示百分点变化，耗时显示两组中位数之差。点击对比方案可在下方查看对应题目。</p>
      <div class="scroll">
        <table aria-label="策略收益">
          <thead><tr><th>对比方案</th><th>Recall@{{ k }}</th><th>NDCG@{{ k }}</th><th>P50 变化（ms）</th></tr></thead>
          <tbody>
            <tr v-for="pair in effects" :key="pair.from+pair.to" :class="{baseline:base===pair.from && target===pair.to}">
              <th><button :aria-pressed="base===pair.from && target===pair.to" @click="inspectPair(pair)">{{ pair.from }} → {{ pair.to }} · {{ pair.label }}</button></th>
              <td>{{ pair.recall }}</td><td>{{ pair.ndcg }}</td><td>{{ pair.latency }}</td>
            </tr>
          </tbody>
        </table>
      </div>
    </template>
    <template v-if="stats.rewrite_gain?.length && current.status==='completed'">
      <h3>规则改写增益 · Top {{ k }} · {{ current.snapshot.rewrite_rules }}</h3>
      <p>固定重排开关，仅切换规则扩展。按同题相减，正值表示改善。单列检索文本确实变化的有答案题，避免未改写题稀释效果。</p>
      <div class="scroll">
        <table aria-label="规则改写增益">
          <thead><tr><th>配对</th><th>指标</th><th>全量变化（百分点）</th><th>改写题变化（百分点）</th><th>改善 / 持平 / 退化</th></tr></thead>
          <tbody v-for="pair in stats.rewrite_gain" :key="pair.base">
            <tr v-for="(m,i) in ['recall','mrr','ndcg']" :key="m">
              <th v-if="!i" rowspan="3">
                <button @click="inspectPair({from:pair.base,to:pair.target})" :aria-pressed="base===pair.base && target===pair.target">{{ pair.base }} → {{ pair.target }} · {{ pair.base==='C'?'关闭重排':'开启重排' }}</button>
                <small>改写 {{ pair.changed }} / {{ pair.count }} 题</small>
              </th>
              <td>{{ columns[m] }}@{{ k }}</td>
              <td>{{ delta(pair.ranking[k][m].delta,0) }}</td>
              <td>{{ delta(pair.ranking[k][m].changed_delta,0) }}</td>
              <td>{{ pair.ranking[k][m].wins }} / {{ pair.ranking[k][m].ties }} / {{ pair.ranking[k][m].losses }}</td>
            </tr>
          </tbody>
        </table>
      </div>
      <p v-for="pair in stats.rewrite_gain" :key="pair.base">{{ pair.base }} → {{ pair.target }} · {{ pair.negatives }} 道无答案题中，{{ pair.new_returns }} 题从空转为有候选，{{ pair.new_empty }} 题从有候选转为空。候选返回不代表已向客户作答。</p>
    </template>
    <h3>逐题分析 · 按 NDCG@{{ k }} 变化</h3>
    <div class="tools">
      <label>{{ base }} → <select aria-label="目标方案" v-model="target"><option v-for="(v,id) in variants" :key="id" :value="id">{{ id }} · {{ v }}</option></select></label>
      <select v-model="filter" aria-label="排名变化"><option v-for="f in ['全部','改善','退化','持平','无答案','异常']" :key="f">{{ f }}</option></select>
      <input type="search" v-model="query" placeholder="搜索题号或问题" aria-label="搜索检索题"/> {{ rows.length }} 题
    </div>
    <div class="tools">
      <button v-for="(n,label) in distribution" :key="label" @click="filter=label;query=''" :aria-pressed="filter===label">{{ label }} {{ n }}</button>
      <button @click="filter='全部';query=''">全部题目</button>
    </div>
    <template v-if="selected">
      <select class="question" aria-label="查看检索题" :value="selected.id" @change="picked=$event.target.value">
        <option v-for="r in rows" :key="r.id" :value="r.id">{{ r.change }} · {{ r.id }} · {{ r.question }}</option>
      </select>
      <p>{{ selected.question }} · 目标 {{ selected.targets.join('、') || '无答案' }}<span v-if="selected.support"> · 辅助 {{ selected.support.join('、') }}</span> · 意图 {{ selected.intent }}</p>
      <div class="diagnosis"><b>{{ base }} → {{ target }} · 逐条依据排名</b>
        <p v-for="reason in explainRank(selected,base,target,k)" :key="reason">{{ reason }}</p>
      </div>
      <details v-for="id in new Set([base,target,...Object.keys(variants)])" :key="selected.id+id" :open="id===base || id===target">
        <summary>{{ id }} · {{ variants[id] }} · {{ selected.groups[id].error || 'NDCG '+pct(selected.groups[id].scores[k].ndcg) }}</summary>
        <template v-for="g in [selected.groups[id]]" :key="id">
          <p v-if="!g.error">检索词 · {{ g.query }} ｜ {{ g.ms }} ms · {{ g.status==='applied'?'重排 '+g.rerank_ms+' ms':'未执行重排' }}</p>
          <div class="scroll" v-if="g.items?.length">
            <table><thead><tr><th>排名</th><th>知识版本</th><th>关键词</th><th>向量</th><th>融合排名</th><th>重排分数</th></tr></thead>
            <tbody><tr v-for="hit in g.items" :key="hit.reference" :class="{best:selected.targets.includes(hit.reference)}">
              <td>{{ hit.rank }}</td><td>{{ hit.reference }} · {{ current.snapshot.documents[hit.reference] }} {{ selected.support?.includes(hit.reference)?'（辅助）':'' }}</td><td>{{ score(hit.lexical_score) }}</td><td>{{ score(hit.cosine_score) }}</td><td>{{ hit.rrf_rank ?? '—' }}</td><td>{{ score(hit.rerank_score) }}</td>
            </tr></tbody></table>
          </div>
          <p v-else>{{ g.error || '没有检索候选' }}</p>
        </template>
      </details>
    </template>
    <p v-else>没有符合条件的题目</p>
  </template>
  </template>
</section>
</template>

<style scoped>
.matrix{min-width:0;display:grid;grid-template-columns:minmax(0,1fr);gap:12px;font-size:13px;color:#29454c}
header,.tools{display:flex;flex-wrap:wrap;align-items:center;gap:10px}
h2,h3,p{margin:0}h2{margin-right:auto;font-size:16px}h3{font-size:14px;margin-top:8px}
p,small{color:#597078;line-height:1.7}small{display:block;font-weight:400}
select,input,button{max-width:100%;border:1px solid #d6e2e4;border-radius:6px;padding:7px;background:white;color:inherit;font:inherit}
button,summary,select{cursor:pointer}button:disabled{opacity:.55;cursor:default}
button[aria-pressed=true],.button-primary{background:#126c64;color:white}progress{accent-color:#126c64;max-width:100%}
.scroll{overflow:auto}table{border-collapse:collapse;width:100%;white-space:nowrap;font-size:12px}
th,td{padding:10px;text-align:right;border-bottom:1px solid #e4eded}
th:first-child,td:first-child{text-align:left}thead,.baseline{background:#f1f6f7}
.best{color:#08715c;font-weight:700;background:#e5f6ed}
.track{height:4px;border-radius:3px;background:#e1ebef;margin:6px 0 3px}
.track i{display:block;background:#80a4b8;height:100%;border-radius:inherit}
.best .track i{background:#098468}
.diagnosis{background:#f2f7f8;border-radius:8px;padding:12px}
.diagnosis p{margin-top:6px}
.scroll th:first-child{position:sticky;left:0;background:#f5f9fa;max-width:165px;white-space:normal}
details{border-top:1px solid #e4eded;padding-top:10px}summary{font-weight:600}details p{margin:8px 0}
[role=alert]{color:#aa3924}.question{width:100%}label{min-width:0}
</style>
