/**
 * ConvertOS Studio Editor Controller
 * Interactive visual editor covering all popular web image tools:
 * Crop & Aspect Ratios, Circle/Rounded Cutout, Filters & Tone Sliders,
 * Smart Backdrop Removal, Draw-to-Blur/Pixelate Privacy Boxes, Watermarks,
 * Dominant Color Palette Extractor & EXIF Inspector.
 */
import { trackEvent } from './tracker.js';
import { formatBytes } from './uploader.js';
import { renderVerificationCertificate } from './verify_ui.js';

const ASPECT_PRESETS = [
  { id: 'original', label: 'Original', ratio: null },
  { id: '1:1', label: '1:1 Square', ratio: 1 },
  { id: '4:5', label: '4:5 IG', ratio: 4 / 5 },
  { id: '16:9', label: '16:9 HD', ratio: 16 / 9 },
  { id: '9:16', label: '9:16 Reels', ratio: 9 / 16 },
  { id: '4:3', label: '4:3 Classic', ratio: 4 / 3 },
  { id: '3:2', label: '3:2 Photo', ratio: 3 / 2 },
  { id: '2:1', label: '2:1 Banner', ratio: 2 },
];

const FILTER_PRESETS = [
  { id: 'none', label: 'Original', css: '' },
  { id: 'vivid', label: 'Vivid', css: 'saturate(1.32) contrast(1.12)' },
  { id: 'warm', label: 'Warm', css: 'sepia(0.18) saturate(1.15) brightness(1.03)' },
  { id: 'cool', label: 'Cool', css: 'hue-rotate(12deg) saturate(1.08) brightness(1.02)' },
  { id: 'noir', label: 'Noir', css: 'grayscale(1) contrast(1.42) brightness(0.95)' },
  { id: 'mono', label: 'Mono', css: 'grayscale(1)' },
  { id: 'fade', label: 'Fade', css: 'contrast(0.84) brightness(1.08) saturate(0.82)' },
  { id: 'sepia', label: 'Sepia', css: 'sepia(0.85)' },
  { id: 'dramatic', label: 'Dramatic', css: 'contrast(1.3) saturate(0.75) brightness(0.94)' },
];

const WATERMARK_STAMPS = [
  { value: '', label: 'Off' },
  { value: 'CONFIDENTIAL', label: 'CONFIDENTIAL' },
  { value: 'DRAFT', label: 'DRAFT' },
  { value: 'SAMPLE', label: 'SAMPLE' },
  { value: '© COPYRIGHT', label: '© COPYRIGHT' },
  { value: 'DO NOT COPY', label: 'DO NOT COPY' },
];

const BG_SWATCHES = [
  { id: 'transparent', label: 'Transparent', css: 'repeating-conic-gradient(#d0d0d5 0% 25%, #fff 0% 50%) 50% / 10px 10px' },
  { id: '#FFFFFF', label: 'White', css: '#FFFFFF' },
  { id: '#F5F5F7', label: 'Light Gray', css: '#F5F5F7' },
  { id: '#0071E3', label: 'Apple Blue', css: '#0071E3' },
  { id: '#1C1C1E', label: 'Graphite', css: '#1C1C1E' },
];

function el(tag, className, text) {
  const n = document.createElement(tag);
  if (className) n.className = className;
  if (text !== undefined) n.textContent = text;
  return n;
}

export class StudioEditorController {
  constructor({ getItems, onAddFiles, onLoadSample, uploader, downloader, showToast }) {
    this.getItems = getItems;
    this.onAddFiles = onAddFiles;
    this.onLoadSample = onLoadSample;
    this.uploader = uploader;
    this.downloader = downloader;
    this.showToast = showToast;

    this.selectedItemId = null;
    this.activeTab = 'crop'; // crop | style | privacy | info
    this.interactMode = 'pan'; // pan | blur

    this.loadedImg = null;
    this.loadedSrc = null;
    this.loadedItemId = null;
    this.inspectCache = new Map();

    this.edit = this._defaultEdit();
    this.panX = 0;
    this.panY = 0;
    this.dragging = false;
    this.dragStart = { x: 0, y: 0, panX: 0, panY: 0 };
    this.draftBlurBox = null;
    this.isProcessing = false;
    this.lastResult = null;

    this.els = {
      dropzone: document.getElementById('studioDropzone'),
      chooseBtn: document.getElementById('studioChooseBtn'),
      sampleBtn: document.getElementById('studioSampleBtn'),
      fileInput: document.getElementById('fileInput'),
      filmstripCard: document.getElementById('studioFilmstripCard'),
      filmstrip: document.getElementById('studioFilmstrip'),
      transferMini: document.getElementById('studioTransferMini'),
      canvasCard: document.getElementById('studioCanvasCard'),
      canvasTitle: document.getElementById('studioCanvasTitle'),
      canvasHint: document.getElementById('studioCanvasHint'),
      modePanBtn: document.getElementById('studioModePanBtn'),
      modeBlurBtn: document.getElementById('studioModeBlurBtn'),
      resetAllBtn: document.getElementById('studioResetAllBtn'),
      frame: document.getElementById('studioFrame'),
      canvas: document.getElementById('studioCanvas'),
      dimPill: document.getElementById('studioDimPill'),
      tabBar: document.getElementById('studioTabBar'),
      panelBody: document.getElementById('studioPanelBody'),
      exportFmtSeg: document.getElementById('studioExportFmtSeg'),
      applyBtn: document.getElementById('studioApplyBtn'),
      applyLabel: document.getElementById('studioApplyLabel'),
      recipe: document.getElementById('studioRecipe'),
      resultCard: document.getElementById('studioResultCard'),
      resultImg: document.getElementById('studioResultImg'),
      resultTitle: document.getElementById('studioResultTitle'),
      resultStats: document.getElementById('studioResultStats'),
      downloadBtn: document.getElementById('studioDownloadBtn'),
      dlProgress: document.getElementById('studioDlProgress'),
      dlStatus: document.getElementById('studioDlStatus'),
      dlDetail: document.getElementById('studioDlDetail'),
      dlFill: document.getElementById('studioDlFill'),
      dlPauseBtn: document.getElementById('studioDlPauseBtn'),
      dlResumeBtn: document.getElementById('studioDlResumeBtn'),
    };

    this._bindEvents();
    this.renderPanel();
    this.syncQueue();
  }

  _defaultEdit() {
    return {
      aspect: 'original',
      zoom: 1.0,
      rotate: 0,
      straighten: 0,
      flipH: false,
      flipV: false,
      cornerRadius: 0,
      borderWidth: 0,
      borderColor: '#FFFFFF',
      filter: 'none',
      brightness: 1.0,
      contrast: 1.0,
      saturation: 1.0,
      sharpness: 1.0,
      vignette: 0,
      removeBg: false,
      bgTolerance: 34,
      bgReplace: 'transparent',
      blurToolMode: 'blur',
      blurStrength: 'medium',
      blurRegions: [],
      watermarkText: '',
      watermarkPosition: 'bottom-right',
      watermarkOpacity: 50,
      watermarkSize: 'md',
      watermarkColor: 'white',
      outputFormat: 'png',
      quality: 90,
    };
  }

  getActiveItem() {
    const items = this.getItems();
    if (!items.length) return null;
    const found = items.find((i) => i.id === this.selectedItemId);
    if (found) return found;
    this.selectedItemId = items[items.length - 1].id;
    return items[items.length - 1];
  }

  _bindEvents() {
    this.els.chooseBtn.addEventListener('click', (e) => {
      e.stopPropagation();
      this.els.fileInput.click();
    });
    this.els.dropzone.addEventListener('click', (e) => {
      if (e.target.closest('button')) return;
      this.els.fileInput.click();
    });
    this.els.sampleBtn.addEventListener('click', (e) => {
      e.stopPropagation();
      this.onLoadSample();
    });

    ['dragenter', 'dragover'].forEach((evt) => {
      this.els.dropzone.addEventListener(evt, (e) => {
        e.preventDefault();
        this.els.dropzone.classList.add('drag-over');
      });
    });
    ['dragleave', 'drop'].forEach((evt) => {
      this.els.dropzone.addEventListener(evt, (e) => {
        e.preventDefault();
        this.els.dropzone.classList.remove('drag-over');
      });
    });
    this.els.dropzone.addEventListener('drop', (e) => {
      if (e.dataTransfer?.files?.length) this.onAddFiles(e.dataTransfer.files);
    });

    // Tab switching
    this.els.tabBar.querySelectorAll('[data-stab]').forEach((btn) => {
      btn.addEventListener('click', () => {
        this.activeTab = btn.dataset.stab;
        this.els.tabBar.querySelectorAll('[data-stab]').forEach((b) =>
          b.classList.toggle('active', b === btn)
        );
        if (this.activeTab === 'info') {
          this._fetchInspectForActive();
        }
        trackEvent('section_view', {
          section: `studio:${this.activeTab}`,
          operation: `studio_tab:${this.activeTab}`,
        });
        this.renderPanel();
      });
    });

    // Export format switcher
    this.els.exportFmtSeg.querySelectorAll('[data-sfmt]').forEach((btn) => {
      btn.addEventListener('click', () => {
        this.edit.outputFormat = btn.dataset.sfmt;
        this.els.exportFmtSeg.querySelectorAll('[data-sfmt]').forEach((b) =>
          b.classList.toggle('active', b === btn)
        );
        this.renderRecipe();
      });
    });

    // Interaction mode: Pan & Crop vs Draw Blur
    this.els.modePanBtn.addEventListener('click', () => this.setInteractMode('pan'));
    this.els.modeBlurBtn.addEventListener('click', () => this.setInteractMode('blur'));

    this.els.resetAllBtn.addEventListener('click', () => {
      const keepFmt = this.edit.outputFormat;
      this.edit = this._defaultEdit();
      this.edit.outputFormat = keepFmt;
      this.panX = 0;
      this.panY = 0;
      this.updateFrameGeometry();
      this.renderPanel();
      this.renderRecipe();
      this.showToast('Studio edits reset');
    });

    // Canvas pointer interactions (Pan OR Draw Blur rectangle)
    const frame = this.els.frame;
    frame.addEventListener('pointerdown', (e) => {
      if (!this.loadedImg) return;
      frame.setPointerCapture(e.pointerId);
      const rect = frame.getBoundingClientRect();
      if (this.interactMode === 'blur') {
        const sx = Math.max(0, Math.min(1, (e.clientX - rect.left) / rect.width));
        const sy = Math.max(0, Math.min(1, (e.clientY - rect.top) / rect.height));
        this.draftBlurBox = { sx, sy, ex: sx, ey: sy };
        this.drawPreview();
      } else {
        this.dragging = true;
        this.dragStart = { x: e.clientX, y: e.clientY, panX: this.panX, panY: this.panY };
      }
    });

    frame.addEventListener('pointermove', (e) => {
      if (!this.loadedImg) return;
      const rect = frame.getBoundingClientRect();
      if (this.draftBlurBox) {
        this.draftBlurBox.ex = Math.max(0, Math.min(1, (e.clientX - rect.left) / rect.width));
        this.draftBlurBox.ey = Math.max(0, Math.min(1, (e.clientY - rect.top) / rect.height));
        this.drawPreview();
      } else if (this.dragging) {
        this.panX = this.dragStart.panX + (e.clientX - this.dragStart.x);
        this.panY = this.dragStart.panY + (e.clientY - this.dragStart.y);
        this._clampPan();
        this.drawPreview();
      }
    });

    const endPointer = () => {
      if (this.draftBlurBox) {
        const b = this.draftBlurBox;
        this.draftBlurBox = null;
        const x = Math.min(b.sx, b.ex);
        const y = Math.min(b.sy, b.ey);
        const w = Math.abs(b.ex - b.sx);
        const h = Math.abs(b.ey - b.sy);
        if (w >= 0.025 && h >= 0.025) {
          this.edit.blurRegions.push({
            x,
            y,
            w,
            h,
            mode: this.edit.blurToolMode,
            strength: this.edit.blurStrength,
          });
          if (this.activeTab === 'privacy') this.renderPanel();
          this.renderRecipe();
        }
        this.drawPreview();
      }
      this.dragging = false;
    };
    frame.addEventListener('pointerup', endPointer);
    frame.addEventListener('pointercancel', endPointer);

    frame.addEventListener(
      'wheel',
      (e) => {
        if (!this.loadedImg || this.interactMode !== 'pan') return;
        e.preventDefault();
        this.edit.zoom = Math.max(1.0, Math.min(3.5, this.edit.zoom - e.deltaY * 0.0015));
        this._clampPan();
        this.drawPreview();
        if (this.activeTab === 'crop') this.renderPanel();
      },
      { passive: false }
    );

    this.els.applyBtn.addEventListener('click', () => this.applyAndExport());

    this.els.downloadBtn.addEventListener('click', () => {
      if (!this.lastResult || !this.downloader) return;
      this.downloader.start('studio-output', {
        url: this.lastResult.downloadUrl,
        filename: this.lastResult.outputName,
        mimeType: this.lastResult.mimeType || 'image/png',
        totalBytes: this.lastResult.size,
        expectedSha256: this.lastResult.sha256 || this.lastResult.verification?.sha256 || '',
      });
    });

    this.els.dlPauseBtn.addEventListener('click', () => this.downloader?.pause('studio-output'));
    this.els.dlResumeBtn.addEventListener('click', () => this.downloader?.resume('studio-output'));
  }

  setInteractMode(mode) {
    this.interactMode = mode === 'blur' ? 'blur' : 'pan';
    this.els.modePanBtn.classList.toggle('active', this.interactMode === 'pan');
    this.els.modeBlurBtn.classList.toggle('active', this.interactMode === 'blur');
    this.els.frame.classList.toggle('blur-cursor', this.interactMode === 'blur');
    this.els.canvasHint.textContent =
      this.interactMode === 'blur'
        ? 'Drag rectangles directly over faces, license plates, or text to censor them'
        : 'Drag to pan · Scroll to zoom · Switch to Draw Blur to censor sensitive areas';
  }

  _getEffectiveDims() {
    if (!this.loadedImg) return { effW: 1, effH: 1 };
    const nw = this.loadedImg.naturalWidth || 1;
    const nh = this.loadedImg.naturalHeight || 1;
    return this.edit.rotate === 90 || this.edit.rotate === 270
      ? { effW: nh, effH: nw }
      : { effW: nw, effH: nh };
  }

  _getTargetRatio() {
    const preset = ASPECT_PRESETS.find((a) => a.id === this.edit.aspect);
    if (preset && preset.ratio) return preset.ratio;
    const { effW, effH } = this._getEffectiveDims();
    return effW / Math.max(1, effH);
  }

  updateFrameGeometry() {
    const ratio = this._getTargetRatio();
    const maxW = 440;
    const maxH = 380;
    let w, h;
    if (ratio >= maxW / maxH) {
      w = maxW;
      h = Math.max(120, Math.round(maxW / ratio));
    } else {
      h = maxH;
      w = Math.max(140, Math.round(maxH * ratio));
    }

    this.els.frame.style.width = `${w}px`;
    this.els.frame.style.height = `${h}px`;
    const dpr = Math.min(2, window.devicePixelRatio || 1);
    this.els.canvas.width = Math.round(w * dpr);
    this.els.canvas.height = Math.round(h * dpr);
    this._frameW = w;
    this._frameH = h;
    this._dpr = dpr;

    this._clampPan();
    this.drawPreview();
  }

  _getDisplayMetrics() {
    const frameW = this._frameW || 380;
    const frameH = this._frameH || 360;
    const { effW, effH } = this._getEffectiveDims();
    const coverScale = Math.max(frameW / effW, frameH / effH);
    const dispW = effW * coverScale * this.edit.zoom;
    const dispH = effH * coverScale * this.edit.zoom;
    return { frameW, frameH, effW, effH, dispW, dispH };
  }

  _clampPan() {
    if (!this.loadedImg) return;
    const { frameW, frameH, dispW, dispH } = this._getDisplayMetrics();
    const maxX = Math.max(0, (dispW - frameW) / 2);
    const maxY = Math.max(0, (dispH - frameH) / 2);
    this.panX = Math.max(-maxX, Math.min(maxX, this.panX));
    this.panY = Math.max(-maxY, Math.min(maxY, this.panY));
  }

  getNormalizedCrop() {
    const { frameW, frameH, dispW, dispH } = this._getDisplayMetrics();
    const width = Math.min(1, frameW / dispW);
    const height = Math.min(1, frameH / dispH);
    const x = Math.max(0, Math.min(1 - width, (dispW / 2 - frameW / 2 - this.panX) / dispW));
    const y = Math.max(0, Math.min(1 - height, (dispH / 2 - frameH / 2 - this.panY) / dispH));
    return { x, y, width, height };
  }

  drawPreview() {
    const canvas = this.els.canvas;
    const ctx = canvas.getContext('2d');
    if (!ctx) return;

    const frameW = this._frameW || 380;
    const frameH = this._frameH || 360;
    const dpr = this._dpr || 1;
    const e = this.edit;

    ctx.save();
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, frameW, frameH);

    // Clip rounded corners or circle preview
    if (e.cornerRadius > 0) {
      ctx.beginPath();
      if (e.cornerRadius >= 50) {
        ctx.ellipse(frameW / 2, frameH / 2, frameW / 2, frameH / 2, 0, 0, Math.PI * 2);
      } else {
        const rad = Math.min(frameW, frameH) * (e.cornerRadius / 100);
        ctx.roundRect(0, 0, frameW, frameH, rad);
      }
      ctx.clip();
    }

    if (this.loadedImg) {
      const { dispW, dispH } = this._getDisplayMetrics();
      const swapped = e.rotate === 90 || e.rotate === 270;
      const drawW = swapped ? dispH : dispW;
      const drawH = swapped ? dispW : dispH;

      const preset = FILTER_PRESETS.find((f) => f.id === e.filter);
      const cssFilters = [];
      if (preset?.css) cssFilters.push(preset.css);
      if (Math.abs(e.brightness - 1) > 0.01) cssFilters.push(`brightness(${e.brightness})`);
      if (Math.abs(e.contrast - 1) > 0.01) cssFilters.push(`contrast(${e.contrast})`);
      if (Math.abs(e.saturation - 1) > 0.01) cssFilters.push(`saturate(${e.saturation})`);

      ctx.save();
      ctx.filter = cssFilters.length ? cssFilters.join(' ') : 'none';
      ctx.translate(frameW / 2 + this.panX, frameH / 2 + this.panY);
      ctx.scale(e.flipH ? -1 : 1, e.flipV ? -1 : 1);
      ctx.rotate(((e.rotate + e.straighten) * Math.PI) / 180);
      ctx.imageSmoothingEnabled = true;
      ctx.imageSmoothingQuality = 'high';
      ctx.drawImage(this.loadedImg, -drawW / 2, -drawH / 2, drawW, drawH);
      ctx.restore();

      // Vignette overlay preview
      if (e.vignette > 0) {
        const grad = ctx.createRadialGradient(
          frameW / 2,
          frameH / 2,
          Math.min(frameW, frameH) * 0.25,
          frameW / 2,
          frameH / 2,
          Math.hypot(frameW, frameH) * 0.55
        );
        grad.addColorStop(0, 'rgba(0,0,0,0)');
        grad.addColorStop(1, `rgba(0,0,0,${(e.vignette / 100) * 0.72})`);
        ctx.fillStyle = grad;
        ctx.fillRect(0, 0, frameW, frameH);
      }

      // Render privacy blur/pixelate indicator boxes
      for (const r of e.blurRegions) {
        const rx = r.x * frameW;
        const ry = r.y * frameH;
        const rw = r.w * frameW;
        const rh = r.h * frameH;
        ctx.save();
        ctx.fillStyle = r.mode === 'pixelate' ? 'rgba(94, 92, 230, 0.34)' : 'rgba(10, 132, 255, 0.32)';
        ctx.strokeStyle = 'rgba(255, 255, 255, 0.92)';
        ctx.lineWidth = 1.5;
        ctx.setLineDash([4, 3]);
        ctx.fillRect(rx, ry, rw, rh);
        ctx.strokeRect(rx, ry, rw, rh);
        ctx.setLineDash([]);
        ctx.fillStyle = '#FFFFFF';
        ctx.font = '600 10px -apple-system, sans-serif';
        ctx.fillText(r.mode === 'pixelate' ? 'PIXELATE' : 'BLUR', rx + 5, ry + 13);
        ctx.restore();
      }

      if (this.draftBlurBox) {
        const b = this.draftBlurBox;
        const rx = Math.min(b.sx, b.ex) * frameW;
        const ry = Math.min(b.sy, b.ey) * frameH;
        const rw = Math.abs(b.ex - b.sx) * frameW;
        const rh = Math.abs(b.ey - b.sy) * frameH;
        ctx.save();
        ctx.fillStyle = 'rgba(10, 132, 255, 0.28)';
        ctx.strokeStyle = '#0A84FF';
        ctx.lineWidth = 2;
        ctx.fillRect(rx, ry, rw, rh);
        ctx.strokeRect(rx, ry, rw, rh);
        ctx.restore();
      }

      // Live Watermark preview
      if (e.watermarkText.trim()) {
        ctx.save();
        const fontSz = Math.max(11, Math.round(Math.min(frameW, frameH) * ({ sm: 0.036, md: 0.056, lg: 0.085 }[e.watermarkSize] || 0.056)));
        ctx.font = `700 ${fontSz}px -apple-system, BlinkMacSystemFont, sans-serif`;
        const alpha = e.watermarkOpacity / 100;
        const fillCol =
          e.watermarkColor === 'dark'
            ? `rgba(28,28,30,${alpha})`
            : e.watermarkColor === 'accent'
            ? `rgba(10,132,255,${alpha})`
            : `rgba(255,255,255,${alpha})`;
        ctx.fillStyle = fillCol;
        ctx.shadowColor = e.watermarkColor === 'dark' ? 'rgba(255,255,255,0.35)' : 'rgba(0,0,0,0.45)';
        ctx.shadowBlur = 3;

        if (e.watermarkPosition === 'tile') {
          ctx.translate(frameW / 2, frameH / 2);
          ctx.rotate((-30 * Math.PI) / 180);
          ctx.textAlign = 'center';
          for (let y = -frameH; y <= frameH; y += Math.max(46, fontSz * 3.2)) {
            for (let x = -frameW; x <= frameW; x += Math.max(96, fontSz * 7.5)) {
              ctx.fillText(e.watermarkText, x, y);
            }
          }
        } else {
          const pad = 14;
          const pos = e.watermarkPosition;
          ctx.textAlign = pos.includes('left') ? 'left' : pos.includes('right') ? 'right' : 'center';
          ctx.textBaseline = pos.includes('top') ? 'top' : pos.includes('bottom') ? 'bottom' : 'middle';
          const tx = pos.includes('left') ? pad : pos.includes('right') ? frameW - pad : frameW / 2;
          const ty = pos.includes('top') ? pad : pos.includes('bottom') ? frameH - pad : frameH / 2;
          ctx.fillText(e.watermarkText, tx, ty);
        }
        ctx.restore();
      }
    }

    // Studio border frame preview
    if (e.borderWidth > 0) {
      ctx.strokeStyle = e.borderColor;
      ctx.lineWidth = Math.max(4, Math.round(e.borderWidth * 0.65));
      ctx.strokeRect(0, 0, frameW, frameH);
    }

    ctx.restore();

    // Update dimension pill
    const active = this.getActiveItem();
    if (active?.meta) {
      const crop = this.getNormalizedCrop();
      const { effW, effH } = this._getEffectiveDims();
      const cw = Math.round(crop.width * effW);
      const ch = Math.round(crop.height * effH);
      this.els.dimPill.textContent = `${cw} × ${ch} px · ${e.aspect === 'original' ? 'Original' : e.aspect}`;
    }
  }

  _buildSlider({ label, value, min, max, step = 0.05, fmt, onChange }) {
    const group = el('div', 'param-group');
    const hdr = el('div', 'param-header');
    hdr.appendChild(el('span', 'param-label', label));
    const pill = el('span', 'param-value-pill', fmt(value));
    hdr.appendChild(pill);
    group.appendChild(hdr);

    const s = document.createElement('input');
    s.type = 'range';
    s.className = 'apple-slider';
    s.min = String(min);
    s.max = String(max);
    s.step = String(step);
    s.value = String(value);

    const paint = (v) => {
      const pct = ((v - min) / Math.max(0.0001, max - min)) * 100;
      s.style.background = `linear-gradient(to right, var(--accent) 0%, var(--accent) ${pct}%, var(--bg-control) ${pct}%, var(--bg-control) 100%)`;
    };
    paint(value);

    s.addEventListener('input', () => {
      const num = Number(s.value);
      pill.textContent = fmt(num);
      paint(num);
      onChange(num);
    });
    group.appendChild(s);
    return group;
  }

  _buildSegmented(label, value, choices, onSelect) {
    const group = el('div', 'param-group');
    const hdr = el('div', 'param-header');
    hdr.appendChild(el('span', 'param-label', label));
    group.appendChild(hdr);
    const seg = el('div', 'segmented');
    for (const c of choices) {
      const b = el('button', `seg-btn${c.value === value ? ' active' : ''}`, c.label);
      b.type = 'button';
      b.addEventListener('click', () => onSelect(c.value));
      seg.appendChild(b);
    }
    group.appendChild(seg);
    return group;
  }

  renderPanel() {
    const box = this.els.panelBody;
    box.innerHTML = '';
    const e = this.edit;

    if (this.activeTab === 'crop') {
      // Aspect Ratio Chips
      const grp = el('div', 'param-group');
      grp.appendChild(el('span', 'param-label', 'Aspect Ratio'));
      const grid = el('div', 'chip-grid chip-grid-4');
      for (const a of ASPECT_PRESETS) {
        const b = el('button', `chip-btn${e.aspect === a.id ? ' active' : ''}`, a.label);
        b.type = 'button';
        b.addEventListener('click', () => {
          e.aspect = a.id;
          this.panX = 0;
          this.panY = 0;
          this.updateFrameGeometry();
          this.renderPanel();
          this.renderRecipe();
        });
        grid.appendChild(b);
      }
      grp.appendChild(grid);
      box.appendChild(grp);

      box.appendChild(
        this._buildSlider({
          label: 'Zoom',
          value: e.zoom,
          min: 1,
          max: 3.5,
          step: 0.02,
          fmt: (v) => `${v.toFixed(2)}×`,
          onChange: (v) => {
            e.zoom = v;
            this._clampPan();
            this.drawPreview();
          },
        })
      );

      box.appendChild(
        this._buildSlider({
          label: 'Straighten',
          value: e.straighten,
          min: -15,
          max: 15,
          step: 0.5,
          fmt: (v) => `${v > 0 ? '+' : ''}${v}°`,
          onChange: (v) => {
            e.straighten = v;
            this.drawPreview();
          },
        })
      );

      // Rotate & Flip quick row
      const geomRow = el('div', 'chip-grid');
      const rotBtn = el('button', 'chip-btn', `Rotate (${e.rotate}°)`);
      rotBtn.type = 'button';
      rotBtn.addEventListener('click', () => {
        e.rotate = (e.rotate + 90) % 360;
        this.panX = 0;
        this.panY = 0;
        this.updateFrameGeometry();
        this.renderPanel();
      });
      const fhBtn = el('button', `chip-btn${e.flipH ? ' active' : ''}`, 'Flip H');
      fhBtn.type = 'button';
      fhBtn.addEventListener('click', () => {
        e.flipH = !e.flipH;
        this.drawPreview();
        this.renderPanel();
      });
      const fvBtn = el('button', `chip-btn${e.flipV ? ' active' : ''}`, 'Flip V');
      fvBtn.type = 'button';
      fvBtn.addEventListener('click', () => {
        e.flipV = !e.flipV;
        this.drawPreview();
        this.renderPanel();
      });
      geomRow.append(rotBtn, fhBtn, fvBtn);
      box.appendChild(geomRow);

      box.appendChild(
        this._buildSegmented(
          'Corner Shape / Cutout',
          e.cornerRadius,
          [
            { value: 0, label: 'Square' },
            { value: 10, label: 'Rounded' },
            { value: 24, label: 'Squircle' },
            { value: 50, label: 'Circle' },
          ],
          (v) => {
            e.cornerRadius = v;
            this.drawPreview();
            this.renderPanel();
            this.renderRecipe();
          }
        )
      );

      box.appendChild(
        this._buildSegmented(
          'Studio Border Frame',
          e.borderWidth,
          [
            { value: 0, label: 'None' },
            { value: 12, label: 'Thin' },
            { value: 28, label: 'Gallery' },
          ],
          (v) => {
            e.borderWidth = v;
            this.drawPreview();
            this.renderPanel();
          }
        )
      );
    } else if (this.activeTab === 'style') {
      // 1-Click Filter Grid
      const fGrp = el('div', 'param-group');
      fGrp.appendChild(el('span', 'param-label', 'Apple Photo Filters'));
      const fGrid = el('div', 'chip-grid');
      for (const f of FILTER_PRESETS) {
        const b = el('button', `chip-btn${e.filter === f.id ? ' active' : ''}`, f.label);
        b.type = 'button';
        b.addEventListener('click', () => {
          e.filter = f.id;
          this.drawPreview();
          this.renderPanel();
          this.renderRecipe();
        });
        fGrid.appendChild(b);
      }
      fGrp.appendChild(fGrid);
      box.appendChild(fGrp);

      box.appendChild(
        this._buildSlider({
          label: 'Brightness',
          value: e.brightness,
          min: 0.5,
          max: 1.5,
          step: 0.02,
          fmt: (v) => `${Math.round(v * 100)}%`,
          onChange: (v) => {
            e.brightness = v;
            this.drawPreview();
          },
        })
      );
      box.appendChild(
        this._buildSlider({
          label: 'Contrast',
          value: e.contrast,
          min: 0.5,
          max: 1.5,
          step: 0.02,
          fmt: (v) => `${Math.round(v * 100)}%`,
          onChange: (v) => {
            e.contrast = v;
            this.drawPreview();
          },
        })
      );
      box.appendChild(
        this._buildSlider({
          label: 'Saturation',
          value: e.saturation,
          min: 0,
          max: 2.0,
          step: 0.05,
          fmt: (v) => `${Math.round(v * 100)}%`,
          onChange: (v) => {
            e.saturation = v;
            this.drawPreview();
          },
        })
      );
      box.appendChild(
        this._buildSlider({
          label: 'Vignette',
          value: e.vignette,
          min: 0,
          max: 100,
          step: 2,
          fmt: (v) => `${v}%`,
          onChange: (v) => {
            e.vignette = v;
            this.drawPreview();
          },
        })
      );

      // Smart Backdrop Removal
      const rmRow = el('label', 'toggle-row');
      const copy = el('div', 'toggle-copy');
      copy.appendChild(el('span', 'param-label', 'Remove Solid Backdrop'));
      copy.appendChild(el('span', 'param-sub', 'Smart edge-feathered studio & logo cutout'));
      const sw = el('span', 'ios-switch');
      const inp = document.createElement('input');
      inp.type = 'checkbox';
      inp.checked = e.removeBg;
      inp.addEventListener('change', () => {
        e.removeBg = inp.checked;
        this.renderPanel();
        this.renderRecipe();
      });
      sw.append(inp, el('span', 'ios-switch-track'));
      rmRow.append(copy, sw);
      box.appendChild(rmRow);

      if (e.removeBg) {
        box.appendChild(
          this._buildSlider({
            label: 'Edge Tolerance',
            value: e.bgTolerance,
            min: 12,
            max: 75,
            step: 1,
            fmt: (v) => `${v}`,
            onChange: (v) => {
              e.bgTolerance = v;
            },
          })
        );
        const bgGrp = el('div', 'param-group');
        bgGrp.appendChild(el('span', 'param-label', 'Replacement Background'));
        const row = el('div', 'swatch-row');
        for (const s of BG_SWATCHES) {
          const sb = el('button', `swatch-btn${e.bgReplace === s.id ? ' active' : ''}`);
          sb.type = 'button';
          sb.style.background = s.css;
          sb.title = s.label;
          sb.addEventListener('click', () => {
            e.bgReplace = s.id;
            this.renderPanel();
          });
          row.appendChild(sb);
        }
        const isCustomBg = e.bgReplace !== 'transparent' && !BG_SWATCHES.some((s) => s.id === e.bgReplace);
        const customLbl = el('label', `swatch-btn swatch-btn-custom${isCustomBg ? ' active' : ''}`);
        customLbl.title = 'Custom Background Color';
        if (isCustomBg) customLbl.style.background = e.bgReplace;
        const colorInp = document.createElement('input');
        colorInp.type = 'color';
        colorInp.value = isCustomBg ? e.bgReplace : '#FFFFFF';
        colorInp.setAttribute('aria-label', 'Custom Studio replacement background color');
        colorInp.addEventListener('change', () => {
          e.bgReplace = colorInp.value;
          this.renderPanel();
        });
        customLbl.appendChild(colorInp);
        row.appendChild(customLbl);
        bgGrp.appendChild(row);
        box.appendChild(bgGrp);
      }
    } else if (this.activeTab === 'privacy') {
      // Privacy Blur / Pixelate section
      const bHdr = el('div', 'param-header');
      bHdr.appendChild(el('span', 'param-label', 'Privacy Blur & Pixelate'));
      bHdr.appendChild(el('span', 'param-value-pill', `${e.blurRegions.length} box${e.blurRegions.length === 1 ? '' : 'es'}`));
      box.appendChild(bHdr);

      box.appendChild(
        this._buildSegmented(
          'Censor Style',
          e.blurToolMode,
          [
            { value: 'blur', label: 'Gaussian Blur' },
            { value: 'pixelate', label: 'Mosaic Pixelate' },
          ],
          (v) => {
            e.blurToolMode = v;
            this.setInteractMode('blur');
            this.renderPanel();
          }
        )
      );

      box.appendChild(
        this._buildSegmented(
          'Strength',
          e.blurStrength,
          [
            { value: 'light', label: 'Light' },
            { value: 'medium', label: 'Medium' },
            { value: 'strong', label: 'Strong' },
          ],
          (v) => {
            e.blurStrength = v;
            this.renderPanel();
          }
        )
      );

      const blurBtns = el('div', 'chip-grid');
      const drawToggle = el('button', `chip-btn${this.interactMode === 'blur' ? ' active' : ''}`, this.interactMode === 'blur' ? 'Drawing Active' : 'Draw on Image');
      drawToggle.type = 'button';
      drawToggle.addEventListener('click', () => {
        this.setInteractMode(this.interactMode === 'blur' ? 'pan' : 'blur');
        this.renderPanel();
      });
      const undoBtn = el('button', 'chip-btn', 'Undo Last');
      undoBtn.type = 'button';
      undoBtn.disabled = e.blurRegions.length === 0;
      undoBtn.addEventListener('click', () => {
        e.blurRegions.pop();
        this.drawPreview();
        this.renderPanel();
        this.renderRecipe();
      });
      const clrBtn = el('button', 'chip-btn', 'Clear All');
      clrBtn.type = 'button';
      clrBtn.disabled = e.blurRegions.length === 0;
      clrBtn.addEventListener('click', () => {
        e.blurRegions = [];
        this.drawPreview();
        this.renderPanel();
        this.renderRecipe();
      });
      blurBtns.append(drawToggle, undoBtn, clrBtn);
      box.appendChild(blurBtns);

      // Watermark section
      const wmGrp = el('div', 'param-group');
      wmGrp.style.marginTop = '6px';
      wmGrp.appendChild(el('span', 'param-label', 'Quick Watermark Stamps'));
      const wmGrid = el('div', 'chip-grid');
      for (const st of WATERMARK_STAMPS) {
        const b = el('button', `chip-btn${e.watermarkText === st.value ? ' active' : ''}`, st.label);
        b.type = 'button';
        b.addEventListener('click', () => {
          e.watermarkText = st.value;
          this.drawPreview();
          this.renderPanel();
          this.renderRecipe();
        });
        wmGrid.appendChild(b);
      }
      wmGrp.appendChild(wmGrid);

      const wmInput = document.createElement('input');
      wmInput.type = 'text';
      wmInput.className = 'studio-text-input';
      wmInput.placeholder = 'Optional custom watermark text…';
      wmInput.value = e.watermarkText;
      wmInput.addEventListener('input', () => {
        e.watermarkText = wmInput.value;
        this.drawPreview();
        this.renderRecipe();
      });
      wmGrp.appendChild(wmInput);
      box.appendChild(wmGrp);

      if (e.watermarkText.trim()) {
        box.appendChild(
          this._buildSegmented(
            'Position',
            e.watermarkPosition,
            [
              { value: 'bottom-right', label: 'Corner' },
              { value: 'center', label: 'Center' },
              { value: 'top-left', label: 'Top-Left' },
              { value: 'tile', label: 'Diagonal Tile' },
            ],
            (v) => {
              e.watermarkPosition = v;
              this.drawPreview();
              this.renderPanel();
            }
          )
        );
        box.appendChild(
          this._buildSegmented(
            'Size & Color',
            e.watermarkSize,
            [
              { value: 'sm', label: 'Small' },
              { value: 'md', label: 'Medium' },
              { value: 'lg', label: 'Large' },
            ],
            (v) => {
              e.watermarkSize = v;
              this.drawPreview();
              this.renderPanel();
            }
          )
        );
        box.appendChild(
          this._buildSegmented(
            'Watermark Tint',
            e.watermarkColor,
            [
              { value: 'white', label: 'White' },
              { value: 'dark', label: 'Dark' },
              { value: 'accent', label: 'Blue' },
            ],
            (v) => {
              e.watermarkColor = v;
              this.drawPreview();
              this.renderPanel();
            }
          )
        );
        box.appendChild(
          this._buildSlider({
            label: 'Opacity',
            value: e.watermarkOpacity,
            min: 15,
            max: 90,
            step: 5,
            fmt: (v) => `${v}%`,
            onChange: (v) => {
              e.watermarkOpacity = v;
              this.drawPreview();
            },
          })
        );
      }
    } else if (this.activeTab === 'info') {
      const active = this.getActiveItem();
      if (!active || !active.uploadId) {
        box.appendChild(el('p', 'param-sub', 'Upload an image to extract its Color Palette and EXIF Metadata.'));
        return;
      }
      const info = this.inspectCache.get(active.uploadId);
      if (!info) {
        box.appendChild(el('p', 'param-sub', 'Analyzing dominant colors & EXIF metadata…'));
        this._fetchInspectForActive();
        return;
      }

      // Dominant Color Palette (click to copy hex!)
      const pGrp = el('div', 'param-group');
      const pHdr = el('div', 'param-header');
      pHdr.appendChild(el('span', 'param-label', 'Dominant Color Palette'));
      pHdr.appendChild(el('span', 'param-sub', 'Tap swatch to copy HEX'));
      pGrp.appendChild(pHdr);

      const pGrid = el('div', 'palette-grid');
      for (const c of info.palette || []) {
        const card = el('button', 'palette-card');
        card.type = 'button';
        const sw = el('div', 'palette-swatch');
        sw.style.backgroundColor = c.hex;
        card.append(sw, el('span', 'palette-hex', c.hex), el('span', 'palette-pct', `${c.percent}%`));
        card.addEventListener('click', () => {
          navigator.clipboard?.writeText(c.hex).catch(() => {});
          this.showToast(`Copied ${c.hex}`);
        });
        pGrid.appendChild(card);
      }
      pGrp.appendChild(pGrid);
      box.appendChild(pGrp);

      // Technical & EXIF table
      const eGrp = el('div', 'param-group');
      eGrp.appendChild(el('span', 'param-label', 'Technical & EXIF Info'));
      const tbl = el('div', 'exif-table');
      const rows = [
        ['Dimensions', `${info.width} × ${info.height} px (${info.megapixels} MP)`],
        ['Aspect Ratio', info.aspectRatio],
        ['Format & Mode', `${info.format} · ${info.colorMode}`],
        ['Transparency', info.hasAlpha ? 'Yes (Alpha Channel)' : 'Opaque'],
        ['Density', info.dpi],
        ['File Size', formatBytes(info.fileSize)],
        ...Object.entries(info.exif || {}),
      ];
      for (const [k, v] of rows) {
        const r = el('div', 'exif-row');
        r.append(el('span', 'exif-key', k), el('span', 'exif-val', String(v)));
        tbl.appendChild(r);
      }
      eGrp.appendChild(tbl);
      box.appendChild(eGrp);
    }
  }

  async _fetchInspectForActive() {
    const active = this.getActiveItem();
    if (!active || !active.uploadId || !active.meta) return;
    if (this.inspectCache.has(active.uploadId)) return;
    try {
      const res = await fetch(`/api/uploads/${encodeURIComponent(active.uploadId)}/inspect`);
      if (!res.ok) return;
      const data = await res.json();
      this.inspectCache.set(active.uploadId, data);
      if (this.activeTab === 'info') this.renderPanel();
    } catch {
      // ignore transient error
    }
  }

  renderRecipe() {
    const e = this.edit;
    const bits = [e.aspect === 'original' ? 'Original Ratio' : e.aspect];
    if (e.filter !== 'none') bits.push(e.filter.charAt(0).toUpperCase() + e.filter.slice(1));
    if (e.removeBg) bits.push('Remove BG');
    if (e.blurRegions.length) bits.push(`${e.blurRegions.length} Blur`);
    if (e.watermarkText.trim()) bits.push('Watermark');
    if (e.cornerRadius >= 50) bits.push('Circle');
    else if (e.cornerRadius > 0) bits.push('Rounded');
    bits.push(e.outputFormat.toUpperCase());
    this.els.recipe.textContent = bits.join(' · ');
  }

  _loadImageForItem(item) {
    const src = item?.meta?.previewUrl || item?.thumbUrl;
    if (!src) return;
    if (this.loadedItemId === item.id && this.loadedImg) {
      if (this.loadedSrc === src || item.localThumb) {
        this.updateFrameGeometry();
        return;
      }
    }
    const isSame = this.loadedItemId === item.id;
    this.loadedSrc = src;
    this.loadedItemId = item.id;
    const img = new Image();
    img.onload = () => {
      if (this.loadedSrc !== src) return;
      this.loadedImg = img;
      if (!isSame) {
        this.panX = 0;
        this.panY = 0;
        this.edit.zoom = 1.0;
        this.edit.blurRegions = [];
      }
      this.updateFrameGeometry();
    };
    img.src = src;
  }

  selectPhoto(itemId) {
    if (this.selectedItemId === itemId) return;
    this.selectedItemId = itemId;
    this.lastResult = null;
    this.els.resultCard.classList.add('hidden');
    this.syncQueue();
    if (this.activeTab === 'info') this._fetchInspectForActive();
  }

  syncQueue() {
    const items = this.getItems();
    const hasFiles = items.length > 0;

    this.els.dropzone.classList.toggle('compact', hasFiles);
    this.els.filmstripCard.classList.toggle('hidden', !hasFiles);
    this.els.canvasCard.classList.toggle('hidden', !hasFiles);

    if (!hasFiles) {
      this.selectedItemId = null;
      this.loadedImg = null;
      this.loadedSrc = null;
      this.loadedItemId = null;
      this.els.resultCard.classList.add('hidden');
      this._updateApplyButton();
      return;
    }

    const active = this.getActiveItem();
    this.els.filmstrip.innerHTML = '';
    for (const it of items) {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = `film-item${active && it.id === active.id ? ' active' : ''}`;
      btn.title = it.file.name;
      if (it.thumbUrl) {
        const im = document.createElement('img');
        im.src = it.thumbUrl;
        im.alt = it.file.name;
        btn.appendChild(im);
      }
      btn.addEventListener('click', () => this.selectPhoto(it.id));
      this.els.filmstrip.appendChild(btn);
    }

    this.els.transferMini.innerHTML = '';
    if (active) {
      this.els.canvasTitle.textContent = active.file.name;
      if (active.status === 'uploading' || active.status === 'queued') {
        const pct = Math.min(100, Math.round((active.bytesUploaded / Math.max(1, active.file.size)) * 100));
        const lbl = el('span', '', `Uploading ${pct}%`);
        const pBtn = el('button', 'pill-action pill-action-orange', 'Pause');
        pBtn.type = 'button';
        pBtn.addEventListener('click', () => this.uploader.pauseItem(active));
        this.els.transferMini.append(lbl, pBtn);
      } else if (active.status === 'paused') {
        const pct = Math.min(100, Math.round((active.bytesUploaded / Math.max(1, active.file.size)) * 100));
        const lbl = el('span', '', `Paused ${pct}%`);
        lbl.style.color = 'var(--orange)';
        const rBtn = el('button', 'pill-action pill-action-blue', 'Resume');
        rBtn.type = 'button';
        rBtn.addEventListener('click', () => this.uploader.resumeItem(active));
        this.els.transferMini.append(lbl, rBtn);
      } else if (active.meta) {
        this.els.transferMini.appendChild(
          el('span', '', `${active.meta.width}×${active.meta.height} · ${formatBytes(active.meta.size)}`)
        );
      }
      this._loadImageForItem(active);
      if (this.activeTab === 'info' && active.meta && !this.inspectCache.has(active.uploadId)) {
        this._fetchInspectForActive();
      }
    }

    this._updateApplyButton();
    this.renderRecipe();
  }

  _updateApplyButton() {
    const active = this.getActiveItem();
    if (!active) {
      this.els.applyBtn.disabled = true;
      this.els.applyLabel.textContent = 'Add an Image to Edit';
    } else if (this.isProcessing) {
      this.els.applyBtn.disabled = true;
      this.els.applyLabel.textContent = 'Rendering Studio Edit…';
    } else if (active.status === 'uploading' || active.status === 'queued') {
      this.els.applyBtn.disabled = true;
      this.els.applyLabel.textContent = 'Waiting for Upload…';
    } else if (active.status === 'paused') {
      this.els.applyBtn.disabled = true;
      this.els.applyLabel.textContent = 'Resume Upload to Export';
    } else if (active.uploadId && active.meta) {
      this.els.applyBtn.disabled = false;
      this.els.applyLabel.textContent = `Apply & Export ${this.edit.outputFormat.toUpperCase()}`;
    } else {
      this.els.applyBtn.disabled = true;
      this.els.applyLabel.textContent = 'Preparing Image…';
    }
  }

  async applyAndExport() {
    const active = this.getActiveItem();
    if (!active || !active.uploadId || this.isProcessing) return;

    this.isProcessing = true;
    this._updateApplyButton();

    try {
      const payload = {
        ...this.edit,
        crop: this.getNormalizedCrop(),
      };
      const res = await fetch('/api/studio/process', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ uploadId: active.uploadId, edit: payload }),
      });
      if (!res.ok) {
        const err = await res.json().catch(() => ({}));
        throw new Error(err.error || 'Studio edit failed.');
      }
      const data = await res.json();
      this.lastResult = data;
      this._renderResult(data);
      this.showToast(`Studio edit ready (${data.width}×${data.height} · ${formatBytes(data.size)})`);
    } catch (err) {
      this.showToast(err instanceof Error ? err.message : 'Export failed.');
    } finally {
      this.isProcessing = false;
      this._updateApplyButton();
    }
  }

  _renderResult(data) {
    this.els.resultImg.src = data.previewUrl;
    this.els.resultTitle.textContent = data.outputName;
    if (data.verification) {
      renderVerificationCertificate(this.els.resultStats, data.verification, {
        showDisclaimer: false,
        title: 'Verified Studio Export',
        filenameBase: 'studio-export',
      });
    } else {
      this.els.resultStats.innerHTML = `
        <div class="check-pill"><span class="check-icon">✓</span><span>${data.width} × ${data.height} px</span></div>
        <div class="check-pill"><span class="check-icon">✓</span><span>${formatBytes(data.size)} · ${data.format.toUpperCase()}</span></div>
        <div class="check-pill"><span class="check-icon">✓</span><span>Rendered in ${data.durationMs} ms</span></div>
      `;
    }
    this.downloader?.cancel('studio-output');
    this.els.dlProgress.classList.add('hidden');
    this.els.resultCard.classList.remove('hidden');
    this.els.resultCard.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
  }

  renderDownloadProgress(task) {
    if (!task || task.key !== 'studio-output') return;
    this.els.dlProgress.classList.remove('hidden');
    const pct = Math.min(100, Math.round((task.bytesDownloaded / Math.max(1, task.totalBytes)) * 100));
    this.els.dlFill.className = 'progress-fill';
    this.els.dlStatus.className = 'progress-status-text';

    if (task.status === 'downloading') {
      this.els.dlFill.style.width = `${pct}%`;
      this.els.dlStatus.classList.add('status-uploading');
      this.els.dlStatus.textContent = `Downloading · ${pct}%`;
      this.els.dlDetail.textContent = `Chunk ${task.completedChunks}/${task.totalChunks}`;
      this.els.dlPauseBtn.classList.remove('hidden');
      this.els.dlResumeBtn.classList.add('hidden');
    } else if (task.status === 'paused') {
      this.els.dlFill.style.width = `${pct}%`;
      this.els.dlFill.classList.add('paused');
      this.els.dlStatus.classList.add('status-paused');
      this.els.dlStatus.textContent = `Download Paused · ${pct}%`;
      this.els.dlDetail.textContent = `${formatBytes(task.bytesDownloaded)} / ${formatBytes(task.totalBytes)}`;
      this.els.dlPauseBtn.classList.add('hidden');
      this.els.dlResumeBtn.classList.remove('hidden');
    } else if (task.status === 'completed') {
      this.els.dlFill.style.width = '100%';
      this.els.dlFill.classList.add('done');
      this.els.dlStatus.classList.add('status-converted');
      this.els.dlStatus.textContent = task.integrityMatch
        ? `✓ Downloaded & Byte-Verified · ${task.filename}`
        : `Downloaded · ${task.filename}`;
      this.els.dlDetail.textContent = task.downloadedSha256
        ? `${formatBytes(task.totalBytes)} · SHA-256 ${task.downloadedSha256.slice(0, 8)}`
        : formatBytes(task.totalBytes);
      this.els.dlPauseBtn.classList.add('hidden');
      this.els.dlResumeBtn.classList.add('hidden');
    }
  }
}
