import { createRouter, createWebHistory } from 'vue-router'

const moduleRoutes = ['overview', 'inbox', 'tickets', 'knowledge', 'customers', 'analytics', 'ai', 'settings']

export default createRouter({
  history: createWebHistory(),
  routes: [
    ...moduleRoutes.map((view) => ({
      path: view === 'inbox' ? '/' : `/${view}`,
      name: view,
      component: () => import('./App.vue'),
      meta: { view },
    })),
    { path: '/:pathMatch(.*)*', redirect: { name: 'inbox' } },
  ],
})
