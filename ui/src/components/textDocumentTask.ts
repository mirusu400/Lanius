import { prepareTextDocument, type TextDocumentResult, type TextDocumentTask } from './textDocumentModel';

interface Job {
  task: TextDocumentTask;
  signal: AbortSignal;
  resolve: (result: TextDocumentResult) => void;
  reject: (error: unknown) => void;
}

const aborted = () => new DOMException('Aborted', 'AbortError');

/** One long-lived worker runs tasks in order. Starting a worker costs more
 * than a typical search, and typing in a find box starts one per keystroke. */
class TextDocumentWorker {
  private worker: Worker | null = null;
  private running: Job | null = null;
  private queue: Job[] = [];

  run({ task, signal, resolve, reject }: Job): void {
    const abort = () => {
      if (this.running === job) {
        // A cancelled viewer must stop CPU work as well as ignore stale
        // results, so the busy worker is discarded.
        this.worker?.terminate();
        this.worker = null;
        this.running = null;
        this.next();
      } else {
        this.queue = this.queue.filter((queued) => queued !== job);
      }
      reject(aborted());
    };
    const job: Job = {
      task,
      signal,
      resolve: (result) => { signal.removeEventListener('abort', abort); resolve(result); },
      reject: (error) => { signal.removeEventListener('abort', abort); reject(error); },
    };
    signal.addEventListener('abort', abort, { once: true });
    this.queue.push(job);
    this.next();
  }

  dispose(): void {
    for (const job of [...(this.running ? [this.running] : []), ...this.queue]) job.reject(aborted());
    this.worker?.terminate();
    this.worker = null;
    this.running = null;
    this.queue = [];
  }

  private next(): void {
    if (this.running || !this.queue.length) return;
    const job = this.queue.shift()!;
    this.running = job;
    try {
      const worker = this.worker ??= this.start();
      worker.postMessage(job.task);
    } catch (error) {
      this.running = null;
      this.worker = null;
      job.reject(error);
      this.next();
    }
  }

  private start(): Worker {
    const worker = new Worker(new URL('./textDocument.worker.ts', import.meta.url), { type: 'module' });
    worker.onmessage = (event: MessageEvent<TextDocumentResult>) => {
      const job = this.running;
      this.running = null;
      job?.resolve(event.data);
      this.next();
    };
    worker.onerror = (event) => {
      event.preventDefault();
      const job = this.running;
      worker.terminate();
      if (this.worker === worker) this.worker = null;
      this.running = null;
      job?.reject(new Error(event.message || 'Text preparation failed'));
      this.next();
    };
    return worker;
  }
}

let shared: TextDocumentWorker | null = null;

export function runTextDocumentTask(task: TextDocumentTask, signal: AbortSignal): Promise<TextDocumentResult> {
  return new Promise((resolve, reject) => {
    if (signal.aborted) { reject(aborted()); return; }
    // Worker-less test/embedded environments still yield before preparing.
    if (typeof Worker === 'undefined') {
      const timer = setTimeout(() => {
        signal.removeEventListener('abort', abort);
        try { resolve(prepareTextDocument(task)); } catch (error) { reject(error); }
      }, 0);
      const abort = () => { clearTimeout(timer); reject(aborted()); };
      signal.addEventListener('abort', abort, { once: true });
      return;
    }
    (shared ??= new TextDocumentWorker()).run({ task, signal, resolve, reject });
  });
}

/** Stop the shared worker; the next task starts a fresh one. */
export function disposeTextDocumentWorker(): void {
  shared?.dispose();
  shared = null;
}
