import { fireEvent, render, screen } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { ThemeProvider, useThemeContext } from '../app/providers/ThemeProvider';
import {
  ConfirmationDialog,
  DataTable,
  ErrorState,
  LoadingState,
  MetricCard,
  PageHeader,
  PriceDisplay,
  StatusIndicator,
} from '../components/shared';
import {
  Badge,
  Button,
  Checkbox,
  Dropdown,
  Input,
  Modal,
  Select,
  Tabs,
  Tooltip,
} from '../components/ui';
import { useUserPreferencesStore } from '../stores/useUserPreferencesStore';

function ThemeProbe() {
  const { theme, toggleTheme } = useThemeContext();
  return (
    <button type="button" onClick={toggleTheme}>
      Theme: {theme}
    </button>
  );
}

describe('Chunk 3 Design System & Reusable Components', () => {
  beforeEach(() => {
    window.localStorage.clear();
    useUserPreferencesStore.setState({ theme: 'dark', uxMode: 'beginner' });
  });

  it('manages global light/dark theme via ThemeProvider', () => {
    render(
      <ThemeProvider>
        <ThemeProbe />
      </ThemeProvider>,
    );
    expect(document.documentElement.classList.contains('dark')).toBe(true);
    expect(document.documentElement.getAttribute('data-theme')).toBe('dark');

    fireEvent.click(screen.getByRole('button', { name: 'Theme: dark' }));
    expect(document.documentElement.classList.contains('light')).toBe(true);
    expect(document.documentElement.getAttribute('data-theme')).toBe('light');
  });

  it('renders Level 1 UI primitives with keyboard accessibility', () => {
    const onTabChange = vi.fn();
    const onModalClose = vi.fn();
    const onDropSelect = vi.fn();

    render(
      <div>
        <Button variant="primary" loading>
          Saving
        </Button>
        <Input aria-label="Symbol" placeholder="TCS" />
        <Select
          aria-label="Broker"
          options={[
            { value: '', label: 'None' },
            { value: 'angel_one', label: 'Angel One' },
          ]}
        />
        <Checkbox id="chk1" label="Show Rejected" />
        <Badge variant="success">LIVE</Badge>
        <Tooltip content="Helpful note">
          <button type="button">Hover me</button>
        </Tooltip>
        <Dropdown
          triggerLabel="Menu"
          items={[{ id: 'a', label: 'Option A' }]}
          onSelect={onDropSelect}
        />
        <Tabs
          activeId="t1"
          onChange={onTabChange}
          items={[
            { id: 't1', label: 'One' },
            { id: 't2', label: 'Two' },
          ]}
        />
        <Modal open title="Confirm" onClose={onModalClose}>
          <p>Body</p>
        </Modal>
      </div>,
    );

    expect(screen.getByRole('button', { name: /Saving/ })).toBeDisabled();
    fireEvent.keyDown(screen.getByRole('tab', { name: 'One' }), { key: 'ArrowRight' });
    expect(onTabChange).toHaveBeenCalledWith('t2');

    fireEvent.keyDown(window, { key: 'Escape' });
    expect(onModalClose).toHaveBeenCalledTimes(1);

    fireEvent.click(screen.getByRole('button', { name: 'Menu' }));
    fireEvent.click(screen.getByRole('menuitem', { name: 'Option A' }));
    expect(onDropSelect).toHaveBeenCalledWith('a');
  });

  it('renders Level 2 shared components honestly without fabricating missing prices', () => {
    const onRetry = vi.fn();
    const onConfirm = vi.fn();
    const onCancel = vi.fn();

    render(
      <div>
        <PageHeader title="Brokers" subtitle="Read-only" badge={<StatusIndicator label="DISABLED" />} />
        <MetricCard label="Nifty 50" value={<PriceDisplay value={25390.65} />} />
        <MetricCard label="Missing" value={<PriceDisplay value={null} />} />
        <DataTable
          columns={[{ key: 'sym', header: 'Symbol', render: (r: { sym: string }) => r.sym }]}
          rows={[]}
          rowKey={(r) => r.sym}
          emptyTitle="No symbols"
        />
        <ErrorState message="Backend offline" onRetry={onRetry} />
        <LoadingState label="Fetching..." rows={2} />
        <ConfirmationDialog
          open
          title="Disconnect"
          message="Disconnect broker?"
          onConfirm={onConfirm}
          onCancel={onCancel}
        />
      </div>,
    );

    expect(screen.getByText('₹25,390.65')).toBeInTheDocument();
    expect(screen.getByText('UNAVAILABLE')).toBeInTheDocument();
    expect(screen.getByText('No symbols')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Retry' }));
    expect(onRetry).toHaveBeenCalledTimes(1);

    fireEvent.click(screen.getByRole('button', { name: 'Confirm' }));
    expect(onConfirm).toHaveBeenCalledTimes(1);
  });
});
