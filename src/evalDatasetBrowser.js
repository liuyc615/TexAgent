import { intents, routes } from './tracePresentation.js'

export function followups(c) {
  return c.turns.slice(1).map((text,i)=>{
    const minutes=c.turn_checks?.find(check=>check.turn===i+2)?.advance_minutes
    return (minutes ? minutes+' 分钟后 · ' : '')+text
  }).join(' → ')
}

export function filterCases(cases, split, term) {
  const q=term.trim().toLowerCase()
  return cases.filter(c=>{
    if (split && c.split!==split) return false
    const e=c.expected
    return !q || [c.id,...c.turns,intents[e.intent],routes[e.route],...(e.required_points || [])]
      .some(part=>part?.toLowerCase().includes(q))
  })
}

export function casePage(items, page, size=8) {
  const pages=Math.max(1,Math.ceil(items.length/size))
  const number=Math.min(pages,Math.max(1,page))
  const offset=(number-1)*size
  return {number,pages,rows:items.slice(offset,offset+size)}
}
