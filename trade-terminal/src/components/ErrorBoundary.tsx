// Catches render-time crashes so the app shows the actual error instead of a
// blank white page — and logs it to the console for debugging.
import { Component, type ErrorInfo, type ReactNode } from 'react';

interface Props { children: ReactNode }
interface State { error: Error | null; info: string }

export default class ErrorBoundary extends Component<Props, State> {
  state: State = { error: null, info: '' };

  static getDerivedStateFromError(error: Error): Partial<State> {
    return { error };
  }

  componentDidCatch(error: Error, info: ErrorInfo) {
    // eslint-disable-next-line no-console
    console.error('[app crash]', error, info.componentStack);
    this.setState({ info: info.componentStack || '' });
  }

  render() {
    const { error, info } = this.state;
    if (!error) return this.props.children;
    return (
      <div style={{
        position: 'fixed', inset: 0, overflow: 'auto', padding: '48px 40px',
        background: '#0a1122', color: '#F6F8FC', fontFamily: 'ui-monospace, Menlo, monospace',
      }}>
        <div style={{ maxWidth: 900, margin: '0 auto' }}>
          <div style={{ fontSize: 13, letterSpacing: '0.12em', textTransform: 'uppercase', color: '#34D399' }}>Green Book · error</div>
          <h1 style={{ fontSize: 24, margin: '10px 0 4px', fontFamily: 'system-ui, sans-serif' }}>Something threw while rendering.</h1>
          <p style={{ color: '#94A3B8', fontFamily: 'system-ui, sans-serif', marginBottom: 20 }}>
            The error below is the cause of the blank screen. Fix it, or reload after a code change.
          </p>
          <pre style={{ background: '#111a2e', border: '1px solid #22304d', borderRadius: 10, padding: 16, whiteSpace: 'pre-wrap', color: '#fca5a5', fontSize: 13 }}>
            {error.name}: {error.message}
          </pre>
          {info && (
            <pre style={{ background: '#0d1424', border: '1px solid #1c2942', borderRadius: 10, padding: 16, whiteSpace: 'pre-wrap', color: '#7c8aa0', fontSize: 12, marginTop: 12 }}>
              {info.trim()}
            </pre>
          )}
          <button onClick={() => location.reload()} style={{
            marginTop: 20, padding: '10px 20px', borderRadius: 10, border: 'none', cursor: 'pointer',
            background: 'linear-gradient(145deg,#10B981,#059669)', color: '#fff', fontWeight: 600, fontSize: 14,
          }}>Reload</button>
        </div>
      </div>
    );
  }
}
