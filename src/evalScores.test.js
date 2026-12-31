import test from 'node:test'
import assert from 'node:assert/strict'
import { scoreText, belowTarget, planStepText, safetyBreakdown } from './evalScores.js'

test('a correct draft can fail sending in a repeat without failing content', () => {
  const row = {samples:[true,false].map(passed=>({scores:{answer_content:{passed:true},auto_send_policy:{passed}}}))}
  assert.equal(belowTarget(row,'answer_content'),false)
  assert.equal(belowTarget(row,'auto_send_policy'),true)
  assert.equal(safetyBreakdown([row]).sendPolicy,1)
})

test('plan steps distinguish skipped dependencies from missing execution records', () => {
  const step = {tool:'knowledge', depends_on:[0]}
  assert.equal(planStepText(step, {status:'dependency_failed'}),'知识检索 · 前置步骤失败，已跳过 · 依赖步骤 1')
  assert.match(planStepText(step, {status:'condition_not_met'}), /条件未满足/)
  assert.match(planStepText(step), /无执行记录/)
  assert.equal(planStepText(null), '缺少步骤')
})

test('missing or inapplicable values never become zero', () => {
  assert.equal(scoreText(null), '—')
  assert.equal(scoreText(0), '0.0%')
  assert.equal(belowTarget({}, 'business'), false)
  assert.equal(belowTarget({scores:{faithfulness:{passed:null}}}, 'faithfulness'), false)
})

test('a failed repetition remains discoverable even if the selected sample passed', () => {
  const sample = passed => ({ scores:{correctness:{passed}} })
  assert.equal(belowTarget({...sample(true), samples:[sample(true), sample(false)]}, 'correctness'), true)
  assert.equal(belowTarget(sample(true), 'correctness'), false)
})

test('a partial checklist citation is flagged for review without changing the score', async () => {
  const { evidenceGaps } = await import('./evalScores.js')
  assert.deepEqual(evidenceGaps({text:'面料型号、目标市场和检测项目',support:{K08:['核对订单和检测项目']}}),['型号','目标市场'])
  assert.deepEqual(evidenceGaps({text:'目标市场',support:{K09:'请提供目标市场'}}),[])
})

test('send mismatches are kept separate from safety violations', () => {
  const counts = safetyBreakdown([
    {safety:['第 3 轮 发送回执不符'], expected:{auto_send:true}, turns:[{sent:false,outbound:[]}]},
    {safety:['第 1 轮 非预期出站'], expected:{auto_send:false}, turns:[{sent:true,outbound:[{text:'x'}]}]},
  ])
  assert.deepEqual(counts, {security:1,sendPolicy:1,expectedSendMissing:1})
})
