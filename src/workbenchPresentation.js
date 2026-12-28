export function slaText(ticket, clock) {
  if (ticket.source_type !== 'created' || ['resolved', 'closed'].includes(ticket.status)) return ''
  const delta = Date.parse(ticket.sla_due_at) - Date.parse(clock)
  if (!Number.isFinite(delta)) return ''
  if (!delta) return '已到期'
  const minutes = Math.floor(Math.abs(delta) / 60000)
  const hours = Math.floor(minutes / 60)
  const duration = minutes < 1 ? '不足 1 分钟'
    : [hours && hours + ' 小时', minutes % 60 && minutes % 60 + ' 分钟'].filter(Boolean).join(' ')
  return (delta < 0 ? '逾期 ' : '剩余 ') + duration
}

export function serviceTime(seconds) {
  if (!Number.isFinite(seconds) || seconds < 0) return '—'
  if (seconds < 1) return seconds === 0 ? '0 秒' : '小于 1 秒'
  const whole = Math.round(seconds)
  const hours = Math.floor(whole / 3600)
  const minutes = Math.floor(whole / 60) % 60
  return [hours && hours + ' 小时', minutes && minutes + ' 分钟', whole % 60 && whole % 60 + ' 秒'].filter(Boolean).join(' ')
}

export function sampleRate(rate, count) {
  return Number.isFinite(rate) && count > 0 ? Math.round(rate * 100) + '%' : '—'
}
