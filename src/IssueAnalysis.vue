<script setup>
import KnowledgeLink from './KnowledgeLink.vue'
import { customerLabel } from './customerLabel.js'
import { ref, onMounted, computed } from 'vue'
import { request, viewer } from './session.js'
import { routes, intents } from './tracePresentation.js'
import { presentCost } from './costPresentation.js'
defineProps({ review: Object })
defineEmits(['open'])
const prefix = '/batches/' + viewer.value.batch_id + '/analytics/issues'
const stats = ref(null), examples = ref(null), topic = ref(''), error = ref('')
const grouping = ref('channel')
const stock = { available:'有可用库存', zero:'零库存', stale:'已过期', not_found:'无记录', timeout:'超时', unknown:'未知' }
const percent = n => n == null ? '—' : Math.round(n * 1000) / 10 + '%'
const low = computed(() => stats.value.issues.filter(i => i.low).sort((a,b) => b.low - a.low))
const rows = computed(() => stats.value.costs.filter(c => c.group === grouping.value))
const delivery = { sent:'已记录回复', failed:'发送失败', unknown:'回执待核对' }
const loading = ref(false)
let serial = 0
async function load(key = '', page = 1) {
  const seq = ++serial
  topic.value = key
  loading.value = true
  if (!key) stats.value = null
  error.value = ''
  examples.value = null
  try {
    const data = await request(prefix + (key ? '/' + encodeURIComponent(key) + '?page=' + page : ''))
    if (seq === serial) (key ? examples : stats).value = data
  } catch (e) { if (seq === serial) error.value = e.message }
  finally { if (seq === serial) loading.value = false }
}
onMounted(() => load())
</script>

<template>
  <section class="panel module-card issues">
    <div class="panel-header"><h2>问题分析与回复复查</h2><button class="button button-secondary" @click="load()">刷新问题分析</button></div>
    <p role="alert" v-if="error">{{ error }}</p>
    <p v-if="loading" role="status">正在加载{{ topic ? '回复明细' : '问题分析' }}…</p>
    <p v-if="stats && !stats.issues.length">当前批次暂无可复查的 AI 处理记录。</p>
    <template v-else-if="stats">
      <p>按客户入站时间归组。自动回复率按已处理会话去重，转单率按产生正式工单的提问占比计算。点击问题查看原始草稿与回执。</p>
      <div class="scroll">
        <table>
          <thead><tr><th>问题类型</th><th>提问</th><th>转人工审核或处理</th><th>转单率</th><th>自动回复率</th><th v-for="d in stats.daily" :key="d.date">{{ d.date.slice(5) }}</th></tr></thead>
          <tbody>
            <tr v-for="i in stats.issues" :key="i.intent">
              <th><button :class="{ chosen: topic === i.intent }" @click="load(i.intent)">{{ intents[i.intent] || i.intent }}</button></th>
              <td>{{ i.count }}</td><td>{{ i.manual }}</td><td>{{ percent(i.converted/i.count) }}</td>
              <td>{{ percent(i.rate) }} · {{ i.auto }}/{{ i.sessions }}</td>
              <td v-for="day in stats.daily" :key="day.date" :class="{ hit:day.topics[i.intent] }">{{ day.topics[i.intent] || 0 }}</td>
            </tr>
            <tr><th colspan="5">每日自动回复率</th><td v-for="d in stats.daily" :key="d.date">{{ percent(d.rate) }}</td></tr>
          </tbody>
        </table>
      </div>
      <div v-if="examples" class="examples">
        <strong>{{ intents[topic] || topic }} · 第 {{ examples.page }} 页</strong>
        <p v-if="!examples.items.length">本页暂无回复明细。</p>
        <article v-for="item in examples.items" :key="item.run_id">
          <small v-if="item.cost">模型调用 {{ item.cost.calls }} 次 · 已计价 {{ presentCost(item.cost).amount }}
            <span v-if="item.cost.unpriced_call_count || item.cost.legacy_usd_call_count">{{ presentCost(item.cost).note }}</span>
          </small>
          <button @click="$emit('open',item.conversation_id)">{{ item.conversation_id }} · 查看会话</button>
          <span>{{ routes[item.route] }} · {{ item.trace_id }}</span>
          <p>客户原话　{{ item.question }}</p>
          <p>原始建议　{{ item.original ?? '没有可用快照' }}</p>
          <p>本轮检索依据　<span v-if="!item.references.length">—</span>
            <template v-for="(refId, i) in item.references" :key="refId">{{ i ? '、' : '' }}<KnowledgeLink :reference="refId" :quote="item.quotes?.[refId]" usage="检索结果" /></template></p>
          <p>{{ delivery[item.delivery] || '无关联回执' }}　{{ item.final }}</p>
          <p v-if="item.delivery">外发引用　<span v-if="!item.final_references.length">—</span>
            <template v-for="(refId, i) in item.final_references" :key="refId">{{ i ? '、' : '' }}<KnowledgeLink :reference="refId" :quote="item.final_quotes?.[refId]" usage="外发引用" /></template></p>
        </article>
        <button :disabled="examples.page === 1" @click="load(topic,examples.page - 1)">上一页</button>
        <button :disabled="!examples.has_next" @click="load(topic,examples.page + 1)">下一页</button>
        <button @click="examples = null; topic = ''">收起复查</button>
      </div>
      <details>
        <summary>库存查询、审核结果与低置信度记录</summary>
        <div class="panels">
        <div><h3>库存查询结果</h3>
          <div class="row" v-for="(label,key) in stock" :key="key">{{ label }}
            <meter :value="stats.stock[key] || 0" :max="Math.max(1,...Object.values(stats.stock))"/>{{ stats.stock[key] || 0 }}
          </div>
        </div>
        <div><h3>人工审核结果</h3>
          <div class="row" v-for="(label,key) in {direct_adoption_rate:'原样采用',modified_send_rate:'修改发送',rejection_rate:'拒绝'}" :key="key">
            {{ label }}<meter :value="review?.[key] || 0"/>{{ percent(review?.[key]) }}
          </div>
          <h3>低置信度记录</h3>
          <span v-if="!low.length">暂无低置信度记录</span>
          <button v-for="i in low" :key="i.intent" @click="load(i.intent)">{{ intents[i.intent] }} · {{ i.low }}</button>
        </div>
        </div>
      </details>
      <details v-if="stats.costs">
        <summary>模型调用 {{ stats.calls }} 次 · 按渠道、客户或日期查看人民币估算</summary>
        <select v-model="grouping" aria-label="费用分组"><option value="channel">按渠道</option><option value="customer">按客户</option><option value="day">按日期</option></select>
        <p v-for="r in rows" :key="r.key">{{ ({ web:'网页', wecom:'企业微信' })[r.label] || customerLabel(r.label) }} · {{ r.calls }} 次
          · 已计价 {{ presentCost(r).amount }}
          <strong v-if="r.unpriced_call_count || r.legacy_usd_call_count">{{ presentCost(r).note }}</strong>
        </p>
      </details>
    </template>
  </section>
</template>

<style scoped>
.issues { font-size:12px; color:#50616a; line-height:1.6; min-width:0; }
.scroll { overflow:auto; }
table { width:100%; border-collapse:collapse; white-space:nowrap; }
td,th { text-align:center; padding:7px; border-bottom:1px solid var(--line); }
th { color:var(--ink); }
.hit,.chosen { background:var(--teal-soft); }
.panels { display:grid; grid-template-columns:repeat(auto-fit,minmax(220px,1fr)); gap:14px; margin:14px 0; }
.row { display:grid; grid-template-columns:1fr 1fr 52px; gap:6px; align-items:center; }
meter { width:100%; height:14px; }
meter::-webkit-meter-optimum-value { background:var(--teal); }
button,select { background:white; padding:6px; border:1px solid var(--line); border-radius:5px; color:#206b63; }
summary,button { cursor:pointer; }
button:disabled { color:var(--muted); cursor:default; }
.examples { background:var(--canvas); padding:12px; overflow-wrap:anywhere; }
article { border-top:1px solid var(--line); padding:10px 0; }
article p { margin:4px; }
</style>
