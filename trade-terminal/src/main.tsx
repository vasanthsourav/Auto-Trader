import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import './styles/globals.css'
import App from './App'
import SupportWidget from './components/support/SupportWidget'
import ErrorBoundary from './components/ErrorBoundary'
import { purgeLegacyKeys } from './lib/userStorage'

// Drop the pre-namespacing localStorage keys once per browser (2026-08-03).
// Before mount, so nothing can read a stale shared value on first paint.
// See lib/userStorage.ts for why those keys leaked across accounts.
purgeLegacyKeys();

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <ErrorBoundary>
      <App />
    </ErrorBoundary>
    <SupportWidget />
  </StrictMode>
)
