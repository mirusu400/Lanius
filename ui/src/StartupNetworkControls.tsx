import { useEffect, useState } from 'react';
import { UndoableInput } from './components/UndoableText';
import { useT } from './i18n';
import { getStartupNetwork, setStartupNetwork, type StartupNetworkSettings, type StartupNetworkState } from './projects';
import { isLoopback } from './tabs/settings/BindAddressField';

type Draft = { host: string; port: string } | null;

export function StartupNetworkControls({ busy, setBusy }: {
  busy: boolean;
  setBusy: (busy: boolean) => void;
}) {
  const t = useT();
  const [network, setNetwork] = useState<StartupNetworkState | null>(null);
  const [draft, setDraft] = useState<Draft>(null);
  const [remoteDraft, setRemoteDraft] = useState<Draft>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    void getStartupNetwork().then(
      (next) => { if (!cancelled) setNetwork(next); },
      (reason: unknown) => { if (!cancelled) setError(reason instanceof Error ? reason.message : String(reason)); },
    );
    return () => { cancelled = true; };
  }, []);

  if (!network) {
    return error ? <p className="banner error">{error}</p> : null;
  }

  const proxy = network.proxy ?? network.default_proxy;
  const host = draft?.host ?? proxy.host;
  const port = draft?.port ?? String(proxy.port);
  const alreadyApplied = network.proxy !== null && host.trim() === proxy.host && port === String(proxy.port);

  const mcpOff = network.disable_mcp || network.mcp_forced_off;
  const remoteHost = remoteDraft?.host ?? network.mcp_remote?.host ?? '';
  const remotePort = remoteDraft?.port ?? String(network.mcp_remote?.port ?? network.default_mcp_remote_port);
  const remoteApplied = network.mcp_remote !== null
    && remoteHost.trim() === network.mcp_remote.host
    && remotePort === String(network.mcp_remote.port);

  const save = async (change: Partial<StartupNetworkSettings>) => {
    setBusy(true);
    setError(null);
    try {
      setNetwork(await setStartupNetwork({
        proxy: network.proxy,
        disable_mcp: network.disable_mcp,
        mcp_auth: network.mcp_auth,
        mcp_remote: network.mcp_remote,
        ...change,
      }));
      if ('proxy' in change) setDraft(null);
      if ('mcp_remote' in change) setRemoteDraft(null);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : String(reason));
    } finally {
      setBusy(false);
    }
  };

  const validPort = (value: string): number | null => {
    const number = Number(value);
    return Number.isInteger(number) && number >= 1 && number <= 65535 ? number : null;
  };

  const applyProxy = () => {
    const number = validPort(port);
    if (number === null) {
      setError(t('mcp.portInvalid'));
      return;
    }
    void save({ proxy: { host: host.trim(), port: number } });
  };

  const applyRemote = () => {
    const number = validPort(remotePort);
    if (number === null) {
      setError(t('mcp.portInvalid'));
      return;
    }
    void save({ mcp_remote: { host: remoteHost.trim(), port: number } });
  };

  return (
    <div className="project-picker-startup-network">
      <p className="muted">{t('startup.proxyHelp')}</p>
      <div className="project-picker-port">
        <label htmlFor="startup-proxy-host">{t('startup.proxyHost')}</label>
        <UndoableInput
          className="project-picker-proxy-host"
          id="startup-proxy-host"
          value={host}
          spellCheck={false}
          autoCapitalize="none"
          disabled={busy}
          onValueChange={(host) => setDraft({ host, port })}
        />
        <label htmlFor="startup-proxy-port">{t('startup.proxyPort')}</label>
        <UndoableInput
          id="startup-proxy-port"
          type="number"
          min="1"
          max="65535"
          value={port}
          disabled={busy}
          onValueChange={(port) => setDraft({ host, port })}
        />
        <button type="button" disabled={busy || alreadyApplied || !host.trim()} onClick={applyProxy}>
          {t('startup.proxyApply')}
        </button>
        {network.proxy && (
          <button type="button" disabled={busy} onClick={() => void save({ proxy: null })}>
            {t('startup.proxyReset')}
          </button>
        )}
      </div>
      <label className="project-picker-lockdown">
        <input
          type="checkbox"
          checked={mcpOff}
          disabled={busy || network.mcp_forced_off}
          onChange={(event) => void save({ disable_mcp: event.target.checked })}
        />{' '}
        {t('startup.disableMcp')}
      </label>
      {network.mcp_forced_off && <p className="muted">{t('startup.mcpForcedOff')}</p>}

      <label className="project-picker-startup-mcp-auth">
        <input
          type="checkbox"
          checked={network.mcp_auth}
          disabled={busy || mcpOff}
          onChange={(event) => void save({ mcp_auth: event.target.checked })}
        />{' '}
        {t('startup.mcpAuth')}
      </label>
      <p className="muted">{t('startup.mcpAuthHelp')}</p>

      <p className="muted">{t('startup.mcpRemoteHelp')}</p>
      <div className="project-picker-port">
        <label htmlFor="startup-mcp-remote-host">{t('startup.mcpRemoteHost')}</label>
        <UndoableInput
          className="project-picker-proxy-host"
          id="startup-mcp-remote-host"
          value={remoteHost}
          placeholder={t('startup.mcpRemoteHostPlaceholder')}
          spellCheck={false}
          autoCapitalize="none"
          disabled={busy || mcpOff}
          onValueChange={(host) => setRemoteDraft({ host, port: remotePort })}
        />
        <label htmlFor="startup-mcp-remote-port">{t('startup.mcpRemotePort')}</label>
        <UndoableInput
          id="startup-mcp-remote-port"
          type="number"
          min="1"
          max="65535"
          value={remotePort}
          disabled={busy || mcpOff}
          onValueChange={(port) => setRemoteDraft({ host: remoteHost, port })}
        />
        <button
          type="button"
          disabled={busy || mcpOff || remoteApplied || !remoteHost.trim()}
          onClick={applyRemote}
        >
          {t('startup.mcpRemoteApply')}
        </button>
        {network.mcp_remote && (
          <button type="button" disabled={busy} onClick={() => void save({ mcp_remote: null })}>
            {t('startup.mcpRemoteReset')}
          </button>
        )}
      </div>
      {remoteHost.trim() && !isLoopback(remoteHost.trim()) && (
        <p className="banner warn">{t('startup.mcpRemoteExposed')}</p>
      )}
      {error && <p className="banner error" role="alert">{error}</p>}
    </div>
  );
}
