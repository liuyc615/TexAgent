import { createRouter, createWebHistory } from 'vue-router'
import { evaluationRoute, validDestination } from './evalNavigation.js'
import { permittedPage, pages, request, setSession, viewer } from './session.js'

const router = createRouter({
  history: createWebHistory(),
  routes: [
    { path: '/login', name: 'login', component: () => import('./Login.vue') },
    ...Object.keys(pages).map((view) => ({
      path: view === 'evaluations' ? evaluationRoute : view === 'inbox' ? '/' : '/' + view,
      name: view,
      component: () => import('./App.vue'),
      meta: { view },
    })),
    { path: '/:pathMatch(.*)*', redirect: { name: 'inbox' } },
  ],
})

router.beforeEach(async (to, from) => {
  if (!from.name || (to.name !== 'login' && !viewer.value)) {
    try { setSession(await request('/me')) }
    catch { setSession(null) }
  }
  if (to.name === 'evaluations' && !validDestination(to.params)) return '/evaluations'
  return permittedPage(to.name)
})

// Recheck the server when a user returns to an already open workbench.
window.addEventListener('focus', async () => {
  const previous = viewer.value
  if (!previous) return
  try {
    const current = await request('/me')
    if (viewer.value === previous && current.csrf_token !== previous.csrf_token) location.reload()
  } catch { /* A 401 already triggers the login route. */ }
})
window.addEventListener('login-required', () => router.replace({ name: 'login', query: { expired: '1' } }))
window.addEventListener('pageshow', (event) => { if (event.persisted) location.reload() })
export default router
