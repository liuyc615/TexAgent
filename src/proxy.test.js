import assert from 'node:assert/strict'
import { once } from 'node:events'
import { createServer } from 'node:http'
import test from 'node:test'
import { createServer as createViteServer } from 'vite'

async function serve(t, handler) {
  const server = createServer(handler).listen(0, '127.0.0.1')
  t.after(() => new Promise(resolve => server.close(resolve)))
  await once(server, 'listening')
  return 'http://127.0.0.1:' + server.address().port
}

test('Vite preserves the browser Host and Origin for the API same-origin check', async t => {
  const upstream = await serve(t, (req, res) => {
    res.end(JSON.stringify({ host: req.headers.host, origin: req.headers.origin }))
  })
  const previous = process.env.TEXAGENT_API_TARGET
  process.env.TEXAGENT_API_TARGET = upstream
  t.after(() => {
    if (previous === undefined) delete process.env.TEXAGENT_API_TARGET
    else process.env.TEXAGENT_API_TARGET = previous
  })
  const { default: createConfig } = await import('../vite.config.js')
  const config = createConfig({ command: 'serve', mode: 'development' })
  assert.equal(config.server.proxy['/api'].target, upstream)
  const vite = await createViteServer({
    configFile: false,
    server: { ...config.server, middlewareMode: true, hmr: false, watch: null },
    optimizeDeps: { noDiscovery: true },
  })
  t.after(() => vite.close())
  const frontend = await serve(t, vite.middlewares)
  for (const origin of [frontend, 'https://example.org']) {
    const response = await fetch(frontend + '/api/v1/auth/demo', {
      method: 'POST', headers: { Origin: origin, 'X-TexAgent': '1' },
    })
    assert.deepEqual(await response.json(), { host: new URL(frontend).host, origin })
  }
})
