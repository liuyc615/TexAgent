const orderPattern = /(?<![a-z0-9-])TX-\d{8}-\d{3}(?![a-z0-9-])/gi
const colorPattern = /(?<!\d)\d{2}-\d{4}(?!\d)/g
const orderChange = /换一?单|另[一外]|其他订单|其它订单|不是这|不是上|不要关联|不关联|取消关联|订单号.{0,3}(?:错|不对)|新订单|换个|换成|别的订单/

function compatible(text, order) {
  const products = text.match(/JX-\d+/gi) || []
  const colors = text.match(colorPattern) || []
  return products.every(code => code.toUpperCase() === order.product_id) &&
    colors.every(code => code === order.color_code)
}

// A prior customer message is a suggestion only. Stop at a topic change or an ambiguous reference.
export function orderSuggestion(item) {
  if (!item?.customerId) return null
  const recent = (item.messages || []).filter(m => m.direction === 'inbound').slice(-3).reverse()
  for (const [index, message] of recent.entries()) {
    const text = message.text || ''
    const ids = new Set((text.match(orderPattern) || []).map(id => id.toUpperCase()))
    if (/不是\s*(?:订单\s*)?TX-|不要关联|不关联|取消关联|订单号.{0,3}(?:错|不对)/i.test(text)) return null
    if (/TX[-－]/i.test(text.replace(orderPattern, ''))) return null
    if (!ids.size && orderChange.test(text)) return null
    const refersBack = /这(?:笔|个)?(?:订单|单)|该订单|该单|上述订单|刚才那单/.test(text)
    const color = text.match(colorPattern)
    if (!index && !ids.size && item.entities?.order_id && !refersBack && !color) {
      ids.add(item.entities.order_id.toUpperCase())
    }
    if (!index && !ids.size && !refersBack && !color) return null
    if (ids.size) {
      if (ids.size !== 1) return null
      const order = item.orders?.find(o => o.customer_id === item.customerId && ids.has(o.id))
      if (index && item.entities?.order_id && item.entities.order_id.toUpperCase() !== order?.id) return null
      if (!order || !recent.slice(0, index + 1).every(m => compatible(m.text || '', order))) return null
      return { order, previous: index > 0, text }
    }
    if (!refersBack && !color && !/样布|色差|质检|补充|复核/.test(text)) return null
    if (!refersBack && /库存|现货|价格|报价|多少钱|规格|成分/.test(text)) return null
  }
  return null
}

export function matchOrder(item) {
  return orderSuggestion(item)?.order || null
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
