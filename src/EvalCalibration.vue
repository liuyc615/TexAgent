<script setup>
import { computed, ref, watch } from 'vue'
import { formatDateTime } from './dateTime.js'
import { scoreText } from './evalScores.js'

const props = defineProps({ report:Object, busy:Boolean, active:Boolean })
const emit = defineEmits(['save'])
const labels = { expression:'表达', completeness:'完整性', relevancy:'切题程度', correctness:'正确性', support:'分句证据' }
const stats = computed(() => props.report.calibration)
const filter = ref('全部'), selected = ref(''), scores = ref({}), note = ref('')
const entries = computed(() => props.report.cases.flatMap(row => (row.calibrations || []).map(c => ({
  ...c, id: row.id, key: row.id + ':' + c.sample, questions: row.case.turns,
  sampleData: row.samples?.[c.sample-1] || row,
  disputed: Object.keys(c.differences).length > 0
}))))
const choices = computed(() => entries.value.filter(e => filter.value==='全部' ||
  (filter.value==='待校准' ? !e.history.length : e.disputed)))
const entry = computed(() => choices.value.find(e=>e.key===selected.value) || choices.value[0])
const raw = computed(() => entry.value?.sampleData.turns.at(-1).model_draft)
const isClaim = k => k.startsWith('claim_')
const name = k => isClaim(k) ? '分句 ' + (Number(k.slice(6))+1) : labels[k]
const total = s => s.matched+s.higher+s.lower
watch(() => [entry.value?.key,entry.value?.history.length], ([key,n],[oldKey,oldN])=>{
  if(key!==oldKey || n!==oldN){ scores.value={}; note.value='' }
})
function save(){
  const e = entry.value
  selected.value=e.key
  filter.value='全部'
  emit('save', e.id, {sample:e.sample, scores:{...scores.value}, note:note.value})
}
</script>

<template>
  <section class="panel module-card calibration">
    <header><h2>原稿校准</h2><span>已评 {{ stats.rated }} / {{ stats.eligible }} 份 · 分歧 {{ stats.disputed }} 份</span></header>
    <p>每次生成独立计数，含未采纳原稿。每份取最新人工评分，不改变实验结果和基线。分歧样本优先复核可能导致统计偏差。</p>
    <div v-if="stats.rated" class="scroll">
      <table><thead><tr><th>维度</th><th>完全一致</th><th>一致率</th><th>裁判偏高</th><th>裁判偏低</th></tr></thead>
        <tbody><tr v-for="(s,k) in stats.dimensions" :key="k">
          <th>{{ labels[k] }}</th><td>{{ s.matched }} / {{ total(s) }}</td><td>{{ scoreText(s.matched/total(s)) }}</td><td>{{ s.higher }}</td><td>{{ s.lower }}</td>
        </tr></tbody>
      </table>
    </div>
    <p v-else>暂无人工校准，一致率待统计。</p>
    <details v-if="stats.eligible && !active">
      <summary>逐份校准与分歧复查</summary>
      <div class="line">
        <select aria-label="校准范围" v-model="filter"><option>全部</option><option>待校准</option><option>存在分歧</option></select>
        <select v-if="entry" aria-label="选择原稿" :value="entry.key" @change="selected=$event.target.value">
          <option v-for="e in choices" :value="e.key" :key="e.key">{{ e.id }} · 第 {{ e.sample }} 次 · {{ e.disputed?'存在分歧':e.history.length?'一致':'待校准' }}</option>
        </select>
      </div>
      <form v-if="entry" @submit.prevent="save">
        <p>客户 · {{ entry.questions.join(' → ') }}</p>
        <p>模型原稿 · {{ raw.body }}</p>
        <p v-if="entry.sampleData.expected.reference_answer">参考答案 · {{ entry.sampleData.expected.reference_answer }}</p>
        <p v-for="(body,key) in raw.sources" :key="key">公开依据 {{ key }} · {{ body }}</p>
        <p>0 差，1 部分满足，2 好。完整性按整体回答评价。分句需由公开依据完整支持。</p>
        <div class="line">
          <label v-for="k in Object.keys(entry.judge)" :key="k">
            {{ name(k) }} {{ isClaim(k) ? entry.sampleData.judge.claims[Number(k.slice(6))].text : '' }}
            <select v-model.number="scores[k]" required>
              <option disabled value="">请选择</option>
              <template v-if="isClaim(k)"><option :value="1">有充分依据</option><option :value="0">依据不足</option></template>
              <template v-else><option v-for="v in [0,1,2]" :key="v" :value="v">{{ v }}</option></template>
            </select>
          </label>
        </div>
        <textarea v-model.trim="note" maxlength="500" required placeholder="说明评分依据或存在分歧的事实"></textarea>
        <button class="button button-primary" :disabled="busy || !note || Object.keys(scores).length!==Object.keys(entry.judge).length">保存人工校准</button>
        <template v-if="entry.history.length">
          <p>裁判理由 · {{ entry.sampleData.judge.reason }}</p>
          <p v-for="(v,k) in entry.judge" :key="k" :class="{issue:entry.differences[k]}">{{ name(k) }} · 人工 {{ entry.history[0].scores[k] }} / 裁判 {{ v }} · {{ entry.differences[k] ? entry.differences[k]>0?'裁判偏高':'裁判偏低' : '一致' }}</p>
          <details><summary>校准历史 · {{ entry.history.length }}</summary>
            <p v-for="h in entry.history" :key="h.created_at">{{ formatDateTime(h.created_at) }} · {{ h.reviewer }} · {{ Object.entries(h.scores).map(([k,v])=>name(k)+' '+v).join(' / ') }} · {{ h.note }}</p>
          </details>
        </template>
      </form>
      <p v-else>当前范围没有原稿。</p>
    </details>
  </section>
</template>
<style scoped>
.calibration{overflow-wrap:anywhere}
.calibration summary{cursor:pointer;font-weight:600}
.calibration .line{display:flex;flex-wrap:wrap;gap:12px;margin:12px 0}
.calibration label{max-width:100%;white-space:normal}
.calibration textarea{display:block;width:100%;margin:12px 0;min-height:65px}
.calibration table{width:100%;text-align:left}
.calibration .scroll{overflow:auto}
.calibration .issue{color:#a33d19}
</style>
