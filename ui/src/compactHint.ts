/** Whether the open project has enough free pages to be worth compacting.
 *
 * Kept outside React for the same reason as the update check: the title
 * bar shows a pill on every tab, and the Settings screen that owns the
 * button shows the detail. The engine decides what "enough" means, so the
 * pill and the Settings numbers never disagree.
 *
 * Free pages come from deleting or trimming requests, and from migrations
 * that rebuild tables. They sit in the file until a compaction, so the
 * answer only changes after a project open, a cleanup, or a migration.
 */

import { useEffect, useState } from 'react';

import { getCompactHint, type CompactHint } from './api/client';

const DISMISSED_KEY = 'lanius.compact.dismissedBytes';
/** A dismissed hint returns once the free space has grown this much. */
const RETURN_GROWTH = 1.5;

export interface CompactHintState {
  hint: CompactHint | null;
  /** True when the pill should show: recommended and not dismissed. */
  visible: boolean;
}

let state: CompactHintState = { hint: null, visible: false };
const listeners = new Set<(value: CompactHintState) => void>();

function dismissedBytes(): number {
  try {
    const stored = Number(window.sessionStorage?.getItem(DISMISSED_KEY));
    return Number.isFinite(stored) && stored > 0 ? stored : 0;
  } catch {
    return 0;
  }
}

function set(hint: CompactHint | null): void {
  const dismissed = dismissedBytes();
  const visible = hint?.recommended === true
    && (dismissed === 0 || hint.reclaimable_bytes >= dismissed * RETURN_GROWTH);
  state = { hint, visible };
  for (const listener of listeners) listener(state);
}

export function getCompactHintState(): CompactHintState {
  return state;
}

export function subscribeCompactHint(listener: (value: CompactHintState) => void): () => void {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

/** Ask the engine again. Offline or a closed project simply hides the pill. */
export async function refreshCompactHint(): Promise<CompactHintState> {
  try {
    set(await getCompactHint());
  } catch {
    set(null);
  }
  return state;
}

/** Hide the pill for this session, until the free space grows further. */
export function dismissCompactHint(): void {
  try {
    window.sessionStorage.setItem(DISMISSED_KEY, String(state.hint?.reclaimable_bytes ?? 0));
  } catch {
    // Storage the browser refuses: the pill stays until the next refresh.
  }
  set(state.hint);
}

export function resetCompactHint(): void {
  try {
    window.sessionStorage?.removeItem(DISMISSED_KEY);
  } catch {
    // Nothing stored, nothing to forget.
  }
  state = { hint: null, visible: false };
  for (const listener of listeners) listener(state);
}

export function useCompactHint(): CompactHintState {
  const [value, setValue] = useState<CompactHintState>(getCompactHintState);
  useEffect(() => subscribeCompactHint(setValue), []);
  return value;
}
