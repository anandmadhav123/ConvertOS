/**
 * ConvertOS / VisaPassportImage Standalone Photo Verification Mode (/verify).
 * Audits any uploaded photo (WhatsApp, phone camera, or previous export) against
 * official 12-country specs or custom KB/dimension rules, and offers 1-click Auto-Fix.
 */

import { formatBytes } from './uploader.js';
import { renderVerificationCertificate } from './verify_ui.js';

export class VerifyPhotoController {
  constructor({ countries, getItems, onAddFiles, onAutoFix, showToast }) {
    this.countries = countries || [];
    this.getItems = getItems;
    this.onAddFiles = onAddFiles;
    this.onAutoFix = onAutoFix;
    this.showToast = showToast;

    this.useCustomRules = false;
    this.selectedCountryCode = 'US';
    this.selectedSpecId = 'us-passport-visa';
    if (this.countries.length > 0 && !this.countries.some((c) => c.code === 'US')) {
      this.selectedCountryCode = this.countries[0].code;
      this.selectedSpecId = this.countries[0].specs[0]?.id || '';
    }

    this.selectedItemId = null;
    this.lastResponse = null;
    this._lastVerifyKey = '';
    this._inFlight = false;

    this.els = {
      dropzone: document.getElementById('verifyDropzone'),
      fileInput: document.getElementById('verifyFileInput'),
      chooseBtn: document.getElementById('verifyChooseBtn'),
      resultCard: document.getElementById('verifyResultCard'),
      previewImg: document.getElementById('verifyPreviewImg'),
      resultTitle: document.getElementById('verifyResultTitle'),
      resultSub: document.getElementById('verifyResultSub'),
      certWrap: document.getElementById('verifyCertWrap'),
      autoFixBtn: document.getElementById('verifyAutoFixBtn'),
      autoFixLabel: document.getElementById('verifyAutoFixLabel'),
      recheckBtn: document.getElementById('verifyRecheckBtn'),
      modePresetBtn: document.getElementById('verifyModePresetBtn'),
      modeCustomBtn: document.getElementById('verifyModeCustomBtn'),
      presetPane: document.getElementById('verifyPresetPane'),
      customPane: document.getElementById('verifyCustomPane'),
      countryPill: document.getElementById('verifySelectedCountryPill'),
      countryGrid: document.getElementById('verifyCountryGrid'),
      docTypePills: document.getElementById('verifyDocTypePills'),
      specSummary: document.getElementById('verifySpecSummary'),
      customFormat: document.getElementById('verifyCustomFormat'),
      customMaxKb: document.getElementById('verifyCustomMaxKb'),
      customWidth: document.getElementById('verifyCustomWidth'),
      customHeight: document.getElementById('verifyCustomHeight'),
      customApplyBtn: document.getElementById('verifyCustomApplyBtn'),
    };

    this._bindEvents();
    this.renderInspector();
    this.syncQueue();
  }

  getActiveCountry() {
    return this.countries.find((c) => c.code === this.selectedCountryCode) || this.countries[0];
  }

  getActiveSpec() {
    const c = this.getActiveCountry();
    if (!c) return null;
    return c.specs.find((s) => s.id === this.selectedSpecId) || c.specs[0];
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
    this.els.dropzone.addEventListener('keydown', (e) => {
      if (e.key === 'Enter' || e.key === ' ') {
        e.preventDefault();
        this.els.fileInput.click();
      }
    });
    this.els.fileInput.addEventListener('change', () => {
      if (this.els.fileInput.files?.length) {
        this.onAddFiles(this.els.fileInput.files);
        this.els.fileInput.value = '';
      }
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

    this.els.modePresetBtn.addEventListener('click', () => {
      this.useCustomRules = false;
      this.renderInspector();
      this.runVerification(true);
    });
    this.els.modeCustomBtn.addEventListener('click', () => {
      this.useCustomRules = true;
      this.renderInspector();
      this.runVerification(true);
    });
    this.els.customApplyBtn.addEventListener('click', () => this.runVerification(true));
    this.els.recheckBtn.addEventListener('click', () => this.runVerification(true));

    this.els.autoFixBtn.addEventListener('click', () => {
      const spec = this.getActiveSpec();
      if (this.onAutoFix && spec) {
        this.onAutoFix({ countryCode: this.selectedCountryCode, specId: spec.id });
      }
    });
  }

  selectCountry(code) {
    this.selectedCountryCode = code;
    const c = this.getActiveCountry();
    if (c && c.specs.length > 0) {
      this.selectedSpecId = c.specs[0].id;
    }
    this.renderInspector();
    this.runVerification(true);
  }

  selectSpec(specId) {
    this.selectedSpecId = specId;
    this.renderInspector();
    this.runVerification(true);
  }

  renderInspector() {
    this.els.modePresetBtn.classList.toggle('active', !this.useCustomRules);
    this.els.modeCustomBtn.classList.toggle('active', this.useCustomRules);
    this.els.presetPane.classList.toggle('hidden', this.useCustomRules);
    this.els.customPane.classList.toggle('hidden', !this.useCustomRules);

    const country = this.getActiveCountry();
    const spec = this.getActiveSpec();
    if (!country || !spec) return;

    this.els.countryPill.textContent = `${country.flag} ${country.name}`;
    this.els.countryGrid.innerHTML = '';
    for (const c of this.countries) {
      const tile = document.createElement('button');
      tile.type = 'button';
      tile.className = `country-tile${c.code === country.code ? ' active' : ''}`;
      tile.innerHTML = `<span class="country-flag">${c.flag}</span><span class="country-name">${c.name}</span>`;
      tile.addEventListener('click', () => this.selectCountry(c.code));
      this.els.countryGrid.appendChild(tile);
    }

    this.els.docTypePills.innerHTML = '';
    for (const s of country.specs) {
      const pill = document.createElement('button');
      pill.type = 'button';
      pill.className = `spec-pill${s.id === spec.id ? ' active' : ''}`;
      pill.innerHTML = `<span>${s.docType}</span><small>${s.physical}</small>`;
      pill.addEventListener('click', () => this.selectSpec(s.id));
      this.els.docTypePills.appendChild(pill);
    }

    const maxKbStr = spec.maxKb >= 1024 ? `${(spec.maxKb / 1024).toFixed(0)} MB` : `${spec.maxKb} KB`;
    this.els.specSummary.innerHTML = `
      <div class="spec-kv"><span>Dimensions</span><strong>${spec.widthPx} × ${spec.heightPx} px</strong></div>
      <div class="spec-kv"><span>File Size</span><strong>${spec.minKb} KB – ${maxKbStr}</strong></div>
      <div class="spec-kv"><span>Resolution</span><strong>${spec.dpi} DPI · JPEG</strong></div>
      <div class="spec-kv"><span>Portal</span><strong>${spec.portal}</strong></div>
    `;
  }

  syncQueue() {
    const active = this.getActiveItem();
    const hasFiles = Boolean(active);
    this.els.dropzone.classList.toggle('compact', hasFiles);

    if (!active) {
      this._lastVerifyKey = '';
      this.els.resultCard.classList.add('hidden');
      return;
    }

    if (active.thumbUrl || active.meta?.previewUrl) {
      this.els.previewImg.src = active.thumbUrl || active.meta.previewUrl;
    }

    if (active.uploadId && active.meta) {
      this.runVerification(false);
    } else {
      this.els.resultCard.classList.remove('hidden');
      this.els.resultTitle.textContent = active.file.name;
      this.els.resultSub.textContent = `Uploading photo (${formatBytes(active.file.size)}) — verification runs automatically…`;
      this.els.certWrap.innerHTML = '';
      this.els.autoFixBtn.classList.add('hidden');
    }
  }

  async runVerification(force = false) {
    const active = this.getActiveItem();
    if (!active || !active.uploadId || !active.meta || this._inFlight) return;

    const spec = this.getActiveSpec();
    const payload = this.useCustomRules
      ? {
          uploadId: active.uploadId,
          customRules: {
            format: this.els.customFormat.value,
            maxKb: Number(this.els.customMaxKb.value) || 0,
            widthPx: Number(this.els.customWidth.value) || 0,
            heightPx: Number(this.els.customHeight.value) || 0,
            stripMetadata: true,
          },
        }
      : {
          uploadId: active.uploadId,
          specId: spec?.id || '',
        };

    const cacheKey = JSON.stringify(payload);
    if (!force && cacheKey === this._lastVerifyKey) return;

    this._inFlight = true;
    this._lastVerifyKey = cacheKey;
    this.els.recheckBtn.disabled = true;

    try {
      const res = await fetch('/api/verify', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
      });
      if (!res.ok) {
        const err = await res.json().catch(() => ({}));
        throw new Error(err.error || 'Could not audit uploaded photo.');
      }
      const data = await res.json();
      this.lastResponse = data;
      this._renderAuditResult(active, data);
    } catch (err) {
      this.showToast(err instanceof Error ? err.message : 'Verification failed.');
    } finally {
      this._inFlight = false;
      this.els.recheckBtn.disabled = false;
    }
  }

  _renderAuditResult(item, data) {
    const v = data.verification;
    this.els.resultCard.classList.remove('hidden');
    this.els.resultTitle.textContent = item.file.name;
    this.els.resultSub.textContent = data.spec
      ? `Checked against ${data.spec.countryFlag} ${data.spec.title}`
      : 'Checked against Custom Portal Rules';

    renderVerificationCertificate(this.els.certWrap, v, {
      title: v.allPassed ? 'Portal Ready' : 'Needs Adjustment',
      filenameBase: data.spec?.id || 'verify-audit',
    });

    if (!v.allPassed && data.canAutoFix && data.spec) {
      this.els.autoFixLabel.textContent = `Auto-Fix to ${data.spec.title} →`;
      this.els.autoFixBtn.classList.remove('hidden');
    } else {
      this.els.autoFixBtn.classList.add('hidden');
    }
  }
}
