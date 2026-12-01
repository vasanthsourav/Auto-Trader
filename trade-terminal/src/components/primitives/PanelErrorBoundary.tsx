// PanelErrorBoundary — class-component error boundary scoped to one
// dashboard panel. A render crash in one panel (e.g. backend contract
// drift, malformed payload) gets isolated here instead of unmounting
// the entire Paper Trade tree.
//
// Renders a small inline error block with a "Retry" affordance — clicking
// it resets the boundary so the panel re-attempts render. Useful when
// the underlying data is fixed by the next poll cycle.

import { Component, type ReactNode, type ErrorInfo } from 'react';

interface Props {
  name?: string;
  children: ReactNode;
}

interface State {
  error: Error | null;
  resetKey: number;
}

export default class PanelErrorBoundary extends Component<Props, State> {
  state: State = { error: null, resetKey: 0 };

  static getDerivedStateFromError(error: Error): Partial<State> {
    return { error };
  }

  componentDidCatch(error: Error, info: ErrorInfo): void {
    // Surface to console so the developer sees the original stack instead
    // of just our placeholder.
    console.error(
      `[PanelErrorBoundary${this.props.name ? ' · ' + this.props.name : ''}]`,
      error, info,
    );
  }

  render() {
    if (this.state.error) {
      return (
        <div style={{
          padding: 12,
          fontSize: 11,
          color: 'var(--down, #d34141)',
          border: '1px solid var(--line)',
          borderRadius: 8,
          background: 'color-mix(in oklab, var(--down, #d34141) 6%, var(--paper))',
        }}>
          <div style={{ fontWeight: 600, marginBottom: 4 }}>
            {this.props.name ?? 'Panel'} failed to render
          </div>
          <div style={{ color: 'var(--ink-2)', marginBottom: 6 }}>
            {this.state.error.message || 'Unknown error'}
          </div>
          <button
            onClick={() => this.setState(s => ({ error: null, resetKey: s.resetKey + 1 }))}
            style={{
              fontSize: 11,
              padding: '3px 8px',
              border: '1px solid var(--line)',
              background: 'transparent',
              color: 'var(--ink-1)',
              borderRadius: 6,
              cursor: 'pointer',
            }}
          >
            Retry
          </button>
        </div>
      );
    }
    // The resetKey re-mounts the wrapped subtree on retry so any
    // memoised state inside the panel is wiped along with the error.
    return <div key={this.state.resetKey} style={{ display: 'contents' }}>{this.props.children}</div>;
  }
}
