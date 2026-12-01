# Trade terminal (frontend)

React + TypeScript + Vite. The browser talks only to the Green Book backend
under `/itb/*`; it never calls a broker. Market data, the option chain, your
broker portfolio and orders are read by the backend through your own Samco
Trade API session.

| Command | What it does |
|---|---|
| `npm run dev` | Dev server on :3000, proxying `/itb/*` to a backend on 127.0.0.1:3032 |
| `npm run build:selfhost` | Production build (used by the Docker image, served by nginx) |

Sign-in is a local email + password account. Connect the broker under
**Account settings → Connect broker** with your Trade API key and secret.

Styling conventions: [docs/STYLING.md](docs/STYLING.md).
