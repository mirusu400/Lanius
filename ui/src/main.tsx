import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import './index.css'
import App from './App.tsx'
import { I18nProvider } from './i18n'
import { apply, load } from './appearance'
import { syncApiBaseWithShell } from './api/client'
import { ToastProvider } from './components/Toast'
import { installExternalLinks } from './externalLinks'
import { installErrorReporting } from './errorReporting'
import { installTitleTooltips } from './titleTooltips'
import { ErrorBoundary } from './components/ErrorBoundary'
import { installAnalytics } from './analytics'

// Before the first paint: otherwise the window flashes the default theme
// and then snaps to the chosen one on launch.
apply(load())

// The desktop webview would otherwise ignore target="_blank" links.
installExternalLinks()

// The desktop webview would otherwise not show `title` tooltips.
installTitleTooltips()

// Errors are recorded locally so they can be attached to a bug report.
installErrorReporting()

// Anonymous metering stays local until a project is open and the shell has
// confirmed both the user's opt-in and the active Lockdown policy.
installAnalytics()

// The shell may have saved a non-default API/MCP port. Resolve it before
// any tab starts polling or opens a WebSocket.
async function start() {
  try {
    await syncApiBaseWithShell()
  } catch {
    // The project picker can still explain a shell startup failure.
  }
  createRoot(document.getElementById('root')!).render(
    <StrictMode>
      <I18nProvider>
        <ToastProvider>
          <ErrorBoundary>
            <App />
          </ErrorBoundary>
        </ToastProvider>
      </I18nProvider>
    </StrictMode>,
  )
}

void start()
