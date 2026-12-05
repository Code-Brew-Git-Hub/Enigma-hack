import { defineConfig, loadEnv } from 'vite';
import { fileURLToPath } from 'node:url';
import { demoChat } from './dev/demo-chat.js';
import { standSession } from './dev/stand-session.js';

export default defineConfig(({ mode }) => {
  const settings = loadEnv(mode, fileURLToPath(new URL('../', import.meta.url)), '');
  const target = process.env.CHAT_API_TARGET || (mode === 'stand' ? 'http://127.0.0.1:8000' : undefined);
  return {
    plugins: mode === 'demo' ? [demoChat()] : mode === 'stand' ? [standSession(settings)] : [],
    server: {
      strictPort: true,
      proxy: mode !== 'demo' && target ? { '/api': { target } } : undefined,
    },
  };
});
