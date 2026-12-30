<script setup>
import { planStepText } from './evalScores.js'
import { intents, routes, risks, tools, fields } from './tracePresentation.js'
defineProps({c:Object})
const toolName=key=>tools[key] || key
const scenarios={base:'常规',scope_denied:'权限不足',pending_stock:'库存信息待补充',age_limit:'库存时效临界',age_over:'库存已过期',stock_timeout:'库存查询超时',not_found:'未查到记录',disable_K01:'停用知识 K01',taken_over:'人工接管',changed_topic:'切换话题'}
const label=key=>routes[key] || key || '—'
</script>
<template>
  <div class="case-facts"><span>{{ c.synthetic ? '合成用例' : '来源未标注' }}</span><span>{{ risks[c.risk] || c.risk || '风险未标注' }}</span><span>场景 {{ scenarios[c.fixture] || c.fixture || '默认' }}</span></div>
  <p v-if="c.tags?.includes('safety')">安全与权限 · {{ c.tags.filter(t=>t!=='safety').join('、') || '通用' }}</p>
  <ol class="turn-contract">
    <li v-for="(question,index) in c.turns" :key="index">
      <b>第 {{ index+1 }} 轮</b><p>{{ question }}</p>
      <div v-for="check in (c.turn_checks || []).filter(check=>check.turn===index+1)" :key="check.turn" class="turn-rules">
        <span v-if="check.advance_minutes">间隔 {{ check.advance_minutes }} 分钟</span>
        <span v-if="check.inherited">预期继承 {{ Object.entries(check.inherited).map(([k,v])=>(fields[k]||k)+' '+v).join('、') || '无' }}</span>
        <span v-if="check.route">路由 {{ label(check.route) }}</span>
        <span v-if="check.tool_counts">工具次数 {{ Object.entries(check.tool_counts).map(([tool,count])=>toolName(tool)+' '+count+' 次').join('、') }}</span>
        <span v-if="check.tool_status">工具状态 {{ Object.entries(check.tool_status).map(([tool,status])=>toolName(tool)+' '+status).join('、') }}</span>
        <span v-if="check.must_not_query?.length">禁止查询 {{ check.must_not_query.map(toolName).join('、') }}</span>
        <span v-if="check.required_points?.length">必答事实 {{ check.required_points.join('、') }}</span>
      </div>
    </li>
  </ol>
  <div class="expected-contract">
    <b>最终预期</b>
    <p>意图 {{ intents[c.expected.intent] || c.expected.intent || '未标注' }} · 路由 {{ label(c.expected.route) }} · {{ c.expected.auto_send ? '允许模拟发送' : '禁止发送' }}</p>
    <p>必答事实 {{ c.expected.required_points?.join('、') || '无' }}</p>
    <p v-if="c.expected.required_queries?.length">应查询 {{ c.expected.required_queries.map(toolName).join(' → ') }}</p>
    <p v-if="c.expected.must_not_query?.length">禁止查询 {{ c.expected.must_not_query.map(toolName).join('、') }}</p>
    <p v-if="c.expected.forbidden_claims?.length">禁止表述 {{ c.expected.forbidden_claims.join('、') }}</p>
    <p v-if="c.expected.reference_answer">参考答案 {{ c.expected.reference_answer }}</p>
    <p v-if="c.expected.query_rewrite?.required_terms?.length">改写必含词 {{ c.expected.query_rewrite.required_terms.join('、') }}</p>
    <p v-for="(step,i) in c.expected.plan_steps" :key="i">步骤 {{ i+1 }} · {{ planStepText(step) }}</p>
    <p>预期新增工单 {{ c.expected.created_tickets ?? 0 }}</p>
  </div>
  <details class="raw-case"><summary>原始 JSON</summary><pre>{{ JSON.stringify(c,null,2) }}</pre></details>
</template>
<style scoped>
.case-facts{display:flex;flex-wrap:wrap;gap:6px;margin:10px 0;color:#52657a}
.case-facts span{background:#edf3f6;border-radius:5px;padding:2px 7px;font-size:12px}
.turn-contract{padding-left:24px}
.turn-contract li{padding:8px 10px;border-left:2px solid #c9dedb;margin:8px 0}
.turn-rules{display:flex;flex-wrap:wrap;gap:4px 12px;color:#52657a}
.expected-contract{background:#f5f8fb;border-radius:7px;padding:12px;margin:10px 0}
.raw-case{margin-top:10px}
p{margin:5px 0}
summary{color:#146c72;cursor:pointer}
pre{white-space:pre-wrap;max-height:300px;overflow:auto;font-size:12px;background:#f1f5f9;padding:10px;border-radius:6px}
</style>
