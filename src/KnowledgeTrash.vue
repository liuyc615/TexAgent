<script setup>
import { computed, onMounted, ref } from 'vue'
import { request } from './session.js'
import { formatDateTime } from './dateTime.js'
import KnowledgeBulk from './KnowledgeBulk.vue'

const props = defineProps({ batchId: String })
const emit = defineEmits(['close', 'saved'])
const items = ref([])
const ids = ref([])
const operation = ref('')
const error = ref('')
const loading = ref(true)
const selected = computed(() => items.value.filter(doc => ids.value.includes(doc.document_id)))
const blocked = computed(() => selected.value.some(doc => doc.cited))

async function refresh(message) {
  operation.value = ''
  ids.value = []
  if (message) emit('saved', message)
  loading.value = true
  error.value = ''
  try {
    items.value = (await request('/batches/' + props.batchId + '/knowledge/documents/trash/items')).items
  } catch (e) { error.value = e.message }
  finally { loading.value = false }
}
onMounted(() => refresh())
</script>

<template>
  <section class="panel module-card kb-library">
    <header class="kb-actions">
      <h2>回收站 <small>{{ items.length }} 篇</small></h2>
      <button class="button button-secondary" @click="emit('close')">返回文档管理</button>
    </header>
    <p v-if="loading" class="empty-note">正在读取回收站…</p>
    <p v-else-if="error" role="alert">{{ error }} <button class="text-button" @click="refresh()">重试</button></p>
    <p v-else-if="!items.length" class="empty-note">回收站为空</p>
    <template v-else>
      <div class="kb-selection">
        <strong>已选 {{ selected.length }} 篇</strong>
        <button class="text-button" :disabled="!selected.length" @click="ids = []">取消选择</button>
        <button class="button button-secondary" :disabled="!selected.length" @click="operation = 'restore'">恢复</button>
        <button class="text-button purge" :disabled="!selected.length || blocked" @click="operation = 'purge'">永久删除</button>
      </div>
      <p v-if="blocked" class="subtle-text">所选文档包含历史引用，可恢复，不能永久删除。</p>
      <div class="knowledge-table-wrap">
        <table class="knowledge-table">
          <thead><tr><th class="kb-check"><input type="checkbox" aria-label="全选回收站" :checked="ids.length === items.length"
            :indeterminate="!!ids.length && ids.length < items.length" @change="ids = $event.target.checked ? items.map(d => d.document_id) : []"></th>
            <th>文档名称</th><th>原状态</th><th>删除人</th><th>删除原因</th><th>删除时间</th></tr></thead>
          <tbody><tr v-for="doc in items" :key="doc.document_id">
            <td class="kb-check"><input type="checkbox" :aria-label="'选择 ' + doc.title" v-model="ids" :value="doc.document_id"></td>
            <td class="kb-name">{{ doc.title }}<small>{{ doc.document_id }}</small><small v-if="doc.cited">有历史引用</small></td>
            <td>{{ doc.published_id ? '已启用' : doc.previous_status === 'draft' ? '草稿' : '已停用' }}<small>{{ doc.visibility === 'public' ? '对客可见' : '仅内部' }}</small></td>
            <td>{{ doc.operator }}</td><td>{{ doc.reason }}</td><td>{{ formatDateTime(doc.deleted_at) }}</td>
          </tr></tbody>
        </table>
      </div>
      <KnowledgeBulk v-if="operation" :fixed="operation" :documents="selected" :batch-id="batchId"
        @close="operation = ''" @saved="refresh" />
    </template>
  </section>
</template>

<style scoped>
.kb-selection {margin:14px 0;flex-wrap:wrap}
.purge {color:#b53737}
button:disabled {opacity:.45;cursor:not-allowed}
.knowledge-table tbody tr {cursor:default}
td {overflow-wrap:anywhere;max-width:240px}
</style>
