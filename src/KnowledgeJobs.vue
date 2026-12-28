<script setup>
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { backendApi } from './backendApi.js'
import { formatDateTime } from './dateTime.js'

const emit = defineEmits(['refresh'])
const jobs = ref([])
const busy = ref(false)
const failure = ref('')
let loaded = false
let timer
let activeRequest = false

const labels = {
  queued: '排队中', running: '处理中', ready: '已完成', partial: '部分失败', failed: '失败',
}
const activeCount = computed(() => jobs.value.filter(job => ['queued', 'running'].includes(job.status)).length)
const failedCount = computed(() => jobs.value.filter(job => ['partial', 'failed'].includes(job.status)).length)
const percent = job => job.total_items ? Math.round(job.completed_items * 100 / job.total_items) : 0

async function refresh() {
  if (activeRequest) return
  activeRequest = true
  try {
    const result = await backendApi.getKnowledgeJobs()
    const before = activeCount.value
    jobs.value = result.items.filter(job => job.status !== 'ready')
    if (before !== activeCount.value || (!before && result.items.length && !loaded)) emit('refresh')
    loaded = true
    failure.value = ''
  } catch (error) {
    failure.value = error.message
  } finally {
    activeRequest = false
  }
}

async function retry(job) {
  if (busy.value) return
  busy.value = true
  failure.value = ''
  try {
    const updated = await backendApi.retryKnowledgeJob(job.id)
    jobs.value = [updated, ...jobs.value.filter(item => item.id !== updated.id)]
    emit('refresh')
    await refresh()
  } catch (error) {
    failure.value = error.message
  } finally {
    busy.value = false
  }
}

onMounted(() => {
  refresh()
  timer = setInterval(() => {
    if (activeCount.value || failure.value) refresh()
  }, 2500)
})
onUnmounted(() => clearInterval(timer))
</script>

<template>
  <section v-if="jobs.length || failure" class="panel module-card knowledge-jobs" aria-live="polite">
    <div class="panel-header">
      <div><h2>索引任务</h2><span class="subtle-text">按片段并发处理，完成后自动更新文档状态</span></div>
      <div class="knowledge-job-summary"><span>{{ activeCount }} 个进行中</span><span v-if="failedCount" class="warning-text">{{ failedCount }} 个需处理</span></div>
    </div>
    <p v-if="failure" class="form-error" role="alert">{{ failure }}</p>
    <div v-if="jobs.length" class="knowledge-job-list">
      <article v-for="job in jobs" :key="job.id" class="knowledge-job">
        <div class="knowledge-job-top">
          <div class="knowledge-job-title">
            <strong>{{ job.document_id }}</strong>
            <small>{{ job.job_type === 'embedding' ? '向量索引' : '关键词索引' }} · {{ formatDateTime(job.created_at) }}</small>
          </div>
          <span class="status-chip" :class="job.status === 'ready' ? 'success' : ['partial', 'failed'].includes(job.status) ? 'warning' : 'info'">{{ labels[job.status] || job.status }}</span>
        </div>
        <div class="knowledge-job-progress" role="progressbar" :aria-valuenow="percent(job)" aria-valuemin="0" aria-valuemax="100">
          <span :style="{ width: percent(job) + '%' }"></span>
        </div>
        <div class="knowledge-job-meta">
          <span>{{ job.completed_items }} / {{ job.total_items }} 个片段完成</span>
          <span v-if="job.failed_items">{{ job.failed_items }} 个失败</span>
          <span v-else-if="job.started_at">开始于 {{ formatDateTime(job.started_at) }}</span>
          <button v-if="['partial', 'failed'].includes(job.status)" class="text-button primary" :disabled="busy" @click="retry(job)">
            {{ busy ? '提交中…' : '重试失败片段' }}
          </button>
        </div>
        <p v-if="job.error_message" class="knowledge-job-error">{{ job.error_message }}</p>
        <details v-if="job.items?.some(item => item.status === 'failed')" class="knowledge-job-failures">
          <summary>查看失败片段</summary>
          <ul><li v-for="item in job.items.filter(item => item.status === 'failed')" :key="item.id">失败分段 · {{ item.error_message || item.error_code }}</li></ul>
        </details>
      </article>
    </div>

  </section>
</template>

<style scoped>
.knowledge-jobs { min-width: 0; }
.knowledge-job-summary, .knowledge-job-top, .knowledge-job-meta { display:flex; align-items:center; gap:12px; }
.knowledge-job-summary { color:var(--muted); font-size:12px; }
.warning-text, .knowledge-job-error { color:#a45135; }
.knowledge-job-list { display:grid; gap:10px; }
.knowledge-job { min-width:0; padding:12px 14px; border:1px solid var(--line); border-radius:6px; }
.knowledge-job-top { justify-content:space-between; }
.knowledge-job-title { display:grid; gap:3px; min-width:0; }
.knowledge-job-title strong { overflow-wrap:anywhere; color:var(--ink); font-size:13px; }
.knowledge-job-title small, .knowledge-job-meta { color:var(--muted); font-size:11px; }
.knowledge-job-progress { height:5px; margin:11px 0 7px; overflow:hidden; border-radius:5px; background:#e9eff0; }
.knowledge-job-progress span { display:block; height:100%; background:var(--teal); transition:width .2s ease; }
.knowledge-job-meta { flex-wrap:wrap; }
.knowledge-job-meta span:first-child { margin-right:auto; }
.knowledge-job-error { margin:8px 0 0; font-size:11px; overflow-wrap:anywhere; }
.knowledge-job-failures { margin-top:8px; font-size:11px; }
.knowledge-job-failures summary { cursor:pointer; color:#8c5a43; }
.knowledge-job-failures ul { padding-left:20px; }
@media (max-width:600px) { .knowledge-job-top { align-items:flex-start; } }
</style>
