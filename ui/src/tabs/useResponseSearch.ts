import { useEffect, useMemo, useRef, useState } from 'react';

import { searchResponses, type ResponseSearch, type ResponseSearchItem } from '../api/client';
import type { RunResult } from '../api/types';

const BATCH = 200;
const TYPING_PAUSE_MS = 300;

/** Search the stored responses of a run, following it while it is live.
 *
 * Works in batches and only asks for results it has not seen, so new ones
 * do not search the whole run again.
 */
export function useResponseSearch(
  runId: string | null,
  results: readonly RunResult[],
  search: ResponseSearch,
  onError: (error: unknown) => void,
): { active: boolean; found: ReadonlyMap<string, ResponseSearchItem> } {
  const { find, match_case, after, before } = search;
  const active = runId !== null && Boolean(find || after);
  const key = active ? JSON.stringify([runId, find, match_case, after, before]) : '';
  const [state, setState] = useState<{ key: string; found: ReadonlyMap<string, ResponseSearchItem> }>(
    { key: '', found: new Map() },
  );
  const resultsRef = useRef(results);
  const onErrorRef = useRef(onError);
  const wakeRef = useRef<(() => void) | null>(null);

  useEffect(() => {
    resultsRef.current = results;
    onErrorRef.current = onError;
    wakeRef.current?.();
  }, [results, onError]);

  useEffect(() => {
    if (!key) return;
    let live = true;
    let busy = false;
    const found = new Map<string, ResponseSearchItem>();
    const run = async () => {
      if (busy) return;
      busy = true;
      try {
        while (live) {
          const ids: string[] = [];
          for (const { flow_id: id } of resultsRef.current) {
            if (id && !found.has(id)) ids.push(id);
            if (ids.length === BATCH) break;
          }
          if (!ids.length) break;
          const { items } = await searchResponses(ids, { find, match_case, after, before });
          if (!live) return;
          // Every id is settled, so the loop always moves on.
          for (const id of ids) found.set(id, { flow_id: id, count: null, value: null });
          for (const item of items) found.set(item.flow_id, item);
          setState({ key, found: new Map(found) });
        }
      } catch (error) {
        // Stop here instead of asking again for every new result.
        if (live) onErrorRef.current(error);
        live = false;
      } finally {
        busy = false;
      }
    };
    const timer = window.setTimeout(() => {
      wakeRef.current = () => void run();
      void run();
    }, TYPING_PAUSE_MS);
    return () => {
      live = false;
      window.clearTimeout(timer);
      wakeRef.current = null;
    };
  }, [key, find, match_case, after, before]);

  // What was found for another text must not be shown under this one.
  const found = useMemo(
    () => (state.key === key ? state.found : new Map<string, ResponseSearchItem>()),
    [state, key],
  );
  return { active, found };
}
