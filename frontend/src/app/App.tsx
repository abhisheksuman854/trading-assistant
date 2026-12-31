export function App() {
  return (
    <main style={{ fontFamily: 'system-ui, sans-serif', padding: '1.5rem', maxWidth: '52rem', margin: '0 auto' }}>
      <header style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '1rem' }}>
        <div>
          <h1 style={{ margin: 0, fontSize: '1.25rem' }}>TradeLens AI</h1>
          <p style={{ margin: '0.25rem 0 0', fontSize: '0.875rem', opacity: 0.8 }}>
            Modern React + TypeScript + Vite Foundation (Chunk 1)
          </p>
        </div>
        <span style={{ fontSize: '0.75rem', padding: '0.25rem 0.5rem', border: '1px solid currentColor', borderRadius: '0.375rem' }}>
          Order Execution: DISABLED (Read-Only)
        </span>
      </header>
      <section aria-label="Migration Foundation Status" style={{ padding: '1rem', border: '1px solid rgba(148, 163, 184, 0.35)', borderRadius: '0.5rem' }}>
        <p style={{ margin: 0, fontSize: '0.875rem' }}>
          Incremental frontend foundation is active alongside the existing legacy dashboard (<code>frontend/index.html</code>).
          No broker authentication, symbol subscriptions, or market-data polling are initiated by this shell.
        </p>
      </section>
    </main>
  );
}
