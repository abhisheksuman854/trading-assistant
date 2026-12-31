import { useThemeContext } from '../../app/providers/ThemeProvider';
import { useUserPreferencesStore } from '../../stores/useUserPreferencesStore';
import { useWorkspaceStore } from '../../stores/useWorkspaceStore';
import { Badge, Button, Tabs } from '../ui';

export function Header() {
  const { theme, toggleTheme } = useThemeContext();
  const uxMode = useUserPreferencesStore((s) => s.uxMode);
  const setUxMode = useUserPreferencesStore((s) => s.setUxMode);
  const sidebarOpen = useWorkspaceStore((s) => s.sidebarOpen);
  const setSidebarOpen = useWorkspaceStore((s) => s.setSidebarOpen);

  return (
    <header className="sticky top-0 z-30 border-b border-border bg-surface/95 backdrop-blur">
      <div className="mx-auto flex max-w-[1440px] flex-wrap items-center justify-between gap-3 px-4 py-3">
        <div className="flex items-center gap-3">
          <Button
            variant="secondary"
            size="sm"
            className="lg:hidden"
            aria-label="Toggle navigation menu"
            aria-expanded={sidebarOpen}
            onClick={() => setSidebarOpen(!sidebarOpen)}
          >
            Menu
          </Button>
          <div>
            <div className="flex flex-wrap items-center gap-2">
              <h1 className="text-sm font-bold text-text-primary">TradeLens AI</h1>
              <Badge variant="neutral">Order Execution: DISABLED (Read-Only)</Badge>
            </div>
            <p className="text-[11px] text-text-secondary">
              Indian Market Research &amp; Decision Support
            </p>
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <Tabs
            ariaLabel="Experience Mode"
            activeId={uxMode}
            onChange={setUxMode}
            items={[
              { id: 'beginner', label: 'Beginner' },
              { id: 'advanced', label: 'Advanced' },
            ]}
          />
          <Button variant="secondary" size="sm" onClick={toggleTheme}>
            {theme === 'dark' ? 'Light Mode' : 'Dark Mode'}
          </Button>
          <a
            href="http://127.0.0.1:8080/"
            target="_blank"
            rel="noreferrer"
            className="inline-flex items-center rounded-md border border-border-strong bg-surface-subtle px-2.5 py-1 text-xs font-semibold text-text-primary hover:bg-surface-hover"
          >
            Legacy UI
          </a>
        </div>
      </div>
    </header>
  );
}
