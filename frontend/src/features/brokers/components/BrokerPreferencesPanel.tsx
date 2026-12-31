import { Badge, Card, Select } from '../../../components/ui';
import type { BrokersStatusResponse } from '../../../types';
import { PREFERRED_PURPOSES } from '../utils/brokerPresentation';

export interface BrokerPreferencesPanelProps {
  readonly payload: BrokersStatusResponse;
  readonly onPreferenceChange: (purpose: string, providerId: string | null) => void;
}

export function BrokerPreferencesPanel({ payload, onPreferenceChange }: BrokerPreferencesPanelProps) {
  const eligibility = payload.preference_eligibility ?? {};

  return (
    <Card subtle className="space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h3 className="text-sm font-bold text-text-primary">Preferred Provider by Capability</h3>
          <p className="text-xs text-text-secondary">
            Select preferred brokers independently for Live Quotes, Historical Candles, Portfolio Holdings, and Open Positions.
          </p>
        </div>
        <Badge variant="neutral">Verified Capabilities Only</Badge>
      </div>

      <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-4">
        {PREFERRED_PURPOSES.map(({ key, label }) => {
          const selected = payload.preferences?.[key] ?? '';
          const purposeElig = (eligibility[key] ?? {}) as Record<
            string,
            { usable?: boolean; capability_state?: string; connection_state?: string }
          >;
          const usableCount = payload.providers.filter((p) => purposeElig[p.provider_id]?.usable).length;

          return (
            <div key={key} className="space-y-2 rounded-lg border border-border bg-surface p-3">
              <div className="flex items-center justify-between gap-2">
                <label htmlFor={`prefSelect-${key}`} className="text-xs font-semibold text-text-primary">
                  {label}
                </label>
                <Badge variant={usableCount > 0 ? 'success' : 'neutral'}>
                  {usableCount > 0 ? `${usableCount} usable` : 'None usable'}
                </Badge>
              </div>
              <Select
                id={`prefSelect-${key}`}
                value={selected}
                onChange={(ev) => onPreferenceChange(key, ev.target.value || null)}
                className="w-full font-mono"
              >
                <option value="">None selected</option>
                {payload.providers.map((p) => {
                  const entry = purposeElig[p.provider_id];
                  const usable = entry?.usable === true;
                  const suffix = usable
                    ? 'USABLE'
                    : (entry?.capability_state ?? p.capabilities?.[key] ?? p.connection_state);
                  return (
                    <option key={p.provider_id} value={p.provider_id} disabled={!usable && selected !== p.provider_id}>
                      {p.display_name} ({suffix})
                    </option>
                  );
                })}
              </Select>
            </div>
          );
        })}
      </div>
    </Card>
  );
}
