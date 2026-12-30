import test from 'node:test'
import assert from 'node:assert/strict'
import {createMemoryHistory,createRouter} from 'vue-router'
import {evaluationRoute,validDestination,pages, evalPage, evalPath, isMatrix, recallLabel, validId} from './evalNavigation.js'
import {matchesPublishedSuite} from './evalInsights.js'

test('evaluation sections and report links identify the same page after reload',()=>{
  const id='386b48d2-cea1-4719-9902-14f9135aab8b'
  assert.equal(validId(id),true)
  assert.equal(validId('new'),false)
  for(const key of [...Object.keys(pages),'rules','create','matrix'])
    assert.equal(evalPage(evalPath(key)),key)
  for(const key of ['matrix','report'])
    assert.equal(evalPage(evalPath(key,id)),key)
})

test('Vue Router resolves matrix and ordinary report identifiers without changing permission scope',()=>{
  const router=createRouter({history:createMemoryHistory(),routes:[
    {name:'evaluations',path:evaluationRoute,component:{}}
  ]})
  const id='386b48d2-cea1-4719-9902-14f9135aab8b'
  for(const key of [...Object.keys(pages),'rules','create','matrix','report']){
    const route=router.resolve(evalPath(key,['matrix','report'].includes(key)?id:null))
    assert.equal(route.name,'evaluations')
    assert.ok(validDestination(route.params))
    if(key==='matrix') assert.equal(route.params.batch,id)
    if(key==='report') assert.equal(route.params.entry,id)
  }
  assert.equal(validDestination(router.resolve('/evaluations/issues/new').params),false)
})

test('matrix rows label the F variant recall separately from workflow pass rate',()=>{
  const row={scope:'rag_matrix',summary:{recall5:{F:0.835}}}
  assert.equal(isMatrix(row),true)
  assert.equal(recallLabel(row),'F 组 Recall@5 83.5%')
  row.summary.recall5.F=0
  assert.equal(recallLabel(row),'F 组 Recall@5 0.0%')
  row.summary.recall5={}
  assert.equal(recallLabel(row),'暂无排名')
})

test('published acceptance excludes drafts, historical builds and experimental overrides',()=>{
  const server={build:'A',template:'T',policy_version:3}
  const snapshot={...server,workspace_policy:true,mode:'mock',retrieval:'keyword'}
  const row={snapshot,status:'completed',scope:'acceptance'}
  assert.equal(matchesPublishedSuite(row,server),true)
  for (const patch of [{build:'B'},{template:'X'},{draft:true},{workspace_policy:false},
    {policy_version:2},{mode:'live'},{retrieval:'hybrid'},{experiment:{query_rewrite_enabled:false}},{experiment:{threshold:0}}])
    assert.ok(!matchesPublishedSuite({...row,snapshot:{...snapshot,...patch}},server))
  assert.ok(!matchesPublishedSuite({...row,scope:'rag'},server))
  assert.equal(matchesPublishedSuite({...row,status:'running'},server),true)
})
