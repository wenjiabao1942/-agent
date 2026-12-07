import { defineConfig, loadEnv } from 'vite';
import react from '@vitejs/plugin-react';
export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, '.', 'TRAFFIC_');
  return { plugins: [react()], server: { host: '127.0.0.1', proxy: { '/api': { target: env.TRAFFIC_DRIVER_URL || 'http://127.0.0.1:8780', changeOrigin: true } } } };
});
