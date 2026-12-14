/**
 * ConvertOS Main Portal Controller
 */
import { CompareModal } from './compare.js';
import { InteractiveDemoController } from './demo.js';
import { ResumableDownloadManager } from './downloader.js';
import { InspectorController } from './inspector.js';
import { PassportStudioController } from './passport.js';
import { StudioEditorController } from './studio.js';
import { trackEvent } from './tracker.js';
import { MAX_UPLOAD_BYTES, ResumableUploadManager, formatBytes } from './uploader.js';
import { VerifyPhotoController } from './verify_mode.js';
import { renderVerificationCertificate } from './verify_ui.js';

const SAMPLE_VARIANTS = ['aurora', 'sunset', 'studio'];

let sampleIdx = 0;
let itemSeq = 1;

const state = {
  mode: 'converter', // 'converter' | 'passport'
  config: null,
  options: null,
  workflow: {
    autoConvert: false,
    slowTransferMode: true,
  },
  items: [],
  isConvertingBatch: false,
  settingsDirty: false,
};

const els = {
  heroSection: document.getElementById('heroSection'),
  heroTitle: document.querySelector('.hero-title'),
  heroSubtitle: document.querySelector('.hero-subtitle'),
  workspace: document.getElementById('workspace'),
  studioWorkspace: document.getElementById('studioWorkspace'),
  passportWorkspace: document.getElementById('passportWorkspace'),
  verifyWorkspace: document.getElementById('verifyWorkspace'),
  modeConverterBtn: document.getElementById('modeConverterBtn'),
  modeStudioBtn: document.getElementById('modeStudioBtn'),
  modePassportBtn: document.getElementById('modePassportBtn'),
  modeVerifyBtn: document.getElementById('modeVerifyBtn'),
  dropzone: document.getElementById('dropzone'),
  composeBar: document.getElementById('composeBar'),
  composeHint: document.getElementById('composeHint'),
  composePdfBtn: document.getElementById('composePdfBtn'),
  composeGifBtn: document.getElementById('composeGifBtn'),
  composeCollageBtn: document.getElementById('composeCollageBtn'),
  composeStripBtn: document.getElementById('composeStripBtn'),
  composeResult: document.getElementById('composeResult'),
  composeResultTitle: document.getElementById('composeResultTitle'),
  composeResultMeta: document.getElementById('composeResultMeta'),
  composeDownloadBtn: document.getElementById('composeDownloadBtn'),
  composePauseBtn: document.getElementById('composePauseBtn'),
  composeResumeBtn: document.getElementById('composeResumeBtn'),
  fileInput: document.getElementById('fileInput'),
  chooseFilesBtn: document.getElementById('chooseFilesBtn'),
  sampleBtn: document.getElementById('sampleBtn'),
  sampleInlineBtn: document.getElementById('sampleInlineBtn'),
  themeToggleBtn: document.getElementById('themeToggleBtn'),
  engineBadge: document.getElementById('engineBadge'),
  topQueuePill: document.getElementById('topQueuePill'),
  topQueuePillText: document.getElementById('topQueuePillText'),
  highlightsStrip: document.getElementById('highlightsStrip'),
  queuePanel: document.getElementById('queuePanel'),
  queueList: document.getElementById('queueList'),
  queueSummaryTitle: document.getElementById('queueSummaryTitle'),
  queueSummarySub: document.getElementById('queueSummarySub'),
  pauseAllBtn: document.getElementById('pauseAllBtn'),
  resumeAllBtn: document.getElementById('resumeAllBtn'),
  downloadZipBtn: document.getElementById('downloadZipBtn'),
  clearAllBtn: document.getElementById('clearAllBtn'),
  convertAllBtn: document.getElementById('convertAllBtn'),
  convertAllLabel: document.getElementById('convertAllLabel'),
  toastStack: document.getElementById('toastStack'),
};

const compareModal = new CompareModal();
let inspector = null;
let studioEditor = null;
let passportStudio = null;
let verifyStudio = null;
let demoController = null;
let lastComposeResult = null;

const uploader = new ResumableUploadManager({
  maxConcurrent: 3,
  getSlowMode: () => state.workflow.slowTransferMode,
  onChange: (item) => {
    renderItemRow(item);
    updateGlobalUI();
    if (studioEditor) studioEditor.syncQueue();
    if (passportStudio) passportStudio.syncQueue();
    if (verifyStudio) verifyStudio.syncQueue();
  },
  onUploaded: (item) => {
    // Replace local blob preview with server preview if original wasn't browser-renderable (e.g. HEIC/TIFF)
    if (item.meta?.previewUrl) {
      item.thumbUrl = item.meta.previewUrl;
      renderItemRow(item);
    }
    if (studioEditor) studioEditor.syncQueue();
    if (passportStudio) passportStudio.syncQueue();
    if (verifyStudio) verifyStudio.syncQueue();
    if (state.mode === 'converter' && state.workflow.autoConvert) {
      convertSingleItem(item);
    }
  },
});

const downloader = new ResumableDownloadManager({
  getSlowMode: () => state.workflow.slowTransferMode,
  onChange: (task) => {
    const item = state.items.find((it) => it.id === task.key);
    if (item) {
      renderItemRow(item);
      updateGlobalUI();
    }
    if (studioEditor && task.key === 'studio-output') {
      studioEditor.renderDownloadProgress(task);
    }
    if (passportStudio && task.key.startsWith('passport-')) {
      passportStudio.renderDownloadProgress(task);
    }
    if (task.key === 'compose-output') {
      renderComposeDownload(task);
    }
  },
  onComplete: (task) => {
    trackEvent('download_complete', {
      section: state.mode,
      operation: task.key,
      format: task.filename.split('.').pop() || '',
    });
    showToast(`Downloaded ${task.filename}`);
  },
});

uploader.setItemsRef(state.items);

function showToast(message) {
  const toast = document.createElement('div');
  toast.className = 'toast';
  toast.textContent = message;
  els.toastStack.appendChild(toast);
  setTimeout(() => {
    toast.style.transition = 'opacity 0.25s ease, transform 0.25s ease';
    toast.style.opacity = '0';
    toast.style.transform = 'translateY(6px)';
    setTimeout(() => toast.remove(), 260);
  }, 2400);
}

/* ==========================================================================
   Theme Management (Apple Light / Dark Appearance)
   ========================================================================== */
function initTheme() {
  const saved = localStorage.getItem('visapassportimage-theme') || localStorage.getItem('convertos-theme');
  const preferred =
    saved || (window.matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light');
  document.documentElement.setAttribute('data-theme', preferred);

  els.themeToggleBtn.addEventListener('click', () => {
    const cur = document.documentElement.getAttribute('data-theme');
    const next = cur === 'dark' ? 'light' : 'dark';
    document.documentElement.setAttribute('data-theme', next);
    localStorage.setItem('visapassportimage-theme', next);
  });
}

/* ==========================================================================
   File Ingestion (Drag & Drop, Picker, Clipboard, Sample Generator)
   ========================================================================== */
function addFiles(fileList) {
  const all = Array.from(fileList || []).filter((f) => f && f.size > 0);
  if (all.length === 0) return;

  const files = [];
  for (const f of all) {
    if (f.size > MAX_UPLOAD_BYTES) {
      showToast(`${f.name} (${formatBytes(f.size)}) exceeds the 50 MB upload limit`);
      continue;
    }
    files.push(f);
  }
  if (files.length === 0) return;

  for (const file of files) {
    const id = `item-${itemSeq++}`;
    const ext = (file.name.split('.').pop() || '').toLowerCase();
    const localThumb = file.type.startsWith('image/') && !['tiff', 'tif', 'heic', 'heif'].includes(ext)
      ? URL.createObjectURL(file)
      : null;

    const item = {
      id,
      file,
      localThumb,
      thumbUrl: localThumb,
      uploadId: null,
      meta: null,
      result: null,
      status: 'queued', // queued | uploading | paused | ready | converting | converted | error
      paused: false,
      cancelled: false,
      chunkSize: 0,
      totalChunks: 1,
      uploadedChunks: new Set(),
      bytesUploaded: 0,
      speedBps: 0,
      error: null,
    };

    state.items.push(item);
    createItemRow(item);
    uploader.enqueue(item);
  }

  if (studioEditor && state.items.length > 0) {
    studioEditor.selectedItemId = state.items[state.items.length - 1].id;
    studioEditor.syncQueue();
  }
  if (passportStudio && state.items.length > 0) {
    passportStudio.selectedItemId = state.items[state.items.length - 1].id;
    passportStudio.syncQueue();
  }
  if (verifyStudio && state.items.length > 0) {
    verifyStudio.selectedItemId = state.items[state.items.length - 1].id;
    verifyStudio.syncQueue();
  }
  updateGlobalUI();
}

async function loadStudioSample() {
  if (state.mode === 'passport') {
    return loadPortraitSample();
  }
  const variant = SAMPLE_VARIANTS[sampleIdx % SAMPLE_VARIANTS.length];
  sampleIdx += 1;

  els.sampleBtn.disabled = true;
  els.sampleInlineBtn.disabled = true;

  try {
    const res = await fetch(`/api/sample-image?variant=${encodeURIComponent(variant)}`);
    if (!res.ok) throw new Error('Could not load sample image.');
    const blob = await res.blob();
    const filename = res.headers.get('X-Sample-Filename') || `${variant}-sample.png`;
    const file = new File([blob], filename, { type: 'image/png' });
    addFiles([file]);
    trackEvent('sample_load', { section: 'converter', operation: variant, format: 'png' });
    showToast(`Added ${filename} (${formatBytes(file.size)})`);
  } catch (err) {
    showToast(err instanceof Error ? err.message : 'Failed to load sample.');
  } finally {
    els.sampleBtn.disabled = false;
    els.sampleInlineBtn.disabled = false;
  }
}

async function loadPortraitSample() {
  els.sampleBtn.disabled = true;
  try {
    const res = await fetch('/api/sample-portrait');
    if (!res.ok) throw new Error('Could not load portrait sample.');
    const blob = await res.blob();
    const filename = res.headers.get('X-Sample-Filename') || 'Studio-Portrait-Sample.png';
    const file = new File([blob], filename, { type: 'image/png' });
    addFiles([file]);
    trackEvent('sample_load', { section: 'passport', operation: 'portrait_sample', format: 'png' });
    showToast(`Added ${filename} (${formatBytes(file.size)})`);
  } catch (err) {
    showToast(err instanceof Error ? err.message : 'Failed to load portrait sample.');
  } finally {
    els.sampleBtn.disabled = false;
  }
}

function resolveDomainDefaultMode() {
  return 'passport';
}

function resolveInitialMode() {
  const params = new URLSearchParams(window.location.search);
  const qMode = (params.get('mode') || '').toLowerCase();
  if (['converter', 'studio', 'passport', 'verify'].includes(qMode)) return qMode;

  if (document.querySelector('meta[name="vpi-preset"]')) return 'passport';

  const p = (window.location.pathname || '/').replace(/\/+$/, '').toLowerCase();
  if (p === '/passport') return 'passport';
  if (p === '/studio') return 'studio';
  if (p === '/converter') return 'converter';
  if (p === '/verify') return 'verify';

  return resolveDomainDefaultMode();
}

function setMode(mode, { updateUrl = true, trackTab = true } = {}) {
  state.mode = ['converter', 'studio', 'passport', 'verify'].includes(mode) ? mode : 'converter';
  const isConverter = state.mode === 'converter';
  const isStudio = state.mode === 'studio';
  const isPassport = state.mode === 'passport';
  const isVerify = state.mode === 'verify';

  els.modeConverterBtn.classList.toggle('active', isConverter);
  els.modeStudioBtn.classList.toggle('active', isStudio);
  els.modePassportBtn.classList.toggle('active', isPassport);
  els.modeVerifyBtn.classList.toggle('active', isVerify);

  els.workspace.classList.toggle('hidden', !isConverter);
  els.studioWorkspace.classList.toggle('hidden', !isStudio);
  els.passportWorkspace.classList.toggle('hidden', !isPassport);
  els.verifyWorkspace.classList.toggle('hidden', !isVerify);

  if (isPassport) {
    els.heroTitle.innerHTML = 'Passport &amp; Visa Photos.<br class="mobile-br"/> Exact compliance.';
    els.heroSubtitle.textContent =
      'Select a country, align your face with the biometric guide, and export portal-ready dimensions & file size.';
    if (passportStudio) {
      passportStudio.syncQueue();
      passportStudio.updateCropFrameGeometry();
    }
  } else if (isVerify) {
    els.heroTitle.innerHTML = 'Verify any photo.<br class="mobile-br"/> Catch rejections early.';
    els.heroSubtitle.textContent =
      'Audit WhatsApp, camera, or exported photos for exact pixels, DPI, KB caps, format & EXIF privacy — then Auto-Fix in 1 click.';
    if (verifyStudio) {
      verifyStudio.syncQueue();
    }
  } else if (isStudio) {
    els.heroTitle.innerHTML = 'Studio Image Editor.<br class="mobile-br"/> Every essential tool.';
    els.heroSubtitle.textContent =
      'Crop aspect ratios, apply filters, remove solid backdrops, blur sensitive info, watermark, and inspect colors.';
    if (studioEditor) {
      studioEditor.syncQueue();
      studioEditor.updateFrameGeometry();
    }
  } else {
    els.heroTitle.innerHTML = 'Resize &amp; convert.<br class="mobile-br"/> Exact dimensions &amp; KB.';
    els.heroSubtitle.textContent =
      'Resize to custom pixel dimensions, compress to exact KB caps (20/50/240 KB), convert formats, or merge PDFs.';
  }

  if (updateUrl && window.history?.replaceState) {
    const nextPath = state.mode === resolveDomainDefaultMode() ? '/' : `/${state.mode}`;
    if (window.location.pathname !== nextPath) {
      window.history.replaceState(null, '', nextPath);
    }
  }

  if (trackTab) {
    trackEvent('section_view', { section: state.mode, operation: `tab:${state.mode}` });
  }
}

async function runBatchCompose(mode, options = {}) {
  const completed = state.items.filter((it) => it.uploadId && it.meta);
  if (completed.length < 2) {
    showToast('Upload at least 2 images to combine');
    return;
  }

  els.composePdfBtn.disabled = true;
  els.composeGifBtn.disabled = true;
  els.composeCollageBtn.disabled = true;
  els.composeStripBtn.disabled = true;

  try {
    const res = await fetch('/api/batch/compose', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        uploadIds: completed.map((it) => it.uploadId),
        mode,
        options,
      }),
    });
    if (!res.ok) {
      const err = await res.json().catch(() => ({}));
      throw new Error(err.error || 'Could not combine images.');
    }
    const data = await res.json();
    lastComposeResult = data;
    downloader.cancel('compose-output');
    els.composeResultTitle.textContent = data.outputName;
    const vTxt = data.verification?.allPassed ? ` · ✓ Verified (ID ${data.verification.verificationId})` : '';
    els.composeResultMeta.textContent = `${data.count} images · ${data.width}×${data.height} · ${formatBytes(data.size)}${vTxt}`;
    els.composeDownloadBtn.classList.remove('hidden');
    els.composePauseBtn.classList.add('hidden');
    els.composeResumeBtn.classList.add('hidden');
    els.composeResult.classList.remove('hidden');
    showToast(`Created ${data.outputName}`);
  } catch (err) {
    showToast(err instanceof Error ? err.message : 'Compose failed.');
  } finally {
    els.composePdfBtn.disabled = false;
    els.composeGifBtn.disabled = false;
    els.composeCollageBtn.disabled = false;
    els.composeStripBtn.disabled = false;
  }
}

function renderComposeDownload(task) {
  if (!task || !lastComposeResult) return;
  const pct = Math.min(100, Math.round((task.bytesDownloaded / Math.max(1, task.totalBytes)) * 100));
  if (task.status === 'downloading') {
    els.composeResultMeta.textContent = `Downloading · ${pct}% (Chunk ${task.completedChunks}/${task.totalChunks})`;
    els.composeDownloadBtn.classList.add('hidden');
    els.composePauseBtn.classList.remove('hidden');
    els.composeResumeBtn.classList.add('hidden');
  } else if (task.status === 'paused') {
    els.composeResultMeta.textContent = `Paused · ${pct}% (${formatBytes(task.bytesDownloaded)} / ${formatBytes(task.totalBytes)})`;
    els.composeDownloadBtn.classList.add('hidden');
    els.composePauseBtn.classList.add('hidden');
    els.composeResumeBtn.classList.remove('hidden');
  } else if (task.status === 'completed') {
    els.composeResultMeta.textContent = `${task.integrityMatch ? '✓ Downloaded & Byte-Verified' : 'Downloaded'} · ${formatBytes(task.totalBytes)}`;
    els.composeDownloadBtn.classList.remove('hidden');
    els.composePauseBtn.classList.add('hidden');
    els.composeResumeBtn.classList.add('hidden');
  }
}

/* ==========================================================================
   Asynchronous Conversion Runner
   ========================================================================== */
async function convertSingleItem(item) {
  if (!item || !item.uploadId || !['ready', 'converted', 'error'].includes(item.status)) {
    return;
  }

  item.status = 'converting';
  item.error = null;
  downloader.cancel(item.id);
  renderItemRow(item);
  updateGlobalUI();

  try {
    const res = await fetch('/api/convert', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        uploadId: item.uploadId,
        options: state.options,
      }),
    });

    if (!res.ok) {
      const err = await res.json().catch(() => ({}));
      throw new Error(err.error || 'Conversion failed.');
    }

    const result = await res.json();
    item.result = result;
    item.status = 'converted';
    renderItemRow(item);
  } catch (err) {
    item.status = 'error';
    item.error = err instanceof Error ? err.message : 'Conversion failed.';
    renderItemRow(item);
  } finally {
    updateGlobalUI();
  }
}

async function convertAllEligible() {
  if (state.isConvertingBatch) return;

  const targets = state.items.filter(
    (it) => it.uploadId && (it.status === 'ready' || (it.status === 'converted' && state.settingsDirty) || it.status === 'error')
  );
  // If none are dirty/ready, re-convert all already-converted items cleanly
  const list = targets.length > 0
    ? targets
    : state.items.filter((it) => it.uploadId && it.status === 'converted');

  if (list.length === 0) return;

  state.isConvertingBatch = true;
  state.settingsDirty = false;
  updateGlobalUI();

  // Run conversions asynchronously with bounded concurrency (3 parallel)
  const concurrency = 3;
  let cursor = 0;
  const workers = Array.from({ length: Math.min(concurrency, list.length) }, async () => {
    while (cursor < list.length) {
      const item = list[cursor++];
      await convertSingleItem(item);
    }
  });

  await Promise.all(workers);
  state.isConvertingBatch = false;
  updateGlobalUI();

  const doneCount = list.filter((it) => it.status === 'converted').length;
  if (doneCount > 0) {
    showToast(`Converted ${doneCount} image${doneCount > 1 ? 's' : ''} to ${state.options.format.toUpperCase()}`);
  }
}

async function downloadAllZip() {
  const converted = state.items.filter((it) => it.status === 'converted' && it.result);
  if (converted.length === 0) return;

  els.downloadZipBtn.disabled = true;
  try {
    const res = await fetch('/api/outputs/batch-zip', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        conversionIds: converted.map((it) => it.result.conversionId),
      }),
    });
    if (!res.ok) throw new Error('Could not build ZIP archive.');

    const blob = await res.blob();
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = `VisaPassportImage-${state.options.format.toUpperCase()}-${converted.length}.zip`;
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 5000);
    showToast(`Downloaded ${converted.length} files as ZIP`);
  } catch (err) {
    showToast(err instanceof Error ? err.message : 'ZIP download failed.');
  } finally {
    els.downloadZipBtn.disabled = false;
  }
}

function removeItem(item) {
  uploader.cancelItem(item);
  downloader.cancel(item.id);
  if (item.localThumb) {
    URL.revokeObjectURL(item.localThumb);
  }
  const idx = state.items.indexOf(item);
  if (idx >= 0) state.items.splice(idx, 1);

  const row = document.getElementById(item.id);
  if (row) row.remove();

  updateGlobalUI();
  if (studioEditor) studioEditor.syncQueue();
  if (passportStudio) passportStudio.syncQueue();
  if (verifyStudio) verifyStudio.syncQueue();
}

function clearAllItems() {
  for (const item of [...state.items]) {
    removeItem(item);
  }
}

/* ==========================================================================
   Surgical DOM Rendering for Queue Rows (Smooth 60fps Progress Bars)
   ========================================================================== */
function createItemRow(item) {
  const row = document.createElement('div');
  row.className = 'file-row';
  row.id = item.id;

  row.innerHTML = `
    <div class="file-thumb">
      <img alt="" loading="lazy" />
    </div>
    <div class="file-info">
      <div class="file-top-line">
        <span class="file-name"></span>
        <span class="fmt-chip fmt-in"></span>
        <span class="fmt-chip fmt-chip-out fmt-out hidden"></span>
      </div>
      <div class="file-sub-line"></div>
      <div class="progress-wrap">
        <div class="progress-track">
          <div class="progress-fill"></div>
        </div>
        <div class="progress-meta">
          <span class="progress-status-text"></span>
          <span class="progress-detail"></span>
        </div>
      </div>
    </div>
    <div class="file-actions"></div>
    <div class="file-cert-drawer hidden"></div>
  `;

  els.queueList.appendChild(row);
  renderItemRow(item);
}

function renderItemRow(item) {
  const row = document.getElementById(item.id);
  if (!row) return;

  const imgEl = row.querySelector('.file-thumb img');
  if (item.thumbUrl && imgEl.getAttribute('src') !== item.thumbUrl) {
    imgEl.src = item.thumbUrl;
  }

  row.querySelector('.file-name').textContent = item.file.name;

  const origExt = (item.meta?.format || item.file.name.split('.').pop() || 'IMG').toUpperCase();
  row.querySelector('.fmt-in').textContent = origExt;

  const outChip = row.querySelector('.fmt-out');
  if (item.result) {
    outChip.textContent = `→ ${item.result.format.toUpperCase()}`;
    outChip.classList.remove('hidden');
  } else {
    outChip.classList.add('hidden');
  }

  // Sub-line: dimensions, size, savings badge
  const sub = row.querySelector('.file-sub-line');
  sub.innerHTML = '';

  const origSizeSpan = document.createElement('span');
  origSizeSpan.textContent = formatBytes(item.meta?.size ?? item.file.size);
  sub.appendChild(origSizeSpan);

  if (item.meta?.width && item.meta?.height) {
    sub.appendChild(sep());
    const dim = document.createElement('span');
    dim.textContent = `${item.meta.width} × ${item.meta.height}`;
    sub.appendChild(dim);
  }

  if (item.result) {
    sub.appendChild(sep());
    const outInfo = document.createElement('span');
    outInfo.textContent = `→ ${formatBytes(item.result.size)}`;
    outInfo.style.fontWeight = '600';
    outInfo.style.color = 'var(--text-primary)';
    sub.appendChild(outInfo);

    const origSz = item.meta?.size ?? item.file.size;
    const pct = origSz > 0 ? Math.round(((origSz - item.result.size) / origSz) * 100) : 0;
    const badge = document.createElement('span');
    badge.className = `savings-badge ${pct > 0 ? 'savings-positive' : 'savings-neutral'}`;
    badge.textContent = pct > 0 ? `−${pct}%` : pct < 0 ? `+${Math.abs(pct)}%` : '0%';
    sub.appendChild(badge);
  }

  // Progress bar & status line
  const fill = row.querySelector('.progress-fill');
  const statusText = row.querySelector('.progress-status-text');
  const detailText = row.querySelector('.progress-detail');

  const uploadPct = Math.min(100, Math.round((item.bytesUploaded / Math.max(1, item.file.size)) * 100));
  const chunksDone = item.uploadedChunks.size;

  fill.className = 'progress-fill';
  statusText.className = 'progress-status-text';

  if (item.status === 'queued') {
    fill.style.width = `${uploadPct}%`;
    statusText.classList.add('status-uploading');
    statusText.textContent = 'Queued for upload…';
    detailText.textContent = `${chunksDone} / ${item.totalChunks} chunks`;
  } else if (item.status === 'uploading') {
    fill.style.width = `${uploadPct}%`;
    statusText.classList.add('status-uploading');
    statusText.textContent = `Uploading · ${uploadPct}%`;
    const speedStr = item.speedBps > 0 ? ` · ${formatBytes(item.speedBps)}/s` : '';
    detailText.textContent = `Chunk ${chunksDone}/${item.totalChunks}${speedStr}`;
  } else if (item.status === 'paused') {
    fill.style.width = `${uploadPct}%`;
    fill.classList.add('paused');
    statusText.classList.add('status-paused');
    statusText.textContent = `Paused · ${uploadPct}%`;
    detailText.textContent = `Saved ${chunksDone}/${item.totalChunks} chunks`;
  } else if (item.status === 'ready') {
    fill.style.width = '100%';
    fill.classList.add('done');
    statusText.classList.add('status-ready');
    statusText.textContent = 'Uploaded · Ready to convert';
    detailText.textContent = `${item.totalChunks} chunks verified`;
  } else if (item.status === 'converting') {
    fill.classList.add('indeterminate');
    statusText.classList.add('status-converting');
    statusText.textContent = `Converting to ${state.options.format.toUpperCase()}…`;
    detailText.textContent = 'Processing';
  } else if (item.status === 'converted') {
    const dlTask = downloader.getTask(item.id);
    if (dlTask && dlTask.status === 'downloading') {
      const dlPct = Math.min(100, Math.round((dlTask.bytesDownloaded / Math.max(1, dlTask.totalBytes)) * 100));
      fill.style.width = `${dlPct}%`;
      statusText.classList.add('status-uploading');
      statusText.textContent = `Downloading · ${dlPct}%`;
      const speedStr = dlTask.speedBps > 0 ? ` · ${formatBytes(dlTask.speedBps)}/s` : '';
      detailText.textContent = `Chunk ${dlTask.completedChunks}/${dlTask.totalChunks}${speedStr}`;
    } else if (dlTask && dlTask.status === 'paused') {
      const dlPct = Math.min(100, Math.round((dlTask.bytesDownloaded / Math.max(1, dlTask.totalBytes)) * 100));
      fill.style.width = `${dlPct}%`;
      fill.classList.add('paused');
      statusText.classList.add('status-paused');
      statusText.textContent = `Download Paused · ${dlPct}%`;
      detailText.textContent = `${formatBytes(dlTask.bytesDownloaded)} / ${formatBytes(dlTask.totalBytes)}`;
    } else if (dlTask && dlTask.status === 'error') {
      const dlPct = Math.min(100, Math.round((dlTask.bytesDownloaded / Math.max(1, dlTask.totalBytes)) * 100));
      fill.style.width = `${Math.max(12, dlPct)}%`;
      fill.classList.add('error');
      statusText.classList.add('status-error');
      statusText.textContent = dlTask.error || 'Download interrupted';
      detailText.textContent = '';
    } else {
      fill.style.width = '100%';
      fill.classList.add('done');
      statusText.classList.add('status-converted');
      const vBadge = item.result.verification?.allPassed ? '✓ Verified · ' : '';
      statusText.textContent =
        dlTask && dlTask.status === 'completed'
          ? `${dlTask.integrityMatch ? '✓ Downloaded & Byte-Verified' : 'Downloaded'} · ${item.result.width}×${item.result.height}`
          : `${vBadge}Converted · ${item.result.width}×${item.result.height}`;
      detailText.textContent = item.result.verification?.verificationId
        ? `${item.result.durationMs} ms · ID ${item.result.verification.verificationId}`
        : `${item.result.durationMs} ms`;
    }
  } else if (item.status === 'error') {
    fill.style.width = `${Math.max(12, uploadPct)}%`;
    fill.classList.add('error');
    statusText.classList.add('status-error');
    statusText.textContent = item.error || 'Error';
    detailText.textContent = '';
  }

  // Row Actions (Pause / Resume / Convert / Compare / Download / Remove)
  const actions = row.querySelector('.file-actions');
  actions.innerHTML = '';

  if (item.status === 'uploading' || item.status === 'queued') {
    const pauseBtn = makeActionPill('Pause', 'pill-action-orange', pauseIconSvg(), () => {
      uploader.pauseItem(item);
    });
    actions.appendChild(pauseBtn);
  } else if (item.status === 'paused') {
    const resumeBtn = makeActionPill('Resume', 'pill-action-blue', playIconSvg(), () => {
      uploader.resumeItem(item);
    });
    actions.appendChild(resumeBtn);
  } else if (item.status === 'ready') {
    const convBtn = makeActionPill('Convert', 'pill-action-blue', sparkIconSvg(), () => {
      convertSingleItem(item);
    });
    actions.appendChild(convBtn);
  } else if (item.status === 'converted' && item.result) {
    const dlTask = downloader.getTask(item.id);
    if (dlTask && dlTask.status === 'downloading') {
      const pauseDlBtn = makeActionPill('Pause', 'pill-action-orange', pauseIconSvg(), () => {
        downloader.pause(item.id);
      });
      actions.appendChild(pauseDlBtn);
    } else if (dlTask && (dlTask.status === 'paused' || dlTask.status === 'error')) {
      const resumeDlBtn = makeActionPill('Resume', 'pill-action-blue', playIconSvg(), () => {
        downloader.resume(item.id);
      });
      actions.appendChild(resumeDlBtn);
    } else {
      const proofBtn = item.result.verification
        ? makeActionPill(item.showCert ? 'Hide Proof' : '✓ Proof', item.showCert ? 'pill-action-blue' : '', '', () => {
            item.showCert = !item.showCert;
            renderItemRow(item);
          })
        : null;
      const cmpBtn = makeActionPill('Compare', '', compareIconSvg(), () => {
        compareModal.open(item);
      });
      const saveBtn = makeActionPill('Save', 'pill-action-green', downloadIconSvg(), () => {
        downloader.start(item.id, {
          url: item.result.downloadUrl,
          filename: item.result.outputName,
          mimeType: item.result.mimeType,
          totalBytes: item.result.size,
          expectedSha256: item.result.sha256 || item.result.verification?.sha256 || '',
        });
      });
      if (proofBtn) actions.append(proofBtn, cmpBtn, saveBtn);
      else actions.append(cmpBtn, saveBtn);
    }
  } else if (item.status === 'error') {
    const retryBtn = makeActionPill('Retry', 'pill-action-blue', playIconSvg(), () => {
      if (item.uploadId && item.meta) {
        convertSingleItem(item);
      } else {
        uploader.resumeItem(item);
      }
    });
    actions.appendChild(retryBtn);
  }

  const removeBtn = document.createElement('button');
  removeBtn.type = 'button';
  removeBtn.className = 'row-icon-btn danger';
  removeBtn.title = 'Remove image';
  removeBtn.setAttribute('aria-label', 'Remove image');
  removeBtn.innerHTML = `<svg class="ico-sm" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"><path d="M4 4l8 8M12 4l-8 8"/></svg>`;
  removeBtn.addEventListener('click', () => removeItem(item));
  actions.appendChild(removeBtn);

  const certDrawer = row.querySelector('.file-cert-drawer');
  if (certDrawer) {
    if (item.status === 'converted' && item.result?.verification && item.showCert) {
      certDrawer.classList.remove('hidden');
      renderVerificationCertificate(certDrawer, item.result.verification, {
        showDisclaimer: false,
        title: 'Quality Gate Certified',
        filenameBase: item.result.outputName.replace(/\.[^.]+$/, ''),
      });
    } else {
      certDrawer.classList.add('hidden');
      certDrawer.innerHTML = '';
    }
  }
}

function sep() {
  const s = document.createElement('span');
  s.className = 'dot-sep';
  s.textContent = '·';
  return s;
}

function makeActionPill(label, extraClass, svgHtml, onClick) {
  const btn = document.createElement('button');
  btn.type = 'button';
  btn.className = `pill-action ${extraClass}`.trim();
  btn.innerHTML = `${svgHtml}<span>${label}</span>`;
  btn.addEventListener('click', onClick);
  return btn;
}

function pauseIconSvg() {
  return `<svg class="ico-sm" viewBox="0 0 16 16" fill="currentColor"><rect x="3.5" y="3" width="3" height="10" rx="1"/><rect x="9.5" y="3" width="3" height="10" rx="1"/></svg>`;
}
function playIconSvg() {
  return `<svg class="ico-sm" viewBox="0 0 16 16" fill="currentColor"><path d="M4.5 3.3a.8.8 0 0 1 1.2-.68l7.5 4.7a.8.8 0 0 1 0 1.36l-7.5 4.7a.8.8 0 0 1-1.2-.68V3.3Z"/></svg>`;
}
function sparkIconSvg() {
  return `<svg class="ico-sm" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"><path d="M8 2v2.4M8 11.6V14M2 8h2.4M11.6 8H14M4 4l1.6 1.6M10.4 10.4L12 12M12 4l-1.6 1.6M5.6 10.4L4 12"/></svg>`;
}
function compareIconSvg() {
  return `<svg class="ico-sm" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"><rect x="2" y="3" width="12" height="10" rx="2"/><path d="M8 3v10"/></svg>`;
}
function downloadIconSvg() {
  return `<svg class="ico-sm" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.65" stroke-linecap="round" stroke-linejoin="round"><path d="M8 2.5v8M5 7.8L8 10.8l3-3M3 13h10"/></svg>`;
}

/* ==========================================================================
   Global State Sync (Header Pill, Dropzone Compactness, Toolbar & CTA)
   ========================================================================== */
function updateGlobalUI() {
  const total = state.items.length;
  const uploading = state.items.filter((i) => i.status === 'uploading' || i.status === 'queued').length;
  const paused = state.items.filter((i) => i.status === 'paused').length;
  const ready = state.items.filter((i) => i.status === 'ready').length;
  const converting = state.items.filter((i) => i.status === 'converting').length;
  const converted = state.items.filter((i) => i.status === 'converted').length;
  const errors = state.items.filter((i) => i.status === 'error').length;

  const hasFiles = total > 0;
  els.heroSection.classList.toggle('compact', hasFiles);
  els.dropzone.classList.toggle('compact', hasFiles);
  els.queuePanel.classList.toggle('hidden', !hasFiles);
  els.highlightsStrip.classList.toggle('hidden', hasFiles);
  els.topQueuePill.classList.toggle('hidden', !hasFiles);

  if (hasFiles) {
    els.topQueuePill.classList.toggle('all-done', converted === total && total > 0);
    els.topQueuePill.classList.toggle('has-paused', paused > 0 && uploading === 0);

    const statusBits = [];
    if (uploading > 0) statusBits.push(`${uploading} uploading`);
    if (paused > 0) statusBits.push(`${paused} paused`);
    if (converting > 0) statusBits.push(`${converting} converting`);
    if (errors > 0) statusBits.push(`${errors} failed`);
    if (ready > 0) statusBits.push(`${ready} ready`);
    if (converted > 0) statusBits.push(`${converted} converted`);

    els.topQueuePillText.textContent = `${total} image${total > 1 ? 's' : ''} · ${statusBits[0] || 'ready'}`;
    els.queueSummaryTitle.textContent = `${total} Image${total > 1 ? 's' : ''}`;
    els.queueSummarySub.textContent = statusBits.join(' · ');
  }

  // Global Pause All / Resume All / ZIP visibility (covers both uploads & downloads)
  const anyActiveTransfer = uploading > 0 || downloader.hasActive();
  const anyPausedTransfer = paused > 0 || downloader.hasPaused();
  els.pauseAllBtn.classList.toggle('hidden', !anyActiveTransfer);
  els.resumeAllBtn.classList.toggle('hidden', !anyPausedTransfer);
  els.downloadZipBtn.classList.toggle('hidden', converted < 2);

  // Multi-image Compose Bar visibility (2+ completed uploaded images)
  const uploadedReadyCount = state.items.filter((i) => i.uploadId && i.meta).length;
  els.composeBar.classList.toggle('hidden', uploadedReadyCount < 2);
  if (uploadedReadyCount < 2) {
    els.composeResult.classList.add('hidden');
  } else {
    els.composeHint.textContent = `Combine all ${uploadedReadyCount} uploaded images in 1 click`;
  }

  // Primary CTA Button state
  const fmtUpper = state.options ? state.options.format.toUpperCase() : 'WEBP';
  const eligibleReady = ready + (state.settingsDirty ? converted : 0);

  if (total === 0) {
    els.convertAllBtn.disabled = true;
    els.convertAllLabel.textContent = 'Add Images to Convert';
  } else if (state.isConvertingBatch || converting > 0) {
    els.convertAllBtn.disabled = true;
    els.convertAllLabel.textContent = `Converting to ${fmtUpper}…`;
  } else if (eligibleReady > 0) {
    els.convertAllBtn.disabled = false;
    els.convertAllLabel.textContent =
      eligibleReady === 1
        ? `Convert to ${fmtUpper}`
        : `Convert ${eligibleReady} Images to ${fmtUpper}`;
  } else if (converted > 0) {
    els.convertAllBtn.disabled = false;
    els.convertAllLabel.textContent =
      converted === 1
        ? `Re-convert to ${fmtUpper}`
        : `Re-convert All (${converted}) to ${fmtUpper}`;
  } else if (uploading > 0) {
    els.convertAllBtn.disabled = true;
    els.convertAllLabel.textContent = 'Waiting for Upload…';
  } else if (paused > 0) {
    els.convertAllBtn.disabled = true;
    els.convertAllLabel.textContent = 'Resume Uploads to Convert';
  } else {
    els.convertAllBtn.disabled = true;
    els.convertAllLabel.textContent = 'Convert All';
  }
}

/* ==========================================================================
   Event Wiring & Bootstrap
   ========================================================================== */
function bindGlobalEvents() {
  // Mode switcher
  els.modeConverterBtn.addEventListener('click', () => setMode('converter'));
  els.modeStudioBtn.addEventListener('click', () => setMode('studio'));
  els.modePassportBtn.addEventListener('click', () => setMode('passport'));
  els.modeVerifyBtn.addEventListener('click', () => setMode('verify'));

  // Multi-image composer actions
  els.composePdfBtn.addEventListener('click', () => runBatchCompose('merge-pdf', { dpi: 150 }));
  els.composeGifBtn.addEventListener('click', () => runBatchCompose('animated-gif', { fps: 2 }));
  els.composeCollageBtn.addEventListener('click', () => runBatchCompose('collage', { layout: 'grid' }));
  els.composeStripBtn.addEventListener('click', () => runBatchCompose('collage', { layout: 'horizontal' }));
  els.composeDownloadBtn.addEventListener('click', () => {
    if (!lastComposeResult) return;
    downloader.start('compose-output', {
      url: lastComposeResult.downloadUrl,
      filename: lastComposeResult.outputName,
      mimeType: lastComposeResult.mimeType,
      totalBytes: lastComposeResult.size,
      expectedSha256: lastComposeResult.sha256 || lastComposeResult.verification?.sha256 || '',
    });
  });
  els.composePauseBtn.addEventListener('click', () => downloader.pause('compose-output'));
  els.composeResumeBtn.addEventListener('click', () => downloader.resume('compose-output'));

  // Dropzone click & keyboard
  els.chooseFilesBtn.addEventListener('click', (e) => {
    e.stopPropagation();
    els.fileInput.click();
  });

  els.dropzone.addEventListener('click', (e) => {
    if (e.target.closest('button')) return;
    els.fileInput.click();
  });

  els.dropzone.addEventListener('keydown', (e) => {
    if (e.key === 'Enter' || e.key === ' ') {
      e.preventDefault();
      els.fileInput.click();
    }
  });

  els.fileInput.addEventListener('change', () => {
    if (els.fileInput.files?.length) {
      addFiles(els.fileInput.files);
      els.fileInput.value = '';
    }
  });

  // Drag and Drop
  ['dragenter', 'dragover'].forEach((evt) => {
    els.dropzone.addEventListener(evt, (e) => {
      e.preventDefault();
      els.dropzone.classList.add('drag-over');
    });
  });

  ['dragleave', 'drop'].forEach((evt) => {
    els.dropzone.addEventListener(evt, (e) => {
      e.preventDefault();
      els.dropzone.classList.remove('drag-over');
    });
  });

  els.dropzone.addEventListener('drop', (e) => {
    if (e.dataTransfer?.files?.length) {
      addFiles(e.dataTransfer.files);
    }
  });

  // Prevent browser opening image if dropped slightly outside dropzone
  window.addEventListener('dragover', (e) => e.preventDefault());
  window.addEventListener('drop', (e) => {
    e.preventDefault();
    if (!e.target.closest('#dropzone') && e.dataTransfer?.files?.length) {
      addFiles(e.dataTransfer.files);
    }
  });

  // Paste from clipboard (⌘V / Ctrl+V)
  window.addEventListener('paste', (e) => {
    const items = e.clipboardData?.items;
    if (!items) return;
    const files = [];
    for (const item of items) {
      if (item.kind === 'file' && item.type.startsWith('image/')) {
        const f = item.getAsFile();
        if (f) {
          const ext = f.type.split('/')[1] || 'png';
          files.push(new File([f], `Pasted-Image-${Date.now()}.${ext}`, { type: f.type }));
        }
      }
    }
    if (files.length) {
      addFiles(files);
      showToast(`Pasted ${files.length} image${files.length > 1 ? 's' : ''} from clipboard`);
    }
  });

  // Sample image buttons
  els.sampleBtn.addEventListener('click', loadStudioSample);
  els.sampleInlineBtn.addEventListener('click', (e) => {
    e.stopPropagation();
    loadStudioSample();
  });

  // Queue controls
  els.pauseAllBtn.addEventListener('click', () => {
    uploader.pauseAll();
    downloader.pauseAll();
    showToast('Transfers paused');
  });
  els.resumeAllBtn.addEventListener('click', () => {
    uploader.resumeAll();
    downloader.resumeAll();
    showToast('Resuming transfers');
  });
  els.downloadZipBtn.addEventListener('click', downloadAllZip);
  els.clearAllBtn.addEventListener('click', clearAllItems);
  els.convertAllBtn.addEventListener('click', convertAllEligible);
}

async function bootstrap() {
  initTheme();
  bindGlobalEvents();
  const initialMode = resolveInitialMode();
  setMode(initialMode, { updateUrl: false, trackTab: false });

  try {
    const [fmtRes, healthRes, passportRes] = await Promise.all([
      fetch('/api/formats'),
      fetch('/api/health'),
      fetch('/api/passport-specs'),
    ]);

    const config = await fmtRes.json();
    const health = await healthRes.json();
    const passportData = await passportRes.json();

    state.config = config;
    state.options = { ...config.defaultOptions };

    if (health.heicSupported) {
      els.engineBadge.textContent = 'Biometric Studio';
    }

    inspector = new InspectorController({
      config,
      health,
      options: state.options,
      workflow: state.workflow,
      onChange: () => {
        state.settingsDirty = true;
        updateGlobalUI();
      },
      onWorkflowChange: () => {
        updateGlobalUI();
      },
      onReset: () => {
        Object.assign(state.options, config.defaultOptions);
        state.settingsDirty = true;
        inspector.renderAll();
        updateGlobalUI();
        showToast('Parameters reset to defaults');
      },
    });

    studioEditor = new StudioEditorController({
      getItems: () => state.items,
      onAddFiles: (files) => addFiles(files),
      onLoadSample: () => loadStudioSample(),
      uploader,
      downloader,
      showToast,
    });

    passportStudio = new PassportStudioController({
      countries: passportData.countries || [],
      getItems: () => state.items,
      onAddFiles: (files) => addFiles(files),
      onLoadPortraitSample: () => loadPortraitSample(),
      uploader,
      downloader,
      showToast,
    });

    const presetMeta = document.querySelector('meta[name="vpi-preset"]')?.getAttribute('content') || '';
    if (presetMeta.includes(':')) {
      const [cc, specId] = presetMeta.split(':');
      if (cc && specId) {
        passportStudio.selectCountry(cc);
        passportStudio.selectSpec(specId);
      }
    }

    verifyStudio = new VerifyPhotoController({
      countries: passportData.countries || [],
      getItems: () => state.items,
      onAddFiles: (files) => addFiles(files),
      onAutoFix: ({ countryCode, specId }) => {
        setMode('passport');
        if (passportStudio) {
          passportStudio.selectCountry(countryCode);
          passportStudio.selectSpec(specId);
        }
        showToast('Align your face inside the guide and click Generate Compliant Photo');
      },
      showToast,
    });

    demoController = new InteractiveDemoController({
      setMode: (m) => setMode(m),
      getPassportStudio: () => passportStudio,
      onEnsureSamplePortrait: async () => {
        if (state.items.length === 0) {
          await loadPortraitSample();
          await new Promise((r) => setTimeout(r, 220));
        }
      },
      showToast,
    });

    setMode(state.mode, { updateUrl: false, trackTab: false });
    updateGlobalUI();
    trackEvent('section_view', { section: state.mode, operation: 'initial_view' });
  } catch (err) {
    console.error('Bootstrap error:', err);
    showToast('Could not connect to VisaPassportImage server.');
  }
}

bootstrap();
