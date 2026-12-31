import { fireEvent, render, screen } from '@testing-library/react';
import { beforeEach, describe, expect, it } from 'vitest';
import { App } from '../app/App';
import { ALL_NAV_ITEMS } from '../app/config/navigation';
import { ThemeProvider } from '../app/providers/ThemeProvider';
import { ErrorBoundary } from '../components/layout';
import { useNotificationStore } from '../stores/useNotificationStore';
import { useUserPreferencesStore } from '../stores/useUserPreferencesStore';
import { useWorkspaceStore } from '../stores/useWorkspaceStore';

function ThrowOnce({ shouldThrow }: { readonly shouldThrow: boolean }) {
  if (shouldThrow) {
    throw new Error('Simulated render crash');
  }
  return <div>Recovered workspace</div>;
}

describe('Chunk 4 Navigation, Theme, Notifications & ErrorBoundary', () => {
  beforeEach(() => {
    window.localStorage.clear();
    useWorkspaceStore.setState({
      activeWorkspace: 'overview',
      activeTab: 'intelligence',
      sidebarOpen: false,
    });
    useUserPreferencesStore.setState({ theme: 'dark', uxMode: 'beginner' });
    useNotificationStore.getState().clearNotifications();
  });

  it('navigates across all 15 TradeLens workspace destinations', () => {
    render(
      <ThemeProvider>
        <App />
      </ThemeProvider>,
    );

    expect(ALL_NAV_ITEMS).toHaveLength(15);
    for (const item of ALL_NAV_ITEMS) {
      fireEvent.click(screen.getByRole('button', { name: item.label }));
      expect(useWorkspaceStore.getState().activeTab).toBe(item.id);
      expect(useWorkspaceStore.getState().activeWorkspace).toBe(item.workspace);
      expect(screen.getByRole('heading', { name: item.label })).toBeInTheDocument();
    }
  });

  it('switches Beginner/Advanced mode, Light/Dark theme, mobile drawer, and dismisses notifications', () => {
    useNotificationStore.getState().pushNotification('warning', 'Historical EOD notice');

    render(
      <ThemeProvider>
        <App />
      </ThemeProvider>,
    );

    // Experience mode toggle
    fireEvent.click(screen.getByRole('tab', { name: 'Advanced' }));
    expect(useUserPreferencesStore.getState().uxMode).toBe('advanced');

    // Theme toggle
    fireEvent.click(screen.getByRole('button', { name: 'Light Mode' }));
    expect(document.documentElement.classList.contains('light')).toBe(true);
    expect(screen.getByRole('button', { name: 'Dark Mode' })).toBeInTheDocument();

    // Mobile drawer open & close
    fireEvent.click(screen.getByRole('button', { name: 'Toggle navigation menu' }));
    expect(screen.getByLabelText('Mobile navigation')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Close navigation menu' }));
    expect(screen.queryByLabelText('Mobile navigation')).not.toBeInTheDocument();

    // Notification dismiss
    expect(screen.getByText('Historical EOD notice')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /Dismiss notification/ }));
    expect(screen.queryByText('Historical EOD notice')).not.toBeInTheDocument();
  });

  it('catches rendering exceptions in ErrorBoundary and supports recovery', () => {
    const spy = vi.spyOn(console, 'error').mockImplementation(() => {});
    const { rerender } = render(
      <ErrorBoundary>
        <ThrowOnce shouldThrow />
      </ErrorBoundary>,
    );

    expect(screen.getByRole('alert')).toBeInTheDocument();
    expect(screen.getByText('Simulated render crash')).toBeInTheDocument();

    rerender(
      <ErrorBoundary>
        <ThrowOnce shouldThrow={false} />
      </ErrorBoundary>,
    );
    fireEvent.click(screen.getByRole('button', { name: 'Retry' }));
    expect(screen.getByText('Recovered workspace')).toBeInTheDocument();
    spy.mockRestore();
  });
});
