<script setup>
import KnowledgeLink from './KnowledgeLink.vue'
import { formatDuration, sourceLocation, traceNodeLabel, traceOutcome, traceStatus } from './tracePresentation.js'

defineProps({ trace: { type: Object, required: true }, question: String })
defineEmits(['reload'])

const stepLabels = { ok:'已核实', timeout:'超时', stale:'已过期', no_evidence:'缺少依据', unavailable:'无法核实',
  dependency_failed:'前置失败，未查', condition_not_met:'条件不符，未查', not_found:'未找到' }
function shareText(share) {
  return share > 0 && share < 0.1 ? '<0.1%' : Number(share.toFixed(1)) + '%'
}

</script>

<template>
  <section class="trace-panel" aria-label="本轮处理轨迹">
    <header>
      <h3>本轮处理轨迹</h3>
      <span class="result" :class="trace.state">{{ traceOutcome(trace) }}</span>
    </header>
    <p v-if="question" class="question">{{ question }}</p>
    <p v-if="trace.loading" role="status">正在读取执行记录…</p>
    <p v-if="trace.error" class="error" role="alert">{{ trace.error }}</p>
    <template v-if="trace.events">
      <div class="metrics">
        <strong>{{ trace.events.length }} 个步骤</strong>
        <span>总耗时 <b>{{ formatDuration(trace.duration_ms) }}</b></span>
        <span v-if="trace.model_call_count != null">模型调用 <b>{{ trace.model_call_count }} 次</b></span>
        <span v-if="trace.stock">可用库存 <b>{{ trace.stock.available_quantity }} 米</b></span>
      </div>
      <section v-if="trace.tasks?.length" class="task-summary" aria-label="任务结果">
        <div v-for="result in trace.tasks" :key="result.step_id">
          <strong>{{ result.step_id }} · {{ result.label }}</strong>
          <span>{{ stepLabels[result.status] || result.status }} {{ result.called ? '· '+formatDuration(result.ms) : '· 未调用' }}</span>
        </div>
      </section>
      <details v-for="step in trace.events" :key="step.sequence" class="step" :class="traceStatus(step.status).tone">
        <summary>
          <span class="mark" :aria-label="traceStatus(step.status).label">{{ step.status === 'succeeded' ? '✓' : step.status === 'failed' ? '×' : '·' }}</span>
          <b>{{ traceNodeLabel(step.node) }}</b>
          <span class="description"><strong v-if="step.status !== 'succeeded'">{{ traceStatus(step.status).label }} · </strong>{{ step.summary }}</span>
          <span class="meter" aria-hidden="true"><i v-if="step.share > 0" :style="{ width: step.share + '%' }"></i></span>
          <span class="time">{{ formatDuration(step.durationMs) }}</span>
        </summary>
        <div class="step-detail">
          <div v-if="step.share != null">占本轮总耗时 {{ shareText(step.share) }}</div>
          <div v-if="step.model">{{ step.model }} · 模型用时 {{ formatDuration(step.output.model_call.duration_ms) }}</div>
          <div v-if="step.errorCode" class="error">错误码 {{ step.errorCode }}</div>
          <div v-if="step.output.knowledge">
            知识检索 · 返回 {{ step.output.knowledge.returned_count }} 条，上限 {{ step.output.knowledge.effective_top_k }} 条
            <span v-if="step.output.knowledge.rerank_status === 'applied'"> · 已重排</span>
            <span v-else-if="step.output.knowledge.rerank_status === 'fallback'"> · 重排失败，已恢复融合顺序</span>
          </div>
          <template v-for="(row, index) in step.output.results" :key="index">
            <div v-if="row.kind === 'knowledge'">
              {{ row.search_mode === 'hybrid' ? '混合检索' : row.search_mode === 'local_bge' ? '向量检索' : '关键词检索' }}
              <span v-if="row.document_id"> · {{ row.reference || row.document_id + '@' + row.version }}</span>
              <span v-if="row.source_spans?.length"> · 来源 {{ sourceLocation(row.source_spans[0]) }}<template v-if="row.source_spans.length > 1">等 {{ row.source_spans.length }} 处</template></span>
              <span v-if="row.rrf_rank"> · 融合第 {{ row.rrf_rank }} 名 → 最终第 {{ row.rank }} 名</span>
              <span v-if="row.rerank_score != null"> · 重排分 {{ Number(row.rerank_score).toFixed(3) }}</span>
              <span v-else-if="row.score != null"> · {{ row.rrf_rank ? '融合分' : '匹配分' }} {{ Number(row.score).toFixed(3) }}</span>
            </div>
          </template>
          <details class="raw">
            <summary>输入与输出摘要 · {{ step.node }}</summary>
            <pre>{{ JSON.stringify({ input: step.input, output: step.output }, null, 2) }}</pre>
          </details>
        </div>
      </details>
      <p class="note">横条表示步骤耗时占比。总耗时包含流程调度，不含人工等待。</p>
      <section class="sources" aria-label="本轮依据">
        <h4>本轮依据<small v-if="trace.evidence.length">{{ trace.evidence.length }} 条</small></h4>
        <span v-if="!trace.evidence.length">无可用查询结果</span>
        <ul v-else>
          <li v-for="(source, i) in trace.evidence" :key="i">
            <KnowledgeLink v-if="source.kind === 'knowledge'" :reference="source.reference" :quote="source" :usage="source.usage" />
            <span v-else>{{ source.label }}</span>
            <span class="usage" :class="{ adopted: source.adopted && source.visibility !== 'internal' }">
              {{ source.usage || (source.adopted ? '草稿采用' : '查询结果') }}
            </span>
          </li>
        </ul>
      </section>
    </template>
    <footer>
      <details><summary>记录编号</summary><div>Trace ID　{{ trace.trace_id }}</div><div>Run ID　{{ trace.run_id }}</div></details>
      <button type="button" :disabled="trace.loading" @click="$emit('reload')">重新加载</button>
    </footer>
  </section>
</template>

<style scoped>
.task-summary div {display:flex;flex-wrap:wrap;gap:4px 12px;justify-content:space-between;border-bottom:1px solid #e4e9ef;padding:8px 0;font-size:13px}
.task-summary span {color:#375766}
.trace-panel {container-type:inline-size; min-width:0; padding:15px 17px 10px; background:white; border:1px solid #dce7e4; border-radius:10px; color:#263c39; font-size:12px; line-height:1.55; overflow-wrap:anywhere; font-variant-numeric:tabular-nums}
header, footer, .metrics {display:flex; align-items:center; justify-content:space-between; flex-wrap:wrap; gap:6px 15px}
h3 {font-size:15px; margin:0}
.result {background:#fff3dd; color:#86500c; border-radius:20px;padding:3px 9px; font-size:11px}
.succeeded {background:#e7f6ef; color:#19684f}
.failed, .invalidated, .error {color:#a63728}
.question, .step-detail {padding:10px 12px; border-radius:7px; background:#f5f8f7}
.metrics {justify-content:flex-start; margin:10px 0; color:#536764}
.metrics b, .metrics strong {color:#205c4f}
.step, .sources, footer {border-top:1px solid #e5ece9}
summary {cursor:pointer}
.step > summary {display:grid; grid-template-columns:20px max-content minmax(0,1fr) 74px 65px 10px; align-items:center; gap:8px; list-style:none; min-height:44px; padding:7px 2px}
.step > summary::-webkit-details-marker {display:none}
.step > summary:hover {background:#f7faf9}
.step > summary::after {content:'';width:6px;height:6px;border-right:1.5px solid #677c77;border-bottom:1.5px solid #677c77; transform:translateY(-2px) rotate(45deg)}
.step[open] > summary::after {transform:translateY(2px) rotate(225deg)}
.mark {display:grid; place-items:center; width:20px; height:20px; border-radius:50%; background:#e8f6f0; color:#247259; font-weight:700}
.warning .mark, .info .mark {background:#fff3db;color:#9f600d}
.error .mark {background:#ffede8;color:#a63728}
.description, .sources, .note, footer {color:#566b68}
.warning .description strong {color:#91560b}
.meter {height:5px;background:#edf3f1;border-radius:4px;overflow:hidden}
.meter i {display:block;height:100%;background:#398672;min-width:1px;border-radius:4px}
.time {text-align:right;white-space:nowrap;font-weight:600}
.step-detail {margin:0 0 10px 30px; font-size:12px}
.raw {margin-top:4px;color:#48645e}
pre {white-space:pre-wrap;overflow-wrap:anywhere;margin:8px 0 0;font-size:11px}
.sources {padding:10px 0 6px}
.sources h4 {margin:0 0 4px;color:#244a42;font-size:13px}
.sources small {margin-left:8px;color:#52616b;font-size:12px;font-weight:400}
.sources ul {list-style:none;margin:0;padding:0}
.sources li {display:grid;grid-template-columns:minmax(0,1fr) auto;align-items:center;gap:12px;padding:6px 0}
.sources li + li {border-top:1px solid #edf2f1}
.usage {min-width:5.4em;text-align:center;padding:2px 8px;border-radius:5px;color:#52616b;background:#f0f3f5;font-size:12px}
.usage.adopted {color:#16634f;background:#e3f5ec;font-weight:600}
.note {font-size:11px;margin:8px 0 10px}
footer {font-size:11px;align-items:baseline;padding-top:6px}
footer button {border:0;background:none;padding:6px 0;color:#216e5b;font:inherit;cursor:pointer}
@container (max-width:540px) {
  .step > summary {grid-template-columns:20px minmax(0,1fr) 54px 65px 10px;row-gap:1px}
  .description {grid-area:2/2/3/-1;font-size:11px}
  .meter {grid-area:1/3}
  .time {grid-area:1/4}
  .step > summary::after {grid-area:1/5}
  .step-detail {margin-left:0}
}
@container (max-width:290px) {
  .step > summary {grid-template-columns:20px minmax(0,1fr) 0 60px 9px;column-gap:5px}
  .meter {display:none}
}
</style>
