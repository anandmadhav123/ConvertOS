// Initialize Google AdSense horizontal banner slot and auto-collapse when unfilled.
const adIns = document.querySelector('ins.adsbygoogle');
const adShell = adIns ? adIns.closest('.ad-slot-shell') : null;

if (adIns) {
  window.adsbygoogle = window.adsbygoogle || [];
  window.adsbygoogle.push({});

  if (adShell) {
    const syncAdState = () => {
      const status = adIns.getAttribute('data-ad-status');
      if (status === 'filled') {
        adShell.classList.add('ad-filled');
        adShell.classList.remove('ad-unfilled');
      } else if (status === 'unfilled') {
        adShell.classList.remove('ad-filled');
        adShell.classList.add('ad-unfilled');
      }
    };

    const obs = new MutationObserver(syncAdState);
    obs.observe(adIns, { attributes: true, attributeFilter: ['data-ad-status'] });
    syncAdState();

    // If AdSense script is blocked or does not fill within 5s, keep shell collapsed
    setTimeout(() => {
      if (adIns.getAttribute('data-ad-status') !== 'filled') {
        adShell.classList.add('ad-unfilled');
      }
    }, 5000);
  }
}
