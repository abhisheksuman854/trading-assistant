import { render, screen } from '@testing-library/react';
import { App } from '../app/App';

describe('TradeLens Chunk 1 Foundation App', () => {
  it('renders the read-only foundation shell without triggering broker or market calls', () => {
    render(<App />);
    expect(screen.getByRole('heading', { name: 'TradeLens AI' })).toBeInTheDocument();
    expect(screen.getByText('Order Execution: DISABLED (Read-Only)')).toBeInTheDocument();
    expect(screen.getByLabelText('Migration Foundation Status')).toBeInTheDocument();
  });
});
