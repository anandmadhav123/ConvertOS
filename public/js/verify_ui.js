/**
 * Shared Verification Certificate Renderer for ConvertOS / VisaPassportImage.
 * Renders the independent Requested-vs-Delivered proof card + soft advisories
 * using safe DOM node creation (zero innerHTML interpolation of dynamic strings).
 */

function el(tag, className, text) {
  const n = document.createElement(tag);
  if (className) n.className = className;
  if (text !== undefined) n.textContent = String(text);
  return n;
}

export function renderVerificationCertificate(container, v, { showDisclaimer = true, title = 'Verified Output Certificate', filenameBase = 'visapassportimage' } = {}) {
  if (!container) return;
  container.innerHTML = '';
  if (!v || !Array.isArray(v.checks)) return;

  const box = el('div', 'verify-cert-box');

  const head = el('div', 'verify-cert-head');
  const badge = el(
    'span',
    v.allPassed ? 'verify-badge-pass' : 'verify-badge-warn',
    v.allPassed ? `✓ ${title} · ID ${v.verificationId}` : `⚠ Check Mismatch · ID ${v.verificationId}`
  );
  head.appendChild(badge);

  const receiptBtn = el('button', 'verify-receipt-btn', 'Receipt .json');
  receiptBtn.type = 'button';
  receiptBtn.addEventListener('click', () => {
    const blob = new Blob([JSON.stringify(v, null, 2)], { type: 'application/json' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = `${filenameBase}-verified-${v.verificationId}.json`;
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 4000);
  });
  head.appendChild(receiptBtn);
  box.appendChild(head);

  const table = el('table', 'verify-table');
  const thead = el('thead');
  const hrow = el('tr');
  ['Parameter', 'Requested', 'Delivered (Measured)'].forEach((h) => hrow.appendChild(el('th', '', h)));
  thead.appendChild(hrow);
  table.appendChild(thead);

  const tbody = el('tbody');
  for (const c of v.checks) {
    const tr = el('tr');
    tr.appendChild(el('td', 'verify-col-param', c.label));
    tr.appendChild(el('td', 'verify-col-req', c.requested));
    const delTd = el('td', c.passed ? 'verify-col-ok' : 'verify-col-fail');
    delTd.textContent = `${c.passed ? '✓ ' : '✕ '}${c.delivered}`;
    tr.appendChild(delTd);
    tbody.appendChild(tr);
  }
  table.appendChild(tbody);
  box.appendChild(table);

  if (Array.isArray(v.advisories) && v.advisories.length > 0) {
    for (const tip of v.advisories) {
      const adv = el('div', 'verify-advisory');
      adv.appendChild(el('span', 'verify-adv-icon', 'i'));
      adv.appendChild(el('span', '', tip));
      box.appendChild(adv);
    }
  }

  if (showDisclaimer && v.disclaimer) {
    box.appendChild(el('div', 'verify-disclaimer', v.disclaimer));
  }

  container.appendChild(box);
}
