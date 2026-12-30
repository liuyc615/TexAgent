import { defineConfig, loadEnv } from 'vite'
import vue from '@vitejs/plugin-vue'

export default defineConfig(({mode}) => ({
  plugins: [vue()],
  server: {
    host: '127.0.0.1',
    proxy: {
      '/api': {
        target: loadEnv(mode, process.cwd(), 'TEXAGENT_API_TARGET').TEXAGENT_API_TARGET || 'http://127.0.0.1:8010',
        // FastAPI compares the browser Origin with the original Host, including its port.
        changeOrigin: false,
      },
    },
  },
}))
