import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'

export default defineConfig({
  plugins: [vue()],
  server: {
    host: '127.0.0.1',
    proxy: {
      '/api': {
        target: process.env.TEXAGENT_API_TARGET || 'http://127.0.0.1:8010',
        // FastAPI compares the browser Origin with the original Host, including its port.
        changeOrigin: false,
      },
    },
  },
})
