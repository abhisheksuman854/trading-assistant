import { Component, type ReactNode } from 'react';
import { ErrorState } from '../shared';

interface ErrorBoundaryProps {
  readonly children: ReactNode;
}

interface ErrorBoundaryState {
  readonly errorMessage: string | null;
}

export class ErrorBoundary extends Component<ErrorBoundaryProps, ErrorBoundaryState> {
  override state: ErrorBoundaryState = { errorMessage: null };

  static getDerivedStateFromError(error: Error): ErrorBoundaryState {
    return { errorMessage: error.message || 'Unexpected rendering error.' };
  }

  override render(): ReactNode {
    if (this.state.errorMessage) {
      return (
        <ErrorState
          title="Workspace render error"
          message={this.state.errorMessage}
          onRetry={() => this.setState({ errorMessage: null })}
        />
      );
    }
    return this.props.children;
  }
}
