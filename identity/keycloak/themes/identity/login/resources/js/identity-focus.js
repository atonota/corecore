// Merkezi klavye odak kipi.
// The mode starts off. Only Tab and Shift+Tab turn it on. Pointer and touch turn it off.
// In identity.css the focus indicators depend on this state and on :focus-visible.
// This script does not move focus, does not call blur() and does not block any key.
(function () {
  var root = document.documentElement;
  root.setAttribute('data-at-js', '');

  document.addEventListener(
    'keydown',
    function (event) {
      if (event.key === 'Tab' && !event.ctrlKey && !event.metaKey) {
        root.setAttribute('data-at-focus', 'keyboard');
      }
    },
    true
  );

  function pointerMode() {
    root.removeAttribute('data-at-focus');
  }

  document.addEventListener('pointerdown', pointerMode, true);
  document.addEventListener('touchstart', pointerMode, { capture: true, passive: true });

  // Page-load mode (AJA-1293). A separate script adds the dark theme class. WebKit paints the page before that script runs.
  // If the transition runs on load, the colours stay faded for 200 ms. identity.css keeps the duration at zero until this marker arrives.
  // The marker arrives two frames after the "load" event. By then the dark theme colours are painted without a transition.
  // Later hover and focus transitions use the central duration token.
  function motionReady() {
    requestAnimationFrame(function () {
      requestAnimationFrame(function () {
        root.setAttribute('data-at-motion', '');
      });
    });
  }

  if (document.readyState === 'complete') {
    motionReady();
  } else {
    window.addEventListener('load', motionReady, { once: true });
  }
})();
