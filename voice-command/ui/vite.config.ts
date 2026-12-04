import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';

export default defineConfig({
  plugins: [react()],
  server: {
    proxy: { '/api': 'http://127.0.0.1:8765' },
  },
  build: {
    // ui/dist는 Raspberry Pi의 server.py가 localhost에서 바로 서빙하고 assets/는 immutable 캐시된다.
    // Astryx(Table·NumberInput·TabList 등)를 포함한 본 청크는 약 800 kB(gzip 약 270 kB)이므로,
    // 네트워크 전송 기준인 Vite 기본 500 kB 경고 대신 실제 크기에 맞춘 상한을 둔다.
    chunkSizeWarningLimit: 900,
    rollupOptions: { output: { manualChunks: { react: ['react', 'react-dom/client'] } } },
  },
});
