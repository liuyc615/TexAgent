import test from 'node:test'
import assert from 'node:assert/strict'
import {casePage, filterCases, followups} from './evalDatasetBrowser.js'

const rows=[
  {id:'M01',turns:['还有吗','19-4024'],split:'regression',turn_checks:[{turn:2,advance_minutes:31}],expected:{intent:'stock',route:'review',required_points:['860 米']}},
  {id:'C01',turns:['有库存吗'],split:'calibration',expected:{intent:'stock',route:'auto'}}
]
test('case search matches followups, expectations and localized labels within the selected split',()=>{
  for (const q of ['m01 ','19-4024','860 米','人工审核'])
    assert.deepEqual(filterCases(rows,'',q),[rows[0]])
  assert.deepEqual(filterCases(rows,'calibration','库存咨询'),[rows[1]])
  assert.deepEqual(filterCases(rows,'regression','C01'),[])
  assert.equal(followups(rows[0]),'31 分钟后 · 19-4024')
  assert.equal(followups(rows[1]),'')
})
test('case pages preserve original order and handle shorter lists and empty results',()=>{
  const cases=Array.from({length:17},(_,i)=>i)
  assert.deepEqual(casePage(cases,2).rows,cases.slice(8,16))
  assert.deepEqual(casePage(cases,9),{number:3,pages:3,rows:[16]})
  assert.deepEqual(casePage([],2),{number:1,pages:1,rows:[]})
})
