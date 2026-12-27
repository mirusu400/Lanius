/** Menu contents for a captured flow.
 *
 * Kept out of the components so the actions a user gets on right-click
 * can be tested without rendering a table.
 */

import type { MenuItem } from '../components/ContextMenu';
import type { FlowSummary, HistoryColor } from '../api/types';
import type { Translator } from '../i18n';
import { MAX_HAR_SELECTION } from '../api/client';
import { requestMenuItems } from '../components/requestMenu';
import type { ScopeKind, ScopeTarget } from '../components/requestScope';

export interface FlowMenuActions {
  sendToReplay: (flow: FlowSummary) => void;
  sendToFuzzer: (flow: FlowSummary) => void;
  addScopeRule: (flow: FlowSummary, kind: ScopeKind, target: ScopeTarget) => void;
  copy: (text: string) => void;
  /** Optional so a menu without deletion still renders. */
  deleteFlow?: (flow: FlowSummary) => void;
  exportHar?: (flow: FlowSummary) => void;
  toggleBookmark?: (flow: FlowSummary) => void;
  setColor?: (flow: FlowSummary, color: HistoryColor | null) => void;
}

/** The full URL as it was requested. */
export function flowUrl(flow: FlowSummary): string {
  const scheme = flow.scheme || 'http';
  const port = flow.port;
  // Leave the default port off, the way a browser would show it.
  const omitPort =
    port == null ||
    (scheme === 'https' && port === 443) ||
    (scheme === 'http' && port === 80);
  const host = omitPort ? flow.host : `${flow.host}:${port}`;
  const query = flow.query ? `?${flow.query}` : '';
  return `${scheme}://${host}${flow.path ?? ''}${query}`;
}

export function flowMenuItems(
  flow: FlowSummary,
  t: Translator,
  actions: FlowMenuActions,
  /** The copy-as submenu, built from the formats the engine offers.
   * Optional so the menu still renders where codegen is unavailable. */
  copyAs?: MenuItem,
  pluginActions?: MenuItem,
): MenuItem[] {
  return requestMenuItems(t, {
    url: flowUrl(flow),
    sendToReplay: () => actions.sendToReplay(flow),
    sendToFuzzer: () => actions.sendToFuzzer(flow),
    addScopeRule: (kind, target) => actions.addScopeRule(flow, kind, target),
    copyUrl: actions.copy,
    copyAs,
    pluginActions,
    before: [
      ...(actions.toggleBookmark ? [{
        label: t(flow.bookmarked ? 'history.removeBookmark' : 'history.addBookmark'),
        onSelect: () => actions.toggleBookmark?.(flow),
      }] : []),
      ...(actions.setColor ? [{
        label: t('history.highlight'),
        items: ([
          { label: t('history.noColor'), onSelect: () => actions.setColor?.(flow, null) },
          ...(['red', 'orange', 'yellow', 'green', 'blue', 'purple'] as HistoryColor[]).map((color) => ({
            label: `${flow.annotation_color === color ? '✓ ' : ''}${t(`history.color.${color}`)}`,
            onSelect: () => actions.setColor?.(flow, color),
          })),
        ]),
      }] : []),
    ],
    // Last, separated and marked: a capture is mostly noise and removing
    // it is what keeps the database from growing without bound, but it
    // is also the one item here that cannot be undone.
    after: [
      ...(actions.exportHar ? [{
        label: t('menu.exportHar'),
        separator: true,
        onSelect: () => actions.exportHar?.(flow),
      }] : []),
      ...(actions.deleteFlow ? [
          {
            label: t('menu.deleteFlow'),
            separator: true,
            danger: true,
            onSelect: () => actions.deleteFlow?.(flow),
          },
        ] : []),
    ],
  });
}

export interface FlowsMenuActions {
  sendToReplay: (flows: FlowSummary[]) => void;
  copy: (text: string) => void;
  setBookmarked: (flows: FlowSummary[], bookmarked: boolean) => void;
  setColor: (flows: FlowSummary[], color: HistoryColor | null) => void;
  exportHar: (flows: FlowSummary[]) => void;
  deleteFlows: (flows: FlowSummary[]) => void;
}

/** Menu contents for several selected flows.
 *
 * Only actions that mean the same thing for each row. Fuzzer takes one
 * template and Copy as builds one request, so those stay single-row.
 */
export function flowsMenuItems(
  flows: FlowSummary[],
  t: Translator,
  actions: FlowsMenuActions,
): MenuItem[] {
  const count = String(flows.length);
  const unmarked = flows.filter((flow) => !flow.bookmarked);
  const marked = flows.filter((flow) => flow.bookmarked);
  return [
    { label: t('history.selectedCount', { count }), disabled: true },
    {
      label: t('history.sendSelectedToReplay', { count }),
      separator: true,
      onSelect: () => actions.sendToReplay(flows),
    },
    ...(unmarked.length ? [{
      label: t('history.bookmarkSelected', { count: String(unmarked.length) }),
      separator: true,
      onSelect: () => actions.setBookmarked(unmarked, true),
    }] : []),
    ...(marked.length ? [{
      label: t('history.unbookmarkSelected', { count: String(marked.length) }),
      separator: !unmarked.length,
      onSelect: () => actions.setBookmarked(marked, false),
    }] : []),
    {
      label: t('history.highlight'),
      items: [
        { label: t('history.noColor'), onSelect: () => actions.setColor(flows, null) },
        ...(['red', 'orange', 'yellow', 'green', 'blue', 'purple'] as HistoryColor[]).map((color) => ({
          label: t(`history.color.${color}`),
          onSelect: () => actions.setColor(flows, color),
        })),
      ],
    },
    {
      label: t('history.copySelectedUrls', { count }),
      separator: true,
      onSelect: () => actions.copy(flows.map(flowUrl).join('\n')),
    },
    {
      label: t('history.exportSelectedHar', { count }),
      disabled: flows.length > MAX_HAR_SELECTION,
      onSelect: () => actions.exportHar(flows),
    },
    {
      label: t('history.deleteSelected', { count }),
      separator: true,
      danger: true,
      onSelect: () => actions.deleteFlows(flows),
    },
  ];
}
