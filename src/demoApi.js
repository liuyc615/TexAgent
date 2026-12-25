import demoData from '../设计/样例/demo.json'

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
