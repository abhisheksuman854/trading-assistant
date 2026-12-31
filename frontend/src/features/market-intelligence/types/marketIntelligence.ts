import type { WorkspaceMode } from '../../../stores/useWorkspaceStore';
import type { DataFreshness } from '../../../types';

export type ResolvedWorkspaceSource = 'LIVE_MARKET' | 'HISTORICAL_EOD' | 'UNAVAILABLE';

export interface WorkspaceResolution {
  readonly requestedMode: WorkspaceMode;
  readonly activeSource: ResolvedWorkspaceSource;
  readonly liveReady: boolean;
  readonly historicalAvailable: boolean;
  readonly reason: string;
}

export type ArchiveSourceId = 'candidate_34' | 'candidate_32' | 'candidate_30' | 'original_10';

export const ARCHIVE_SOURCE_OPTIONS: readonly { readonly value: ArchiveSourceId; readonly label: string }[] = [
  { value: 'candidate_34', label: 'Candidate 34 (Extended NSE EOD)' },
  { value: 'candidate_32', label: 'Candidate 32' },
  { value: 'candidate_30', label: 'Candidate 30' },
  { value: 'original_10', label: 'Original 10' },
];

export type ExtendedFreshnessState =
  | DataFreshness
  | 'DELAYED'
  | 'INSUFFICIENT_HISTORY';
