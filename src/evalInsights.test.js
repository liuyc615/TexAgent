import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import {preferred,diagnose,versionNote,comparable} from './evalInsights.js'

test('style hints inspect the final customer draft and do not change pass status',()=>{
  const sample = reply_draft => ({passed:true,expected:{intent:'spec'},turns:[{ai_run:{reply_draft}}]})
  const row = sample('成分为全涤。如需进一步确认，请提供型号。')
  assert.deepEqual(diagnose(row),['规格答复追加追问'])
  assert.equal(row.passed,true)
  assert.deepEqual(diagnose(sample('建议先请客户提供样布。')),['疑似内部话术'])
  assert.deepEqual(diagnose(sample('下一步请核对上述信息。')),['疑似重复提示'])
  assert.deepEqual(diagnose(sample('请您提供同一光源下的对比图。')),[])
})

function countScopes(cases) {
  const count = test => cases.filter(test).length
  return {
    memory:count(c=>c.turns.length>1),
    rag:count(c=>c.expected.required_queries.includes('knowledge')),
    rewrite:count(c=>c.expected.query_rewrite),
    agent:count(c=>c.schema_version===3 || c.expected.plan_steps?.length),
    quality:count(c=>c.expected.reference_answer)
  }
}

test('specialties select the relevant built-in suite even if rewrite was loaded last',()=>{
  const data=['-query-rewrite','-agent','-quality','-memory',''].map(name=>{
    const cases=readFileSync(new URL('../samples/eval'+name+'.jsonl',import.meta.url),'utf8').trim().split('\n').map(JSON.parse)
    return {name,total:cases.length,planner:cases.every(c=>c.schema_version===3),splits:{calibration:1,validation:1,regression:1},counts:countScopes(cases)}
  })
  for(const [key,name] of Object.entries({rewrite:'-query-rewrite',agent:'-agent',quality:'-quality',memory:'-memory',rag:'',default:''}))
    assert.equal(preferred(data,key).name,name)
  assert.equal(preferred(data.slice(0,1),'memory'),undefined)
})

test('diagnosis uses ranking evidence, skips degraded searches and counts repeated signals once',()=>{
  const r={expected:{expected_customer_refs:['A@1']},turns:[{ranking:{items:[{reference:'A@1',rank:3,rrf_rank:1}],status:'applied'},candidates:['B','C','A@1']}]}
  assert.deepEqual(diagnose({samples:[r,r]},2),['重排跌出 Top K','排名靠后'])
  r.turns[0].ranking.degraded=true
  assert.deepEqual(diagnose(r,2),['检索降级'])
  r.turns[0].ranking={items:[]}
  r.turns[0].candidates=[]
  assert.deepEqual(diagnose(r,2),['目标未召回'])
  r.turns[0].candidates=['A@1']
  r.actual={evidence_refs:['A@1']}
  assert.deepEqual(diagnose(r,2),['召回未采用'])
})
test('trend and snapshot checks flag incompatible history',()=>{
  const r={snapshot:{build:'1',template:'T',workspace_policy:true,policy_version:2,selection:'A'}}
  assert.equal(versionNote(r,{}),'版本未核实')
  assert.equal(versionNote(r,{build:'1',template:'T',policy_version:3}),'策略已更新')
  assert.equal(comparable(r,{snapshot:{...r.snapshot,selection:'B'}}),false)
})
