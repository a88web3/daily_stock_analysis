export type ProviderCapabilityStatus = 'ok' | 'partial' | 'unconfigured' | 'unavailable' | 'unknown';

export type DatasetQualityStatus =
  | 'ok'
  | 'degraded'
  | 'partial'
  | 'unconfigured'
  | 'unavailable'
  | 'unknown'
  | 'stale';

export type ProviderBreakerHealth = {
  state: 'closed' | 'open' | 'half_open' | string;
  failures: number;
  cooldownRemainingSeconds: number;
  cooldownActive: boolean;
};

export type DataProviderCapability = {
  name: string;
  label: string;
  enabled: boolean;
  configured: boolean;
  status: ProviderCapabilityStatus;
  priority?: number | null;
  markets: string[];
  datasets: string[];
  datasetMarkets: Record<string, string[]>;
  warnings: string[];
  lastError?: string | null;
  cooldown?: boolean | null;
  health?: ProviderBreakerHealth | null;
  upstreams?: string[];
};

export type DataDatasetQuality = {
  dataset: string;
  status: DatasetQualityStatus;
  source?: string | null;
  stale?: boolean | null;
  lastSuccess?: string | null;
  lastError?: string | null;
  fallbackFrom: string[];
  coverage?: Record<string, unknown> | null;
  warnings: string[];
};

export type DataPriorityView = {
  scenario: string;
  providers: string[];
  source: string;
  warnings: string[];
};

export type DataUpstreamView = {
  key: string;
  label: string;
  providers: string[];
  states: Record<string, string>;
  sharedFailureActive: boolean;
  degradedProviders: string[];
  note: string;
};

export type DataCapabilityOverview = {
  asOf: string;
  providers: DataProviderCapability[];
  datasets: DataDatasetQuality[];
  priorities: DataPriorityView[];
  warnings: string[];
  upstreams: DataUpstreamView[];
};
