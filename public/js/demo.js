/**
 * ConvertOS / VisaPassportImage Interactive Demo Wizard & Biometric Dimension Explorer.
 * Zero external dependencies — drives the real Passport, Studio, and Converter UI live.
 */

import { trackEvent } from './tracker.js';

const EXPLORER_SPECS = [
  {
    id: 'us-passport-visa',
    countryCode: 'US',
    chip: '🇺🇸 US DS-160',
    title: 'US Passport & DS-160 Visa',
    pixels: '600 × 600 px',
    physical: '2 × 2 in (51 × 51 mm)',
    dpi: '300 DPI',
    kb: '≤ 240 KB JPEG',
    ratioW: 1,
    ratioH: 1,
    eyeRatio: 0.43,
    headRatio: 0.62,
    sheetCols: 2,
    sheetRows: 2,
    portal: 'CEAC DS-160 / Travel.State.Gov',
    tip: 'Use a plain off-white wall, face natural window light, and remove eyeglasses.',
  },
  {
    id: 'in-passport',
    countryCode: 'IN',
    chip: '🇮🇳 India Passport',
    title: 'Indian Passport (Passport Seva)',
    pixels: '630 × 810 px',
    physical: '35 × 45 mm',
    dpi: '300 DPI',
    kb: '20 – 1000 KB JPEG',
    ratioW: 35,
    ratioH: 45,
    eyeRatio: 0.42,
    headRatio: 0.72,
    sheetCols: 3,
    sheetRows: 2,
    portal: 'Passport Seva / MEA',
    tip: 'Keep both ears visible with neutral expression and full face centered inside the oval.',
  },
  {
    id: 'in-govt-50kb',
    countryCode: 'IN',
    chip: '🇮🇳 PAN / UPSC ≤50 KB',
    title: 'India PAN / UPSC / SSC Portal',
    pixels: '413 × 531 px',
    physical: '35 × 45 mm',
    dpi: '300 DPI',
    kb: '10 – 50 KB Strict',
    ratioW: 35,
    ratioH: 45,
    eyeRatio: 0.42,
    headRatio: 0.72,
    sheetCols: 4,
    sheetRows: 2,
    portal: 'NSDL / UPSC / SSC Strict',
    tip: 'VisaPassportImage automatically compresses output under 50 KB while preserving facial sharpness.',
  },
  {
    id: 'uk-passport-visa',
    countryCode: 'UK',
    chip: '🇬🇧 UK GOV.UK',
    title: 'UK Passport & Visa Digital',
    pixels: '600 × 750 px',
    physical: '35 × 45 mm',
    dpi: '300 DPI',
    kb: '50 KB – 10 MB',
    ratioW: 4,
    ratioH: 5,
    eyeRatio: 0.42,
    headRatio: 0.68,
    sheetCols: 3,
    sheetRows: 2,
    portal: 'GOV.UK Digital Photo Standard',
    tip: 'Light grey or cream backdrop works best; avoid shadows behind shoulders.',
  },
  {
    id: 'eu-schengen',
    countryCode: 'EU',
    chip: '🇪🇺 Schengen Visa',
    title: 'Schengen Visa & EU (ICAO)',
    pixels: '413 × 531 px',
    physical: '35 × 45 mm',
    dpi: '300 DPI',
    kb: '20 – 500 KB JPEG',
    ratioW: 35,
    ratioH: 45,
    eyeRatio: 0.42,
    headRatio: 0.74,
    sheetCols: 4,
    sheetRows: 2,
    portal: 'VFS / Germany / France / Italy',
    tip: 'Head should fill ~70–74% of vertical frame height with eyes right on the green line.',
  },
  {
    id: 'ca-ircc-visa',
    countryCode: 'CA',
    chip: '🇨🇦 Canada IRCC',
    title: 'Canada Visa & PR (IRCC)',
    pixels: '420 × 540 px',
    physical: '35 × 45 mm',
    dpi: '300 DPI',
    kb: '60 – 240 KB JPEG',
    ratioW: 35,
    ratioH: 45,
    eyeRatio: 0.43,
    headRatio: 0.72,
    sheetCols: 4,
    sheetRows: 2,
    portal: 'IRCC Digital Portal',
    tip: 'Requires both minimum (60 KB) and maximum (240 KB) bounds — enforced automatically.',
  },
];

export class InteractiveDemoController {
  constructor({ setMode, getPassportStudio, onEnsureSamplePortrait, showToast }) {
    this.setMode = setMode;
    this.getPassportStudio = getPassportStudio;
    this.onEnsureSamplePortrait = onEnsureSamplePortrait;
    this.showToast = showToast;

    this.activeExplorerId = EXPLORER_SPECS[0].id;
    this.tourActive = false;
    this.tourIndex = 0;
    this.autoPlaying = false;
    this._autoTimer = null;
    this._zoomRaf = 0;
    this._highlightedEl = null;

    this.els = {
      topDemoBtn: document.getElementById('interactiveDemoBtn'),
      passportDemoBtn: document.getElementById('passportDemoBtn'),
      guideDemoBtn: document.getElementById('guideStartDemoBtn'),
      explorerChips: document.getElementById('demoExplorerChips'),
      explorerUseBtn: document.getElementById('demoExplorerUseBtn'),
      morphFrame: document.getElementById('demoMorphFrame'),
      morphEyeLine: document.getElementById('demoEyeLine'),
      morphOval: document.getElementById('demoHeadOval'),
      specTitle: document.getElementById('demoSpecTitle'),
      specPortal: document.getElementById('demoSpecPortal'),
      specBadges: document.getElementById('demoSpecBadges'),
      specTip: document.getElementById('demoSpecTip'),
      printGrid: document.getElementById('demoPrintGrid'),
      printLabel: document.getElementById('demoPrintLabel'),
      popover: document.getElementById('demoPopover'),
      stepPill: document.getElementById('demoStepPill'),
      stepTitle: document.getElementById('demoStepTitle'),
      stepBody: document.getElementById('demoStepBody'),
      stepHint: document.getElementById('demoStepHint'),
      progressFill: document.getElementById('demoProgressFill'),
      autoBtn: document.getElementById('demoAutoBtn'),
      prevBtn: document.getElementById('demoPrevBtn'),
      nextBtn: document.getElementById('demoNextBtn'),
      closeBtn: document.getElementById('demoCloseBtn'),
    };

    this._bindEvents();
    this.renderExplorer();
  }

  _bindEvents() {
    [this.els.topDemoBtn, this.els.passportDemoBtn, this.els.guideDemoBtn].forEach((btn) => {
      if (!btn) return;
      btn.addEventListener('click', (e) => {
        e.stopPropagation();
        this.startTour();
      });
    });

    if (this.els.explorerUseBtn) {
      this.els.explorerUseBtn.addEventListener('click', () => {
        const spec = this._getActiveExplorerSpec();
        this.setMode('passport');
        const ps = this.getPassportStudio();
        if (ps) {
          ps.selectCountry(spec.countryCode);
          ps.selectSpec(spec.id);
        }
        window.scrollTo({ top: 0, behavior: 'smooth' });
        this.showToast(`Ready for ${spec.title} — drop your photo or click Try Portrait Sample`);
      });
    }

    if (this.els.prevBtn) {
      this.els.prevBtn.addEventListener('click', () => this.goToStep(this.tourIndex - 1));
    }
    if (this.els.nextBtn) {
      this.els.nextBtn.addEventListener('click', () => {
        if (this.tourIndex >= this._steps().length - 1) {
          this.stopTour(true);
        } else {
          this.goToStep(this.tourIndex + 1);
        }
      });
    }
    if (this.els.autoBtn) {
      this.els.autoBtn.addEventListener('click', () => this.toggleAutoPlay());
    }
    if (this.els.closeBtn) {
      this.els.closeBtn.addEventListener('click', () => this.stopTour(false));
    }

    document.addEventListener('keydown', (e) => {
      if (e.key === 'Escape' && this.tourActive) {
        this.stopTour(false);
      }
    });
  }

  _getActiveExplorerSpec() {
    return EXPLORER_SPECS.find((s) => s.id === this.activeExplorerId) || EXPLORER_SPECS[0];
  }

  renderExplorer() {
    const spec = this._getActiveExplorerSpec();
    if (!this.els.explorerChips) return;

    this.els.explorerChips.innerHTML = '';
    for (const item of EXPLORER_SPECS) {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = `demo-chip${item.id === spec.id ? ' active' : ''}`;
      btn.textContent = item.chip;
      btn.addEventListener('click', () => {
        this.activeExplorerId = item.id;
        this.renderExplorer();
      });
      this.els.explorerChips.appendChild(btn);
    }

    // Morph frame cleanly between square (1:1) and vertical portrait (35:45, 4:5)
    const maxW = 148;
    const maxH = 190;
    const ratio = spec.ratioW / spec.ratioH;
    let frameW = maxW;
    let frameH = Math.round(maxW / ratio);
    if (frameH > maxH) {
      frameH = maxH;
      frameW = Math.round(maxH * ratio);
    }
    this.els.morphFrame.style.width = `${frameW}px`;
    this.els.morphFrame.style.height = `${frameH}px`;

    // Sync SVG biometric eye-line & oval head-height proportions
    const eyeY = (spec.eyeRatio * 100).toFixed(1);
    const ovalRy = ((spec.headRatio * 100) / 2).toFixed(1);
    const ovalCy = Math.max(44, Math.min(52, spec.eyeRatio * 100 + 4)).toFixed(1);
    this.els.morphEyeLine.setAttribute('y1', eyeY);
    this.els.morphEyeLine.setAttribute('y2', eyeY);
    this.els.morphOval.setAttribute('cy', ovalCy);
    this.els.morphOval.setAttribute('ry', ovalRy);

    this.els.specTitle.textContent = spec.title;
    this.els.specPortal.textContent = spec.portal;
    this.els.specTip.textContent = spec.tip;

    this.els.specBadges.innerHTML = '';
    [spec.pixels, spec.physical, spec.dpi, spec.kb].forEach((txt) => {
      const span = document.createElement('span');
      span.className = 'demo-spec-pill';
      span.textContent = txt;
      this.els.specBadges.appendChild(span);
    });

    // Update 4x6 printable sheet mini grid
    const totalCopies = spec.sheetCols * spec.sheetRows;
    this.els.printLabel.textContent = `4×6" Sheet · ${totalCopies} copies`;
    this.els.printGrid.style.gridTemplateColumns = `repeat(${spec.sheetCols}, minmax(0, 1fr))`;
    this.els.printGrid.innerHTML = '';
    for (let i = 0; i < totalCopies; i += 1) {
      const cell = document.createElement('div');
      cell.className = 'demo-sheet-cell';
      cell.style.aspectRatio = `${spec.ratioW} / ${spec.ratioH}`;
      this.els.printGrid.appendChild(cell);
    }
  }

  _steps() {
    return [
      {
        title: '1. Pick Country & Official Spec',
        body: 'Select from 12 countries in Passport & Visa mode. Dimensions (e.g. 2×2" US DS-160 or 35×45 mm India), 300 DPI, and exact portal KB caps auto-configure with zero typing.',
        hint: 'Switching between India & US DS-160 presets live in the inspector.',
        run: async () => {
          this.setMode('passport');
          const ps = this.getPassportStudio();
          if (ps) {
            ps.selectCountry('IN');
            setTimeout(() => {
              if (this.tourActive && this.tourIndex === 0) {
                ps.selectCountry('US');
              }
            }, 950);
          }
          this._highlight(document.getElementById('passportCountryGrid'));
        },
      },
      {
        title: '2. Align Face with Biometric Guide',
        body: 'Drag, scroll, or slide Zoom & Tilt so your eyes sit on the green Biometric Eye-Line and your head fills the dashed oval. Use a rear camera 4–5 ft away facing a window.',
        hint: 'Loading sample portrait & demonstrating live zoom alignment inside #cropFrame.',
        run: async () => {
          this.setMode('passport');
          await this.onEnsureSamplePortrait();
          const ps = this.getPassportStudio();
          if (!this.tourActive || this.tourIndex !== 1) return;
          if (ps) {
            ps.updateCropFrameGeometry();
            this._animateDemoZoom(ps, 1.0, 1.24, 900);
          }
          this._highlight(document.getElementById('cropFrame') || document.getElementById('passportDropzone'));
        },
      },
      {
        title: '3. Lighting Balance & 4×6" Print Sheet',
        body: 'Toggle Auto Studio Lighting for natural exposure cleanup and enable 4×6" Printable Sheet to export both your single portal JPEG (≤240 KB / ≤50 KB) and a multi-copy print sheet.',
        hint: 'All processing runs privately — photos auto-delete after 1 hour with zero watermarks.',
        run: async () => {
          this.setMode('passport');
          this._highlight(document.getElementById('passportGenerateBtn'));
        },
      },
      {
        title: '4. Studio Editor: Blur IDs & Backdrop',
        body: 'Need to mask sensitive numbers on a passport/PAN card, swap a backdrop, crop to 1:1 / 16:9, or add a watermark? Switch to Studio Editor with the same uploaded image.',
        hint: 'Showcasing Studio Editor tools (Crop, Style, Blur Privacy, Inspect).',
        run: async () => {
          this.setMode('studio');
          this._highlight(document.getElementById('studioTabBar') || document.getElementById('studioWorkspace'));
        },
      },
      {
        title: '5. Resize & Convert: Dimensions, KB & Merge PDF',
        body: 'In Resize & Convert mode, set custom pixel dimensions, enforce strict Target KB caps (20 KB, 50 KB, 240 KB), convert WebP/AVIF/PNG/JPEG, or merge multiple photos/documents into a single PDF.',
        hint: 'Click Finish to jump back to Passport & Visa and upload your own portrait.',
        run: async () => {
          this.setMode('converter');
          this._highlight(document.querySelector('#workspace .inspector-card') || document.getElementById('workspace'));
        },
      },
    ];
  }

  _animateDemoZoom(ps, fromVal, toVal, durationMs) {
    if (this._zoomRaf) cancelAnimationFrame(this._zoomRaf);
    const t0 = performance.now();
    const tick = (now) => {
      if (!this.tourActive || this.tourIndex !== 1) return;
      const p = Math.min(1, (now - t0) / durationMs);
      const eased = 1 - Math.pow(1 - p, 3);
      ps.setZoom(fromVal + (toVal - fromVal) * eased);
      if (p < 1) {
        this._zoomRaf = requestAnimationFrame(tick);
      }
    };
    this._zoomRaf = requestAnimationFrame(tick);
  }

  _clearHighlight() {
    if (this._highlightedEl) {
      this._highlightedEl.classList.remove('demo-spotlight-target');
      this._highlightedEl = null;
    }
  }

  _highlight(el) {
    this._clearHighlight();
    if (!el) return;
    this._highlightedEl = el;
    el.classList.add('demo-spotlight-target');
    el.scrollIntoView({ behavior: 'smooth', block: 'center' });
  }

  startTour() {
    this.tourActive = true;
    this.autoPlaying = true;
    this.els.popover.classList.remove('hidden');
    trackEvent('section_view', { section: 'portal', operation: 'interactive_demo_start' });
    this.goToStep(0);
  }

  stopTour(returnToPassport = false) {
    this.tourActive = false;
    this.autoPlaying = false;
    if (this._autoTimer) clearTimeout(this._autoTimer);
    if (this._zoomRaf) cancelAnimationFrame(this._zoomRaf);
    this._clearHighlight();
    this.els.popover.classList.add('hidden');
    if (returnToPassport) {
      this.setMode('passport');
      window.scrollTo({ top: 0, behavior: 'smooth' });
      this.showToast('Demo complete — drop your photo or click Choose Photo to begin');
    }
  }

  toggleAutoPlay() {
    this.autoPlaying = !this.autoPlaying;
    this._renderAutoBtn();
    if (this.autoPlaying) {
      this._scheduleAutoNext();
    } else if (this._autoTimer) {
      clearTimeout(this._autoTimer);
    }
  }

  _renderAutoBtn() {
    if (!this.els.autoBtn) return;
    this.els.autoBtn.textContent = this.autoPlaying ? 'Pause Auto' : 'Auto Play';
  }

  _scheduleAutoNext() {
    if (this._autoTimer) clearTimeout(this._autoTimer);
    if (!this.tourActive || !this.autoPlaying) return;
    this._autoTimer = setTimeout(() => {
      if (!this.tourActive || !this.autoPlaying) return;
      if (this.tourIndex < this._steps().length - 1) {
        this.goToStep(this.tourIndex + 1);
      } else {
        this.autoPlaying = false;
        this._renderAutoBtn();
      }
    }, 4800);
  }

  async goToStep(idx) {
    const steps = this._steps();
    this.tourIndex = Math.max(0, Math.min(steps.length - 1, idx));
    const step = steps[this.tourIndex];

    this.els.stepPill.textContent = `Step ${this.tourIndex + 1} of ${steps.length}`;
    this.els.stepTitle.textContent = step.title;
    this.els.stepBody.textContent = step.body;
    this.els.stepHint.textContent = step.hint;
    this.els.progressFill.style.width = `${((this.tourIndex + 1) / steps.length) * 100}%`;
    this.els.prevBtn.disabled = this.tourIndex === 0;
    this.els.nextBtn.textContent = this.tourIndex === steps.length - 1 ? 'Finish & Try It' : 'Next →';
    this._renderAutoBtn();

    await step.run();
    this._scheduleAutoNext();
  }
}
