<script setup>
import { computed, ref, watch } from 'vue'
import { amount } from './aiPolicy.js'
import { submit } from './session.js'
import { formatDuration, intents, reasons, risks, routes, traceNodeLabel } from './tracePresentation.js'
const props = defineProps({ options: Object, version: Number, blocked: Boolean })
const emit = defineEmits(['refresh'])
const message = ref('JX-220 的门幅是多少？')
const busy = ref(false), result = ref(null), error = ref('')
const examples = ['你好', 'JX-220 的 19-4024 有多少现货？', '想查一下订单进度', '这批面料有色差，能赔偿吗？']
const input = computed(() => JSON.stringify({ message: message.value.trim(), expected_version: props.version, options: props.options }))
watch(input, () => { result.value = null; error.value = '' })
async function run(live) {
  if (busy.value || !message.value.trim()) return
  if (live && (props.blocked || !window.confirm('可能将咨询内容和公开依据发给 DeepSeek 并产生费用，请确认不含敏感信息。继续？'))) return
  const key = input.value
  busy.value = true
  error.value = ''
  result.value = null
  try {
    const data = await submit(live ? '/ai/live-preview' : '/ai/preview',
      { ...JSON.parse(key), ...(live ? { confirm_cost: true } : {}) })
    if (key === input.value) result.value = data
  } catch (e) { error.value = e.message }
  finally { busy.value = false; if (live) emit('refresh') }
}
</script>

<template>
  <div class="debug-layout">
    <section class="panel">
      <h2>访客咨询 · v{{ version }}{{ Object.keys(options).length ? ' + 未发布修改' : '' }}</h2>
      <p>单轮测试，不发送消息、不建单、不计入运营指标。模型调用计入全局预算。</p>
      <textarea aria-label="客户咨询" rows="5" v-model="message" maxlength="2000" :disabled="busy"></textarea>
      <div class="examples"><button v-for="text in examples" :key="text" :disabled="busy" @click="message = text">{{ text }}</button></div>
      <div class="actions">
        <button class="button button-secondary" :disabled="busy || !message.trim()" @click="run(false)">规则测试</button>
        <button class="button button-primary" :disabled="blocked || busy || !message.trim()" @click="run(true)">模型测试</button>
      </div>
      <p v-if="blocked">模型测试不可用，请核对连接、预算和策略版本。</p>
      <p role="alert" v-if="error">{{ error }}</p>
    </section>
    <section class="panel" aria-live="polite">
      <h2>执行结果</h2>
      <p v-if="busy">正在执行…</p>
      <p v-else-if="!result">输入问题并运行测试，查看意图、处理步骤、依据和回复。</p>
      <template v-else>
        <p>{{ result.mode === 'live' ? '模型测试' : '规则测试' }} · {{ formatDuration(result.duration_ms) }}</p>
        <strong>{{ [result.intent,...result.additional_intents].map(i=>intents[i] || i).join('、') }} · {{ routes[result.route] }} · {{ risks[result.risk_level] }}</strong>
        <p v-if="Object.keys(result.entities).length">已识别 {{ Object.values(result.entities).join(' · ') }}</p>
        <p v-if="result.policy_reason">{{ reasons[result.policy_reason] || result.policy_reason }}</p>
        <blockquote>{{ result.reply_draft || '未生成草稿' }}</blockquote>
        <div v-for="step in result.steps" :key="step.node" class="step">
          <b>{{ traceNodeLabel(step.node) }}</b><span>{{ reasons[step.reason] || step.reason || (step.status === 'succeeded' ? '完成' : step.status) }}</span><small>{{ formatDuration(step.duration_ms) }}</small>
        </div>
        <h3>公开依据</h3>
        <p v-for="(row,i) in result.evidence" :key="i">{{ row.title || ({stock:'库存',knowledge:'知识库'})[row.kind] || row.kind }} · {{ row.reference || ({ok:'已核实',stale:'已过期',not_found:'无记录',timeout:'超时'})[row.status] || row.status }}</p>
        <p v-if="!result.evidence.length">无公开依据</p>
        <h3>模型调用</h3>
        <p v-if="!result.calls.length">本轮未调用模型。</p>
        <p v-for="c in result.calls" :key="c.call_id">{{ traceNodeLabel(c.stage) }} · {{ c.error_code || '成功' }} · {{ formatDuration(c.duration_ms) }} · {{ c.usage_known ? '输入 ' + c.input_tokens + ' / 输出 ' + c.output_tokens + ' Token' : '用量未知' }} · {{ c.estimated_cost_cny == null ? '费用未知' : amount(c.estimated_cost_cny) }}</p>
      </template>
    </section>
  </div>
</template>
<style scoped>
.debug-layout{display:grid;grid-template-columns:minmax(0,2fr) minmax(0,3fr);gap:16px;align-items:start}
section{padding:22px;overflow-wrap:anywhere}h2{font-size:16px}h3{font-size:13px;margin-top:20px}
p{color:#607478;line-height:1.7;margin:10px 0;font-size:12px}p[role=alert]{color:#ad4821}
textarea{width:100%;padding:12px;border:1px solid #d4e0dc;border-radius:8px;font:inherit;resize:vertical}
.actions,.examples,.step{display:flex;gap:8px;flex-wrap:wrap;align-items:center}
.examples{margin:12px 0 24px}.examples button{border:0;padding:7px 10px;background:#eef5f2;color:#33675c;border-radius:6px;font-size:12px}
.step{padding:10px 0;border-bottom:1px solid #edf1ef;font-size:12px}.step small{margin-left:auto}
blockquote{background:#eff7f4;color:#205e51;margin:15px 0;padding:14px;white-space:pre-wrap;line-height:1.7;border-radius:8px}
button:disabled{opacity:.5;cursor:not-allowed}
@media(max-width:930px){.debug-layout{grid-template-columns:1fr}}
</style>
