<script setup>
import { onMounted, onUnmounted, ref } from 'vue'

const message = ref('')
let timer
let stopped = false
let failures = 0
async function checkBuild() {
  try {
    const response = await fetch('/api/v1/health/version', { cache: 'no-store', signal: AbortSignal.timeout(4000) })
    if (response.status === 404) {
      message.value = '后端未支持版本检查，请用 npm run dev 启动当前项目。'
    } else {
      if (!response.ok) throw new Error()
      const info = await response.json()
      failures = 0
      message.value = info.up_to_date ? '' : info.managed
        ? '后端代码已更新，正在等待服务空闲后重载。请稍后再提交消息或评测。'
        : '后端仍在运行旧代码，请用 npm run dev 重新启动。'
    }
  } catch {
    message.value = ++failures < 3 ? '正在重新连接后端…' : '后端连接失败，请检查本地开发服务。'
  } finally {
    if (!stopped) timer = setTimeout(checkBuild, message.value ? 2000 : 10000)
  }
}
onMounted(checkBuild)
onUnmounted(() => { stopped = true; clearTimeout(timer) })
</script>

<template>
  <div v-if="message" role="status" class="runtime-status">{{ message }}</div>
</template>

<style scoped>
.runtime-status { position:fixed; z-index:10000; bottom:16px; left:50%; transform:translateX(-50%); width:max-content; max-width:90vw; padding:10px 16px; background:#fff4d6; color:#694413; border:1px solid #e8c77f; border-radius:8px; font-size:14px; pointer-events:none }
</style>
