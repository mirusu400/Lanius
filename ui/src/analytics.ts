/** Anonymous usage metering. Raw activity never leaves this module. */

import {
  flushAnalyticsEvents,
  getAnalyticsStatus,
  recordAnalyticsFeature,
  recordAnalyticsUsage,
  startAnalytics,
  type AnalyticsStatus,
} from './api/client';
import type { FlowSummary } from './api/types';
import { LOCKDOWN_CHANGED } from './lockdownEvents';

export const ANALYTICS_CHANGED = 'lanius:analytics-changed';

const TICK_MS = 15_000;
const REPORT_MS = 60_000;
const FLUSH_MS = 15 * 60_000;
const UI_IDLE_MS = 5 * 60_000;
const PROXY_ACTIVE_MS = 60_000;
const MAX_TICK_SECONDS = 30;
const POSTHOG_CAPTURE_HOST = 'eu.i.posthog.com';
const POSTHOG_CAPTURE_PATH = '/i/v1/analytics/events';

type ProxyActivityFlow = Pick<FlowSummary, 'scheme' | 'method' | 'host' | 'path'>;

let installed = false;
let enabled = false;
let projectReady = false;
let lastTick = performance.now();
let lastInteraction = Date.now();
let proxyActiveUntil = 0;
let openSeconds = 0;
let uiSeconds = 0;
let proxySeconds = 0;
let operations: Promise<void> = Promise.resolve();
const reportedFeatures = new Set<string>();

function schedule(work: () => Promise<void>): Promise<void> {
  operations = operations.then(work, work).catch(() => undefined);
  return operations;
}

function resetCounters() {
  openSeconds = 0;
  uiSeconds = 0;
  proxySeconds = 0;
  lastTick = performance.now();
}

function applyStatus(status: AnalyticsStatus) {
  const wasEnabled = enabled;
  enabled = status.available && status.enabled && !status.suspended;
  if (!enabled) {
    resetCounters();
  } else if (!wasEnabled) {
    lastInteraction = Date.now();
    lastTick = performance.now();
  }
}

function tick() {
  const now = performance.now();
  const seconds = Math.max(0, Math.min((now - lastTick) / 1000, MAX_TICK_SECONDS));
  lastTick = now;
  if (!enabled || !projectReady) return;
  openSeconds += seconds;
  if (document.hasFocus() && Date.now() - lastInteraction <= UI_IDLE_MS) uiSeconds += seconds;
  if (Date.now() <= proxyActiveUntil) proxySeconds += seconds;
}

async function report(): Promise<void> {
  tick();
  // Keep every native command inside its validation bound. If local IPC was
  // unavailable for several minutes, the remainder is delivered next time.
  const appOpenSeconds = Math.min(Math.floor(openSeconds), 300);
  const uiActiveSeconds = Math.min(Math.floor(uiSeconds), 300);
  const proxyActiveSeconds = Math.min(Math.floor(proxySeconds), 300);
  openSeconds -= appOpenSeconds;
  uiSeconds -= uiActiveSeconds;
  proxySeconds -= proxyActiveSeconds;
  if (!enabled || !projectReady || appOpenSeconds + uiActiveSeconds + proxyActiveSeconds === 0) return;
  try {
    await recordAnalyticsUsage(appOpenSeconds, uiActiveSeconds, proxyActiveSeconds);
  } catch {
    // Local IPC failed. Keep the counters for the next report without ever
    // writing captured content or an error string into analytics.
    openSeconds += appOpenSeconds;
    uiSeconds += uiActiveSeconds;
    proxySeconds += proxyActiveSeconds;
  }
}

async function startForProject(): Promise<void> {
  if (!enabled || !projectReady) return;
  try {
    applyStatus(await startAnalytics());
    if (enabled) await recordFeatureUsed('dashboard');
  } catch {
    // Analytics cannot make the application unavailable.
  }
}

/** Install once before React mounts. Development/browser builds are no-ops. */
export function installAnalytics() {
  if (installed) return;
  installed = true;
  const interacted = () => { lastInteraction = Date.now(); };
  document.addEventListener('pointerdown', interacted, true);
  document.addEventListener('keydown', interacted, true);
  document.addEventListener('wheel', interacted, true);
  document.addEventListener('touchstart', interacted, true);
  window.addEventListener('focus', interacted);
  window.addEventListener(LOCKDOWN_CHANGED, () => {
    void schedule(async () => {
      const status = await getAnalyticsStatus();
      applyStatus(status);
      if (status.suspended) await flushAnalyticsEvents();
      else if (enabled && projectReady) await startForProject();
    });
  });
  window.setInterval(tick, TICK_MS);
  window.setInterval(() => { void schedule(report); }, REPORT_MS);
  window.setInterval(() => {
    void schedule(async () => {
      await report();
      if (enabled && projectReady) await flushAnalyticsEvents();
    });
  }, FLUSH_MS);
  void getAnalyticsStatus().then((status) => {
    applyStatus(status);
    if (enabled && projectReady) void schedule(startForProject);
  }).catch(() => undefined);
}

/** Called once the engine has loaded a project and can answer Lockdown checks. */
export function analyticsProjectReady() {
  projectReady = true;
  // The first status read happens before the project engine exists and must
  // fail closed. Refresh now that the engine can confirm Lockdown state.
  void schedule(async () => {
    try {
      applyStatus(await getAnalyticsStatus());
      await startForProject();
    } catch {
      resetCounters();
    }
  });
}

export function analyticsProjectClosed() {
  projectReady = false;
  resetCounters();
}

/** Keep Lanius's own analytics delivery out of the user-traffic estimate. */
export function isLaniusAnalyticsDelivery(flow: ProxyActivityFlow): boolean {
  return flow.scheme?.toLowerCase() === 'https'
    && flow.method?.toUpperCase() === 'POST'
    && flow.host?.toLowerCase() === POSTHOG_CAPTURE_HOST
    && flow.path === POSTHOG_CAPTURE_PATH;
}

/** One user request extends a traffic-activity bucket; no request data is retained. */
export function recordProxyActivity(flow: ProxyActivityFlow) {
  if (isLaniusAnalyticsDelivery(flow)) return;
  if (enabled && projectReady) proxyActiveUntil = Date.now() + PROXY_ACTIVE_MS;
}

/** Feature adoption is counted at most once per feature per app session. */
export async function recordFeatureUsed(feature: string): Promise<void> {
  if (!enabled || !projectReady || reportedFeatures.has(feature)) return;
  reportedFeatures.add(feature);
  try {
    await recordAnalyticsFeature(feature);
  } catch {
    reportedFeatures.delete(feature);
  }
}

/** Settings calls this after the native preference has been committed. */
export function analyticsPreferenceChanged(status: AnalyticsStatus) {
  applyStatus(status);
  window.dispatchEvent(new CustomEvent(ANALYTICS_CHANGED, { detail: status }));
  if (enabled && projectReady) void schedule(startForProject);
}

/** Save the final partial period and attempt one guarded send before exit. */
export function flushAnalytics(): Promise<void> {
  return schedule(async () => {
    await report();
    if (enabled && projectReady) await flushAnalyticsEvents();
  });
}
