export const labels = {
  auto_paused: '暂停自动回复', suggest_only: '仅生成建议', auto_intents: '自动处理范围',
  understanding_enabled: '模型意图识别', generation_enabled: '模型生成草稿',
  retry_enabled: '失败重试', temperature: '生成温度', max_tokens: '最大输出 Token',
  timeout_seconds: '超时时间', intent_confidence: '置信度阈值', stock_max_age_minutes: '库存有效期',
  context_ttl_minutes: '会话记忆有效期',
  query_rewrite_enabled: '知识查询意图扩展词',
  retrieval_mode: '默认检索模式', knowledge_min_cosine: '向量相似度阈值',
  rerank_enabled: '本地重排序', reranker_threads: '重排序 CPU 线程数', reranker_top_n: '候选片段数', reranker_timeout_ms: '重排序超时（毫秒）',
  knowledge_top_k: '检索条数', knowledge_min_lexical_score: '关键词覆盖率',
  reply_instructions: '回复提示词', intent_instructions: '意图提示词',
}
export const modes = { auto: '按策略自动回复', suggest: '仅生成建议', paused: '暂停自动回复' }
export function modeOf(p) {
  return p.auto_paused ? 'paused' : p.suggest_only ? 'suggest' : 'auto'
}
export function changes(before, after) {
  return Object.fromEntries(Object.keys(labels).filter(k => {
    const normalize = v => Array.isArray(v) ? [...v].sort().join(',') : v
    return normalize(before[k]) !== normalize(after[k])
  }).map(k => [k, after[k]]))
}
export function blockers(c) {
  const issues = []
  if (c.ai_mode !== 'live') issues.push('尚未启用默认对话模型')
  if (!c.has_api_key) issues.push('未配置 API Key')
  if (!c.pricing_configured) issues.push('缺少输入或输出单价')
  if (!c.message_budget_cny) issues.push('缺少单条预算')
  if (!c.rolling_budget_cny) issues.push('缺少 30 天滚动预算')
  if (c.rolling_budget_status === 'unavailable') issues.push('预算服务暂不可用')
  if (c.rolling_budget_remaining_cny != null &&
      Number(c.rolling_budget_remaining_cny) < Number(c.message_budget_cny)) issues.push('剩余预算不足一次预留')
  return issues
}
export const amount = value => value == null ? '未配置' : '¥' + Number(value).toLocaleString('zh-CN', {maximumFractionDigits: 10})
export const copy = obj => JSON.parse(JSON.stringify(obj))
