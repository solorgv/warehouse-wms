import {defineConfig} from 'vite';
import react from '@vitejs/plugin-react';
// Existing desktop tabs may still request a previous hashed lazy chunk.
export default defineConfig({plugins:[react()],build:{outDir:'../build/web',emptyOutDir:false},server:{proxy:{'/api':'http://127.0.0.1:8768'}}});
