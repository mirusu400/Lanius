/** Pure helpers for the proxy history table (unit tested). */

import type { FlowFilters, FlowSummary } from '../api/types';

interface FilterableFlow {
  host: string | null;
  method: string | null;
  path: string | null;
  query?: string | null;
  status_code?: number | null;
  bookmarked?: boolean;
  annotation_color?: FlowSummary['annotation_color'];
  source?: string;
  request_number?: number | null;
}

export const MAX_FLOWS = 5000;

/** Insert or replace a flow, keeping newest-first order and bounding memory. */
export function mergeFlow(
  flows: FlowSummary[],
  incoming: FlowSummary,
  maxFlows = MAX_FLOWS,
): FlowSummary[] {
  const index = flows.findIndex((f) => f.id === incoming.id);
  if (index >= 0) {
    const next = flows.slice();
    next[index] = { ...next[index], ...incoming };
    return next;
  }
  return [incoming, ...flows].slice(0, maxFlows);
}

/** `#123` in the history search box means request number 123. */
export function requestNumberSearch(search: string | undefined): number | null {
  const match = /^\s*#\s*(\d{1,15})\s*$/.exec(search ?? '');
  return match ? Number(match[1]) : null;
}

/** The text to highlight for a search; a request-number search has none. */
export function searchHighlight(search: string | undefined): string {
  return requestNumberSearch(search) === null ? search ?? '' : '';
}

export function matchesFilters(
  flow: FilterableFlow,
  filters: FlowFilters,
): boolean {
  if (filters.host && !(flow.host ?? '').toLowerCase().includes(filters.host.toLowerCase())) return false;
  if (filters.bookmarkedOnly && !flow.bookmarked) return false;
  if (filters.annotationColor && flow.annotation_color !== filters.annotationColor) return false;
  if (filters.excludeSources?.some((source) => source === flow.source)) return false;
  if (filters.method && flow.method !== filters.method.toUpperCase()) {
    return false;
  }
  if (
    filters.statusCode !== undefined &&
    !Number.isNaN(filters.statusCode) &&
    flow.status_code !== filters.statusCode
  ) {
    return false;
  }
  if (filters.methods?.length && !filters.methods.some((method) => method.toUpperCase() === flow.method)) return false;
  if (filters.statusClasses?.length && !filters.statusClasses.includes(Math.floor((flow.status_code ?? 0) / 100))) return false;
  const filename = (flow.path ?? '').split('/').pop() ?? '';
  const extension = filename.includes('.') ? filename.split('.').pop()?.toLowerCase() : undefined;
  if (filters.extensions?.length && !filters.extensions.some((ext) => ext.toLowerCase().replace(/^\./, '') === extension)) return false;
  if (filters.excludeExtensions?.some((ext) => ext.toLowerCase().replace(/^\./, '') === extension)) return false;
  const requestNumber = requestNumberSearch(filters.search);
  if (requestNumber !== null) {
    if (flow.request_number !== requestNumber) return false;
  } else if (filters.search) {
    const needle = filters.search.toLowerCase();
    const haystack =
      `${flow.host ?? ''}${flow.path ?? ''}${flow.query ?? ''}`.toLowerCase();
    if (!haystack.includes(needle)) return false;
  }
  return true;
}

export function statusClass(status: number | null): string {
  if (status === null) return 'status-pending';
  if (status < 200) return 'status-1xx';
  if (status < 300) return 'status-2xx';
  if (status < 400) return 'status-3xx';
  if (status < 500) return 'status-4xx';
  return 'status-5xx';
}

export function formatUrl(flow: FlowSummary): string {
  const port =
    (flow.scheme === 'https' && flow.port === 443) ||
    (flow.scheme === 'http' && flow.port === 80)
      ? ''
      : `:${flow.port ?? ''}`;
  const query = flow.query ? `?${flow.query}` : '';
  return `${flow.scheme}://${flow.host}${port}${flow.path ?? ''}${query}`;
}

const historyTimeFormat = new Intl.DateTimeFormat('en-GB', {
  hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false,
});

export function formatTime(ts: number | null): string {
  if (!ts) return '';
  return historyTimeFormat.format(new Date(ts * 1000));
}

export function formatBytes(size: number): string {
  if (size < 1024) return `${size} B`;
  if (size < 1024 * 1024) return `${(size / 1024).toFixed(1)} KB`;
  return `${(size / 1024 / 1024).toFixed(1)} MB`;
}

export function formatDuration(ms: number | null): string {
  if (ms === null) return '';
  return ms < 1000 ? `${Math.round(ms)} ms` : `${(ms / 1000).toFixed(2)} s`;
}
