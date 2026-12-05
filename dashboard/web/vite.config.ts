import { svelte } from '@sveltejs/vite-plugin-svelte';
import { defineConfig } from 'vite';
import { mockApi } from './mock/plugin.ts';

// `vite --mode mock` answers every /api request from synthetic data (mock/).
// Plain `vite` proxies /api to the real API when OMI_API_URL is set.
export default defineConfig(({ mode }) => {
  const mock = mode === 'mock';
  const apiUrl = process.env.OMI_API_URL;
  return {
    plugins: [svelte(), ...(mock ? [mockApi()] : [])],
    server: {
      proxy: !mock && apiUrl ? { '/api': apiUrl } : undefined,
    },
    build: { target: 'es2022' },
  };
});
