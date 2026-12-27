export function matchOrder(item) {
  const text = item?.messages.findLast(m => m.direction === 'inbound')?.text || ''
  const ids = new Set((text.match(/(?<![a-z0-9-])TX-\d{8}-\d{3}(?![a-z0-9-])/gi) || []).map(id => id.toUpperCase()))
  if (!ids.size && item?.entities?.order_id) ids.add(item.entities.order_id)
  if (ids.size !== 1) return null
  return item.orders.find(order => ids.has(order.id) && order.customer_id === item.customerId) || null
}

export const nextSteps = {
  quality: '收集样布标签与对比资料，交技术质检复核。', delivery: '请生产计划核实交期，预计日期仅供参考。',
  cert: '核对型号、认证范围和目标市场。', after_sales: '收集问题描述与凭证，再确认售后处理方式。',
  stock: '核对型号、色号、数量和更新时间。', order: '核实客户身份、订单号和生产节点。',
  spec: '核对规格字段及已发布的知识版本。', greeting: '等待客户补充需求。', other: '确认客户诉求，必要时接管会话。',
}

export function replyWarnings(text) {
  const warnings = []
  if (/保证|承诺|一定能|确保|包赔|无条件退款|全额赔偿|准时到货/.test(text)) warnings.push('请核实交付或赔偿承诺')
  if (/我方责任|质量合格|质量不合格|不存在色差|肯定是|已通过认证/.test(text)) warnings.push('请确认质检结论或认证有依据')
  if (/已退款|已建单|已创建|已发货|已分派/.test(text)) warnings.push('请核实业务动作确已完成')
  if (/内部参考|仅供内部|建议客服|内部处理|底价|成本价/.test(text)) warnings.push('可能包含内部建议或敏感价格')
  return warnings
}
