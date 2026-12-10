import { trackEvent } from './tracker.js';

/**
 * ConvertOS Resumable Chunked Download Manager
 * Uses HTTP Byte-Range requests (Range: bytes=start-end -> 206 Partial Content)
 * so downloads can be paused mid-stream and resumed from the exact byte offset.
 */

export class ResumableDownloadManager {
  constructor({ onChange, onComplete, getSlowMode }) {
    this.onChange = onChange || (() => {});
    this.onComplete = onComplete || (() => {});
    this.getSlowMode = getSlowMode || (() => false);
    this.tasks = new Map();
  }

  getTask(key) {
    return this.tasks.get(key) || null;
  }

  hasActive() {
    for (const t of this.tasks.values()) {
      if (t.status === 'downloading') return true;
    }
    return false;
  }

  hasPaused() {
    for (const t of this.tasks.values()) {
      if (t.status === 'paused') return true;
    }
    return false;
  }

  computeChunkSize(totalBytes) {
    // Target ~18-24 chunks for responsive Pause/Resume on both small KB photos and large MB exports
    if (totalBytes <= 16384) return Math.max(1, totalBytes);
    const ideal = Math.ceil(totalBytes / 20);
    const minChunk = 4096;
    const maxChunk = 512 * 1024;
    return Math.min(maxChunk, Math.max(minChunk, ideal));
  }

  start(key, { url, filename, mimeType = 'application/octet-stream', totalBytes = 0, expectedSha256 = '' }) {
    const existing = this.tasks.get(key);
    if (existing && existing.status === 'paused' && existing.url === url) {
      this.resume(key);
      return existing;
    }
    if (existing && existing.status === 'downloading' && existing.url === url) {
      return existing;
    }

    // Cancel any previous task under the same key
    if (existing) {
      this.cancel(key);
    }

    const task = {
      key,
      url,
      filename,
      mimeType,
      totalBytes,
      bytesDownloaded: 0,
      chunkSize: 0,
      totalChunks: 1,
      completedChunks: 0,
      chunks: [],
      expectedSha256: expectedSha256 || '',
      downloadedSha256: '',
      integrityMatch: null,
      speedBps: 0,
      status: 'downloading', // downloading | paused | completed | error
      paused: false,
      cancelled: false,
      error: null,
      abortController: null,
    };

    this.tasks.set(key, task);
    this.onChange(task);
    this._run(task);
    return task;
  }

  pause(key) {
    const task = this.tasks.get(key);
    if (!task || task.status !== 'downloading') return;
    task.paused = true;
    task.status = 'paused';
    task.speedBps = 0;
    if (task.abortController) {
      task.abortController.abort();
      task.abortController = null;
    }
    trackEvent('download_pause', { section: 'portal', operation: 'pause_download' });
    this.onChange(task);
  }

  resume(key) {
    const task = this.tasks.get(key);
    if (!task) return;
    if (task.status !== 'paused' && task.status !== 'error') return;
    task.paused = false;
    task.error = null;
    task.status = 'downloading';
    trackEvent('download_resume', { section: 'portal', operation: 'resume_download' });
    this.onChange(task);
    this._run(task);
  }

  pauseAll() {
    for (const [key, task] of this.tasks.entries()) {
      if (task.status === 'downloading') {
        this.pause(key);
      }
    }
  }

  resumeAll() {
    for (const [key, task] of this.tasks.entries()) {
      if (task.status === 'paused' || task.status === 'error') {
        this.resume(key);
      }
    }
  }

  cancel(key) {
    const task = this.tasks.get(key);
    if (!task) return;
    task.cancelled = true;
    task.paused = true;
    if (task.abortController) {
      task.abortController.abort();
      task.abortController = null;
    }
    this.tasks.delete(key);
  }

  async _run(task) {
    try {
      // 1. Discover exact byte size via HEAD if not already known
      if (!task.totalBytes || task.totalBytes <= 0) {
        const controller = new AbortController();
        task.abortController = controller;
        const headRes = await fetch(task.url, { method: 'HEAD', signal: controller.signal });
        if (!headRes.ok) throw new Error('File unavailable for download.');
        const len = Number(headRes.headers.get('Content-Length') || '0');
        if (len <= 0) throw new Error('Could not determine file size.');
        task.totalBytes = len;
      }

      if (!task.chunkSize) {
        task.chunkSize = this.computeChunkSize(task.totalBytes);
        task.totalChunks = Math.max(1, Math.ceil(task.totalBytes / task.chunkSize));
      }

      // 2. Fetch remaining byte ranges sequentially starting from exact bytesDownloaded offset
      while (task.bytesDownloaded < task.totalBytes) {
        if (task.paused || task.cancelled) return;

        const start = task.bytesDownloaded;
        const end = Math.min(task.totalBytes - 1, start + task.chunkSize - 1);

        const controller = new AbortController();
        task.abortController = controller;
        const t0 = performance.now();

        const res = await fetch(task.url, {
          method: 'GET',
          headers: { Range: `bytes=${start}-${end}` },
          signal: controller.signal,
        });

        if (res.status !== 206 && res.status !== 200) {
          throw new Error(`Download interrupted (HTTP ${res.status}).`);
        }

        const buf = new Uint8Array(await res.arrayBuffer());
        if (task.paused || task.cancelled) return;

        if (res.status === 200) {
          // Fallback if server ignored Range and returned the complete payload
          task.chunks = [buf];
          task.bytesDownloaded = buf.byteLength;
          task.completedChunks = task.totalChunks;
        } else {
          task.chunks.push(buf);
          task.bytesDownloaded += buf.byteLength;
          task.completedChunks = Math.min(
            task.totalChunks,
            Math.ceil(task.bytesDownloaded / task.chunkSize)
          );
        }

        const elapsedSec = Math.max(0.004, (performance.now() - t0) / 1000);
        const instantSpeed = buf.byteLength / elapsedSec;
        task.speedBps = task.speedBps ? task.speedBps * 0.65 + instantSpeed * 0.35 : instantSpeed;
        this.onChange(task);

        // Optional pacing so local Pause/Resume testing is clearly visible & responsive
        if (this.getSlowMode() && task.bytesDownloaded < task.totalBytes) {
          await new Promise((resolve) => {
            const timer = setTimeout(resolve, 85);
            controller.signal.addEventListener(
              'abort',
              () => {
                clearTimeout(timer);
                resolve();
              },
              { once: true }
            );
          });
        }
      }

      if (task.paused || task.cancelled) return;

      // 3. Assemble chunks into final Blob, verify SHA-256 integrity, & trigger browser file save
      const blob = new Blob(task.chunks, { type: task.mimeType });
      if (task.expectedSha256 && window.crypto?.subtle) {
        const ab = await blob.arrayBuffer();
        const digest = await window.crypto.subtle.digest('SHA-256', ab);
        const actualSha = Array.from(new Uint8Array(digest))
          .map((b) => b.toString(16).padStart(2, '0'))
          .join('');
        task.downloadedSha256 = actualSha;
        task.integrityMatch = actualSha === task.expectedSha256;
        if (!task.integrityMatch) {
          throw new Error('Download integrity mismatch — click Resume to re-fetch verified bytes.');
        }
      }
      const blobUrl = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = blobUrl;
      a.download = task.filename;
      document.body.appendChild(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(blobUrl), 8000);

      task.status = 'completed';
      task.speedBps = 0;
      task.abortController = null;
      this.onChange(task);
      this.onComplete(task);
    } catch (err) {
      if (err && err.name === 'AbortError') {
        if (!task.cancelled) {
          task.status = 'paused';
          task.speedBps = 0;
          this.onChange(task);
        }
      } else if (!task.cancelled) {
        task.status = 'error';
        task.error = err instanceof Error ? err.message : 'Download failed.';
        task.speedBps = 0;
        this.onChange(task);
      }
    } finally {
      task.abortController = null;
    }
  }
}
