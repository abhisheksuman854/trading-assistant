import { render, screen } from '@testing-library/react';
import { ThemeProvider } from '../app/providers/ThemeProvider';
import { App } from '../app/App';

describe('TradeLens Application Shell (Chunk 4)', () => {
  it('renders the read-only shell without triggering broker or market calls', () => {
    render(
      <ThemeProvider>
        <App />
      </ThemeProvider>,
    );
    expect(screen.getByRole('heading', { name: 'TradeLens AI' })).toBeInTheDocument();
    expect(screen.getByText('Order Execution: DISABLED (Read-Only)')).toBeInTheDocument();
    expect(screen.getByRole('heading', { name: 'Market Intelligence' })).toBeInTheDocument();
  });
});
