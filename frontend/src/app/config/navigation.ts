import type { TabId, WorkspaceId } from '../../types';

export interface NavItem {
  readonly id: TabId;
  readonly label: string;
  readonly workspace: WorkspaceId;
  readonly group: 'primary' | 'more';
  readonly sectionTitle?: string;
}

export const PRIMARY_NAV_SECTIONS: readonly {
  readonly title: string;
  readonly items: readonly NavItem[];
}[] = [
  {
    title: '1. Market Overview',
    items: [{ id: 'intelligence', label: 'Market Intelligence', workspace: 'overview', group: 'primary' }],
  },
  {
    title: '2. Watchlist & EOD',
    items: [
      { id: 'personal-watchlist', label: 'My Personal Watchlist', workspace: 'screener', group: 'primary' },
      { id: 'watchlist', label: 'Public NSE EOD Research', workspace: 'screener', group: 'primary' },
    ],
  },
  {
    title: '3. Charts & Scanner',
    items: [
      { id: 'charts', label: 'Multi-Timeframe Chart Study', workspace: 'analysis', group: 'primary' },
      { id: 'scanner', label: 'NSE Opportunity Scanner', workspace: 'opportunities', group: 'primary' },
    ],
  },
  {
    title: '4. Brokers & System',
    items: [
      { id: 'brokers', label: 'Broker Connections', workspace: 'health', group: 'primary' },
      { id: 'setup', label: 'Setup & Remote Access', workspace: 'health', group: 'primary' },
    ],
  },
];

export const MORE_TOOLS_NAV_ITEMS: readonly NavItem[] = [
  { id: 'shortlist', label: 'Top Shortlisted Trades', workspace: 'opportunities', group: 'more' },
  { id: 'vetoed', label: 'Vetoed Gatekeeper', workspace: 'opportunities', group: 'more' },
  { id: 'options', label: 'F&O Option Strike Selector', workspace: 'analysis', group: 'more' },
  { id: 'verifier', label: 'Tip Sanity Verifier', workspace: 'analysis', group: 'more' },
  { id: 'research', label: 'NIFTY Historical Research', workspace: 'research', group: 'more' },
  { id: 'fundamentals', label: 'Fundamental Health & DCF', workspace: 'research', group: 'more' },
  { id: 'positions', label: 'Position Exit & Trailing Monitor', workspace: 'research', group: 'more' },
  { id: 'ledger', label: 'Capital & P&L Ledger', workspace: 'research', group: 'more' },
];

export const ALL_NAV_ITEMS: readonly NavItem[] = [
  ...PRIMARY_NAV_SECTIONS.flatMap((s) => s.items),
  ...MORE_TOOLS_NAV_ITEMS,
];
