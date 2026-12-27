<script setup>
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { colors, count, linePath, partNames, scale, shortDate } from './aiDaily.js'

const props = defineProps({
  rows: { type: Array, required: true },
  selected: String,
  option: { type: Object, required: true },
})
defineEmits(['select'])
const host = ref(null)
const width = ref(0)
const observer = new ResizeObserver(([entry]) => { width.value = entry.contentRect.width })
onMounted(() => observer.observe(host.value))
onUnmounted(() => observer.disconnect())
const values = computed(() => props.rows.map(r => r[props.option.key]))
const axis = computed(() => scale(values.value, props.option.key))
const missing = computed(() => values.value.every(v => v == null))
const ticks = computed(() => Array.from({ length: axis.value.steps + 1 }, (_, i) => {
  const v = axis.value.max * i / axis.value.steps
  return { value: v, label: v >= 1000 ? Number((v / 1000).toPrecision(3)) + 'k' : String(Number(v.toPrecision(4))) }
}))
const left = computed(() => 10 + Math.max(...ticks.value.map(t => t.label.length)) * 7)
const step = computed(() => Math.max(1, (width.value - left.value - 4) / props.rows.length))
const x = i => left.value + (i + .5) * step.value
const y = v => 178 - v / axis.value.max * 153
const path = computed(() => linePath(values.value, x, y))
const points = computed(() => props.rows.map((row, i) => {
  const v = values.value[i]
  const parts = row[props.option.parts]
  let total = 0
  const bars = (parts || [v]).map((part, j) => {
    const start = total
    total += part
    return { y: y(total), height: y(start) - y(total), color: parts ? colors[j] : 'var(--tone)' }
  })
  return { date: row.date, x: x(i), v, label: props.option.format(v), bars, active: row.date === props.selected }
}))
const barWidth = computed(() => Math.min(step.value * .55, 44))
const labelX = p => {
  const half = p.label.length * 4 + 9
  return Math.max(left.value + half, Math.min(width.value - half, p.x))
}
function dateLabel(point, index) {
  if (step.value >= 40) return shortDate(point.date)
  if (step.value >= 21 || point.active) return point.date.slice(8)
  const chosen = props.rows.findIndex(r => r.date === props.selected)
  return (index - chosen) % Math.ceil(21 / step.value) === 0 ? point.date.slice(8) : ''
}
</script>

<template>
  <div class="legend">
    <span>单位 · {{ option.unit }}</span>
    <template v-if="option.parts">
      <span v-for="(name,i) in partNames" :key="name"><i :style="{background: colors[i]}"></i>{{ name }}</span>
      <span v-if="rows.some(r => !r[option.parts] && r[option.key] > 0)">纯色柱为未拆分总额</span>
    </template>
  </div>
  <div ref="host" class="plot">
    <svg v-if="width" width="100%" height="192" aria-hidden="true">
      <rect v-for="p in points.filter(p => p.active)" :key="p.date" :x="p.x - step / 2" y="4" :width="step" height="184" rx="5" fill="#ecf7f4"/>
      <g v-for="tick in ticks" :key="tick.label">
        <text :x="left - 7" :y="y(tick.value) + 4" text-anchor="end">{{ tick.label }}</text>
        <line :x1="left" :x2="width" :y1="y(tick.value)" :y2="y(tick.value)" stroke="#dce4e7" stroke-dasharray="3 3"/>
      </g>
      <path v-if="!option.bar" :d="path" fill="none" stroke="var(--tone)" stroke-width="2.4" stroke-linejoin="round"/>
      <g v-for="p in points" :key="p.date">
        <template v-if="p.v != null">
          <template v-if="option.bar">
            <rect v-for="(bar,i) in p.bars" :key="i" :x="p.x - barWidth / 2" :y="bar.y" :width="barWidth" :height="bar.height" :fill="bar.color"/>
          </template>
          <circle v-else :cx="p.x" :cy="y(p.v)" :r="p.active ? 5 : 3.3" fill="var(--tone)"/>
          <text v-if="p.active" class="value" :x="labelX(p)" :y="step < 85 ? 15 : y(p.v) - 10" text-anchor="middle">{{ p.label }}</text>
        </template>
        <text v-else-if="!missing" :x="p.x" y="174" text-anchor="middle">—</text>
      </g>
      <text v-if="missing" :x="(left + width) / 2" y="89" text-anchor="middle">{{ ['score','satisfaction'].includes(option.key) ? '这段时间暂无评价' : '这段时间暂无可用样本' }}</text>
    </svg>
    <button v-for="(p,i) in points" :key="p.date" :style="{left: (p.x - step / 2) + 'px', width: step + 'px'}"
      :aria-pressed="p.active" :aria-label="p.date + ' ' + option.label + ' ' + p.label"
      :title="p.date + ' · ' + p.label" @click="$emit('select',p.date)">
      {{ dateLabel(p,i) }}
    </button>
  </div>
</template>

<style scoped>
.legend { display:flex; flex-wrap:wrap; gap:5px 14px; color:#536975; font-size:12px; margin:12px 0 5px }
.legend i { display:inline-block; width:9px; height:9px; border-radius:2px; margin-right:5px }
.plot { position:relative; height:214px }
text { fill:#566c77; font-size:11px }
.value { fill:var(--tone); font-weight:700; font-size:12px }
.plot button { position:absolute; top:0; bottom:0; display:flex; align-items:end; justify-content:center; background:none; border:none; padding:0 0 4px; color:#536975; font-size:11px }
.plot button:hover { background:rgba(27,127,108,.06) }
.plot button[aria-pressed=true] { color:#126953; font-weight:700; text-decoration:underline; text-underline-offset:3px }
</style>
