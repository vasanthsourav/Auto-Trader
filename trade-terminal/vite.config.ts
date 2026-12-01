import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'
import yaml from 'js-yaml'
import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

// Per-tier build config lives in YAML files under `config/`. The Vite
// mode (passed via `vite --mode <name>` or `vite build --mode <name>`)
// selects which file is loaded:
//
//   --mode dev   → config/dev.yaml    (npm run dev / build:dev)
//   --mode beta  → config/beta.yaml   (npm run build:beta)
//   --mode prod  → config/prod.yaml   (npm run build / build:prod)
//
// The YAML is parsed at config-evaluation time and its values are
// injected into the bundle through Vite's `define:`, so existing app
// code that reads `import.meta.env.VITE_OPENCLAW_URL` keeps working
// without changes — the text is statically replaced at build.
//
// Add a new tier by dropping `config/<name>.yaml` and a matching
// `build:<name>` script in package.json. No vite.config.ts changes
// needed.

const here = path.dirname(fileURLToPath(import.meta.url))

interface AppConfig {
  env: string
  api: {
    openclawUrl: string
    streamingUrl: string
    chartwsUrl: string
    itbUrl?: string
  }
  graphql: {
    login: string
    account: string
    portfolio: string
    order: string
    watchlist: string
    quote: string
    search: string
  }
}

function loadAppConfig(mode: string): AppConfig {
  const cfgPath = path.resolve(here, 'config', `${mode}.yaml`)
  if (!fs.existsSync(cfgPath)) {
    throw new Error(
      `Build config not found: ${cfgPath}\n` +
      `Vite was invoked with --mode "${mode}" but config/${mode}.yaml does not exist.\n` +
      `Known modes: config/dev.yaml (local) and config/selfhost.yaml (docker).`
    )
  }
  const parsed = yaml.load(fs.readFileSync(cfgPath, 'utf8')) as AppConfig
  parsed.api = parsed.api ?? ({} as AppConfig['api'])
  parsed.graphql = parsed.graphql ?? ({} as AppConfig['graphql'])
  return parsed
}


export default defineConfig(({ mode }) => {
  const cfg = loadAppConfig(mode)
  const itbUrl = cfg.api.itbUrl ?? 'http://127.0.0.1:3032'

  return {
    plugins: [react()],
    define: {
      'import.meta.env.VITE_OPENCLAW_URL': JSON.stringify(cfg.api.openclawUrl),
      'import.meta.env.VITE_STREAMING_URL': JSON.stringify(cfg.api.streamingUrl),
      'import.meta.env.VITE_CHARTWS_URL': JSON.stringify(cfg.api.chartwsUrl),
      'import.meta.env.VITE_ITB_URL': JSON.stringify(itbUrl),
      'import.meta.env.VITE_GQL_LOGIN_URL': JSON.stringify(cfg.graphql.login),
      'import.meta.env.VITE_GQL_ACCOUNT_URL': JSON.stringify(cfg.graphql.account),
      'import.meta.env.VITE_GQL_PORTFOLIO_URL': JSON.stringify(cfg.graphql.portfolio),
      'import.meta.env.VITE_GQL_ORDER_URL': JSON.stringify(cfg.graphql.order),
      'import.meta.env.VITE_GQL_WATCHLIST_URL': JSON.stringify(cfg.graphql.watchlist),
      'import.meta.env.VITE_GQL_QUOTE_URL': JSON.stringify(cfg.graphql.quote),
      'import.meta.env.VITE_GQL_SEARCH_URL': JSON.stringify(cfg.graphql.search),
      'import.meta.env.VITE_BUILD_ENV': JSON.stringify(cfg.env),
    },
    server: {
      port: 3000,
      strictPort: true,
      // Bind all interfaces so the phone can reach the dashboard over the
      // private Tailscale network (100.x.x.x / *.ts.net MagicDNS). This also
      // exposes it on the local LAN (192.168.x) — fine on a home network; the
      // Tailscale ACL is what gates remote access. (2026-07-13)
      host: true,
      // Allow tunnel + Tailscale MagicDNS hostnames. Cloudflared quick tunnels
      // (.trycloudflare.com) stay whitelisted; .ts.net is the Tailscale tailnet.
      allowedHosts: ['.trycloudflare.com', '.ts.net'],
      proxy: {
        // India Trade Brain (paper-trade) backend. The proxy injects the
        // shared service token server-side so it never reaches the browser.
        // The browser only sends X-Samco-UID (read from its Samco session).
        '/itb': {
          target: itbUrl,
          changeOrigin: true,
          rewrite: (p: string) => p.replace(/^\/itb/, ''),
          // No X-Service-Token injection: the browser's session cookie is the
          // only credential (injecting it would let any page act as any user).
        },
      },
    },
  }
})
