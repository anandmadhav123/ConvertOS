/**
 * ConvertOS Passport & Visa Photo Studio
 * Zero-typing country & document selection, interactive biometric cropper,
 * and strict portal size/dimension compliance generation.
 */
import { formatBytes } from './uploader.js';
import { renderVerificationCertificate } from './verify_ui.js';

export class PassportStudioController {
  constructor({ countries, getItems, onAddFiles, onLoadPortraitSample, uploader, downloader, showToast }) {
    this.countries = countries || [];
    this.getItems = getItems;
    this.onAddFiles = onAddFiles;
    this.onLoadPortraitSample = onLoadPortraitSample;
    this.uploader = uploader;
    this.downloader = downloader;
    this.showToast = showToast;
    this.activeDownloadKey = null;

    this.selectedCountryCode = this.countries[0]?.code || 'IN';
    this.selectedSpecId = this.countries[0]?.specs?.[0]?.id || 'in-passport';
    this.selectedItemId = null;

    // Interactive crop state
    this.loadedImg = null;
    this.loadedSrc = null;
    this.loadedItemId = null;
    this.zoom = 1.0;
    this.panX = 0;
    this.panY = 0;
    this.rotate = 0; // 0, 90, 180, 270
    this.straighten = 0; // -12 .. +12
    this.bgMode = 'original'; // 'original' | '#RRGGBB'
    this.bgTolerance = 32;
    this.dragging = false;
    this.dragStartX = 0;
    this.dragStartY = 0;
    this.dragOriginPanX = 0;
    this.dragOriginPanY = 0;
    this.isProcessing = false;
    this.lastResult = null;

    this.els = {
      dropzone: document.getElementById('passportDropzone'),
      chooseBtn: document.getElementById('passportChooseBtn'),
      sampleBtn: document.getElementById('passportSampleBtn'),
      fileInput: document.getElementById('fileInput'),
      filmstripCard: document.getElementById('passportFilmstripCard'),
      filmstrip: document.getElementById('passportFilmstrip'),
      transferMini: document.getElementById('passportTransferMini'),
      cropStudioCard: document.getElementById('cropStudioCard'),
      cropSpecHeader: document.getElementById('cropSpecHeader'),
      cropSpecSub: document.getElementById('cropSpecSub'),
      cropFrame: document.getElementById('cropFrame'),
      cropCanvas: document.getElementById('cropCanvas'),
      biometricOverlay: document.getElementById('biometricOverlay'),
      bioEyeLine: document.getElementById('bioEyeLine'),
      bioCrownLine: document.getElementById('bioCrownLine'),
      bioChinLine: document.getElementById('bioChinLine'),
      bioHeadOval: document.getElementById('bioHeadOval'),
      cropDimPill: document.getElementById('cropDimPill'),
      cropRotateBtn: document.getElementById('cropRotateBtn'),
      cropResetBtn: document.getElementById('cropResetBtn'),
      cropZoomSlider: document.getElementById('cropZoomSlider'),
      cropZoomVal: document.getElementById('cropZoomVal'),
      cropTiltSlider: document.getElementById('cropTiltSlider'),
      cropTiltVal: document.getElementById('cropTiltVal'),
      resultCard: document.getElementById('passportResultCard'),
      resultImg: document.getElementById('passportResultImg'),
      resultTitle: document.getElementById('passportResultTitle'),
      complianceList: document.getElementById('passportComplianceList'),
      downloadBtn: document.getElementById('passportDownloadBtn'),
      sheetDownloadBtn: document.getElementById('passportSheetDownloadBtn'),
      dlProgress: document.getElementById('passportDlProgress'),
      dlStatus: document.getElementById('passportDlStatus'),
      dlDetail: document.getElementById('passportDlDetail'),
      dlFill: document.getElementById('passportDlFill'),
      dlPauseBtn: document.getElementById('passportDlPauseBtn'),
      dlResumeBtn: document.getElementById('passportDlResumeBtn'),
      countryPill: document.getElementById('passportSelectedCountryPill'),
      countryGrid: document.getElementById('passportCountryGrid'),
      docTypePills: document.getElementById('passportDocTypePills'),
      specSummary: document.getElementById('passportSpecSummary'),
      bgNote: document.getElementById('passportBgNote'),
      guideToggle: document.getElementById('passportGuideToggle'),
      enhanceToggle: document.getElementById('passportEnhanceToggle'),
      bgModePill: document.getElementById('passportBgModePill'),
      bgSwatches: document.getElementById('passportBgSwatches'),
      bgCustomSwatch: document.getElementById('passportBgCustomSwatch'),
      bgCustomInput: document.getElementById('passportBgCustomInput'),
      bgTolWrap: document.getElementById('passportBgTolWrap'),
      bgTolSlider: document.getElementById('passportBgTolSlider'),
      bgTolVal: document.getElementById('passportBgTolVal'),
      printSheetToggle: document.getElementById('passportPrintSheetToggle'),
      generateBtn: document.getElementById('passportGenerateBtn'),
      generateLabel: document.getElementById('passportGenerateLabel'),
      recipe: document.getElementById('passportRecipe'),
    };

    this._bindEvents();
    this.renderInspector();
    this.syncQueue();
  }

  getActiveCountry() {
    return this.countries.find((c) => c.code === this.selectedCountryCode) || this.countries[0];
  }

  getActiveSpec() {
    const country = this.getActiveCountry();
    if (!country) return null;
    return country.specs.find((s) => s.id === this.selectedSpecId) || country.specs[0];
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
    // Dropzone & Choose Photo
    this.els.chooseBtn.addEventListener('click', (e) => {
      e.stopPropagation();
      this.els.fileInput.click();
    });
    this.els.dropzone.addEventListener('click', (e) => {
      if (e.target.closest('button')) return;
      this.els.fileInput.click();
    });
    this.els.dropzone.addEventListener('keydown', (e) => {
      if (e.key === 'Enter' || e.key === ' ') {
        e.preventDefault();
        this.els.fileInput.click();
      }
    });
    this.els.sampleBtn.addEventListener('click', (e) => {
      e.stopPropagation();
      this.onLoadPortraitSample();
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
      if (e.dataTransfer?.files?.length) {
        this.onAddFiles(e.dataTransfer.files);
      }
    });

    // Interactive Crop Pan & Wheel Zoom
    const frame = this.els.cropFrame;
    frame.addEventListener('pointerdown', (e) => {
      if (!this.loadedImg) return;
      this.dragging = true;
      this.dragStartX = e.clientX;
      this.dragStartY = e.clientY;
      this.dragOriginPanX = this.panX;
      this.dragOriginPanY = this.panY;
      frame.setPointerCapture(e.pointerId);
    });
    frame.addEventListener('pointermove', (e) => {
      if (!this.dragging) return;
      this.panX = this.dragOriginPanX + (e.clientX - this.dragStartX);
      this.panY = this.dragOriginPanY + (e.clientY - this.dragStartY);
      this._clampPan();
      this.scheduleDraw();
    });
    const endDrag = () => {
      this.dragging = false;
    };
    frame.addEventListener('pointerup', endDrag);
    frame.addEventListener('pointercancel', endDrag);

    frame.addEventListener(
      'wheel',
      (e) => {
        if (!this.loadedImg) return;
        e.preventDefault();
        const delta = -e.deltaY * 0.0015;
        this.setZoom(this.zoom + delta);
      },
      { passive: false }
    );

    // Zoom & Straighten sliders
    this.els.cropZoomSlider.addEventListener('input', () => {
      this.setZoom(Number(this.els.cropZoomSlider.value));
    });
    this.els.cropTiltSlider.addEventListener('input', () => {
      this.setStraighten(Number(this.els.cropTiltSlider.value));
    });

    // Quick stops
    document.querySelectorAll('#cropStudioCard [data-zoom]').forEach((btn) => {
      btn.addEventListener('click', () => this.setZoom(Number(btn.dataset.zoom)));
    });
    document.querySelectorAll('#cropStudioCard [data-tilt]').forEach((btn) => {
      btn.addEventListener('click', () => this.setStraighten(Number(btn.dataset.tilt)));
    });

    this.els.cropRotateBtn.addEventListener('click', () => {
      this.rotate = (this.rotate + 90) % 360;
      this.panX = 0;
      this.panY = 0;
      this._clampPan();
      this.drawCropPreview();
    });

    this.els.cropResetBtn.addEventListener('click', () => {
      this.resetFraming();
    });

    this.els.guideToggle.addEventListener('change', () => {
      this.els.biometricOverlay.classList.toggle('hidden-guide', !this.els.guideToggle.checked);
    });

    if (this.els.bgSwatches) {
      this.els.bgSwatches.querySelectorAll('[data-bg]').forEach((btn) => {
        btn.addEventListener('click', () => {
          this.setBackgroundMode(btn.dataset.bg || 'original', false);
        });
      });
    }
    if (this.els.bgCustomInput) {
      this.els.bgCustomInput.addEventListener('input', () => {
        this.setBackgroundMode(this.els.bgCustomInput.value, true);
      });
    }
    if (this.els.bgTolSlider) {
      this.els.bgTolSlider.addEventListener('input', () => {
        this.bgTolerance = Math.max(14, Math.min(65, Number(this.els.bgTolSlider.value) || 32));
        this.els.bgTolVal.textContent = String(this.bgTolerance);
        this._updateSliderTracks();
      });
    }

    this.els.generateBtn.addEventListener('click', () => this.generateCompliantPhoto());

    this.els.downloadBtn.addEventListener('click', () => {
      if (!this.lastResult || !this.downloader) return;
      this.activeDownloadKey = 'passport-photo';
      this.downloader.start('passport-photo', {
        url: this.lastResult.downloadUrl,
        filename: this.lastResult.outputName,
        mimeType: this.lastResult.mimeType || 'image/jpeg',
        totalBytes: this.lastResult.size,
        expectedSha256: this.lastResult.sha256 || this.lastResult.verification?.sha256 || '',
      });
    });

    this.els.sheetDownloadBtn.addEventListener('click', () => {
      if (!this.lastResult?.printSheet || !this.downloader) return;
      const sh = this.lastResult.printSheet;
      this.activeDownloadKey = 'passport-sheet';
      this.downloader.start('passport-sheet', {
        url: sh.downloadUrl,
        filename: sh.outputName,
        mimeType: sh.mimeType || 'image/jpeg',
        totalBytes: sh.size,
        expectedSha256: sh.sha256 || sh.verification?.sha256 || '',
      });
    });

    this.els.dlPauseBtn.addEventListener('click', () => {
      if (this.activeDownloadKey && this.downloader) {
        this.downloader.pause(this.activeDownloadKey);
      }
    });

    this.els.dlResumeBtn.addEventListener('click', () => {
      if (this.activeDownloadKey && this.downloader) {
        this.downloader.resume(this.activeDownloadKey);
      }
    });
  }

  resetFraming() {
    this.zoom = 1.0;
    this.panX = 0;
    this.panY = 0;
    this.rotate = 0;
    this.straighten = 0;
    this.els.cropZoomSlider.value = '1';
    this.els.cropZoomVal.textContent = '1.00×';
    this.els.cropTiltSlider.value = '0';
    this.els.cropTiltVal.textContent = '0°';
    this._updateSliderTracks();
    this.drawCropPreview();
  }

  setZoom(val) {
    this.zoom = Math.max(1.0, Math.min(3.0, Number(val) || 1.0));
    this.els.cropZoomSlider.value = String(this.zoom.toFixed(2));
    this.els.cropZoomVal.textContent = `${this.zoom.toFixed(2)}×`;
    this._clampPan();
    this._updateSliderTracks();
    this.scheduleDraw();
  }

  setStraighten(deg) {
    this.straighten = Math.max(-12, Math.min(12, Number(deg) || 0));
    this.els.cropTiltSlider.value = String(this.straighten);
    this.els.cropTiltVal.textContent = `${this.straighten > 0 ? '+' : ''}${this.straighten}°`;
    this._updateSliderTracks();
    this.scheduleDraw();
  }

  _updateSliderTracks() {
    const zPct = ((this.zoom - 1) / 2) * 100;
    this.els.cropZoomSlider.style.background = `linear-gradient(to right, var(--accent) 0%, var(--accent) ${zPct}%, var(--bg-control) ${zPct}%, var(--bg-control) 100%)`;
    const tPct = ((this.straighten + 12) / 24) * 100;
    this.els.cropTiltSlider.style.background = `linear-gradient(to right, var(--accent) 0%, var(--accent) ${tPct}%, var(--bg-control) ${tPct}%, var(--bg-control) 100%)`;
    if (this.els.bgTolSlider) {
      const bPct = ((this.bgTolerance - 14) / (65 - 14)) * 100;
      this.els.bgTolSlider.style.background = `linear-gradient(to right, var(--accent) 0%, var(--accent) ${bPct}%, var(--bg-control) ${bPct}%, var(--bg-control) 100%)`;
    }
  }

  setBackgroundMode(val, isCustom = false) {
    this.bgMode = val || 'original';
    const isReplace = this.bgMode !== 'original';
    const labels = {
      original: 'Original',
      '#FFFFFF': 'Pure White',
      '#F4F4F0': 'Off-White',
      '#E8ECEF': 'Light Grey',
      '#DCEBFF': 'Light Blue',
    };

    if (this.els.bgSwatches) {
      this.els.bgSwatches.querySelectorAll('[data-bg]').forEach((b) => {
        b.classList.toggle('active', !isCustom && b.dataset.bg === this.bgMode);
      });
    }
    if (this.els.bgCustomSwatch) {
      this.els.bgCustomSwatch.classList.toggle('active', isCustom);
      if (isCustom && isReplace) {
        this.els.bgCustomSwatch.style.background = this.bgMode;
      } else {
        this.els.bgCustomSwatch.style.background = '';
      }
    }
    if (this.els.bgModePill) {
      this.els.bgModePill.textContent = isCustom ? this.bgMode.toUpperCase() : (labels[this.bgMode] || this.bgMode);
    }
    if (this.els.bgTolWrap) {
      this.els.bgTolWrap.classList.toggle('hidden', !isReplace);
    }
    this._updateSliderTracks();
  }

  selectCountry(code) {
    this.selectedCountryCode = code;
    const country = this.getActiveCountry();
    if (country && country.specs.length > 0) {
      this.selectedSpecId = country.specs[0].id;
    }
    this.lastResult = null;
    this.els.resultCard.classList.add('hidden');
    this.renderInspector();
    this.updateCropFrameGeometry();
  }

  selectSpec(specId) {
    this.selectedSpecId = specId;
    this.lastResult = null;
    this.els.resultCard.classList.add('hidden');
    this.renderInspector();
    this.updateCropFrameGeometry();
  }

  renderInspector() {
    const country = this.getActiveCountry();
    const spec = this.getActiveSpec();
    if (!country || !spec) return;

    this.els.countryPill.textContent = `${country.flag} ${country.name}`;

    // Render country grid
    this.els.countryGrid.innerHTML = '';
    for (const c of this.countries) {
      const tile = document.createElement('button');
      tile.type = 'button';
      tile.className = `country-tile${c.code === country.code ? ' active' : ''}`;
      tile.innerHTML = `<span class="country-flag">${c.flag}</span><span class="country-name">${c.name}</span>`;
      tile.addEventListener('click', () => this.selectCountry(c.code));
      this.els.countryGrid.appendChild(tile);
    }

    // Render document / visa types for selected country
    this.els.docTypePills.innerHTML = '';
    for (const s of country.specs) {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = `doc-pill${s.id === spec.id ? ' active' : ''}`;
      btn.textContent = s.docType;
      btn.addEventListener('click', () => this.selectSpec(s.id));
      this.els.docTypePills.appendChild(btn);
    }

    // Official Spec Summary Grid
    const maxSizeStr = spec.maxKb >= 1024 ? `${(spec.maxKb / 1024).toFixed(0)} MB` : `${spec.maxKb} KB`;
    const sizeRange = `${spec.minKb} KB – ${maxSizeStr}`;

    this.els.specSummary.innerHTML = `
      <div class="spec-tile">
        <span class="spec-tile-label">Exact Pixels</span>
        <span class="spec-tile-val">${spec.widthPx} × ${spec.heightPx} px</span>
      </div>
      <div class="spec-tile">
        <span class="spec-tile-label">Physical Size</span>
        <span class="spec-tile-val">${spec.physical}</span>
      </div>
      <div class="spec-tile">
        <span class="spec-tile-label">Portal File Limit</span>
        <span class="spec-tile-val">${sizeRange}</span>
      </div>
      <div class="spec-tile">
        <span class="spec-tile-label">Format &amp; DPI</span>
        <span class="spec-tile-val">${spec.format.toUpperCase()} · ${spec.dpi} DPI</span>
      </div>
    `;

    this.els.bgNote.textContent = `${spec.portal} · ${spec.background}.`;
    this.els.cropSpecHeader.textContent = `${country.flag} ${spec.title}`;
    this.els.cropDimPill.textContent = `${spec.widthPx} × ${spec.heightPx} px · ${spec.physical}`;
    this.els.recipe.textContent = `${spec.widthPx} × ${spec.heightPx} px · ${spec.physical} · ${sizeRange} · ${spec.dpi} DPI`;

    this._updateBiometricGuide(spec);
    this._updateGenerateButton();
  }

  _updateBiometricGuide(spec) {
    const eyeY = Math.round((spec.eyeLineRatio || 0.42) * 100);
    const headH = Math.round((spec.headHeightRatio || 0.68) * 100);
    const topY = Math.max(7, Math.round(eyeY - headH * 0.46));
    const chinY = Math.min(92, topY + headH);
    const cy = (topY + chinY) / 2;
    const ry = (chinY - topY) / 2;
    // Scale oval width proportional to frame aspect ratio so face oval stays naturally proportioned
    const ratio = spec.widthPx / spec.heightPx;
    const rx = Math.min(34, Math.max(18, Math.round((ry * 0.72) / ratio)));

    this.els.bioEyeLine.setAttribute('y1', String(eyeY));
    this.els.bioEyeLine.setAttribute('y2', String(eyeY));
    this.els.bioCrownLine.setAttribute('y1', String(topY));
    this.els.bioCrownLine.setAttribute('y2', String(topY));
    this.els.bioChinLine.setAttribute('y1', String(chinY));
    this.els.bioChinLine.setAttribute('y2', String(chinY));
    this.els.bioHeadOval.setAttribute('cy', String(cy));
    this.els.bioHeadOval.setAttribute('rx', String(rx));
    this.els.bioHeadOval.setAttribute('ry', String(ry));
  }

  updateCropFrameGeometry() {
    const spec = this.getActiveSpec();
    if (!spec) return;

    const ratio = spec.widthPx / spec.heightPx;
    const maxW = 360;
    const maxH = 400;
    let w, h;
    if (ratio >= maxW / maxH) {
      w = maxW;
      h = Math.round(maxW / ratio);
    } else {
      h = maxH;
      w = Math.round(maxH * ratio);
    }

    this.els.cropFrame.style.width = `${w}px`;
    this.els.cropFrame.style.height = `${h}px`;

    const dpr = Math.min(2, window.devicePixelRatio || 1);
    this.els.cropCanvas.width = Math.round(w * dpr);
    this.els.cropCanvas.height = Math.round(h * dpr);
    this._frameW = w;
    this._frameH = h;
    this._dpr = dpr;

    this._clampPan();
    this.drawCropPreview();
  }

  _getEffectiveImgDims() {
    if (!this.loadedImg) return { effW: 1, effH: 1 };
    const nw = this.loadedImg.naturalWidth || 1;
    const nh = this.loadedImg.naturalHeight || 1;
    if (this.rotate === 90 || this.rotate === 270) {
      return { effW: nh, effH: nw };
    }
    return { effW: nw, effH: nh };
  }

  _getDisplayMetrics() {
    const frameW = this._frameW || 310;
    const frameH = this._frameH || 398;
    const { effW, effH } = this._getEffectiveImgDims();
    const coverScale = Math.max(frameW / effW, frameH / effH);
    const dispW = effW * coverScale * this.zoom;
    const dispH = effH * coverScale * this.zoom;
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

  scheduleDraw() {
    if (this._drawRaf) return;
    this._drawRaf = requestAnimationFrame(() => {
      this._drawRaf = 0;
      this.drawCropPreview();
    });
  }

  drawCropPreview() {
    const canvas = this.els.cropCanvas;
    const ctx = canvas.getContext('2d');
    if (!ctx) return;

    const frameW = this._frameW || 310;
    const frameH = this._frameH || 398;
    const dpr = this._dpr || 1;

    ctx.save();
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.fillStyle = '#FFFFFF';
    ctx.fillRect(0, 0, frameW, frameH);

    if (this.loadedImg) {
      const { dispW, dispH } = this._getDisplayMetrics();
      const nw = this.loadedImg.naturalWidth || 1;
      const nh = this.loadedImg.naturalHeight || 1;
      const swapped = this.rotate === 90 || this.rotate === 270;
      const drawW = swapped ? dispH : dispW;
      const drawH = swapped ? dispW : dispH;

      ctx.translate(frameW / 2 + this.panX, frameH / 2 + this.panY);
      ctx.rotate(((this.rotate + this.straighten) * Math.PI) / 180);
      ctx.imageSmoothingEnabled = true;
      ctx.imageSmoothingQuality = 'high';
      ctx.drawImage(this.loadedImg, -drawW / 2, -drawH / 2, drawW, drawH);
    }
    ctx.restore();
  }

  _loadImageForItem(item) {
    const src = item?.meta?.previewUrl || item?.thumbUrl;
    if (!src) return;
    if (this.loadedItemId === item.id && this.loadedImg) {
      // Already loaded for this photo (e.g. local blob preview); preserve user's zoom & pan!
      if (this.loadedSrc === src || item.localThumb) {
        this.updateCropFrameGeometry();
        return;
      }
    }

    const isSameItem = this.loadedItemId === item.id;
    this.loadedSrc = src;
    this.loadedItemId = item.id;
    const img = new Image();
    img.onload = () => {
      if (this.loadedSrc !== src) return;
      this.loadedImg = img;
      if (!isSameItem) {
        this.resetFraming();
      }
      this.updateCropFrameGeometry();
    };
    img.src = src;
  }

  selectPhoto(itemId) {
    if (this.selectedItemId === itemId) return;
    this.selectedItemId = itemId;
    this.lastResult = null;
    this.els.resultCard.classList.add('hidden');
    this.syncQueue();
  }

  syncQueue() {
    const items = this.getItems();
    const hasFiles = items.length > 0;

    this.els.dropzone.classList.toggle('compact', hasFiles);
    this.els.filmstripCard.classList.toggle('hidden', !hasFiles);
    this.els.cropStudioCard.classList.toggle('hidden', !hasFiles);

    if (!hasFiles) {
      this.selectedItemId = null;
      this.loadedImg = null;
      this.loadedSrc = null;
      this.els.resultCard.classList.add('hidden');
      this._updateGenerateButton();
      return;
    }

    const active = this.getActiveItem();

    // Render photo filmstrip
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

      if (it.status === 'uploading' || it.status === 'queued') {
        const pct = Math.min(100, Math.round((it.bytesUploaded / Math.max(1, it.file.size)) * 100));
        const badge = document.createElement('span');
        badge.className = 'film-badge';
        badge.textContent = `${pct}%`;
        btn.appendChild(badge);
      } else if (it.status === 'paused') {
        const badge = document.createElement('span');
        badge.className = 'film-badge';
        badge.style.background = 'var(--orange-bright)';
        badge.textContent = 'Paused';
        btn.appendChild(badge);
      }

      btn.addEventListener('click', () => this.selectPhoto(it.id));
      this.els.filmstrip.appendChild(btn);
    }

    // Mini async Pause/Resume controls right inside Passport Studio when active file is uploading/paused
    this.els.transferMini.innerHTML = '';
    if (active) {
      if (active.status === 'uploading' || active.status === 'queued') {
        const pct = Math.min(100, Math.round((active.bytesUploaded / Math.max(1, active.file.size)) * 100));
        const lbl = document.createElement('span');
        lbl.textContent = `Uploading ${pct}% · Chunk ${active.uploadedChunks.size}/${active.totalChunks}`;
        const pBtn = document.createElement('button');
        pBtn.type = 'button';
        pBtn.className = 'pill-action pill-action-orange';
        pBtn.textContent = 'Pause';
        pBtn.addEventListener('click', () => this.uploader.pauseItem(active));
        this.els.transferMini.append(lbl, pBtn);
      } else if (active.status === 'paused') {
        const pct = Math.min(100, Math.round((active.bytesUploaded / Math.max(1, active.file.size)) * 100));
        const lbl = document.createElement('span');
        lbl.style.color = 'var(--orange)';
        lbl.textContent = `Paused at ${pct}%`;
        const rBtn = document.createElement('button');
        rBtn.type = 'button';
        rBtn.className = 'pill-action pill-action-blue';
        rBtn.textContent = 'Resume';
        rBtn.addEventListener('click', () => this.uploader.resumeItem(active));
        this.els.transferMini.append(lbl, rBtn);
      } else if (active.status === 'error') {
        const lbl = document.createElement('span');
        lbl.style.color = 'var(--red)';
        lbl.textContent = active.error || 'Upload error';
        const retryBtn = document.createElement('button');
        retryBtn.type = 'button';
        retryBtn.className = 'pill-action pill-action-blue';
        retryBtn.textContent = 'Retry';
        retryBtn.addEventListener('click', () => this.uploader.resumeItem(active));
        this.els.transferMini.append(lbl, retryBtn);
      } else if (active.meta) {
        const lbl = document.createElement('span');
        lbl.textContent = `${active.file.name} · ${active.meta.width}×${active.meta.height}`;
        this.els.transferMini.appendChild(lbl);
      }

      this._loadImageForItem(active);
    }

    this._updateGenerateButton();
  }

  _updateGenerateButton() {
    const active = this.getActiveItem();
    const spec = this.getActiveSpec();
    if (!spec) return;

    if (!active) {
      this.els.generateBtn.disabled = true;
      this.els.generateLabel.textContent = 'Add a Photo to Begin';
    } else if (this.isProcessing) {
      this.els.generateBtn.disabled = true;
      this.els.generateLabel.textContent = 'Optimizing for Portal…';
    } else if (active.status === 'uploading' || active.status === 'queued') {
      this.els.generateBtn.disabled = true;
      this.els.generateLabel.textContent = 'Waiting for Upload…';
    } else if (active.status === 'paused') {
      this.els.generateBtn.disabled = true;
      this.els.generateLabel.textContent = 'Resume Upload to Generate';
    } else if (active.status === 'error') {
      this.els.generateBtn.disabled = false;
      this.els.generateLabel.textContent = 'Retry Upload';
    } else if (active.uploadId && active.meta) {
      this.els.generateBtn.disabled = false;
      const maxStr = spec.maxKb >= 1024 ? `${(spec.maxKb / 1024).toFixed(0)} MB` : `${spec.maxKb} KB`;
      this.els.generateLabel.textContent = `Generate ${spec.widthPx}×${spec.heightPx} · ≤${maxStr}`;
    } else {
      this.els.generateBtn.disabled = true;
      this.els.generateLabel.textContent = 'Preparing Photo…';
    }
  }

  async generateCompliantPhoto() {
    const active = this.getActiveItem();
    const spec = this.getActiveSpec();
    if (!active || !spec || this.isProcessing) return;

    if (active.status === 'error') {
      this.uploader.resumeItem(active);
      return;
    }
    if (!active.uploadId) return;

    this.isProcessing = true;
    this._updateGenerateButton();

    try {
      const crop = this.getNormalizedCrop();
      const res = await fetch('/api/passport/process', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          uploadId: active.uploadId,
          specId: spec.id,
          crop,
          options: {
            rotate: this.rotate,
            straighten: this.straighten,
            autoEnhance: this.els.enhanceToggle.checked,
            generatePrintSheet: this.els.printSheetToggle.checked,
            replaceBg: this.bgMode !== 'original',
            bgTolerance: this.bgTolerance,
            backgroundColor: this.bgMode !== 'original' ? this.bgMode : '#FFFFFF',
          },
        }),
      });

      if (!res.ok) {
        const err = await res.json().catch(() => ({}));
        throw new Error(err.error || 'Could not generate passport photo.');
      }

      const data = await res.json();
      this.lastResult = data;
      this._renderResultCard(data);
      this.showToast(`Ready for ${data.spec.countryName} (${data.width}×${data.height} · ${data.sizeKb} KB)`);
    } catch (err) {
      this.showToast(err instanceof Error ? err.message : 'Processing failed.');
    } finally {
      this.isProcessing = false;
      this._updateGenerateButton();
    }
  }

  _renderResultCard(data) {
    this.els.resultImg.src = data.previewUrl;
    this.els.resultTitle.textContent = `${data.spec.countryFlag} ${data.spec.title}`;

    if (data.verification) {
      renderVerificationCertificate(this.els.complianceList, data.verification, {
        title: 'Verified Output',
        filenameBase: data.spec.id || 'passport-photo',
      });
    } else {
      const maxStr = data.spec.maxKb >= 1024 ? `${(data.spec.maxKb / 1024).toFixed(0)} MB` : `${data.spec.maxKb} KB`;
      this.els.complianceList.innerHTML = `
        <div class="check-pill"><span class="check-icon">✓</span><span>${data.width} × ${data.height} px (${data.spec.physical})</span></div>
        <div class="check-pill"><span class="check-icon">✓</span><span>${data.sizeKb} KB (Limit: ${data.spec.minKb} KB–${maxStr})</span></div>
        <div class="check-pill"><span class="check-icon">✓</span><span>${data.format.toUpperCase()} · ${data.dpi} DPI</span></div>
        <div class="check-pill"><span class="check-icon">✓</span><span>Auto Quality ${data.qualityUsed}% · ${data.durationMs} ms</span></div>
      `;
    }

    if (this.downloader) {
      this.downloader.cancel('passport-photo');
      this.downloader.cancel('passport-sheet');
    }
    this.activeDownloadKey = null;
    this.els.dlProgress.classList.add('hidden');

    if (data.printSheet) {
      this.els.sheetDownloadBtn.classList.remove('hidden');
      const shOk = data.printSheet.verification?.allPassed;
      this.els.sheetDownloadBtn.textContent = shOk ? '✓ Download 4×6" Sheet (300 DPI)' : 'Download 4×6" Sheet';
    } else {
      this.els.sheetDownloadBtn.classList.add('hidden');
    }

    this.els.resultCard.classList.remove('hidden');
    this.els.resultCard.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
  }

  renderDownloadProgress(task) {
    if (!task || task.key !== this.activeDownloadKey) return;
    this.els.dlProgress.classList.remove('hidden');

    const pct = Math.min(100, Math.round((task.bytesDownloaded / Math.max(1, task.totalBytes)) * 100));
    this.els.dlFill.className = 'progress-fill';
    this.els.dlStatus.className = 'progress-status-text';

    if (task.status === 'downloading') {
      this.els.dlFill.style.width = `${pct}%`;
      this.els.dlStatus.classList.add('status-uploading');
      this.els.dlStatus.textContent = `Downloading · ${pct}%`;
      const spd = task.speedBps > 0 ? ` · ${formatBytes(task.speedBps)}/s` : '';
      this.els.dlDetail.textContent = `Chunk ${task.completedChunks}/${task.totalChunks}${spd}`;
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
    } else if (task.status === 'error') {
      this.els.dlFill.style.width = `${Math.max(12, pct)}%`;
      this.els.dlFill.classList.add('error');
      this.els.dlStatus.classList.add('status-error');
      this.els.dlStatus.textContent = task.error || 'Download interrupted';
      this.els.dlDetail.textContent = '';
      this.els.dlPauseBtn.classList.add('hidden');
      this.els.dlResumeBtn.classList.remove('hidden');
    }
  }
}
