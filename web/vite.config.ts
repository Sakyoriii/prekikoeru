import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';
import { viteSingleFile } from 'vite-plugin-singlefile';

// 单文件构建：把 JS/CSS 全部内联进 index.html。
// 原因：file:// 下 <script type="module" src="…"> 受 CORS 限制（origin 为 null），
// 外链模块会被拒绝加载，页面空白。内联脚本没有这个限制。
export default defineConfig({
  plugins: [react(), viteSingleFile()],
  base: './',
  build: {
    outDir: 'dist',
    assetsInlineLimit: 100 * 1024 * 1024,
    cssCodeSplit: false,
    target: 'es2020',
  },
});
