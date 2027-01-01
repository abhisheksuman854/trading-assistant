import type { ReactNode } from 'react';
import { ErrorBoundary } from './ErrorBoundary';
import { GlobalMarketHeader } from './GlobalMarketHeader';
import { Header } from './Header';
import { NotificationBar } from './NotificationBar';
import { Sidebar } from './Sidebar';

export function AppLayout({ children }: { readonly children: ReactNode }) {
  return (
    <div className="min-h-screen bg-canvas text-text-primary">
      <div className="sticky top-0 z-30">
        <Header />
        <GlobalMarketHeader />
      </div>
      <div className="mx-auto flex max-w-[1440px] gap-5 px-4 py-5">
        <Sidebar />
        <main className="min-w-0 flex-1 space-y-4">
          <NotificationBar />
          <ErrorBoundary>{children}</ErrorBoundary>
        </main>
      </div>
    </div>
  );
}
