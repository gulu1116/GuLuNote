import {defineConfig} from 'vite';
import react from '@vitejs/plugin-react';
import {version} from "./package.json";
process.env.VITE_PRODUCT_VERSION = version;
export default defineConfig({plugins:[react()],server:{host:'0.0.0.0',port:4173,allowedHosts:['terminal.local'],proxy:{'/api':{target:'http://127.0.0.1:8000',changeOrigin:true}}},build:{chunkSizeWarningLimit:1600}});
