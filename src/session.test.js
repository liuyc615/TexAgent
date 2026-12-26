import test from 'node:test'
import assert from 'node:assert/strict'
import { pages, permittedPage, setSession, viewer, request, submit } from './session.js'

test('anonymous users are sent to sign-in', () => {
  assert.equal(permittedPage('login'), true)
  for (const page of Object.keys(pages)) assert.equal(permittedPage(page).name, 'login')
})

test('routes follow the server grants, including independent system access', () => {
  try {
    viewer.value = { permissions: ['ticket:read', 'knowledge:read'] }
    assert.equal(permittedPage('tickets'), true)
    assert.equal(permittedPage('knowledge'), true)
    for (const name of ['analytics', 'inbox', 'users', 'customers', 'ai']) {
      assert.equal(permittedPage(name).name, 'tickets')
    }
    viewer.value = { permissions: ['ticket:read', 'conversation:read', 'analytics:read', 'config:read'] }
    assert.equal(permittedPage('analytics'), true)
    assert.equal(permittedPage('users').name, 'inbox')
    viewer.value.role = 'manager'
    assert.equal(permittedPage('login').name, 'analytics')
    viewer.value.permissions.push('user:manage')
    assert.equal(permittedPage('users'), true)
  } finally { setSession(null) }
})

test('writes include CSRF, a denial does not attempt a second request and expiry discards the profile', async (t) => {
  const originalWindow = globalThis.window
  globalThis.window = new EventTarget()
  const events = []
  window.addEventListener('login-required', () => events.push('login'))
  window.addEventListener('access-denied', () => events.push('denied'))
  const fetch = t.mock.method(globalThis, 'fetch', async (_, options) => {
    assert.equal(options.credentials, 'same-origin')
    assert.equal(options.headers['X-CSRF-Token'], 'fixture')
    assert.equal(options.headers['X-TexAgent'], '1')
    return Response.json({ error: { message: '拒绝' } }, { status: events.length ? 401 : 403 })
  })
  try {
    viewer.value = { csrf_token: 'fixture' }
    await assert.rejects(submit('/example', {}), { status: 403 })
    assert.equal(fetch.mock.callCount(), 1)
    assert.ok(viewer.value)
    await assert.rejects(submit('/example', {}), { status: 401 })
    assert.equal(viewer.value, null)
    assert.deepEqual(events, ['denied', 'login'])
  } finally {
    setSession(null)
    globalThis.window = originalWindow
  }
})

test('multipart uploads leave the content type boundary to the browser', async (t) => {
  const originalWindow = globalThis.window
  globalThis.window = new EventTarget()
  const fetch = t.mock.method(globalThis, 'fetch', async (_, options) => {
    assert.equal(options.headers['Content-Type'], undefined)
    assert.equal(options.headers['X-CSRF-Token'], 'fixture')
    assert.ok(options.body instanceof FormData)
    return Response.json({ import_id: 'IMP-1' })
  })
  try {
    viewer.value = { csrf_token: 'fixture' }
    const data = new FormData()
    data.set('file', new Blob(['sample']), 'sample.txt')
    assert.deepEqual(await request('/imports', { method: 'POST', body: data }), { import_id: 'IMP-1' })
    assert.equal(fetch.mock.callCount(), 1)
  } finally {
    setSession(null)
    globalThis.window = originalWindow
  }
})
