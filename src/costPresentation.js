export function presentCost(metrics, sample) {
  if (!metrics) return { amount: `¥ ${Number(sample).toFixed(6)}`, note: '离线预设估算，Mock 实际不计费。' }
  const value = metrics.estimated_cost_cny
  if (metrics.currency !== 'CNY' || value == null || !Number.isFinite(Number(value))) {
    return { amount: '待计价', note: '人民币费用数据尚未就绪。' }
  }
  const unknown = Number(metrics.unpriced_call_count || 0)
  const legacy = Number(metrics.legacy_usd_call_count || 0)
  return {
    amount: `¥ ${Number(value).toFixed(12).replace(/0+$/, '').replace(/\.$/, '.00')}`,
    note: unknown || legacy
      ? `仅合计已计价人民币费用。${unknown} 次调用待计价，${legacy} 次历史非人民币调用未纳入。以供应商账单为准。`
      : '按人民币配置单价和接口用量估算，以供应商账单为准。Mock 实际不计费。',
  }
}
