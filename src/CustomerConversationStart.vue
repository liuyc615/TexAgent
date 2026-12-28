<script setup>
import { computed, ref, watch } from 'vue'
import { backendApi } from './backendApi.js'

const props = defineProps({
  profile: { type: Object, required: true },
  canStart: { type: Boolean, default: false },
})
const emit = defineEmits(['created'])
const open = ref(false)
const contactId = ref('')
const identityKey = ref('')
const body = ref('')
const confirmed = ref(false)
const busy = ref(false)
const targets = computed(() => (props.profile.contacts || []).flatMap((contact) =>
  (contact.identities || []).map((identity) => ({
    contact_id: contact.contact_id,
    contact_name: contact.display_name,
    channel: identity.channel,
    channel_account: identity.channel_account,
  }))))
const availableTargets = computed(() => targets.value.filter((item) => item.contact_id === contactId.value))
const selected = computed(() => availableTargets.value.find((item) =>
  `${item.channel}:${item.channel_account}` === identityKey.value))

watch(contactId, () => { identityKey.value = ''; confirmed.value = false })

async function submit() {
  if (!selected.value || !body.value.trim() || !confirmed.value || busy.value) return
  busy.value = true
  try {
    const target = selected.value
    const result = await backendApi.startCustomerConversation(props.profile.customer_id,
      `START-${crypto.randomUUID()}`, target.contact_id, target.channel, target.channel_account, body.value.trim())
    open.value = false
    body.value = ''
    confirmed.value = false
    emit('created', result)
  } catch (error) {
    emit('error', `会话未创建：${error.message}`)
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <template v-if="canStart && targets.length">
    <button class="customer-outreach-trigger" @click="open = true">发起会话</button>
    <div v-if="open" class="customer-outreach-backdrop" @click.self="open = false">
      <section class="customer-outreach-dialog" role="dialog" aria-modal="true" aria-labelledby="outreach-title">
        <header><div><h2 id="outreach-title">发起会话</h2></div><button class="icon-action" aria-label="关闭" @click="open = false">关闭</button></header>
        <form @submit.prevent="submit">
          <label>联系人<select v-model="contactId" required><option value="" disabled>选择联系人</option><option v-for="contact in profile.contacts.filter(item => item.identities?.length)" :key="contact.contact_id" :value="contact.contact_id">{{ contact.display_name }}</option></select></label>
          <label>渠道<select v-model="identityKey" required><option value="" disabled>选择渠道身份</option><option v-for="target in availableTargets" :key="target.channel + ':' + target.channel_account" :value="target.channel + ':' + target.channel_account">{{ target.channel === 'wecom' ? '企业微信' : '网页' }}{{ ['WC-DEMO', 'WEB-DEMO'].includes(target.channel_account) ? '' : ' · ' + target.channel_account }}</option></select></label>
          <label>首条消息<textarea v-model="body" rows="4" maxlength="10000" placeholder="输入需要发送的内容" required></textarea></label>
          <label class="customer-outreach-confirm"><input v-model="confirmed" type="checkbox" />我已确认内容与联系人、渠道无误</label>
          <footer><button type="button" class="button button-secondary" @click="open = false">取消</button><button class="button button-primary" :disabled="busy || !selected || !body.trim() || !confirmed">{{ busy ? '创建中…' : '确认并发起' }}</button></footer>
        </form>
      </section>
    </div>
  </template>
</template>
