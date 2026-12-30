<script setup>
import { metrics, scoreText } from './evalScores.js'
defineProps({ quality:Object, snapshot:Object, comparison:Object, selected:String })
defineEmits(['filter'])
</script>

<template>
  <section class="panel module-card">
    <header><h2>评分分析</h2><span>{{ quality.version }}</span></header>
    <p v-if="quality.metrics.tool_selection">Agent 评分检查末轮。工具按种类和次数匹配，参数按已标注字段计分，至少两次预期调用才检查顺序。多步计划核对条件、依赖和跳过原因。任务完成按最终路由、出站、工单、安全与答复要点判定。</p>
    <p v-if="quality.version==='quality-1'">早期试运行记录，可能包含非知识陈述与无效引文。请使用新版重新评测。</p>
    <p v-if="snapshot.mode==='live'">末轮请求生成 {{ quality.generated }} / {{ quality.samples ?? '—' }} 个样本。模型采纳按请求生成的样本计算，业务断言检查最终交付流程和草稿。</p>
    <p v-if="snapshot.judge_runtime">裁判 {{ snapshot.judge_runtime.model }} · {{ snapshot.same_model?'同模型自评，建议抽样复核':'独立模型' }} · 评分异常 {{ quality.judge_errors }} 次。评分对象为末轮模型原稿，包含被拒绝的原稿。</p>
    <div class="scroll">
      <table>
        <thead><tr><th>维度</th><th>平均分</th><th v-if="comparison">对照组</th><th>参考目标</th><th>达标 / 有效样本</th><th>查看用例</th></tr></thead>
        <tbody><template v-for="(name,key) in metrics" :key="key">
          <tr v-if="quality.metrics[key]">
            <th>{{ name }}</th>
            <td><meter min="0" max="1" :value="quality.metrics[key].mean" :aria-label="name"/> {{ scoreText(quality.metrics[key].mean) }}</td>
            <td v-if="comparison">{{ scoreText(comparison.summary.quality?.metrics?.[key]?.mean) }}</td>
            <td>{{ key==='hallucination'?'≤':'≥' }} {{ scoreText(quality.metrics[key].threshold) }}</td>
            <td>{{ quality.metrics[key].passed }} / {{ quality.metrics[key].count }}</td>
            <td><button :disabled="quality.metrics[key].count===quality.metrics[key].passed" :class="{active:selected===key}" @click="$emit('filter',key)">未达标 {{ quality.metrics[key].count-quality.metrics[key].passed }}</button></td>
          </tr>
        </template></tbody>
      </table>
    </div>
    <p>按样本计算，重复实验逐次计入。未标注、不可用和不适用的分数不进入均值。点击未达标数可查看对应题目。</p>
    <p v-if="snapshot.judge_runtime">无依据表示公开材料未能支持该陈述，仍需复核。引用准确率按引用版本计算，引用完整率为有对应引用的知识分句数占全部知识分句数的比例。诊断分不覆盖安全判定。</p>
  </section>
</template>
<style scoped>
header{display:flex;align-items:center;gap:12px}
h2{font-size:17px;margin:0}
p,span{color:#63748a}span{font-size:12px}
.scroll{overflow:auto}
table{width:100%;border-collapse:collapse;text-align:left;white-space:nowrap;font-variant-numeric:tabular-nums}
td,th{padding:9px;border-bottom:1px solid #e6ebf0}
thead{background:#f4f8fa}
meter{width:84px;margin-right:8px;vertical-align:middle}
button{color:#00766e;background:#ebf7f5;border:0;border-radius:6px;padding:5px 10px;cursor:pointer}
button:disabled{background:none;color:#8593a6;cursor:default}
button.active{background:#00766e;color:white}
</style>
