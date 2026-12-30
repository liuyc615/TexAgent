export const metrics = {
  business:'业务断言通过', model_acceptance:'模型原稿采纳', correctness:'回答正确性',
  relevancy:'回答相关性', completeness:'必要事实覆盖', expression:'表达质量',
  faithfulness:'知识忠实度', hallucination:'无依据事实占比', citation_precision:'引用准确率', citation_recall:'引用完整率'
}

export function belowTarget(row, key) {
  return (row.samples?.length ? row.samples : [row]).some(s => s.scores?.[key]?.passed === false)
}

export function scoreText(n) {
  return n == null ? '—' : (n * 100).toFixed(1) + '%'
}
