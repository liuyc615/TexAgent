import { formatDate } from './dateTime.js'
export function sourceLocation({ locator: loc }) {
  if (loc.page) return '第 ' + loc.page + ' 页 · 第 ' + loc.line + ' 行'
  if (loc.sheet) return loc.sheet + ' · 第 ' + loc.row + ' 行' + (loc.letters?.length ? ' · ' + loc.letters.join('、') + ' 列' : '')
  if (loc.table) return '表 ' + loc.table + ' · 第 ' + loc.row + ' 行'
  if (loc.record) return 'CSV 记录 ' + loc.record + ' · 第 ' + [...new Set(loc.lines)].join('–') + ' 行'
  if (loc.paragraph) return '段落 ' + loc.paragraph
  return '第 ' + loc.line + ' 行'
}

const nodeLabels = {
  ingest: '接收消息', understand: '意图识别', route: '查询路由', query: '业务查询',
  risk_check: '风险检查', compose: '生成回复', mock_send: '渠道发送',
  shadow_v2: 'V2 影子规划', plan: '任务规划', verify_plan: '多步结果校验',
  policy_check: '自动回复策略检查',
  stock_query: '可用库存查询', knowledge_search: '知识检索', order_query: '订单查询',
  order_scope_check: '订单归属校验', owner_check: '人工接管检查',
  human_review: '等待客服审核', human_takeover: '客服接管',
  human_confirm_send: '客服确认发送', auto_send: '自动回复',
  backend_langgraph: '后端工作流结果', backend_fallback: '离线回退',
  copilot_suggest: '内部辅助建议', copilot_toggle: '切换 AI 辅助', resume_ai: '交回 AI',
  ticket_draft_saved: '保存工单草稿', ticket_confirmed: '确认建单', ticket_assigned: '分派工单',
}

const statuses = {
  succeeded: { label: '完成', tone: 'success' },
  waiting: { label: '等待处理', tone: 'warning' },
  degraded: { label: '降级回退', tone: 'warning' },
  failed: { label: '失败', tone: 'error' },
  running: { label: '执行中', tone: 'info' },
  skipped: { label: '已跳过', tone: 'info' },
}

export function traceNodeLabel(node) { return nodeLabels[node] || node }
export function traceStatus(status) { return statuses[status] || { label: '未知状态', tone: 'warning' } }

export const routes = { auto: '自动回复', clarify: '澄清', review: '人工审核', handoff: '转人工', human_only: '内部辅助' }
export const intents = {
  stock: '库存咨询', spec: '规格咨询', quality: '质量问题', delivery: '交期咨询',
  cert: '认证咨询', after_sales: '售后', order: '订单进度', greeting: '问候', other: '其他诉求',
}
export const tools = { colors: '色号查询', stock: '库存', knowledge: '知识库', customer: '客户资料', order: '订单' }
export const fields = { product_id: '型号', color_code: '色号', order_id: '订单号' }
export const reasons = {
  missing_color: '等待补充色号', frozen: '原任务已冻结，请人工确认', invalid_semantics: '模型候选与原文不一致',
  semantic_unavailable: '语义复核不可用', unresolved_clause: '条件或诉求待确认', unresolved_subject: '查询对象待确认',
  unsupported_topic: '暂不支持该任务', handoff:'客户要求转人工', nested_condition:'多层条件需人工核实',
  PLAN_MISSING_FIELDS: '缺少查询参数，待客服核实',
  PLAN_ORDER_SCOPE: '无法确认客户身份，停止订单查询',
  PLAN_UNSUPPORTED: '当前工具无法覆盖全部需求',
  PLAN_INVALID: '计划无效，未执行查询',
  INVALID_MODEL_OUTPUT: '模型输出格式不符合要求',
  PLAN_UNCERTAIN_INTENT: '意图不确定，停止规划',
  PLAN_AMBIGUOUS_ENTITY: '存在多个查询对象，需确认',
  PLAN_UNSUPPORTED_CONDITION: '条件不明确，需客服确认',
  PLAN_CONDITION_MISMATCH: '计划与库存条件不符',
  PLAN_INCOMPLETE: '查询结果不完整，需客服复核',
  PLAN_TOOL_SET_MISMATCH: '查询工具与授权清单不符',
  PLAN_DEPENDENCY_INVALID: '步骤依赖无效',
  PLAN_TOOL_INTENT_MISMATCH: '工具与意图不符',
  PLAN_DEPENDENCY_DUPLICATE: '步骤依赖重复',
  LOW_CONFIDENCE: '意图置信度低于策略门槛，需人工复核',
  STOCK_STALE: '库存快照已过期', STOCK_NOT_FOUND: '未匹配到库存', KNOWLEDGE_NOT_FOUND: '未找到可用知识',
  PUBLIC_CHECKLIST: '根据公开知识整理核对项', CHECKLIST_UNAVAILABLE: '未找到适用的公开核对清单，交由客服核实',
  STOCK_STALE_REVIEW: '需客服核实最新库存', MODEL_FALLBACK: '模型未被采用，已回退到规则草稿',
  MODEL_REVIEW: '模型草稿须人工审核',
  MODEL_ADJUSTED: '草稿经本地修正并通过校验，仍需人工审核',
  SPEC_EVIDENCE_MISSING: '缺少已核实的规格依据，跳过模型生成并转审核',
  KNOWN_FIELD_REQUESTED: '草稿重复询问已知信息',
  PHOTO_DETAILS_MISSING: '售后草稿未说明具体拍摄内容',
  IMPORTED_KNOWLEDGE_REVIEW: '导入的知识需要客服复核', DEGRADED: '检索降级，需人工复核',
  NO_EVIDENCE: '未找到适用的知识依据',
  BUDGET_NOT_CONFIGURED: '单条消息或滚动 30 天费用预算未配置，未调用云端模型',
  BUDGET_PRICE_UNCONFIGURED: '人民币模型单价未配置，未调用云端模型',
  BUDGET_EXCEEDED: '费用预算不足，未发起或未继续模型调用',
  RULE_CONFIDENT: '规则已明确识别，跳过模型理解',
  EXPLICIT_HANDOFF: '客户明确要求转人工，跳过模型理解',
  DISABLED: '模型辅助理解已关闭',
  MOCK_MODE: '模拟模式，跳过云端模型',
  POLICY_CHANGED: '生成期间策略或批次时间已变化，需重新核实',
  AUTO_PAUSED: '管理层已暂停自动回复', SUGGEST_ONLY: '当前仅生成建议，不自动发送',
  INTENT_NOT_ENABLED: '该意图未启用自动回复',
}
export const risks = { low: '低风险', medium: '中风险', high: '高风险' }
const join = (values) => values.filter(Boolean).join(' · ')
const validTime = (value) => Number.isFinite(value) && value >= 0

export function formatDuration(ms) {
  if (!validTime(ms)) return '未计时'
  if (ms === 0) return '0 ms'
  if (ms < 0.01) return '<0.01 ms'
  if (ms < 1000) return Number(ms.toFixed(ms < 1 ? 2 : 1)) + ' ms'
  return Number((ms / 1000).toFixed(2)) + ' s'
}

export function traceOutcome(trace) {
  if (trace.state === 'waiting_review') {
    if (trace.route === 'human_only') return '仅内部建议'
    return trace.route === 'handoff' ? '等待接管' : '待客服审核'
  }
  if (trace.state === 'succeeded') {
    if (trace.route === 'clarify') return '已发出追问'
    if (trace.route === 'auto') return '已自动回复'
    return '已完成'
  }
  return trace.state === 'invalidated' ? '已失效' : traceStatus(trace.state).label
}

function describeResult(row) {
  const name = tools[row.kind] || row.kind || '查询'
  if (row.status === 'stale') return name + '快照已过期'
  if (row.status === 'not_found') return name + '未匹配到记录'
  if (row.status !== 'ok') return join([name, row.status])
  if (row.kind === 'colors') return join([row.product_id, '库存记录色号', row.codes?.join('、')])
  if (row.kind === 'stock') {
    const time = formatDate(row.updated_at)
    return join([row.available_quantity != null ? '可用 ' + row.available_quantity + ' 米' : '库存已匹配', time && time + ' 更新'])
  }
  if (row.kind === 'knowledge') return join([row.title, row.section_path, row.reference || row.document_id + '@' + row.version])
  if (row.kind === 'order') return join([row.order_id, row.stage])
  return name + '已匹配'
}

function describeNode(node, input, output) {
  const before = routes[input.route]
  const after = routes[output.route]
  const decision = before && after && before !== after ? before + ' → ' + after : after
  const reason = reasons[output.reason_code] || output.reason_code
  if (output.model_skipped === 'human_owned') return '人工处理中，跳过模型'
  switch (node) {
    case 'understand':
      return join([intents[output.intent] || output.intent, ...Object.values(output.entities || {}),
        output.model_skipped && reasons[output.model_skipped],
        output.intent_source === 'model' && '模型辅助分类已采纳',
        output.inherited_fields?.length && '沿用上轮' + output.inherited_fields.map(k => fields[k] || k).join('、')])
    case 'route':
      return join([decision, ({ simple: '简单任务', complex: '多步任务', policy: '固定策略' })[output.complexity],
        output.missing_slots?.length && '缺少' + output.missing_slots.map(k => fields[k] || k).join('、'),
        output.additional_intents?.length && '多个诉求需复核',
        output.queries?.length ? '计划查询' + output.queries.map(k => tools[k] || k).join('、') : '无需业务查询'])
    case 'shadow_v2':
      return join(['仅比较计划', '当前 ' + (output.actual_plan || []).map(x=>tools[x] || x).join(' → '),
        'V2 ' + ((output.steps || []).map(s=>tools[s.tool] || s.tool).join(' → ') || '待确认')])
    case 'plan':
      return join([output.source === 'semantic_v2' ? '语义复核' : output.source === 'rules_v2' ? '规则规划' : output.source === 'model' ? '模型规划' : '规则规划', output.resumed && '恢复已确认的追问', output.corrected && '已按本轮更正', reason,
        output.order_bindings?.length && '从本客户订单补齐查询参数',
        output.condition && '库存' + ({gt:'超过',ge:'至少',lt:'小于',le:'不超过',eq:'等于'}[output.condition.operator] || '') + output.condition.meters + ' 米',
        (output.steps || []).map(s => (s.clause || tools[s.tool]) + (s.branch === false ? '（否则）' : '') + (s.depends_on?.length ? '（依赖第' + s.depends_on.map(i => i + 1).join('、') + '步）' : '')).join(' → ')])
    case 'verify_plan':
      return join([reason, ...(output.step_results || []).map(r => tools[r.tool] + '：' + ({
        ok: '通过', timeout:'超时', stale:'已过期', unavailable:'无法核实', no_evidence:'缺少依据', condition_not_met: '未满足条件，跳过', dependency_failed: '前置查询失败，跳过',
      }[r.status] || r.status))])
    case 'query':
      return (output.results || []).map(describeResult).join('，') || '未返回查询结果'
    case 'risk_check':
      return join([risks[output.risk_level], decision, reason])
    case 'compose':
      return join([decision, reason || (output.draft_created ? '已生成草稿' : '未生成草稿')])
    case 'copilot_suggest':
      return '仅客服可见，未自动发送'
    case 'mock_send':
      return output.send_status === 'unknown' ? '发送结果待核对' : output.send_status === 'failed' ? '发送失败，保留待处理记录' : '已记录回复'
    default:
      return '查看节点详情'
  }
}

export function presentTraceEvent(event) {
  const input = event.input || {}
  const output = event.output || {}
  const call = output.model_call
  const model = call && join([call.model || call.requested_model, call.status,
    call.usage_known ? '输入 ' + call.input_tokens + ' / 输出 ' + call.output_tokens + ' token' : '用量未返回'])
  const attempts = output.attempts || []
  const retry = attempts.length > 1 && attempts.map(a =>
    `第 ${a.attempt} 次 ${a.error_code || '成功'}（${a.duration_ms} ms）`).join('，')
  const summary = join([describeNode(event.node, input, output), retry || ''])
  const ms = validTime(event.duration_us) ? event.duration_us / 1000 : event.duration_ms
  return {
    sequence: event.sequence_no, node: event.node, status: event.status, summary, model,
    detail: join([summary, model]), durationMs: validTime(ms) ? ms : null,
    errorCode: event.error_code || call?.error_code || null, input, output, source: 'backend',
  }
}

export function presentTrace(data) {
  const events = (data.events || []).map(presentTraceEvent)
  const plan = events.find(e => e.node === 'plan' && e.output.workflow_version === 'v2')?.output
  const resultsByStep = new Map((events.find(e => e.node === 'verify_plan')?.output.step_results || []).map(r => [r.step_id,r]))
  const tasks = (plan?.steps || []).map(step => {
    const result = resultsByStep.get(step.id)
    const branch = step.branch === false ? '否则' : step.branch ? '满足条件时' : ''
    const product = result?.arguments?.product_id || step.product_id
    return { ...result, step_id: step.id, label: join([product, branch, step.clause]) }
  })
  const total = data.duration_ms
  const results = events.flatMap(e => e.output.results || [])
  const used = events.find(e => e.node === 'compose')?.output.draft_evidence_refs
  const evidence = results.filter(r => r.status === 'ok').map(row => {
    const ref = row.kind === 'knowledge' ? row.reference || row.document_id + '@' + row.version
      : row.kind === 'order' ? 'order:' + row.order_id : row.kind === 'colors' ? row.reference : null
    const adopted = Array.isArray(used) && used.some(id => row.kind === 'stock' ? id.startsWith('inventory:') : ref === id)
    return { label: describeResult(row), adopted, kind: row.kind, visibility: row.visibility || 'public',
      ...(row.kind === 'knowledge' && { reference: ref, title: row.title, section_path: row.section_path, runId: data.run_id,
        usage: row.visibility === 'internal' ? '仅客服可见' : adopted ? '草稿采用' : Array.isArray(used) ? '仅召回' : '查询结果' }) }
  })
  return {
    ...data, evidence, tasks, stock: results.find(r => r.kind === 'stock' && r.status === 'ok'),
    events: events.map(event => ({
      ...event,
      share: validTime(total) && total > 0 && event.durationMs != null
        ? Math.min(100, event.durationMs * 100 / total) : null,
    })),
  }
}
