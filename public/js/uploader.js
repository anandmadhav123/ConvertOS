/**
 * ConvertOS Asynchronous Chunked Resumable Uploader
 * Supports concurrent uploads, exact chunk-level Pause & Resume via AbortController,
 * server status reconciliation, and optional localhost pacing for testing pause/resume.
 */

import { trackEvent } from './tracker.js';

export const MAX_UPLOAD_BYTES = 50 * 1024 * 1024; // 50 MB max per image

export function formatBytes(bytes) {
  if (!Number.isFinite(bytes) || bytes <= 0) return '0 B';
  const units = ['B', 'KB', 'MB', 'GB'];
  const idx = Math.min(units.length - 1, Math.floor(Math.log(bytes) / Math.log(1024)));
  const val = bytes / Math.pow(1024, idx);
  return `${val >= 100 ? val.toFixed(0) : val >= 10 ? val.toFixed(1) : val.toFixed(2)} ${units[idx]}`;
}

export class ResumableUploadManager {
  constructor({ maxConcurrent = 3, onChange, onUploaded, getSlowMode }) {
    this.maxConcurrent = maxConcurrent;
    this.onChange = onChange;
    this.onUploaded = onUploaded;
    this.getSlowMode = getSlowMode || (() => false);
    this.activeCount = 0;
    this.items = [];
  }

  setItemsRef(items) {
    this.items = items;
  }

  computeChunkSize(fileSize) {
    // Split files into ~24-50 chunks (48 KB .. 1 MB) for smooth Pause & Resume up to 50 MB
    const targetChunks = 24;
    const ideal = Math.ceil(fileSize / targetChunks);
    const minChunk = 48 * 1024;
    const maxChunk = 1024 * 1024;
    return Math.min(maxChunk, Math.max(minChunk, ideal));
  }

  enqueue(item) {
    item.chunkSize = this.computeChunkSize(item.file.size);
    item.totalChunks = Math.max(1, Math.ceil(item.file.size / item.chunkSize));
    item.uploadedChunks = new Set();
    item.bytesUploaded = 0;
    item.speedBps = 0;
    item.status = 'queued';
    item.paused = false;
    item.error = null;
    item.abortController = null;
    this.onChange(item);
    this.pump();
  }

  pump() {
    while (this.activeCount < this.maxConcurrent) {
      const next = this.items.find(
        (it) => it.status === 'queued' && !it.paused
      );
      if (!next) break;
      this._runUpload(next);
    }
  }

  pauseItem(item) {
    if (!item) return;
    if (item.status === 'uploading' || item.status === 'queued') {
      item.paused = true;
      item.status = 'paused';
      item.speedBps = 0;
      if (item.abortController) {
        item.abortController.abort();
        item.abortController = null;
      }
      trackEvent('upload_pause', { section: 'portal', operation: 'pause_upload' });
      this.onChange(item);
    }
  }

  resumeItem(item) {
    if (!item) return;
    if (item.status === 'paused' || item.status === 'error') {
      item.paused = false;
      item.error = null;
      item.status = 'queued';
      trackEvent('upload_resume', { section: 'portal', operation: 'resume_upload' });
      this.onChange(item);
      this.pump();
    }
  }

  pauseAll() {
    for (const item of this.items) {
      if (item.status === 'uploading' || item.status === 'queued') {
        this.pauseItem(item);
      }
    }
  }

  resumeAll() {
    for (const item of this.items) {
      if (item.status === 'paused' || item.status === 'error') {
        item.paused = false;
        item.error = null;
        item.status = 'queued';
        this.onChange(item);
      }
    }
    this.pump();
  }

  async cancelItem(item) {
    item.paused = true;
    item.cancelled = true;
    if (item.abortController) {
      item.abortController.abort();
      item.abortController = null;
    }
    if (item.uploadId) {
      fetch(`/api/uploads/${encodeURIComponent(item.uploadId)}`, {
        method: 'DELETE',
      }).catch(() => {});
    }
  }

  async _runUpload(item) {
    this.activeCount += 1;
    item.status = 'uploading';
    item.error = null;
    this.onChange(item);

    try {
      // Step 1: Initialize upload session if needed, or reconcile chunks with server on resume
      if (!item.uploadId) {
        const controller = new AbortController();
        item.abortController = controller;

        const initRes = await fetch('/api/uploads/init', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            filename: item.file.name,
            fileSize: item.file.size,
            mimeType: item.file.type || 'application/octet-stream',
            chunkSize: item.chunkSize,
            totalChunks: item.totalChunks,
          }),
          signal: controller.signal,
        });

        if (!initRes.ok) {
          const err = await initRes.json().catch(() => ({}));
          throw new Error(err.error || 'Could not initialize upload.');
        }

        const initData = await initRes.json();
        item.uploadId = initData.uploadId;
      } else {
        // Reconcile exact uploaded chunks on server so Resume skips already-persisted parts
        const controller = new AbortController();
        item.abortController = controller;

        const statusRes = await fetch(
          `/api/uploads/${encodeURIComponent(item.uploadId)}/status`,
          { signal: controller.signal }
        );
        if (statusRes.ok) {
          const statusData = await statusRes.json();
          item.uploadedChunks = new Set(statusData.uploadedChunks || []);
          item.bytesUploaded = statusData.bytesReceived || 0;
        }
      }

      // Step 2: Sequentially stream missing chunks for this file (multiple files run concurrently)
      for (let idx = 0; idx < item.totalChunks; idx++) {
        if (item.paused || item.cancelled) {
          return;
        }
        if (item.uploadedChunks.has(idx)) {
          continue;
        }

        const start = idx * item.chunkSize;
        const end = Math.min(item.file.size, start + item.chunkSize);
        const chunkBlob = item.file.slice(start, end);

        const controller = new AbortController();
        item.abortController = controller;
        const chunkStarted = performance.now();

        const res = await fetch(
          `/api/uploads/${encodeURIComponent(item.uploadId)}/chunks/${idx}`,
          {
            method: 'PUT',
            headers: { 'Content-Type': 'application/octet-stream' },
            body: chunkBlob,
            signal: controller.signal,
          }
        );

        if (!res.ok) {
          const err = await res.json().catch(() => ({}));
          throw new Error(err.error || `Chunk ${idx + 1} failed.`);
        }

        const chunkData = await res.json();
        item.uploadedChunks.add(idx);
        item.bytesUploaded = Math.min(item.file.size, chunkData.bytesReceived ?? end);

        const elapsedSec = Math.max(0.004, (performance.now() - chunkStarted) / 1000);
        const instantSpeed = (end - start) / elapsedSec;
        item.speedBps = item.speedBps ? item.speedBps * 0.65 + instantSpeed * 0.35 : instantSpeed;
        this.onChange(item);

        // Optional pacing mode so users testing on localhost can comfortably click Pause/Resume mid-flight
        if (this.getSlowMode() && idx < item.totalChunks - 1) {
          await new Promise((resolve) => {
            const timer = setTimeout(resolve, 95);
            controller.signal.addEventListener('abort', () => {
              clearTimeout(timer);
              resolve();
            }, { once: true });
          });
        }
      }

      if (item.paused || item.cancelled) {
        return;
      }

      // Step 3: Complete & assemble file on server
      const controller = new AbortController();
      item.abortController = controller;

      const compRes = await fetch(
        `/api/uploads/${encodeURIComponent(item.uploadId)}/complete`,
        {
          method: 'POST',
          signal: controller.signal,
        }
      );

      if (!compRes.ok) {
        const err = await compRes.json().catch(() => ({}));
        throw new Error(err.error || 'Could not finalize image.');
      }

      const meta = await compRes.json();
      item.meta = meta;
      item.status = 'ready';
      item.bytesUploaded = item.file.size;
      item.speedBps = 0;
      item.abortController = null;
      this.onChange(item);
      if (this.onUploaded) {
        this.onUploaded(item);
      }
    } catch (err) {
      if (err && err.name === 'AbortError') {
        // Expected when user clicks Pause or Remove
        if (!item.cancelled) {
          item.status = 'paused';
          item.speedBps = 0;
          this.onChange(item);
        }
      } else if (!item.cancelled) {
        item.status = 'error';
        item.error = err instanceof Error ? err.message : 'Upload failed.';
        item.speedBps = 0;
        this.onChange(item);
      }
    } finally {
      item.abortController = null;
      this.activeCount = Math.max(0, this.activeCount - 1);
      this.pump();
    }
  }
}
