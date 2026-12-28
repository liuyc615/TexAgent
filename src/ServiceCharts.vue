<script setup>
import { computed } from 'vue'
import { serviceTime as duration } from './workbenchPresentation.js'
import { intents } from './tracePresentation.js'

const props = defineProps({ stats: Object, tickets: Object, statusName: Function, ownerName: Function })
const emit = defineEmits(['drill'])
const forTickets = filters => emit('drill', { kind: 'tickets', ...filters })
const hours = computed(() => Object.entries(props.stats?.hourly_counts || {}))
const peak = computed(() => Math.max(1, ...hours.value.map(([,n]) => n)))
const buckets = { under_1m: '不足 1 分钟', '1_5m': '1 至不足 5 分钟', '5_15m': '5 至不足 15 分钟', over_15m: '15 分钟及以上', unresponded: '未响应' }
const charts = computed(() => [
  ['首响时间分布', 'response_bucket', Object.entries(props.stats.first_response_buckets || {}).map(([key,n]) => [key,n,buckets[key]])],
  ['渠道会话量', 'channel', Object.entries(props.stats.channel_counts).map(([key,n]) => [key,n,key === 'wecom' ? '企业微信' : '网页'])],
  ['问题类型排行', 'intent', props.stats.intent_counts.map(i => [i.intent,i.count,intents[i.intent] || i.intent])],
])
const palette = ['#d37438','#507bc0','#208d86','#9677bc','#63af9b','#7d8996']
const ring = computed(() => {
  if (!props.tickets?.count) return 'var(--line)'
  let angle = 0
  return 'conic-gradient(' + Object.values(props.tickets.status_counts).map((count, index) => {
    const from = angle
    angle += 360 * count / props.tickets.count
    return palette[index] + ' ' + from + 'deg ' + angle + 'deg'
  }).join(',') + ')'
})
const maxTickets = computed(() => Math.max(1, ...(props.tickets?.trend || []).flatMap(d => [d.created,d.closed])))

const ranking = items => [...(items || [])].sort((a,b) => (b.on_time_resolution_rate ?? -1) - (a.on_time_resolution_rate ?? -1))
</script>

<template>
  <p v-if="stats?.conversation_count === 0" class="empty-note">暂无会话样本</p>
  <div v-else-if="stats" class="charts">
    <div class="wide">
      <h3>入站高峰 · 北京时间</h3>
      <p>同一会话在每个小时内只计一次。问题按会话去重，一次会话可涉及多个类型。</p>
      <div class="heat">
        <button v-for="[h,n] in hours" :key="h" :aria-label="h+'时入站 '+n+' 个会话'"
          :style="{ background: 'rgba(39,153,139,' + (0.05 + n / peak * 0.45) + ')' }" @click="emit('drill', { hour: h })">
          <small>{{ h }}时</small><strong>{{ n }}</strong>
        </button>
      </div>
    </div>
    <div v-for="[title,filter,rows] in charts" :key="filter">
      <h3>{{ title }}</h3>
      <button v-for="[key,n,label] in rows" :key="key" class="bar" @click="emit('drill', { [filter]: key })">
        {{ label }}<meter min="0" :max="Math.max(1,stats.conversation_count)" :value="n"/><b>{{ n }}</b>
      </button>
      <p v-if="!rows.length">暂无记录</p>
    </div>
  </div>
  <p v-if="tickets?.count === 0" class="empty-note">暂无正式工单</p>
  <div v-else-if="tickets" class="charts">
    <div>
      <h3>工单状态</h3>
      <div class="distribution">
        <button class="ring" :style="{ background: ring }" @click="forTickets({})"><b>{{ tickets.count }} 张</b></button>
        <div>
          <button v-for="(n,status,i) in tickets.status_counts" :key="status" class="status" @click="forTickets({ status })">
            <i :style="{background: palette[i]}"/>{{ statusName(status) }} · {{ n }}
          </button>
        </div>
      </div>
    </div>
    <div>
      <h3>近 7 日工单趋势</h3>
      <p>绿色为新建，橙色为关闭。点击柱条查看当日记录。</p>
      <div class="days">
        <div v-for="day in tickets.trend" :key="day.date">
          <div class="pair">
            <button v-for="key in ['created','closed']" :key="key" :class="key"
              :aria-label="day.date + (key === 'created' ? ' 新建 ' : ' 关闭 ') + day[key]"
              @click="forTickets({ date_basis: key, from: day.date, to: day.date })">
              {{ day[key] }}<i :style="{ height: 70 * day[key] / maxTickets + 'px' }"/>
            </button>
          </div>
          <small>{{ day.date.slice(5) }}</small>
        </div>
      </div>
    </div>
    <div v-for="group in ['by_issue','by_owner']" :key="group" class="wide">
      <h3>{{ group === 'by_issue' ? '问题类型' : '负责人' }} · 按时解决率排行</h3>
      <button v-for="r in ranking(tickets[group])" :key="r.intent || r.assignee" class="rank"
        @click="forTickets(r.intent ? { intent: r.intent } : { assignee: r.assignee })">
        <b>{{ r.intent ? (intents[r.intent] || '未分类') : r.assignee === 'unassigned' ? '未分派' : ownerName(r.assignee) }}</b>
        <span>{{ r.count }} 张 · 平均解决 {{ duration(r.average_resolution_seconds) }}</span>
        <span>{{ r.due_count ? Math.round(r.on_time_resolution_rate * 100) + '% · 按时 ' + r.on_time_resolved_count + ' / 到期 ' + r.due_count : '暂无已到期工单' }}</span>
      </button>
      <p v-if="!tickets[group]?.length">暂无正式工单</p>
    </div>
  </div>
</template>

<style scoped>
.charts { display:grid; grid-template-columns:repeat(auto-fit,minmax(min(260px,100%),1fr)); gap:16px; font-size:12px; margin:16px 0; }
.charts > div { padding:14px; border:1px solid var(--line); border-radius:8px; }
.wide { grid-column:1/-1; }
h3 { margin:0 0 10px; font-size:13px; }
p,small { color:#586974; }
button { background:none; color:var(--ink); border:0; padding:6px 4px; border-radius:4px; }
button:hover { background:var(--teal-soft); outline:1px solid var(--teal); }
.heat { display:grid; grid-template-columns:repeat(12,1fr); gap:4px; }
.heat button { display:grid; gap:4px; }
.bar,.rank { display:grid; grid-template-columns:1fr 1fr 24px; text-align:left; align-items:center; gap:8px; width:100%; }
meter { width:100%; height:14px; }
meter::-webkit-meter-optimum-value { background:#319e91; }
.rank { grid-template-columns:1fr 2fr 2fr; border-top:1px solid var(--line); padding:10px; }
.distribution,.days,.pair { display:flex; align-items:center; justify-content:space-around; gap:4px; }
.ring { border-radius:50%; padding:16px; }
.ring b { display:grid; place-items:center; border-radius:50%; background:white; width:72px; height:72px; }
.status { display:block; }
.status i { display:inline-block; width:8px; height:8px; border-radius:50%; margin-right:6px; }
.days { text-align:center; overflow:auto; }
.pair { height:100px; align-items:end; gap:0; }
.pair button { padding:4px 2px; }
.pair i { display:block; background:var(--teal); width:12px; margin-top:4px; border-radius:3px 3px 0 0; }
.closed i { background:var(--orange); }
@media(max-width:780px){.heat{grid-template-columns:repeat(6,1fr)}}
</style>
