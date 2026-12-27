/** Shared history and Intercept queue filter.
 *
 * A capture is mostly images, scripts and stylesheets, and the requests
 * worth looking at are a handful somewhere in the middle. One host, one
 * method and one status code was not enough to find them.
 *
 * Applied on close rather than as each box is ticked: building a filter
 * takes several clicks, and reloading the table after every one is both
 * slow and disorienting.
 */

import { useEffect, useState } from 'react';

import type { FlowFilters, FlowTool, HistoryColor } from '../api/types';
import { Dialog } from './Dialog';
import { useT, type TranslationKey } from '../i18n';
import { UndoableInput } from './UndoableText';

/** The methods worth a checkbox. Anything else is still reachable
 *  through the search box. */
const METHODS = ['GET', 'POST', 'PUT', 'PATCH', 'DELETE', 'HEAD', 'OPTIONS'];

/** By class, because 2xx is the useful unit rather than 200 against 201. */
const STATUS_CLASSES = [2, 3, 4, 5];
const TOOLS: [FlowTool, TranslationKey][] = [
  ['replay', 'filter.hideReplay'],
  ['fuzzer', 'filter.hideFuzzer'],
  ['import', 'filter.hideImport'],
];
const HISTORY_COLORS: HistoryColor[] = ['red', 'orange', 'yellow', 'green', 'blue', 'purple'];

/** Request formats commonly inspected in history. */
const INCLUDE_EXTENSIONS = ['php', 'aspx', 'json', 'asp', 'html', 'htm', 'js', 'jsp', 'xml'];

/** Static assets commonly muted in history. */
const EXCLUDE_EXTENSIONS = [
  'png',
  'jpg',
  'jpeg',
  'gif',
  'webp',
  'svg',
  'ico',
  'css',
  'js',
  'woff',
  'woff2',
];

function toggle<T extends string>(list: T[], value: T): T[] {
  return list.includes(value)
    ? list.filter((v) => v !== value)
    : [...list, value];
}

/** Extensions as typed: trimmed, dot optional, blanks dropped. */
function parseExtensions(text: string): string[] {
  return text
    .split(',')
    .map((e) => e.trim().replace(/^\./, ''))
    .filter(Boolean);
}

/** The ones that have a checkbox. */
function commonOf(extensions: string[] | undefined): string[] {
  return (extensions ?? []).filter((e) => INCLUDE_EXTENSIONS.includes(e));
}

/** The ones with no checkbox, for the free-text box. */
function otherOf(extensions: string[] | undefined): string {
  return (extensions ?? [])
    .filter((e) => !INCLUDE_EXTENSIONS.includes(e))
    .join(', ');
}

export function FilterDialog({
  open,
  filters,
  onClose,
  onApply,
  title,
}: {
  open: boolean;
  filters: FlowFilters;
  onClose: () => void;
  onApply: (filters: FlowFilters) => void;
  title?: string;
}) {
  const t = useT();
  // Edited locally so a half-built filter is not applied on the way.
  const [draft, setDraft] = useState<FlowFilters>(filters);
  // The ticked boxes and the typed text are kept apart and merged on
  // the way out. Merged state cannot tell them apart, so typing ".js"
  // on the way to ".json" ticked the js box and left it ticked.
  const [ticked, setTicked] = useState(() => commonOf(filters.extensions));
  const [otherText, setOtherText] = useState(() => otherOf(filters.extensions));

  useEffect(() => {
    if (open) {
      setDraft(filters);
      setTicked(commonOf(filters.extensions));
      setOtherText(otherOf(filters.extensions));
    }
  }, [open, filters]);

  const methods = draft.methods ?? [];
  const methodOptions = [...METHODS, ...methods.filter((method) => !METHODS.includes(method))];
  const classes = draft.statusClasses ?? [];
  const setInclude = (boxes: string[], text: string) => {
    setTicked(boxes);
    setOtherText(text);
    set({ extensions: [...boxes, ...parseExtensions(text)] });
  };
  const exclude = draft.excludeExtensions ?? [];
  const excludeSources = draft.excludeSources ?? [];

  const set = (patch: Partial<FlowFilters>) =>
    setDraft((current) => ({ ...current, ...patch }));

  return (
    <Dialog
      open={open}
      title={title ?? t('filter.title')}
      onClose={onClose}
      className="filter-dialog"
      footer={
        <>
          <button
            type="button"
            onClick={() => {
              // Keeps the free-text search: it is typed in the bar and
              // clearing it from in here would be a surprise.
              setDraft({ search: draft.search });
              setTicked([]);
              setOtherText('');
            }}
          >
            {t('filter.reset')}
          </button>
          <span className="spacer" />
          <button type="button" onClick={onClose}>
            {t('common.cancel')}
          </button>
          <button
            type="button"
            className="send"
            onClick={() => {
              onApply(draft);
              onClose();
            }}
          >
            {t('filter.apply')}
          </button>
        </>
      }
    >
      <div className="filter-grid">
        <section>
          <h5>{t('history.marks')}</h5>
          <label className="filter-toggle">
            <input type="checkbox" checked={draft.bookmarkedOnly ?? false}
              onChange={(event) => set({ bookmarkedOnly: event.target.checked })} />
            {t('history.bookmarkedOnly')}
          </label>
          <label className="filter-toggle">
            {t('history.highlight')}
            <select value={draft.annotationColor ?? ''}
              onChange={(event) => set({ annotationColor: (event.target.value || undefined) as HistoryColor | undefined })}>
              <option value="">{t('history.anyColor')}</option>
              {HISTORY_COLORS.map((color) => <option key={color} value={color}>{t(`history.color.${color}`)}</option>)}
            </select>
          </label>
        </section>
        <section>
          <h5>{t('filter.tools')}</h5>
          {TOOLS.map(([tool, label]) => (
            <label className="filter-toggle" key={tool}>
              <input type="checkbox" checked={excludeSources.includes(tool)}
                onChange={() => set({ excludeSources: toggle(excludeSources, tool) })} />
              {t(label)}
            </label>
          ))}
        </section>
        <section>
          <h5>{t('filter.methods')}</h5>
          <div className="filter-checks">
            {methodOptions.map((method) => (
              <label key={method}>
                <input
                  type="checkbox"
                  checked={methods.includes(method)}
                  onChange={() => set({ methods: toggle(methods, method) })}
                />
                {method}
              </label>
            ))}
          </div>
          {/* Nothing ticked means everything, which is less surprising
              than an empty table. */}
          <p className="muted">{t('filter.allWhenEmpty')}</p>
        </section>

        <section>
          <h5>{t('filter.status')}</h5>
          <div className="filter-checks">
            {STATUS_CLASSES.map((cls) => (
              <label key={cls}>
                <input
                  type="checkbox"
                  checked={classes.includes(cls)}
                  onChange={() =>
                    set({
                      statusClasses: classes.includes(cls)
                        ? classes.filter((c) => c !== cls)
                        : [...classes, cls],
                    })
                  }
                />
                {cls}xx
              </label>
            ))}
          </div>
          <p className="muted">{t('filter.statusHelp')}</p>
        </section>

        <section>
          <h5>{t('filter.host')}</h5>
          <UndoableInput
            aria-label={t('filter.host')}
            placeholder={t('filter.hostPlaceholder')}
            value={draft.host ?? ''}
            onValueChange={(value) => set({ host: value || undefined })}
          />
          <label className="filter-toggle">
            <input
              type="checkbox"
              checked={draft.inScopeOnly ?? false}
              onChange={(event) => set({ inScopeOnly: event.target.checked })}
            />
            {t('filter.inScopeOnly')}
          </label>
        </section>

        <section>
          <h5>{t('filter.showOnly')}</h5>
          <div className="filter-checks">
            {INCLUDE_EXTENSIONS.map((ext) => (
              <label key={ext}>
                <input
                  type="checkbox"
                  checked={ticked.includes(ext)}
                  onChange={() => setInclude(toggle(ticked, ext), otherText)}
                />
                {ext}
              </label>
            ))}
          </div>
          {/* The text is kept as typed. Deriving it back from the parsed
              list ate the separator: "php," parses to ["php"], which
              renders as "php", so the comma vanished as it was typed. */}
          <UndoableInput
            aria-label={t('filter.showOnlyOther')}
            placeholder={t('filter.extensionsPlaceholder')}
            value={otherText}
            onValueChange={(value) => setInclude(ticked, value)}
          />
        </section>

        <section>
          <h5>{t('filter.hide')}</h5>
          <div className="filter-checks">
            {EXCLUDE_EXTENSIONS.map((ext) => (
              <label key={ext}>
                <input
                  type="checkbox"
                  checked={exclude.includes(ext)}
                  onChange={() =>
                    set({ excludeExtensions: toggle(exclude, ext) })
                  }
                />
                {ext}
              </label>
            ))}
          </div>
          <button
            type="button"
            className="link-button"
            onClick={() => set({ excludeExtensions: [...EXCLUDE_EXTENSIONS] })}
          >
            {t('filter.hideAllStatic')}
          </button>
        </section>
      </div>
    </Dialog>
  );
}

/** How many filters are active, for the button that opens this. */
export function countActive(filters: FlowFilters): number {
  return (
    (filters.methods?.length ? 1 : 0) +
    (filters.statusClasses?.length ? 1 : 0) +
    (filters.extensions?.length ? 1 : 0) +
    (filters.excludeExtensions?.length ? 1 : 0) +
    (filters.host ? 1 : 0) +
    (filters.inScopeOnly ? 1 : 0)
    + (filters.excludeSources?.length ? 1 : 0)
    + (filters.bookmarkedOnly ? 1 : 0)
    + (filters.annotationColor ? 1 : 0)
  );
}
