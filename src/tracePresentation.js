const nodeLabels = {
  ingest: '接收消息', understand: '意图识别', route: '查询路由', query: '业务查询',
  risk_check: '风险检查', compose: '生成回复', mock_send: '模拟渠道发送',
  stock_query: '可用库存查询', knowledge_search: '知识检索', order_query: '订单查询',
  order_scope_check: '订单归属校验', owner_check: '人工接管检查',
  human_review: '等待客服审核', human_takeover: '客服接管',
  human_confirm_send: '客服确认发送', auto_send: '模拟自动回复',
  backend_langgraph: '后端工作流结果', backend_fallback: '离线回退',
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

export function presentTraceEvent(event) {
  const call = event.output?.model_call
  const detail = call
    ? `${call.model || call.requested_model} · ${call.status} · ${call.usage_known ? `输入 ${call.input_tokens} / 输出 ${call.output_tokens} token` : '用量未返回'}`
    : JSON.stringify(event.output || {})
  return {
    node: event.node, status: event.status, detail,
    durationMs: Number.isFinite(event.duration_ms) && event.duration_ms >= 0 ? event.duration_ms : null,
    errorCode: event.error_code || call?.error_code || null,
    input: event.input || {}, output: event.output || {}, source: 'backend',
  }
}
