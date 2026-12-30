import test from 'node:test'
import assert from 'node:assert/strict'
import { change, delta, explainRank, pairedEffects, variants } from './ragMatrix.js'

test('rerank attribution requires a real cutoff crossing within the reranked search',()=>{
  const row={targets:['K01'],groups:{A:{items:[]},F:{status:'applied',items:[{reference:'K01',rank:4,rrf_rank:1}]}}}
  assert.match(explainRank(row,'A','F','3')[0],/重排跌出/)
  assert.match(explainRank(row,'A','F','5')[0],/命中/)
  assert.match(explainRank(row,'F','A','3')[0],/未进入候选池/)
})

test('strategy effects compare absolute percentage points and median latency at the chosen K',()=>{
  const groups=Object.fromEntries(Object.keys(variants).map(id=>[id,{ranking:{5:{recall:.75,ndcg:.5}},latency:{50:20}}]))
  groups.D={ranking:{5:{recall:.625,ndcg:.625}},latency:{50:15}}
  const effects=pairedEffects(groups,5)
  assert.equal(effects.length,6)
  const d=effects.find(row=>row.from==='C' && row.to==='D')
  assert.deepEqual([d.recall,d.ndcg,d.latency],['-12.5','+12.5','-5.0'])
  assert.equal(pairedEffects(groups,1)[0].ndcg,'—')
})

test('paired rankings distinguish gains, losses, negatives and degraded queries', () => {
  const row = {targets:['K01@2'], groups:{A:{scores:{5:{ndcg:.25}}},F:{scores:{5:{ndcg:.5}}}}}
  assert.equal(change(row,'A','F','5'),'改善')
  assert.equal(change(row,'F','A','5'),'退化')
  assert.equal(change(row,'A','A','5'),'持平')
  assert.equal(change({...row,targets:[]},'A','F','5'),'无答案')
  row.groups.B={error:'RERANKER_TIMEOUT'}
  assert.equal(change(row,'A','F','5'),'异常')
  assert.equal(delta(.5,.25),'+25.0')
  assert.equal(delta(0,.5),'-50.0')
  assert.equal(delta(null,0),'—')
})
