import { useEffect, useState } from 'react';
import {
  MORE_TOOLS_NAV_ITEMS,
  PRIMARY_NAV_SECTIONS,
  type NavItem,
} from '../../app/config/navigation';
import { useWorkspaceStore } from '../../stores/useWorkspaceStore';
import { cn } from '../../utils/cn';

function NavButton({
  item,
  active,
  onSelect,
}: {
  readonly item: NavItem;
  readonly active: boolean;
  readonly onSelect: (item: NavItem) => void;
}) {
  return (
    <button
      type="button"
      aria-current={active ? 'page' : undefined}
      onClick={() => onSelect(item)}
      className={cn(
        'w-full rounded-lg px-2.5 py-1.5 text-left text-xs font-medium transition-colors',
        active
          ? 'border border-brand/40 bg-brand/15 font-semibold text-text-primary'
          : 'border border-transparent text-text-secondary hover:bg-surface-hover hover:text-text-primary',
      )}
    >
      {item.label}
    </button>
  );
}

export function Sidebar() {
  const activeTab = useWorkspaceStore((s) => s.activeTab);
  const sidebarOpen = useWorkspaceStore((s) => s.sidebarOpen);
  const setActiveTab = useWorkspaceStore((s) => s.setActiveTab);
  const setSidebarOpen = useWorkspaceStore((s) => s.setSidebarOpen);
  const [moreOpen, setMoreOpen] = useState(true);

  useEffect(() => {
    if (!sidebarOpen) return undefined;
    const onKey = (ev: KeyboardEvent) => {
      if (ev.key === 'Escape') setSidebarOpen(false);
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [sidebarOpen, setSidebarOpen]);

  const handleSelect = (item: NavItem) => {
    setActiveTab(item.id, item.workspace);
    setSidebarOpen(false);
  };

  const navContent = (
    <nav aria-label="Workspaces" className="space-y-4">
      {PRIMARY_NAV_SECTIONS.map((sec) => (
        <div key={sec.title} className="space-y-1">
          <div className="px-2 text-[10px] font-bold uppercase tracking-wider text-text-muted">
            {sec.title}
          </div>
          {sec.items.map((item) => (
            <NavButton
              key={item.id}
              item={item}
              active={activeTab === item.id}
              onSelect={handleSelect}
            />
          ))}
        </div>
      ))}

      <div className="space-y-1 border-t border-border pt-3">
        <button
          type="button"
          aria-expanded={moreOpen}
          onClick={() => setMoreOpen((v) => !v)}
          className="flex w-full items-center justify-between px-2 text-[10px] font-bold uppercase tracking-wider text-text-muted hover:text-text-primary"
        >
          <span>More Tools ({MORE_TOOLS_NAV_ITEMS.length})</span>
          <span>{moreOpen ? '▾' : '▸'}</span>
        </button>
        {moreOpen &&
          MORE_TOOLS_NAV_ITEMS.map((item) => (
            <NavButton
              key={item.id}
              item={item}
              active={activeTab === item.id}
              onSelect={handleSelect}
            />
          ))}
      </div>
    </nav>
  );

  return (
    <>
      <aside className="hidden w-64 shrink-0 lg:block">
        <div className="sticky top-16 rounded-xl border border-border bg-surface p-3">
          {navContent}
        </div>
      </aside>

      {sidebarOpen && (
        <div
          className="fixed inset-0 z-40 flex bg-black/60 lg:hidden"
          role="presentation"
          onClick={(ev) => {
            if (ev.target === ev.currentTarget) setSidebarOpen(false);
          }}
        >
          <aside
            aria-label="Mobile navigation"
            className="h-full w-72 overflow-y-auto border-r border-border bg-surface p-4 shadow-xl"
          >
            <div className="mb-3 flex items-center justify-between">
              <span className="text-xs font-bold uppercase tracking-wider text-text-secondary">
                Workspaces
              </span>
              <button
                type="button"
                aria-label="Close navigation menu"
                onClick={() => setSidebarOpen(false)}
                className="rounded px-2 py-0.5 text-xs text-text-secondary hover:bg-surface-hover"
              >
                Close
              </button>
            </div>
            {navContent}
          </aside>
        </div>
      )}
    </>
  );
}
