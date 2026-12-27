import { useCallback } from 'react';
import { useT } from '../i18n';
import { copyTextToClipboard, notifyClipboardError, readClipboardText } from '../clipboard';
import { parseCurlCommand } from '../curlImport';
import { decodeSharedRequest, encodeSharedRequest, type SharedRequest } from '../requestShare';
import { addTab } from '../tabs/replayStore';
import { emptyTab } from '../tabs/replayModel';
import { useToast } from './Toast';

/** "GET /path" from the request line, the way captured tabs are named. */
function requestLineTitle(text: string): string | null {
  const [method, target] = text.split(/\r?\n/, 1)[0].trim().split(/\s+/);
  return method && target ? `${method} ${target}` : null;
}

/** Export a request to the clipboard, or import one into a new Replay tab.
 *
 * Shared by Replay, HTTP history and Intercept so the line one of them
 * copies is the line the others read. An import always opens a new Replay
 * tab: a held request or a draft is never replaced by the clipboard.
 */
export function useRequestShare() {
  const t = useT();
  const { showToast } = useToast();

  const exportRequest = useCallback((request: SharedRequest) => {
    copyTextToClipboard(encodeSharedRequest(request), t('replay.exported'));
  }, [t]);

  const importRequest = useCallback(async () => {
    let clipboard: string;
    try {
      clipboard = await readClipboardText();
    } catch (err) {
      notifyClipboardError(err);
      return;
    }
    const curl = parseCurlCommand(clipboard);
    if (curl && 'unsupported' in curl) {
      showToast({
        id: 'replay-import',
        message: t('replay.importCurlUnsupported', { option: curl.unsupported }),
        tone: 'error',
      });
      return;
    }
    const shared = curl?.request ?? decodeSharedRequest(clipboard);
    if (!shared) {
      showToast({ id: 'replay-import', message: t('replay.importInvalid'), tone: 'error' });
      return;
    }
    addTab({
      ...emptyTab(),
      url: shared.url,
      text: shared.text,
      bodyHex: shared.bodyHex,
      httpMode: shared.httpMode,
      title: shared.title ?? requestLineTitle(shared.text) ?? t('replay.importedTitle'),
    });
    showToast({ id: 'replay-import', message: t('replay.imported'), category: 'replay' });
  }, [showToast, t]);

  return { exportRequest, importRequest };
}
