import demoData from '../samples/demo.json'

export const demoApi = {
  getTemplate() {
    return structuredClone(demoData)
  },
  listInventory() {
    return structuredClone(demoData.inventory)
  },
  listKnowledge() {
    return structuredClone(demoData.knowledge)
  },
  getProducts() {
    return structuredClone(demoData.products)
  },
  getOrders() {
    return structuredClone(demoData.orders)
  },
}
