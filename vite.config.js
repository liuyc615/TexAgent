import { defineConfig, loadEnv } from 'vite'
import vue from '@vitejs/plugin-vue'

export default defineConfig(({mode}) => ({
  plugins: [vue()],
  server: {
    host: '127.0.0.1', port: 5173, strictPort: true,
    watch: { ignored: ['**/.texagent-dev-*/**'] },
    proxy: {
      '/api': {
        target: loadEnv(mode, process.cwd(), 'TEXAGENT_API_TARGET').TEXAGENT_API_TARGET || 'http://127.0.0.1:8011',
        // FastAPI compares the browser Origin with the original Host, including its port.
        changeOrigin: false,
      },
    },
  },
}))
