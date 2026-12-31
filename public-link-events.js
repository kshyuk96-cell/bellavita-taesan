// Include only in the successful public customer HTML response.
(() => {
  const match = location.pathname.match(/^\/(?:erp\/)?i\/([a-f0-9]{32})\/(93500|99000)\.html$/);
  if (location.hash === '#erp-staff-preview' || !match || window.top !== window || navigator.webdriver ||
      /bot|crawler|spider|preview|kakaotalk-scrap/i.test(navigator.userAgent)) return;
  const [, id, price] = match;
  const checkoutId = document.currentScript?.dataset.checkoutId;
  const path = '/i/' + id + '/' + price;
  function emit(kind) {
    try {
      const key = 'invitation-event:' + path + ':' + kind;
      let nonce = sessionStorage.getItem(key);
      if (!nonce) {
        nonce = crypto.randomUUID().replaceAll('-', '');
        sessionStorage.setItem(key, nonce);
      }
      navigator.sendBeacon('/erp/invitation-events', new URLSearchParams({id, price, kind, nonce}));
    } catch {}
  }
  const onVisible = () => {
    if (document.visibilityState === 'visible') {
      emit('visit');
      document.removeEventListener('visibilitychange', onVisible);
    }
  };
  if (document.visibilityState === 'visible') onVisible();
  else document.addEventListener('visibilitychange', onVisible);
  document.addEventListener('click', event => {
    const link = event.target.closest?.('a[href]');
    if (!event.isTrusted || !link || document.visibilityState !== 'visible') return;
    const url = new URL(link.href);
    const oldPublic = 'https://bellavita-taesan-test.onrender.com';
    const orderPublic = 'https://order.bellavita.kr';
    const officialAlias = [oldPublic,orderPublic].includes(location.origin) && [oldPublic,orderPublic].includes(url.origin);
    if ((url.origin === location.origin || officialAlias) && checkoutId && url.pathname === '/i/' + checkoutId + '/' + price + '/order') emit('click');
  }, true);
})();
