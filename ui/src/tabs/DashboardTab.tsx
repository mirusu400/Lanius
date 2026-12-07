import { useCallback, useEffect, useRef, useState } from 'react';

import { getDashboard } from '../api/client';
import type { Dashboard, DashboardHost } from '../api/types';
import { connectStream } from '../api/stream';
import { useT } from '../i18n';
import { OpenBrowserButton } from '../components/OpenBrowserButton';
import { NetworkExtensionsSettingsButton } from '../components/NetworkExtensionsSettingsButton';
import { useReportBusy } from '../components/busy';
import { DoctorPanel } from './DoctorPanel';
import {
  formatBytes,
  formatDuration,
  formatMillis,
  shortenModeError,
  STATUS_ORDER,
} from './dashboardModel';

/** Live traffic keeps arriving, so refreshes are coalesced into one call. */
const REFRESH_MS = 1000;
const TRAFFIC_SAMPLE_COUNT = 48;

export function DashboardTab({
  onOpenTab,
  onOpenHost,
  onOpenHistory,
  onOpenIntercept,
  onOpenSiteMap,
  onOpenMethod,
  onOpenSettings,
  onOpenFuzzerRun,
}: {
  onOpenTab?: (tab: string) => void;
  onOpenHost?: (host: DashboardHost) => void;
  onOpenHistory?: () => void;
  onOpenIntercept?: () => void;
  onOpenSiteMap?: () => void;
  onOpenMethod?: (method: string) => void;
  onOpenSettings?: (group: 'proxy' | 'browser' | 'project') => void;
  onOpenFuzzerRun?: (id: string) => void;
}) {
  const t = useT();
  const [data, setData] = useState<Dashboard | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [doctorOpen, setDoctorOpen] = useState(false);
  const [trafficSamples, setTrafficSamples] = useState<number[]>(
    () => Array.from({ length: TRAFFIC_SAMPLE_COUNT }, () => 0),
  );
  const pending = useRef(false);
  const latestBytes = useRef<number | null>(null);
  const sampledBytes = useRef<number | null>(null);

  const [loading, setLoading] = useState(true);
  useReportBusy('dashboard', loading);

  const refresh = useCallback(async () => {
    if (pending.current) return;
    pending.current = true;
    try {
      setData(await getDashboard());
      setError(null);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : String(cause));
    } finally {
      pending.current = false;
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  useEffect(() => {
    if (!data) return;
    latestBytes.current = data.bytes;
    if (sampledBytes.current === null) sampledBytes.current = data.bytes;
  }, [data]);

  // The API exposes a cheap cumulative byte counter. Sampling its delta keeps
  // the live graph meaningful without making the engine aggregate history on
  // every stream event.
  useEffect(() => {
    const timer = window.setInterval(() => {
      const total = latestBytes.current;
      if (total === null) return;
      const previous = sampledBytes.current ?? total;
      sampledBytes.current = total;
      const bytes = Math.max(0, total - previous);
      setTrafficSamples((samples) => [...samples.slice(1), bytes]);
    }, REFRESH_MS);
    return () => window.clearInterval(timer);
  }, []);

  useEffect(() => {
    window.addEventListener('focus', refresh);
    return () => window.removeEventListener('focus', refresh);
  }, [refresh]);

  // Recompute on traffic, but no more than once a second: a busy capture
  // would otherwise refetch on every single flow.
  useEffect(() => {
    let timer: number | undefined;
    const dispose = connectStream({
      onState: (state) => { if (state === 'open') void refresh(); },
      onEvent: () => {
        if (timer !== undefined) return;
        timer = window.setTimeout(() => {
          timer = undefined;
          void refresh();
        }, REFRESH_MS);
      },
    });
    return () => {
      if (timer !== undefined) window.clearTimeout(timer);
      dispose();
    };
  }, [refresh]);

  if (!data) return <div className="dash">
    <header className="dash-head dash-head-compact">
      <button type="button" onClick={() => setDoctorOpen((open) => !open)} aria-expanded={doctorOpen}>{t('doctor.title')}</button>
    </header>
    {error && <div className="banner error" role="alert">
      <p>{t('doctor.engineError', { message: error })}</p>
      <button type="button" onClick={() => void refresh()}>{t('common.refresh')}</button>
    </div>}
    {loading && <p className="muted">{t('doctor.checking')}</p>}
    {doctorOpen && <DoctorPanel onOpenSettings={onOpenSettings} />}
  </div>;

  const address = `${data.proxy.host}:${data.proxy.port}`;
  const totalStatus = Object.values(data.status_groups).reduce((a, b) => a + b, 0);
  const failures = (data.status_groups['4xx'] ?? 0) + (data.status_groups['5xx'] ?? 0);

  const downModes = (data.modes ?? []).filter((m) => !m.running);
  // Local capture reports itself as running while it waits for approval,
  // so an unapproved extension is a separate signal from a dead mode.
  const capture = data.local_capture;
  const captureBlocked =
    capture && !capture.approved && (data.modes ?? []).some((m) => m.spec.startsWith('local'));
  const activeFuzzerRuns = (data.fuzzer_runs ?? []).filter((run) => run.status === 'pending' || run.status === 'running');
  const captureReady = data.proxy.running && downModes.length === 0 && !captureBlocked;
  const liveTraffic = trafficSamples.at(-1) ?? 0;
  const primaryMetric = <>
    <TrafficSparkline samples={trafficSamples} />
    <span>{t('dash.requestsCaptured')}</span>
    <strong>{data.flows.toLocaleString()}</strong>
    <div className="dash-primary-meta">
      <span className="dash-meta-traffic">
        <strong>{formatBytes(data.bytes)}</strong> {t('dash.traffic').toLocaleLowerCase()}
      </span>
      <span className="dash-live-rate">
        {t('dash.liveTraffic', { rate: formatBytes(liveTraffic) })}
      </span>
      {data.pending > 0 && <span className="warn">
        {data.pending} {t('dash.pending')}
      </span>}
      {data.span_seconds > 0 && <span>
        {t('dash.captureSpan', { duration: formatDuration(data.span_seconds) })}
      </span>}
    </div>
  </>;

  return (
    <div className="dash">
      <section className={`dash-hero ${data.proxy.running ? 'is-live' : 'is-offline'}`}>
        <div className="dash-hero-glow" aria-hidden="true" />
        <div className="dash-hero-top">
          <div className="dash-hero-heading">
            <span className={`dash-kicker ${data.proxy.running ? 'live' : 'offline'}`}>
              <span className="dash-live-dot" aria-hidden="true" />
              {data.proxy.running
                ? data.flows > 0 ? t('dash.captureLive') : t('dash.captureReady')
                : t('dash.captureStopped')}
            </span>
          </div>
          <div className="dash-engine">
            <span className={data.proxy.running ? 'pill ok' : 'pill bad'}>
              {data.proxy.running
                ? t('dash.proxyRunning', { address })
                : t('dash.proxyStopped')}
            </span>
            {(data.proxy.listener_count ?? 1) > 1 && (
              <span className="pill">
                {t('dash.listenersActive', {
                  active: data.proxy.active_listeners ?? 0,
                  total: data.proxy.listener_count ?? 1,
                })}
              </span>
            )}
            {onOpenIntercept
              ? <button
                  type="button"
                  className={`pill pill-button${data.intercept_enabled ? ' warn' : ''}`}
                  onClick={onOpenIntercept}
                >
                  {data.intercept_enabled ? t('dash.interceptOn') : t('dash.interceptOff')}
                </button>
              : <span className={data.intercept_enabled ? 'pill warn' : 'pill'}>
                  {data.intercept_enabled ? t('dash.interceptOn') : t('dash.interceptOff')}
                </span>}
            {data.paused > 0 && (
              <span className="pill warn">
                {t('dash.pausedFlows', { count: String(data.paused) })}
              </span>
            )}
          </div>
        </div>

        <div className="dash-hero-body">
          {onOpenHistory
            ? <button
                type="button"
                className="dash-primary-metric dash-primary-metric-button"
                onClick={onOpenHistory}
                aria-label={t('dash.openHistory')}
              >
                {primaryMetric}
              </button>
            : <div className="dash-primary-metric">{primaryMetric}</div>}

          <div className="dash-hero-aside">
            <div className="dash-actions">
              <div className="dash-primary-action"><OpenBrowserButton /></div>
              <button
                type="button"
                className={`dash-health ${captureReady ? 'ok' : 'warn'}`}
                onClick={() => setDoctorOpen((open) => !open)}
                aria-expanded={doctorOpen}
                aria-label={t('doctor.title')}
              >
                <span className="dash-health-status" aria-hidden="true" />
                <span>
                  <strong>{t('doctor.title')}</strong>
                  <small>{captureReady ? t('dash.healthReady') : t('dash.healthAttention')}</small>
                </span>
              </button>
            </div>
          </div>
        </div>

        {totalStatus > 0 && <div className="dash-status-overview">
          <div className="dash-status-track" aria-label={t('dash.statusTitle')}>
            {STATUS_ORDER.filter((key) => data.status_groups[key]).map((key) => (
              <span
                key={key}
                className={`dash-status-segment s${key}`}
                style={{ width: `${(data.status_groups[key] / totalStatus) * 100}%` }}
                title={`${t(`dash.status${key}` as 'dash.status2xx')}: ${data.status_groups[key]}`}
              />
            ))}
          </div>
          <div className="dash-status-legend">
            {STATUS_ORDER.filter((key) => data.status_groups[key]).map((key) => (
              <span key={key} className={`s${key}`}>
                <i aria-hidden="true" />
                {key} <strong>{data.status_groups[key]}</strong>
              </span>
            ))}
          </div>
        </div>}
      </section>

      {error && <div className="banner error" role="alert">
        <p>{t('doctor.dashboardStale', { message: error })}</p>
        <button type="button" onClick={() => void refresh()}>{t('common.refresh')}</button>
      </div>}
      {doctorOpen && <DoctorPanel onOpenSettings={onOpenSettings} />}

      {activeFuzzerRuns.length > 0 && <section className="dash-panel dash-fuzzer-runs">
        <h3>{t('dash.fuzzerRuns')}</h3>
        {activeFuzzerRuns.map((run) => <button type="button" key={run.id}
          onClick={() => onOpenFuzzerRun?.(run.id)}>
          <span className="mono">{run.url}</span>
          <span>{run.completed}/{run.total}</span>
        </button>)}
      </section>}

      {(downModes.length > 0 || captureBlocked) && (
        <section className="dash-alerts">
          {captureBlocked && (
            <div className="dash-alert">
              <strong>
                {capture.detail === 'not installed' ||
                capture.supported === false
                  ? t('dash.captureUnavailable', {
                      detail: capture.detail ?? '',
                    })
                  : t('dash.captureWaiting')}
              </strong>
              {capture.supported !== false && <>
                <span>{t('dash.captureWaitingHelp')}</span>
                <NetworkExtensionsSettingsButton />
              </>}
            </div>
          )}
          {downModes.map((mode) => (
            <div className="dash-alert" key={mode.spec}>
              <strong>{t('dash.modeDown', { spec: mode.spec })}</strong>
              {mode.error && (
                <span className="mono" title={mode.error}>
                  {shortenModeError(mode.error)}
                </span>
              )}
            </div>
          ))}
        </section>
      )}

      <section className="dash-cards">
        <Card
          label={t('dash.hosts')}
          value={String(data.hosts)}
          onClick={onOpenSiteMap ?? (onOpenTab ? () => onOpenTab('Target') : undefined)}
        />
        <Card
          label={t('dash.avgDuration')}
          value={formatMillis(data.avg_duration_ms)}
          onClick={onOpenHistory}
        >
          {failures > 0 && (
            <span className="dash-note bad">
              {failures} {t('dash.failures')}
            </span>
          )}
        </Card>
        <Card
          label={t('dash.recent', {
            seconds: String(Math.round(data.recent_window_seconds)),
          })}
          value={String(data.recent_flows)}
          onClick={onOpenHistory}
        >
          {data.span_seconds > 0 && (
            <span className="dash-note">
              {t('dash.captureSpan', {
                duration: formatDuration(data.span_seconds),
              })}
            </span>
          )}
        </Card>
        <Card
          label={t('dash.projectSize')}
          value={formatBytes(data.project_bytes)}
          onClick={onOpenSettings ? () => onOpenSettings('project') : undefined}
        />
      </section>

      {data.flows === 0 ? (
        <section className="dash-empty">
          <div className="dash-empty-copy">
            <span className="dash-empty-mark" aria-hidden="true">01</span>
            <div>
              <h3>{t('dash.empty')}</h3>
              <p>{t('dash.emptyHelp', { address })}</p>
            </div>
          </div>
          <ol className="dash-onboarding">
            <li><span>01</span><strong>{t('dash.startBrowser')}</strong></li>
            <li><span>02</span><strong>{t('dash.startTraffic')}</strong></li>
            <li><span>03</span><strong>{t('dash.startInspect')}</strong></li>
          </ol>
        </section>
      ) : (
        <section className="dash-grid">
            <Panel title={t('dash.statusTitle')}>
              {totalStatus === 0 ? (
                <p className="dash-sub">{t('dash.noStatus')}</p>
              ) : (
                <ul className="dash-bars">
                  {STATUS_ORDER.filter((k) => data.status_groups[k]).map((key) => {
                    const count = data.status_groups[key];
                    return (
                      <li key={key}>
                        <span className="dash-bar-label">
                          {t(`dash.status${key}` as 'dash.status2xx')}
                        </span>
                        <span className="dash-bar-track">
                          <span
                            className={`dash-bar s${key}`}
                            style={{ width: `${(count / totalStatus) * 100}%` }}
                          />
                        </span>
                        <span className="dash-bar-value">{count}</span>
                      </li>
                    );
                  })}
                </ul>
              )}
            </Panel>

            <Panel title={t('dash.methodsTitle')}>
              <ul className="dash-chips">
                {data.methods.map((m) => (
                  <li key={m.method}>
                    <button
                      type="button"
                      className="dash-chip"
                      aria-label={`${m.method} ${m.count}`}
                      onClick={() => onOpenMethod?.(m.method)}
                    >
                      <span className="dash-chip-name">{m.method}</span>
                      <span className="dash-chip-count">{m.count}</span>
                    </button>
                  </li>
                ))}
              </ul>
            </Panel>

            <Panel title={t('dash.hostsTitle')} wide>
              <table className="dash-table">
                <tbody>
                  {data.top_hosts.map((h) => (
                    <tr
                      key={h.host}
                      onClick={() => {
                        if (onOpenHost) onOpenHost(h);
                        else onOpenTab?.('Target');
                      }}
                      className={onOpenHost || onOpenTab ? 'clickable' : undefined}
                    >
                      <td className="dash-host">{h.host}</td>
                      <td className="dash-num">{h.flows}</td>
                      <td className="dash-num dim">{formatBytes(h.bytes)}</td>
                      <td className="dash-num">
                        {h.errors > 0 && (
                          <span className="bad">
                            {t('dash.errorsShort', { count: String(h.errors) })}
                          </span>
                        )}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </Panel>
        </section>
      )}
    </div>
  );
}

function TrafficSparkline({ samples }: { samples: number[] }) {
  const width = 100;
  const height = 32;
  const baseline = height - 1;
  const max = Math.max(1, ...samples);
  const points = samples.map((value, index) => {
    const x = samples.length <= 1 ? 0 : (index / (samples.length - 1)) * width;
    const y = baseline - (value / max) * (height - 4);
    return [x, y] as const;
  });
  const polyline = points.map(([x, y]) => `${x.toFixed(2)},${y.toFixed(2)}`).join(' ');
  const area = points.length === 0
    ? ''
    : `M 0 ${baseline} L ${points.map(([x, y]) => `${x.toFixed(2)} ${y.toFixed(2)}`).join(' L ')} L ${width} ${baseline} Z`;

  return <svg
    className="dash-traffic-chart"
    viewBox={`0 0 ${width} ${height}`}
    preserveAspectRatio="none"
    aria-hidden="true"
    focusable="false"
  >
    <path className="dash-traffic-area" d={area} />
    <polyline className="dash-traffic-line" points={polyline} />
  </svg>;
}

function Card({
  label,
  value,
  children,
  onClick,
}: {
  label: string;
  value: string;
  children?: React.ReactNode;
  onClick?: () => void;
}) {
  const content = (
    <>
      <span className="dash-card-label">{label}</span>
      <strong className="dash-card-value">{value}</strong>
      {children}
    </>
  );
  return onClick
    ? <button type="button" className="dash-card dash-card-button" onClick={onClick}>{content}</button>
    : <div className="dash-card">{content}</div>;
}

function Panel({
  title,
  children,
  wide = false,
}: {
  title: string;
  children: React.ReactNode;
  wide?: boolean;
}) {
  return (
    <section className={wide ? 'dash-panel wide' : 'dash-panel'}>
      <h3>{title}</h3>
      {children}
    </section>
  );
}
