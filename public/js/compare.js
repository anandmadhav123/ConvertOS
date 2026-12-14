/**
 * Interactive Before / After Split-Slider Comparison Modal
 */
import { trackEvent } from './tracker.js';
import { formatBytes } from './uploader.js';
import { renderVerificationCertificate } from './verify_ui.js';

export class CompareModal {
  constructor() {
    this.backdrop = document.getElementById('compareModal');
    this.closeBtn = document.getElementById('closeCompareBtn');
    this.title = document.getElementById('compareTitle');
    this.subtitle = document.getElementById('compareSubtitle');
    this.stage = document.getElementById('compareStage');
    this.checker = this.stage.querySelector('.compare-checkerboard');
    this.beforeImg = document.getElementById('compareBeforeImg');
    this.afterImg = document.getElementById('compareAfterImg');
    this.beforeClip = document.getElementById('compareBeforeClip');
    this.divider = document.getElementById('compareDivider');
    this.beforeLabel = document.getElementById('compareBeforeLabel');
    this.afterLabel = document.getElementById('compareAfterLabel');
    this.stats = document.getElementById('compareStats');
    this.certWrap = document.getElementById('compareCertWrap');
    this.downloadLink = document.getElementById('compareDownloadLink');

    this.dragging = false;
    this.percent = 50;

    this._bindEvents();
  }

  _bindEvents() {
    this.closeBtn.addEventListener('click', () => this.close());
    this.backdrop.addEventListener('click', (e) => {
      if (e.target === this.backdrop) this.close();
    });

    window.addEventListener('keydown', (e) => {
      if (e.key === 'Escape' && !this.backdrop.classList.contains('hidden')) {
        this.close();
      }
    });

    const updateFromClientX = (clientX) => {
      const rect = this.checker.getBoundingClientRect();
      if (rect.width <= 0) return;
      const pct = Math.max(0, Math.min(100, ((clientX - rect.left) / rect.width) * 100));
      this.setSplit(pct);
    };

    this.checker.addEventListener('pointerdown', (e) => {
      this.dragging = true;
      this.checker.setPointerCapture(e.pointerId);
      updateFromClientX(e.clientX);
    });

    this.checker.addEventListener('pointermove', (e) => {
      if (!this.dragging) return;
      updateFromClientX(e.clientX);
    });

    const endDrag = () => {
      this.dragging = false;
    };
    this.checker.addEventListener('pointerup', endDrag);
    this.checker.addEventListener('pointercancel', endDrag);
  }

  setSplit(pct) {
    this.percent = pct;
    this.beforeClip.style.clipPath = `inset(0 ${100 - pct}% 0 0)`;
    this.divider.style.left = `${pct}%`;
  }

  open(item) {
    if (!item || !item.result || !item.meta) return;
    const orig = item.meta;
    const out = item.result;

    this.title.textContent = item.file.name;
    this.subtitle.textContent = `Drag slider to inspect pixel fidelity · ${orig.format.toUpperCase()} → ${out.format.toUpperCase()}`;

    this.beforeImg.src = orig.previewUrl;
    this.afterImg.src = out.previewUrl;

    this.beforeLabel.textContent = `Original · ${orig.format.toUpperCase()} · ${formatBytes(orig.size)}`;
    this.afterLabel.textContent = `${out.format.toUpperCase()} · ${formatBytes(out.size)}`;

    const diff = orig.size > 0 ? Math.round(((orig.size - out.size) / orig.size) * 100) : 0;
    const badgeClass = diff >= 0 ? 'savings-positive' : 'savings-neutral';
    const badgeText = diff > 0 ? `−${diff}% smaller` : diff < 0 ? `+${Math.abs(diff)}% larger` : 'Same size';

    this.stats.innerHTML = '';
    const dimSpan = document.createElement('span');
    dimSpan.textContent = `${out.width} × ${out.height} px`;
    const timeSpan = document.createElement('span');
    timeSpan.textContent = `· ${out.durationMs} ms`;
    const badge = document.createElement('span');
    badge.className = `savings-badge ${badgeClass}`;
    badge.textContent = badgeText;

    this.stats.append(dimSpan, timeSpan, badge);

    if (this.certWrap) {
      if (out.verification) {
        this.certWrap.classList.remove('hidden');
        renderVerificationCertificate(this.certWrap, out.verification, {
          showDisclaimer: false,
          title: 'Quality Gate Certified',
          filenameBase: out.outputName.replace(/\.[^.]+$/, ''),
        });
      } else {
        this.certWrap.classList.add('hidden');
        this.certWrap.innerHTML = '';
      }
    }

    this.downloadLink.href = out.downloadUrl;
    this.downloadLink.setAttribute('download', out.outputName);

    this.setSplit(50);
    this.backdrop.classList.remove('hidden');
    trackEvent('compare_open', {
      section: 'compare_modal',
      operation: `${orig.format}->${out.format}`,
      format: out.format,
    });
  }

  close() {
    this.backdrop.classList.add('hidden');
  }
}
