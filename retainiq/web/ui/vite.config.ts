import { defineConfig } from 'vitest/config'
import react from '@vitejs/plugin-react'
import tailwindcss from '@tailwindcss/vite'

// The build lands in ../static, which FastAPI mounts at /static (hashed file names, so they cache for good).
export default defineConfig({
  base: '/static/',
  plugins: [react(), tailwindcss()],
  build: {
    outDir: '../static', emptyOutDir: true, assetsDir: 'assets', sourcemap: false,
    // two pages: the app, and the public recall check (which is forbidden to send anything, so no preload polyfill that fetches)
    modulePreload: { polyfill: false },
    rollupOptions: { input: { main: 'index.html', check: 'check.html' } },
  },
  server: { port: 5173, proxy: { '/api': 'http://127.0.0.1:8000', '/healthz': 'http://127.0.0.1:8000' } },
  test: { environment: 'jsdom', setupFiles: ['./src/test/setup.ts'], include: ['src/**/*.test.{ts,tsx}'], testTimeout: 45000 },
})
