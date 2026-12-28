export const timeZone = 'Asia/Shanghai'
const clock = { hour: '2-digit', minute: '2-digit', hourCycle: 'h23', timeZone }
const shortTime = new Intl.DateTimeFormat('zh-CN', clock)
const shortDate = new Intl.DateTimeFormat('zh-CN', { ...clock, month: '2-digit', day: '2-digit' })
const fullDate = new Intl.DateTimeFormat('zh-CN', { ...clock, year: 'numeric', month: '2-digit', day: '2-digit', second: '2-digit' })
const day = new Intl.DateTimeFormat('sv-SE', { timeZone, year: 'numeric', month: '2-digit', day: '2-digit' })

// API timestamps include an offset. Calendar-only fields stay as YYYY-MM-DD strings.
function display(formatter, value) {
  if (value == null || value === '') return ''
  const date = new Date(value)
  return Number.isFinite(date.getTime()) ? formatter.format(date) : ''
}

export const formatTime = value => display(shortTime, value)
export const formatDate = value => display(shortDate, value)
export const formatDateTime = value => display(fullDate, value)
export const shanghaiDay = value => display(day, value)
