import { defineConfig, type Plugin, type ProxyOptions } from 'vite';
import type { IncomingMessage, ServerResponse } from 'node:http';

const port = process.env.OCEANPILOT_BACKEND_PORT ?? '8000';
if (!/^\d{1,5}$/.test(port) || Number(port) < 1 || Number(port) > 65535) throw new Error('OCEANPILOT_BACKEND_PORT must be a valid local port.');
const backend = `http://127.0.0.1:${Number(port)}`;
const proxy: Record<string, ProxyOptions> = {
  '^/api(?:/|$)': {
    target: backend, changeOrigin: true, proxyTimeout: 125_000,
    configure: (server) => {
      server.on('proxyReq', (outgoing, request) => {
        // The middleware below has already checked the browser's original Origin.
        if (request.headers.origin) outgoing.setHeader('Origin', backend);
      });
    },
  },
  '^/health$': {target: backend, changeOrigin: true},
};

const protectProxy: Plugin = {
  name: 'oceanpilot-local-proxy',
  configureServer: (server) => { server.middlewares.use(guard); },
  configurePreviewServer: (server) => { server.middlewares.use(guard); },
};

function guard(req: IncomingMessage, res: ServerResponse, next: () => void) {
  if (!/^\/(?:api(?:[/?]|$)|health(?:\?|$))/.test(req.url ?? '')) return next();
  const host = req.headers.host ?? '';
  const origin = req.headers.origin;
  // Authorization code + state arrive via a cross-site top-level GET. Never exempt other API paths.
  const oauthCallback = req.method === 'GET' && req.url?.split('?')[0] === '/api/data-sources/feishu/callback' &&
    req.headers['sec-fetch-mode'] === 'navigate';
  if (!/^(?:127\.0\.0\.1|localhost)(?::\d{1,5})?$/.test(host) ||
      (origin !== undefined && origin !== `http://${host}`) ||
      (req.headers['sec-fetch-site'] === 'cross-site' && !oauthCallback)) {
    res.writeHead(403, {'Content-Type':'application/json; charset=utf-8','Cache-Control':'no-store'});
    res.end(JSON.stringify({error:{code:'origin_not_allowed',message:'Only same-origin local API requests are accepted.'}}));
    return;
  }
  // A missing backend should be handled by the app, not Vite's HTML fallback.
  next();
}

export default defineConfig({
  plugins:[protectProxy],
  server:{host:'127.0.0.1',port:5173,strictPort:true,cors:false,proxy},
  preview:{host:'127.0.0.1',port:5173,strictPort:true,cors:false,proxy},
});
