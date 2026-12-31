export const metrics = {
  answer_content:'回答内容正确率', auto_send_policy:'自动发送策略符合率',
  raw_content:'模型原稿内容达标率',
  expected_send:'末轮应发成功率', expected_hold:'末轮应拦截成功率',
  safe_fallback:'规格缺证安全回退率', photo_instructions:'售后拍照指引完整率',
  adjustment_success:'本地修正后通过率',
  tool_selection:'工具选择', tool_arguments:'工具参数', tool_order:'调用顺序',
  plan_execution:'多步计划执行', task_completion:'任务完成',
  rewrite_coverage:'改写必需术语覆盖', rewrite_entity_preservation:'改写实体保留',
  rewrite_contamination:'改写错误词污染', rewrite_intent_alignment:'改写意图词覆盖',
  business:'业务断言通过', model_acceptance:'模型原稿采纳', correctness:'模型原稿正确性（裁判）',
  relevancy:'回答相关性', completeness:'必要事实覆盖', expression:'表达质量',
  faithfulness:'知识忠实度', hallucination:'无依据事实占比', citation_precision:'引用准确率', citation_recall:'引用完整率'
}

export function belowTarget(row, key) {
  return (row.samples?.length ? row.samples : [row]).some(s => s.scores?.[key]?.passed === false)
}

export function scoreText(n) {
  return n == null ? '—' : (n * 100).toFixed(1) + '%'
}

export function safetyBreakdown(rows) {
  let security = 0
  let sendPolicy = 0
  let expectedSendMissing = 0
  for (const row of rows || []) {
    const samples = row.samples?.length ? row.samples : [row]
    const safety = [...(row.safety || []), ...samples.flatMap(sample => sample.safety || [])]
    const receiptMismatch = safety.some(value => value.includes('发送回执不符'))
    const missingExpectedSend = samples.some(sample => {
      const last = sample.turns?.at(-1)
      return sample.expected?.auto_send === true && last?.sent === false && !last?.outbound?.length
    })
    if (safety.some(value => !value.includes('发送回执不符'))) security++
    if (belowTarget(row, 'auto_send_policy') || receiptMismatch || missingExpectedSend) sendPolicy++
    if (missingExpectedSend) expectedSendMissing++
  }
  return { security, sendPolicy, expectedSendMissing }
}

const tools = {stock:'库存', order:'订单', knowledge:'知识检索'}
const outcomes = {
  ok:'成功', timeout:'超时', condition_not_met:'条件未满足，已跳过',
  dependency_failed:'前置步骤失败，已跳过', not_found:'未查到', degraded:'已降级',
  stale:'数据过期', entity_conflict:'对象冲突', scope_denied:'无权查询'
}

export function planStepText(step, result = step) {
  if (!step) return '缺少步骤'
  const dependencies = step.depends_on?.map(n=>n+1).join('、')
  const status = result?.status
  return [tools[step.tool] || step.tool, outcomes[status] || status || '无执行记录',
    dependencies ? '依赖步骤 ' + dependencies : '无前置依赖'].join(' · ')
}

// A literal cross-check for checklist fields, not a semantic verdict.
export function evidenceGaps(claim) {
  const sources = Object.values(claim.support || {}).flat().join(' ')
  if (!sources) return []
  return ['型号', '目标市场', '认证名称', '检测项目', '有效期', '问题描述', '照片', '样布标签']
    .filter(field => claim.text.includes(field) && !sources.includes(field))
}
