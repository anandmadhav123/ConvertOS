/**
 * ConvertOS Zero-Typing Apple-Style Parameter Inspector
 * Dynamically renders format-specific and universal image parameters with
 * sliders, preset stops, segmented controls, switches, and swatches — zero typing!
 */

const QUALITY_STOPS = [
  { value: 40, label: 'Tiny' },
  { value: 60, label: 'Compact' },
  { value: 75, label: 'Balanced' },
  { value: 85, label: 'High' },
  { value: 95, label: 'Studio' },
];

const MATTE_SWATCHES = [
  { hex: '#FFFFFF', label: 'Pure White' },
  { hex: '#F5F5F7', label: 'Apple Gray' },
  { hex: '#1C1C1E', label: 'Graphite' },
  { hex: '#000000', label: 'Pure Black' },
];

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

export class InspectorController {
  constructor({ config, health, options, workflow, onChange, onWorkflowChange, onReset }) {
    this.config = config;
    this.health = health || {};
    this.options = options;
    this.workflow = workflow;
    this.onChange = onChange;
    this.onWorkflowChange = onWorkflowChange;
    this.onReset = onReset;
    this.activePresetId = 'web-fast';

    this.els = {
      smartPresetStrip: document.getElementById('smartPresetStrip'),
      formatGrid: document.getElementById('formatGrid'),
      activeFormatTagline: document.getElementById('activeFormatTagline'),
      activeFormatDesc: document.getElementById('activeFormatDesc'),
      formatParamsHeading: document.getElementById('formatParamsHeading'),
      formatParamsContainer: document.getElementById('formatParamsContainer'),
      resizeParamsContainer: document.getElementById('resizeParamsContainer'),
      toneParamsContainer: document.getElementById('toneParamsContainer'),
      workflowParamsContainer: document.getElementById('workflowParamsContainer'),
      resizeSummaryBadge: document.getElementById('resizeSummaryBadge'),
      toneSummaryBadge: document.getElementById('toneSummaryBadge'),
      workflowSummaryBadge: document.getElementById('workflowSummaryBadge'),
      inspectorRecipe: document.getElementById('inspectorRecipe'),
      resetDefaultsBtn: document.getElementById('resetDefaultsBtn'),
    };

    this.els.resetDefaultsBtn.addEventListener('click', () => {
      this.activePresetId = 'web-fast';
      this.onReset();
    });

    this.renderAll();
  }

  updateOptions(patch, presetId = null) {
    Object.assign(this.options, patch);
    this.activePresetId = presetId;
    this.renderAll();
    this.onChange(this.options);
  }

  updateWorkflow(patch) {
    Object.assign(this.workflow, patch);
    this.renderWorkflowParams();
    this.onWorkflowChange(this.workflow);
  }

  renderAll() {
    this.renderSmartPresets();
    this.renderFormatGrid();
    this.renderFormatParams();
    this.renderResizeParams();
    this.renderToneParams();
    this.renderWorkflowParams();
    this.renderRecipe();
  }

  renderSmartPresets() {
    const strip = this.els.smartPresetStrip;
    strip.innerHTML = '';
    for (const preset of this.config.smartPresets) {
      const btn = el('button', `preset-pill${this.activePresetId === preset.id ? ' active' : ''}`);
      btn.type = 'button';
      btn.appendChild(el('span', 'preset-pill-title', preset.label));
      btn.appendChild(el('span', 'preset-pill-sub', preset.subtitle));
      btn.addEventListener('click', () => {
        this.updateOptions(preset.patch, preset.id);
      });
      strip.appendChild(btn);
    }
  }

  renderFormatGrid() {
    const grid = this.els.formatGrid;
    grid.innerHTML = '';
    const activeFmt = this.config.formats.find((f) => f.id === this.options.format) || this.config.formats[0];

    this.els.activeFormatTagline.textContent = activeFmt.tagline;
    this.els.activeFormatDesc.textContent = activeFmt.description;
    this.els.formatParamsHeading.textContent = `${activeFmt.label} Parameters`;

    for (const fmt of this.config.formats) {
      const tile = el('button', `format-tile${fmt.id === this.options.format ? ' active' : ''}`);
      tile.type = 'button';
      tile.title = `${fmt.label} — ${fmt.tagline}`;
      tile.appendChild(el('span', 'format-tile-name', fmt.label));
      tile.appendChild(el('span', 'format-tile-ext', `.${fmt.extension}`));
      tile.addEventListener('click', () => {
        this.updateOptions({ format: fmt.id }, null);
      });
      grid.appendChild(tile);
    }
  }

  // Reusable Zero-Typing Controls
  buildSlider({ label, sub, value, min, max, step = 1, suffix = '%', stops = null, onInput }) {
    const group = el('div', 'param-group');
    const header = el('div', 'param-header');
    const left = el('div');
    left.appendChild(el('span', 'param-label', label));
    if (sub) {
      const s = el('div', 'param-sub', sub);
      left.appendChild(s);
    }
    const pill = el('span', 'param-value-pill', `${value}${suffix}`);
    header.appendChild(left);
    header.appendChild(pill);
    group.appendChild(header);

    const slider = document.createElement('input');
    slider.type = 'range';
    slider.className = 'apple-slider';
    slider.min = String(min);
    slider.max = String(max);
    slider.step = String(step);
    slider.value = String(value);

    const updateTrackFill = (val) => {
      const pct = ((val - min) / Math.max(1, max - min)) * 100;
      slider.style.background = `linear-gradient(to right, var(--accent) 0%, var(--accent) ${pct}%, var(--bg-control) ${pct}%, var(--bg-control) 100%)`;
    };
    updateTrackFill(value);

    slider.addEventListener('input', () => {
      const num = Number(slider.value);
      pill.textContent = `${num}${suffix}`;
      updateTrackFill(num);
      onInput(num, false);
    });
    slider.addEventListener('change', () => {
      onInput(Number(slider.value), true);
    });
    group.appendChild(slider);

    if (stops && stops.length > 0) {
      const row = el('div', 'stops-row');
      for (const st of stops) {
        const b = el('button', `stop-btn${Number(value) === st.value ? ' active' : ''}`, st.label);
        b.type = 'button';
        b.addEventListener('click', () => onInput(st.value, true));
        row.appendChild(b);
      }
      group.appendChild(row);
    }

    return group;
  }

  buildSegmented({ label, sub, value, choices, onSelect }) {
    const group = el('div', 'param-group');
    const header = el('div', 'param-header');
    const left = el('div');
    left.appendChild(el('span', 'param-label', label));
    if (sub) left.appendChild(el('div', 'param-sub', sub));
    header.appendChild(left);
    group.appendChild(header);

    const seg = el('div', 'segmented');
    for (const c of choices) {
      const btn = el('button', `seg-btn${c.value === value ? ' active' : ''}`, c.label);
      btn.type = 'button';
      btn.addEventListener('click', () => onSelect(c.value));
      seg.appendChild(btn);
    }
    group.appendChild(seg);
    return group;
  }

  buildToggle({ label, sub, checked, onToggle }) {
    const row = el('label', 'toggle-row');
    const copy = el('div', 'toggle-copy');
    copy.appendChild(el('span', 'param-label', label));
    if (sub) copy.appendChild(el('span', 'param-sub', sub));

    const sw = el('span', 'ios-switch');
    const input = document.createElement('input');
    input.type = 'checkbox';
    input.checked = Boolean(checked);
    input.addEventListener('change', () => onToggle(input.checked));
    sw.appendChild(input);
    sw.appendChild(el('span', 'ios-switch-track'));

    row.appendChild(copy);
    row.appendChild(sw);
    return row;
  }

  buildSwatches({ label, sub, value, onSelect }) {
    const group = el('div', 'param-group');
    const header = el('div', 'param-header');
    const left = el('div');
    left.appendChild(el('span', 'param-label', label));
    if (sub) left.appendChild(el('div', 'param-sub', sub));
    header.appendChild(left);
    group.appendChild(header);

    const row = el('div', 'swatch-row');
    for (const sw of MATTE_SWATCHES) {
      const btn = el('button', `swatch-btn${value === sw.hex ? ' active' : ''}`);
      btn.type = 'button';
      btn.style.backgroundColor = sw.hex;
      btn.title = sw.label;
      btn.setAttribute('aria-label', sw.label);
      btn.addEventListener('click', () => onSelect(sw.hex));
      row.appendChild(btn);
    }
    group.appendChild(row);
    return group;
  }

  renderFormatParams() {
    const box = this.els.formatParamsContainer;
    box.innerHTML = '';
    const o = this.options;
    const fmt = o.format;

    if (fmt === 'webp') {
      box.appendChild(
        this.buildToggle({
          label: 'Lossless Compression',
          sub: 'Exact pixel fidelity with transparency',
          checked: o.lossless,
          onToggle: (v) => this.updateOptions({ lossless: v }),
        })
      );

      box.appendChild(
        this.buildSlider({
          label: o.lossless ? 'Lossless Effort' : 'Image Quality',
          value: o.quality,
          min: 10,
          max: 100,
          stops: QUALITY_STOPS,
          onInput: (val, commit) => {
            o.quality = val;
            this.renderRecipe();
            if (commit) this.updateOptions({ quality: val });
          },
        })
      );

      box.appendChild(
        this.buildSegmented({
          label: 'Compression Effort',
          value: o.method,
          choices: [
            { value: 1, label: 'Fast' },
            { value: 4, label: 'Balanced' },
            { value: 6, label: 'Best' },
          ],
          onSelect: (v) => this.updateOptions({ method: v }),
        })
      );

      if (o.lossless) {
        box.appendChild(
          this.buildToggle({
            label: 'Preserve Transparent RGB',
            sub: 'Keep exact colors beneath invisible pixels',
            checked: o.exact,
            onToggle: (v) => this.updateOptions({ exact: v }),
          })
        );
      }
    } else if (fmt === 'avif') {
      box.appendChild(
        this.buildSlider({
          label: 'AV1 Quality',
          value: o.quality,
          min: 15,
          max: 100,
          stops: QUALITY_STOPS,
          onInput: (val, commit) => {
            o.quality = val;
            this.renderRecipe();
            if (commit) this.updateOptions({ quality: val });
          },
        })
      );

      box.appendChild(
        this.buildSegmented({
          label: 'Encoder Speed',
          value: o.avifSpeed,
          choices: [
            { value: 3, label: 'Max Compact' },
            { value: 6, label: 'Balanced' },
            { value: 9, label: 'Fast' },
          ],
          onSelect: (v) => this.updateOptions({ avifSpeed: v }),
        })
      );

      box.appendChild(
        this.buildSegmented({
          label: 'Chroma Subsampling',
          value: o.subsampling,
          choices: [
            { value: '4:4:4', label: '4:4:4 Sharp' },
            { value: '4:2:2', label: '4:2:2' },
            { value: '4:2:0', label: '4:2:0 Small' },
          ],
          onSelect: (v) => this.updateOptions({ subsampling: v }),
        })
      );
    } else if (fmt === 'heic') {
      box.appendChild(
        this.buildSlider({
          label: 'HEIC Quality',
          sub: 'Encoded natively via macOS CoreGraphics',
          value: o.quality,
          min: 20,
          max: 100,
          stops: QUALITY_STOPS,
          onInput: (val, commit) => {
            o.quality = val;
            this.renderRecipe();
            if (commit) this.updateOptions({ quality: val });
          },
        })
      );
    } else if (fmt === 'jpeg') {
      box.appendChild(
        this.buildSlider({
          label: 'JPEG Quality',
          value: o.quality,
          min: 15,
          max: 100,
          stops: QUALITY_STOPS,
          onInput: (val, commit) => {
            o.quality = val;
            this.renderRecipe();
            if (commit) this.updateOptions({ quality: val });
          },
        })
      );

      box.appendChild(
        this.buildSegmented({
          label: 'Chroma Subsampling',
          value: o.subsampling,
          choices: [
            { value: '4:4:4', label: '4:4:4 Best' },
            { value: '4:2:2', label: '4:2:2' },
            { value: '4:2:0', label: '4:2:0 Web' },
          ],
          onSelect: (v) => this.updateOptions({ subsampling: v }),
        })
      );

      box.appendChild(
        this.buildToggle({
          label: 'Progressive Scan',
          sub: 'Loads smoothly from blurry to crisp on web',
          checked: o.progressive,
          onToggle: (v) => this.updateOptions({ progressive: v }),
        })
      );

      box.appendChild(
        this.buildToggle({
          label: 'Optimize Huffman Tables',
          sub: 'Extra lossless size reduction pass',
          checked: o.optimize,
          onToggle: (v) => this.updateOptions({ optimize: v }),
        })
      );

      box.appendChild(
        this.buildSwatches({
          label: 'Transparent Background Fill',
          sub: 'Used when flattening PNG/WebP transparency',
          value: o.backgroundColor,
          onSelect: (v) => this.updateOptions({ backgroundColor: v }),
        })
      );
    } else if (fmt === 'png') {
      box.appendChild(
        this.buildSlider({
          label: 'Compression Level',
          value: o.compressionLevel,
          min: 0,
          max: 9,
          suffix: '',
          stops: [
            { value: 1, label: 'Fast' },
            { value: 6, label: 'Standard' },
            { value: 9, label: 'Maximum' },
          ],
          onInput: (val, commit) => {
            o.compressionLevel = val;
            this.renderRecipe();
            if (commit) this.updateOptions({ compressionLevel: val });
          },
        })
      );

      box.appendChild(
        this.buildToggle({
          label: 'Smart 8-bit Quantization',
          sub: 'Up to 70% smaller PNGs using adaptive color palette',
          checked: o.quantize,
          onToggle: (v) => this.updateOptions({ quantize: v }),
        })
      );

      if (o.quantize) {
        box.appendChild(
          this.buildSegmented({
            label: 'Color Palette Size',
            value: o.colors,
            choices: [
              { value: 32, label: '32' },
              { value: 64, label: '64' },
              { value: 128, label: '128' },
              { value: 256, label: '256' },
            ],
            onSelect: (v) => this.updateOptions({ colors: v }),
          })
        );
        box.appendChild(
          this.buildToggle({
            label: 'Floyd-Steinberg Dithering',
            sub: 'Smooths gradients in indexed palettes',
            checked: o.dither,
            onToggle: (v) => this.updateOptions({ dither: v }),
          })
        );
      } else {
        box.appendChild(
          this.buildToggle({
            label: 'Optimize Deflate Stream',
            sub: 'Maximum lossless compression pass',
            checked: o.optimize,
            onToggle: (v) => this.updateOptions({ optimize: v }),
          })
        );
      }
    } else if (fmt === 'tiff') {
      box.appendChild(
        this.buildSegmented({
          label: 'Compression Codec',
          value: o.tiffCompression,
          choices: [
            { value: 'tiff_lzw', label: 'LZW' },
            { value: 'tiff_adobe_deflate', label: 'Deflate' },
            { value: 'packbits', label: 'PackBits' },
            { value: 'jpeg', label: 'JPEG' },
            { value: 'raw', label: 'Raw' },
          ],
          onSelect: (v) => this.updateOptions({ tiffCompression: v }),
        })
      );

      if (o.tiffCompression === 'jpeg') {
        box.appendChild(
          this.buildSlider({
            label: 'TIFF JPEG Quality',
            value: o.quality,
            min: 20,
            max: 100,
            stops: QUALITY_STOPS,
            onInput: (val, commit) => {
              o.quality = val;
              this.renderRecipe();
              if (commit) this.updateOptions({ quality: val });
            },
          })
        );
      }
    } else if (fmt === 'gif') {
      box.appendChild(
        this.buildSegmented({
          label: 'Color Palette',
          value: o.colors,
          choices: [
            { value: 32, label: '32' },
            { value: 64, label: '64' },
            { value: 128, label: '128' },
            { value: 256, label: '256' },
          ],
          onSelect: (v) => this.updateOptions({ colors: v }),
        })
      );

      box.appendChild(
        this.buildToggle({
          label: 'Floyd-Steinberg Dither',
          sub: 'Smoother photographic tones',
          checked: o.dither,
          onToggle: (v) => this.updateOptions({ dither: v }),
        })
      );

      box.appendChild(
        this.buildToggle({
          label: 'Optimize Palette',
          sub: 'Remove unused color entries',
          checked: o.optimize,
          onToggle: (v) => this.updateOptions({ optimize: v }),
        })
      );
    } else if (fmt === 'bmp') {
      box.appendChild(
        this.buildSegmented({
          label: 'Color Depth',
          value: o.bmpBitDepth,
          choices: [
            { value: 32, label: '32-bit RGBA' },
            { value: 24, label: '24-bit RGB' },
          ],
          onSelect: (v) => this.updateOptions({ bmpBitDepth: v }),
        })
      );

      if (o.bmpBitDepth === 24) {
        box.appendChild(
          this.buildSwatches({
            label: 'Background Fill',
            value: o.backgroundColor,
            onSelect: (v) => this.updateOptions({ backgroundColor: v }),
          })
        );
      }
    } else if (fmt === 'ico') {
      const group = el('div', 'param-group');
      const header = el('div', 'param-header');
      header.appendChild(el('span', 'param-label', 'Icon Dimensions'));
      header.appendChild(el('span', 'param-value-pill', `${o.icoSize} × ${o.icoSize}`));
      group.appendChild(header);

      const grid = el('div', 'chip-grid');
      for (const size of [16, 32, 48, 64, 128, 256]) {
        const chip = el('button', `chip-btn${o.icoSize === size ? ' active' : ''}`, `${size}px`);
        chip.type = 'button';
        chip.addEventListener('click', () => this.updateOptions({ icoSize: size }));
        grid.appendChild(chip);
      }
      group.appendChild(grid);
      box.appendChild(group);

      box.appendChild(
        this.buildToggle({
          label: 'Multi-Resolution Bundle',
          sub: 'Include 16px up to target size inside one .ico',
          checked: o.icoMultiSize,
          onToggle: (v) => this.updateOptions({ icoMultiSize: v }),
        })
      );
    } else if (fmt === 'pdf') {
      box.appendChild(
        this.buildSegmented({
          label: 'Document Resolution',
          value: o.pdfDpi,
          choices: [
            { value: 72, label: '72 DPI' },
            { value: 150, label: '150 DPI' },
            { value: 300, label: '300 Print' },
          ],
          onSelect: (v) => this.updateOptions({ pdfDpi: v }),
        })
      );

      box.appendChild(
        this.buildSlider({
          label: 'Embedded Image Quality',
          value: o.quality,
          min: 40,
          max: 100,
          stops: QUALITY_STOPS,
          onInput: (val, commit) => {
            o.quality = val;
            this.renderRecipe();
            if (commit) this.updateOptions({ quality: val });
          },
        })
      );
    }

    // Target File Size (Compress to Exact KB / MB — ResizePixel / iLoveIMG style, zero typing!)
    if (['webp', 'avif', 'heic', 'jpeg', 'png'].includes(fmt)) {
      const targetGroup = el('div', 'param-group');
      const hdr = el('div', 'param-header');
      const left = el('div');
      left.appendChild(el('span', 'param-label', 'Target Max File Size'));
      left.appendChild(el('div', 'param-sub', 'Auto-optimizes quality to stay under limit'));
      hdr.appendChild(left);
      const curTarget = Number(o.targetSizeKb || 0);
      hdr.appendChild(
        el(
          'span',
          'param-value-pill',
          curTarget === 0 ? 'Auto' : curTarget >= 1024 ? '≤ 1 MB' : `≤ ${curTarget} KB`
        )
      );
      targetGroup.appendChild(hdr);

      const grid = el('div', 'chip-grid chip-grid-4');
      for (const opt of [
        { kb: 0, label: 'Off' },
        { kb: 20, label: '20 KB' },
        { kb: 50, label: '50 KB' },
        { kb: 100, label: '100 KB' },
        { kb: 200, label: '200 KB' },
        { kb: 500, label: '500 KB' },
        { kb: 1024, label: '1 MB' },
      ]) {
        const c = el('button', `chip-btn${curTarget === opt.kb ? ' active' : ''}`, opt.label);
        c.type = 'button';
        c.addEventListener('click', () => this.updateOptions({ targetSizeKb: opt.kb }));
        grid.appendChild(c);
      }
      targetGroup.appendChild(grid);
      box.appendChild(targetGroup);
    }
  }

  renderResizeParams() {
    const box = this.els.resizeParamsContainer;
    box.innerHTML = '';
    const o = this.options;

    if (o.format === 'ico') {
      this.els.resizeSummaryBadge.textContent = `${o.icoSize}×${o.icoSize}`;
      box.appendChild(el('p', 'param-sub', 'Icon dimensions are controlled directly above in ICO Parameters.'));
      box.appendChild(
        this.buildSegmented({
          label: 'Icon Framing',
          value: o.fitMode,
          choices: [
            { value: 'cover', label: 'Fill Square' },
            { value: 'contain', label: 'Fit Inside' },
          ],
          onSelect: (v) => this.updateOptions({ fitMode: v }),
        })
      );
      return;
    }

    if (o.resizeMode === 'original') {
      this.els.resizeSummaryBadge.textContent = o.dpi ? `Original · ${o.dpi} DPI` : 'Original';
    } else if (o.resizeMode === 'scale') {
      this.els.resizeSummaryBadge.textContent = `${o.scalePercent}%`;
    } else if (o.resizeMode === 'upscale') {
      this.els.resizeSummaryBadge.textContent = `${o.upscaleFactor}× Upscale`;
    } else {
      const p = this.config.resolutionPresets.find((r) => r.id === o.resolutionPreset);
      this.els.resizeSummaryBadge.textContent = p ? p.label : 'Preset';
    }

    box.appendChild(
      this.buildSegmented({
        label: 'Resize Mode',
        value: o.resizeMode,
        choices: [
          { value: 'original', label: 'Original' },
          { value: 'scale', label: 'Scale %' },
          { value: 'preset', label: 'Preset' },
          { value: 'upscale', label: 'Upscale' },
        ],
        onSelect: (v) => this.updateOptions({ resizeMode: v }),
      })
    );

    if (o.resizeMode === 'upscale') {
      box.appendChild(
        this.buildSegmented({
          label: 'Crisp Upscale Factor',
          sub: 'Lanczos super-sampling with edge clarity enhancement',
          value: o.upscaleFactor || 2,
          choices: [
            { value: 2, label: '2× Crisp HD' },
            { value: 4, label: '4× Ultra (cap 8K)' },
          ],
          onSelect: (v) => this.updateOptions({ upscaleFactor: v }),
        })
      );
    } else if (o.resizeMode === 'scale') {
      const grid = el('div', 'chip-grid');
      for (const pct of [25, 50, 75, 100, 150, 200]) {
        const chip = el('button', `chip-btn${o.scalePercent === pct ? ' active' : ''}`, `${pct}%`);
        chip.type = 'button';
        chip.addEventListener('click', () => this.updateOptions({ scalePercent: pct }));
        grid.appendChild(chip);
      }
      box.appendChild(grid);
    } else if (o.resizeMode === 'preset') {
      const grid = el('div', 'chip-grid chip-grid-2');
      for (const p of this.config.resolutionPresets) {
        const chip = el('button', `chip-btn${o.resolutionPreset === p.id ? ' active' : ''}`);
        chip.type = 'button';
        chip.appendChild(document.createTextNode(p.label));
        chip.appendChild(el('span', 'chip-sub', p.sublabel));
        chip.addEventListener('click', () => this.updateOptions({ resolutionPreset: p.id }));
        grid.appendChild(chip);
      }
      box.appendChild(grid);

      box.appendChild(
        this.buildSegmented({
          label: 'Fit Strategy',
          value: o.fitMode,
          choices: [
            { value: 'inside', label: 'Inside' },
            { value: 'cover', label: 'Cover' },
            { value: 'contain', label: 'Contain' },
            { value: 'fill', label: 'Stretch' },
          ],
          onSelect: (v) => this.updateOptions({ fitMode: v }),
        })
      );
    }

    if (o.resizeMode !== 'original' && o.resizeMode !== 'upscale') {
      box.appendChild(
        this.buildSegmented({
          label: 'Resampling Filter',
          value: o.resample,
          choices: [
            { value: 'lanczos', label: 'Lanczos' },
            { value: 'bicubic', label: 'Bicubic' },
            { value: 'bilinear', label: 'Bilinear' },
            { value: 'nearest', label: 'Pixel' },
          ],
          onSelect: (v) => this.updateOptions({ resample: v }),
        })
      );
    }

    box.appendChild(
      this.buildSegmented({
        label: 'Print Density (DPI)',
        value: Number(o.dpi || 0),
        choices: [
          { value: 0, label: 'Auto' },
          { value: 72, label: '72' },
          { value: 150, label: '150' },
          { value: 300, label: '300' },
          { value: 600, label: '600' },
        ],
        onSelect: (v) => this.updateOptions({ dpi: v }),
      })
    );
  }

  renderToneParams() {
    const box = this.els.toneParamsContainer;
    box.innerHTML = '';
    const o = this.options;

    const activeEdits = [];
    if (o.rotate) activeEdits.push(`${o.rotate}°`);
    if (o.flipH) activeEdits.push('Flip H');
    if (o.flipV) activeEdits.push('Flip V');
    if (o.grayscale) activeEdits.push('B&W');
    if (o.autoContrast) activeEdits.push('Contrast');
    if (o.sharpen !== 'none') activeEdits.push(o.sharpen === 'crisp' ? 'Crisp' : 'Sharpen');
    this.els.toneSummaryBadge.textContent = activeEdits.length ? activeEdits.join(' · ') : 'Default';

    box.appendChild(
      this.buildSegmented({
        label: 'Rotate Clockwise',
        value: o.rotate,
        choices: [
          { value: 0, label: '0°' },
          { value: 90, label: '90°' },
          { value: 180, label: '180°' },
          { value: 270, label: '270°' },
        ],
        onSelect: (v) => this.updateOptions({ rotate: v }),
      })
    );

    const flipRow = el('div', 'chip-grid chip-grid-2');
    const flipHBtn = el('button', `chip-btn${o.flipH ? ' active' : ''}`, 'Flip Horizontal');
    flipHBtn.type = 'button';
    flipHBtn.addEventListener('click', () => this.updateOptions({ flipH: !o.flipH }));
    const flipVBtn = el('button', `chip-btn${o.flipV ? ' active' : ''}`, 'Flip Vertical');
    flipVBtn.type = 'button';
    flipVBtn.addEventListener('click', () => this.updateOptions({ flipV: !o.flipV }));
    flipRow.appendChild(flipHBtn);
    flipRow.appendChild(flipVBtn);
    box.appendChild(flipRow);

    box.appendChild(
      this.buildSegmented({
        label: 'Sharpening',
        value: o.sharpen,
        choices: [
          { value: 'none', label: 'Off' },
          { value: 'subtle', label: 'Subtle' },
          { value: 'crisp', label: 'Crisp' },
        ],
        onSelect: (v) => this.updateOptions({ sharpen: v }),
      })
    );

    box.appendChild(
      this.buildToggle({
        label: 'Black & White',
        sub: 'Convert image to clean monochrome',
        checked: o.grayscale,
        onToggle: (v) => this.updateOptions({ grayscale: v }),
      })
    );

    box.appendChild(
      this.buildToggle({
        label: 'Auto Contrast',
        sub: 'Balance dynamic range automatically',
        checked: o.autoContrast,
        onToggle: (v) => this.updateOptions({ autoContrast: v }),
      })
    );
  }

  renderWorkflowParams() {
    const box = this.els.workflowParamsContainer;
    box.innerHTML = '';
    const o = this.options;
    const w = this.workflow;

    const tags = [o.keepMetadata ? 'Keep EXIF' : 'Strip EXIF'];
    if (w.autoConvert) tags.push('Auto');
    if (w.slowTransferMode) tags.push('Paced');
    this.els.workflowSummaryBadge.textContent = tags.join(' · ');

    box.appendChild(
      this.buildToggle({
        label: 'Strip EXIF & GPS Metadata',
        sub: 'Removes camera & location info for privacy',
        checked: !o.keepMetadata,
        onToggle: (strip) => this.updateOptions({ keepMetadata: !strip }),
      })
    );

    box.appendChild(
      this.buildToggle({
        label: 'Auto-Convert on Upload',
        sub: 'Automatically convert each image once chunks finish',
        checked: w.autoConvert,
        onToggle: (v) => this.updateWorkflow({ autoConvert: v }),
      })
    );

    box.appendChild(
      this.buildToggle({
        label: 'Paced Chunk Transfer',
        sub: 'Gentle pacing to easily try Pause & Resume locally',
        checked: w.slowTransferMode,
        onToggle: (v) => this.updateWorkflow({ slowTransferMode: v }),
      })
    );

    const h = this.health || {};
    const backendLabel =
      h.storageBackend === 'cloudflare-r2'
        ? 'Cloudflare R2'
        : h.storageBackend === 'aws-s3'
        ? 'AWS S3'
        : 'Local Disk';
    const ttlMins = h.retentionMinutes || 60;
    const info = el(
      'p',
      'param-sub',
      `Storage: ${backendLabel} · Private signed session · Auto-deletes after ${ttlMins} min`
    );
    info.style.margin = '4px 0 0';
    box.appendChild(info);
  }

  renderRecipe() {
    const o = this.options;
    const fmt = this.config.formats.find((f) => f.id === o.format);
    const parts = [fmt ? fmt.label : o.format.toUpperCase()];

    if (o.format === 'webp') {
      parts.push(o.lossless ? 'Lossless' : `Quality ${o.quality}%`);
    } else if (['avif', 'heic', 'jpeg'].includes(o.format)) {
      parts.push(`Quality ${o.quality}%`);
    } else if (o.format === 'png') {
      parts.push(o.quantize ? `8-bit (${o.colors} colors)` : `Lossless L${o.compressionLevel}`);
    } else if (o.format === 'tiff') {
      parts.push(o.tiffCompression.replace('tiff_', '').toUpperCase());
    } else if (o.format === 'gif') {
      parts.push(`${o.colors} Colors`);
    } else if (o.format === 'bmp') {
      parts.push(`${o.bmpBitDepth}-bit`);
    } else if (o.format === 'ico') {
      parts.push(o.icoMultiSize ? `Multi ≤${o.icoSize}px` : `${o.icoSize}px`);
    } else if (o.format === 'pdf') {
      parts.push(`${o.pdfDpi} DPI`);
    }

    if (Number(o.targetSizeKb || 0) > 0 && ['webp', 'avif', 'heic', 'jpeg', 'png'].includes(o.format)) {
      parts.push(o.targetSizeKb >= 1024 ? '≤1 MB' : `≤${o.targetSizeKb} KB`);
    }

    if (o.format !== 'ico') {
      if (o.resizeMode === 'scale' && o.scalePercent !== 100) {
        parts.push(`${o.scalePercent}% Scale`);
      } else if (o.resizeMode === 'upscale') {
        parts.push(`${o.upscaleFactor || 2}× Upscale`);
      } else if (o.resizeMode === 'preset') {
        const p = this.config.resolutionPresets.find((r) => r.id === o.resolutionPreset);
        if (p) parts.push(p.label);
      } else {
        parts.push('Original Size');
      }
    }

    parts.push(o.keepMetadata ? 'Keep EXIF' : 'Strip EXIF');
    this.els.inspectorRecipe.textContent = parts.join(' · ');
  }
}
