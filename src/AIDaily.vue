<script setup>
import { timeZone } from './dateTime.js'
import { computed, ref, watch } from 'vue'
import { backendApi } from './backendApi.js'
import { colors, count, dayDetails, dayMetrics, linePath, metrics, money, percent, score,
  seconds, shortDate, sum, summarize } from './aiDaily.js'
import AIDailyChart from './AIDailyChart.vue'
import CostBreakdown from './CostBreakdown.vue'

const props = defineProps({ costs: Object, config: Object })
const days = ref(7)
const all = ref([])
const selected = ref('')
const group = ref(3)
const variant = ref(0)
const error = ref('')
const busy = ref(false)
let requestId = 0
async function load() {
  const id = ++requestId
  busy.value = true
  error.value = ''
  try {
    const { items } = await backendApi.getAIDaily()
    if (id !== requestId) return
    all.value = items.map(dayMetrics)
    if (!rows.value.some(r => r.date === selected.value)) {
      selected.value = [...rows.value].reverse().find(r => r.messages || r.reviews)?.date || rows.value.at(-1)?.date
    }
  } catch (e) {
    if (id === requestId) error.value = e.message
  } finally {
    if (id === requestId) busy.value = false
  }
}
const rows = computed(() => all.value.slice(-days.value))
const summary = computed(() => summarize(rows.value))
const metric = computed(() => metrics[group.value])
const option = computed(() => metric.value.options[variant.value])
const day = computed(() => rows.value.find(r => r.date === selected.value) || rows.value.at(-1))
const detail = computed(() => dayDetails(group.value, option.value, day.value))
watch(() => props.costs, load, { immediate: true })
function changeDays(n) {
  days.value = n
  selected.value = day.value.date
}
const cards = computed(() => metrics.map(m => {
  const primary = m.options[0]
  const values = rows.value.map(r => r[primary.key])
  const known = values.filter(v => v != null)
  const lo = Math.min(...known), hi = Math.max(...known)
  const x = i => 2 + 96 * i / (values.length - 1)
  const y = v => hi === lo ? 15 : 26 - 22 * (v - lo) / (hi - lo)
  const isolated = values.flatMap((v, i) => v != null && values[i-1] == null && values[i+1] == null
    ? [{ x:x(i), y:y(v) }] : [])
  return { ...m, value: primary.format(summary.value[primary.key]), path: linePath(values,x,y), isolated }
}))
</script>

<template>
  <section class="daily" aria-label="AI 服务与 Token 成本">
    <div class="headline">
      <div><h2>AI 服务与 Token 成本</h2>
        <small v-if="rows.length">{{ rows[0].date }} 至 {{ rows.at(-1).date }} · 当前批次 · {{ timeZone }}</small>
      </div>
      <div v-if="day" class="choices" role="group" aria-label="统计范围">
        <button v-for="n in [7,14]" :key="n" :aria-pressed="days===n" @click="changeDays(n)">近 {{ n }} 天</button>
      </div>
    </div>
    <div v-if="error" class="notice" role="alert">日趋势读取失败，{{ error }} <button class="button button-secondary" @click="load">重新加载</button></div>
    <p v-else-if="busy" role="status">正在读取日趋势…</p>
    <template v-else-if="day">
      <div class="cards" role="group" aria-label="周期汇总与趋势选择">
        <button v-for="(card,i) in cards" :key="card.name" :style="{'--tone':card.color}"
          :aria-pressed="i===group" @click="group=i; variant=0">
          <span>{{ card.name }}</span>
          <strong>{{ card.value }}</strong>
          <small>{{ card.hint(summary) }}</small>
          <svg aria-hidden="true" viewBox="0 0 100 30" preserveAspectRatio="none">
            <path :d="card.path" fill="none" stroke="var(--tone)" stroke-linejoin="round" stroke-linecap="round" stroke-width="2" vector-effect="non-scaling-stroke"/>
            <circle v-for="p in card.isolated" :key="p.x" :cx="p.x" :cy="p.y" r="2" fill="var(--tone)"/>
          </svg>
        </button>
      </div>
      <p v-if="summary.unpriced || summary.legacy || summary.usageUnknown" class="notice">
        仅汇总已知用量与人民币估算。用量未知 {{ summary.usageUnknown }} 次，人民币未计价 {{ summary.unpriced }} 次，历史美元调用 {{ summary.legacy }} 次。各项可能重叠。
      </p>
      <div class="plot-panel" :style="{'--tone':metric.color}">
        <div class="chart">
          <div class="headline">
            <h3>{{ option.label }}日趋势</h3>
            <div class="choices" role="group" :aria-label="metric.name">
              <button v-for="(item,i) in metric.options" :key="item.key" :aria-pressed="variant===i" @click="variant=i">{{ item.label }}</button>
            </div>
          </div>
          <AIDailyChart :rows="rows" :selected="day.date" :option="option" @select="selected=$event" />
        </div>
        <aside aria-live="polite">
          <div class="headline"><h3>{{ shortDate(day.date) }} 当日明细</h3><small>{{ option.label }}</small></div>
          <strong>{{ option.format(day[option.key]) }}</strong>
          <div v-if="detail.parts && sum(detail.parts)" class="parts" aria-hidden="true">
            <span v-for="(v,i) in detail.parts" :key="i" :style="{flexGrow: v * 100 / sum(detail.parts), background:colors[i]}"></span>
          </div>
          <div v-for="([key,value],i) in detail.lines" :key="key" class="line">
            <span><i v-if="detail.parts" :style="{background:colors[i]}"></i>{{ key }}</span><b>{{ value }}</b>
          </div>
          <small class="foot">{{ detail.note }}</small>
          <small v-if="group===3 && (day.usageUnknown || day.unpriced || day.legacy)">当日数据不完整，仅展示已知部分。</small>
        </aside>
      </div>
      <div class="report">
        <div class="headline"><h3>每日明细</h3><small>按自然日汇总 · 费用待供应商账单核对</small></div>
        <table>
          <thead><tr><th>日期</th><th>AI 处理</th><th>未能回答 / 占比</th><th>平均耗时</th><th>Token 用量</th><th>估算费用</th><th>会话评分 / 评价数</th></tr></thead>
          <tbody>
            <tr v-for="r in [...rows].reverse()" :key="r.date" :class="{active: day.date===r.date}" @click="selected=r.date">
              <td><button :aria-label="'查看 '+r.date+' 当日明细'" :aria-pressed="day.date===r.date">{{ shortDate(r.date) }}</button></td>
              <td data-label="AI 处理">{{ count(r.messages) }} 条</td>
              <td data-label="未答 / 占比">{{ count(r.unanswered) }} 条 <small>{{ percent(r.rate) }}</small></td>
              <td data-label="平均耗时">{{ seconds(r.average) }}</td>
              <td data-label="Token 用量">{{ count(r.volume) }}<small v-if="r.usageUnknown">（不完整）</small></td>
              <td data-label="估算费用">{{ money(r.fee) }}<small v-if="r.unpriced || r.legacy">（不完整）</small></td>
              <td data-label="评分 / 评价数">{{ score(r.score) }} <small>{{ r.reviews ? r.reviews+' 条' : '无评价' }}</small></td>
            </tr>
          </tbody>
        </table>
      </div>
    </template>
    <details>
      <summary>指标口径与缺失数据</summary>
      <dl>
        <dt>统计日期</dt><dd>截至批次时钟、最近入站消息和相关评价登记时间中的最晚日期。无业务日数量为零，无样本的均值、比例显示为 —。</dd>
        <dt>AI 处理量</dt><dd>按客户消息入站日统计，每条进入 AI 的消息计一次，含规则答复、澄清和人工辅助。纯人工消息不计。会话按日去重，模型重试单计调用。</dd>
        <dt>未能回答</dt><dd>按处理记录识别规格缺少依据、库存或订单无法核实、系统失败且未生成草稿等情况。每条只计一个主因。正常澄清、合规转审、转人工、回退后有可用答复及单纯发送失败均不计为未答。未答率以结果可判定的处理消息为分母。</dd>
        <dt>处理耗时</dt><dd>按有有效计时的 AI 工作流计算，不含人工等待。零值或缺失的历史耗时不参与平均值和 P95。</dd>
        <dt>Token 与费用</dt><dd>按原消息归集调用与重试，输入中的缓存命中只计一次。按每次调用的人民币价格快照估算。每条费用以全部处理消息为分母，费用不完整时不计算。</dd>
        <dt>会话满意度</dt><dd>按首次登记日统计 AI 参与过的会话，每个会话取最新明确评分，4–5 分为满意。评价覆盖整段服务，可能包含人工服务。</dd>
      </dl>
    </details>
    <details v-if="costs">
      <summary>批次累计与滚动预算 · 不受趋势日期限制</summary>
      <CostBreakdown :costs="costs" :config="config" />
    </details>
  </section>
</template>

<style scoped src="./AIDaily.css"></style>
