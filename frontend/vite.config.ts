import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

const apiTarget = process.env.E2E_API_TARGET || process.env.VITE_API_TARGET || 'http://127.0.0.1:8799'

export default defineConfig({
  plugins: [react()],
  server: {
    port: 5173,
    proxy: { '/api': apiTarget },
  },
  preview: {
    port: 4173,
    proxy: { '/api': apiTarget },
  },
})
