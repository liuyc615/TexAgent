<script setup>
import { useKnowledgeImport } from './useKnowledgeImport.js'
import { sourceLocation } from './tracePresentation.js'

const props = defineProps({ batchId: String })
const emit = defineEmits(['saved'])
const {
  file, preview, busy, failure, checked, tagsText, visibility, acknowledged, current, chunkNumber, options,
  extension, changed, group, chunk, selected, canSave,
  choose, showGroup, parse, confirm,
} = useKnowledgeImport(props, drafts => emit('saved', drafts))
</script>

<template>
  <section class="panel module-card importer" :aria-busy="busy">
    <div class="panel-header">
      <div>
        <h2>导入知识文件</h2>
        <span class="subtle-text">PDF、DOCX、Excel（.xlsx）、CSV、Markdown 或 TXT，单个文件最大 10 MB</span>
      </div>
      <span class="status-chip info">仅管理层</span>
    </div>
    <form @submit.prevent="parse">
      <fieldset :disabled="busy">
        <div class="bar">
          <button type="button" class="button button-secondary" @click="$refs.picker.click()">{{ file ? '更换文件' : '选择文件' }}</button>
          <input ref="picker" hidden type="file" accept=".pdf,.docx,.xlsx,.csv,.md,.markdown,.txt"
            @change="choose($event.target.files[0]); $event.target.value = ''" />
          <span class="filename">{{ file?.name || '选择文件后可预览文档分段' }}</span>
          <button v-if="file" type="button" class="text-button" @click="choose(null)">清除选择</button>
          <button class="button button-primary" :disabled="!file || (preview && !changed)">
            {{ preview ? '重新解析' : '上传并预览' }}
          </button>
        </div>
        <details v-if="file" class="settings">
          <summary>解析选项 · 标题与型号</summary>
          <div class="fields">
            <label>文档标题<input v-model="options.title" maxlength="180" placeholder="默认使用文件名" /></label>
            <label>指定型号<input v-model="options.product_id" maxlength="100" placeholder="留空使用表内型号或通用资料" /></label>
            <label v-if="['csv','md','markdown','txt'].includes(extension)">文本编码
              <select v-model="options.encoding">
                <option value="auto">自动识别</option><option value="utf-8">UTF-8</option><option value="gb18030">GB18030</option>
              </select>
            </label>
            <label v-if="extension === 'csv'">CSV 分隔符
              <select v-model="options.delimiter">
                <option value="">自动识别</option><option value=",">逗号</option><option value=";">分号</option><option value="|">竖线</option>
              </select>
            </label>
            <label v-if="extension === 'xlsx'">工作表<input v-model="options.sheet" maxlength="100" placeholder="全部可见工作表" /></label>
            <template v-if="['csv','xlsx','docx'].includes(extension)">
              <label>表头行<input v-model.number="options.header_row" required type="number" min="1" max="5000" /></label>
              <label>型号列<input v-model="options.product_column" maxlength="200" placeholder="默认自动识别，或填写列名" /></label>
            </template>
          </div>
        </details>
      </fieldset>
    </form>
    <p v-if="busy" role="status">正在处理，请稍候…</p>
    <p v-if="failure" class="form-error" role="alert">{{ failure }}</p>
    <p v-if="changed" class="notice" role="status">选项已修改，请重新解析并核对分组。</p>
    <fieldset v-else-if="preview" :disabled="busy" class="review">
      <div class="bar">
        <strong>预览 · {{ preview.groups.length }} 个分组 · {{ preview.chunk_count }} 个切片</strong>
        <span>按{{ preview.length_unit === 'tokens' ? '模型 Token' : '字符' }}计长</span>
        <button type="button" class="text-button primary" @click="checked = checked.length === preview.groups.length ? [] : preview.groups.map(g => g.group_id)">
          {{ checked.length === preview.groups.length ? '取消全选' : '全部选中' }}
        </button>
      </div>
      <div class="inspector">
        <div class="groups" aria-label="选择导入分组">
          <div v-for="(g, i) in preview.groups" :key="g.group_id" class="group" :class="{ active: current === i }">
            <input v-model="checked" type="checkbox" :value="g.group_id" :aria-label="'导入 ' + g.title" />
            <button type="button" :aria-pressed="current === i" @click="showGroup(i)">
              <strong>{{ g.title }}</strong>
              <small>{{ g.product_id || '通用资料' }}{{ g.color_code ? ' · 色号 ' + g.color_code : '' }} · {{ g.chunks.length }} 段</small>
            </button>
          </div>
        </div>
        <div class="reading">
          <div class="replace-note">{{ group.title }}<small>同名文件按分组覆盖，索引完成后生效</small></div>
          <div class="bar">
            <strong>切片 {{ chunkNumber + 1 }} / {{ group.chunks.length }}</strong>
            <button class="text-button primary" :disabled="!chunkNumber" @click="chunkNumber--">上一段</button>
            <button class="text-button primary" :disabled="chunkNumber + 1 >= group.chunks.length" @click="chunkNumber++">下一段</button>
          </div>
          <small v-if="chunk.section_path">{{ chunk.section_path }}</small>
          <p :key="current + '-' + chunkNumber" class="excerpt" tabindex="0">{{ chunk.text }}</p>
          <details>
            <summary>{{ sourceLocation(chunk.source_spans[0]) }} · {{ chunk.source_spans.length }} 处来源</summary>
            <ul><li v-for="s in chunk.source_spans" :key="s.body_span[0]">{{ sourceLocation(s) }} · 正文区间 [{{ s.body_span.join(', ') }})</li></ul>
          </details>
        </div>
      </div>
      <div v-if="preview.warnings.length" class="notice">
        <p v-for="warning in preview.warnings" :key="warning">{{ warning }}</p>
        <label><input v-model="acknowledged" type="checkbox" />我已核对以上提示</label>
      </div>
      <div class="bar">
        <label>标签 <input v-model="tagsText" maxlength="200" placeholder="逗号分隔，留空沿用原标签" /></label>
        <label>可见范围 <select v-model="visibility"><option value="">沿用原范围，新文件仅内部</option><option value="internal">仅内部</option><option value="public">对客可见</option></select></label>
        <span>已选 {{ selected.length }} / {{ preview.groups.length }} 组，未选分组将跳过</span>
        <button class="button button-primary" :disabled="!canSave" @click="confirm">导入文档</button>
      </div>
    </fieldset>
  </section>
</template>

<style scoped>
.importer { font-size:12px; color:#51646d; overflow-wrap:anywhere; line-height:1.55 }
.importer .subtle-text, .importer .text-button, .importer .button, small { font-size:12px }
.importer .status-chip { font-size:11px }
fieldset { min-width:0; border:0; margin:0; padding:0 }
.bar, .group, .notice label { display:flex; align-items:center; gap:10px }
.bar { flex-wrap:wrap }
.bar > :first-child:not(button), .filename { flex:1; min-width:120px }
.settings, .review, .notice, .form-error { margin-top:14px }
summary { color:#236f65; cursor:pointer }
.fields { display:grid; grid-template-columns:repeat(auto-fit,minmax(min(204px,100%),1fr)); gap:12px; margin-top:12px }
.fields label, .reading label { display:grid; gap:5px; min-width:0 }
.fields input, .bar input, select { width:100%; min-width:0; padding:8px; border:1px solid #d5dfe2; color:var(--ink); background:white; border-radius:5px }
.review { border-top:1px solid var(--line); padding-top:14px }
.inspector { display:grid; grid-template-columns:minmax(180px,30%) minmax(0,1fr); margin:12px 0; border:1px solid var(--line); border-radius:6px; overflow:hidden }
.groups { max-height:380px; overflow:auto; background:#f7f9fa }
.group { padding:0 12px; border-bottom:1px solid var(--line) }
.group button { padding:12px 0; flex:1; text-align:left; background:none; color:inherit; border:0; display:grid; gap:3px; min-width:0 }
.group.active { background:#e6f4f1; color:#22685d }
input[type=checkbox] { margin:0; width:15px; height:15px; flex:none; accent-color:var(--teal) }
.reading { display:grid; gap:10px; padding:14px; grid-template-columns:minmax(0,1fr) }
.excerpt { margin:0; white-space:pre-wrap; line-height:1.8; max-height:180px; overflow:auto; font-size:13px }
.replace-note { display:grid; gap:3px; padding:9px 11px; border-radius:5px; color:#236f65; background:#f0f8f5; }
.replace-note small { color:#6e817d; font-size:11px; }
.reading ul { max-height:110px; overflow:auto; padding-left:18px }
.notice { padding:10px 12px; color:#865427; background:#fff6ea; border-radius:5px; margin:12px 0 }
.notice p { margin:0 0 5px }
button:disabled { opacity:.5; cursor:not-allowed }
@media (max-width:760px) {
  .inspector { grid-template-columns:minmax(0,1fr) }
  .groups { max-height:150px }
}
</style>
