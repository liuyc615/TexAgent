import { ref } from 'vue'

export function useNotifications(batchId, request, submit) {
  const items = ref([])
  const unreadCount = ref(0)
  const pending = ref(new Set())
  const actionIds = new Map()
  const path = `/batches/${batchId}/notifications`
  async function load() {
    const data = await request(path)
    items.value = data.items
    unreadCount.value = data.unread_count
  }
  async function acknowledge(notice) {
    if (notice.acknowledged || pending.value.has(notice.id)) return
    pending.value.add(notice.id)
    if (!actionIds.has(notice.id)) actionIds.set(notice.id, crypto.randomUUID())
    try {
      await submit(`${path}/${encodeURIComponent(notice.id)}:ack`, { action_id: actionIds.get(notice.id) })
      // A fresh read keeps the count consistent when another tab confirms a reminder.
      await load()
      actionIds.delete(notice.id)
    } finally { pending.value.delete(notice.id) }
  }
  return { items, unreadCount, pending, load, acknowledge }
}
