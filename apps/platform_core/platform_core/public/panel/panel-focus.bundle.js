const docRoot = document.documentElement;
docRoot.setAttribute('data-panel-js', '');
const DEFAULT_STARTUP_TIMEOUT_MS = 15000;

function clearPreservedFocus() {
  for (const marked of document.querySelectorAll('[data-focus-preserved]')) {
    marked.removeAttribute('data-focus-preserved');
  }
}

document.addEventListener(
  'keydown',
  (event) => {
    if (event.key === 'Tab' && !event.ctrlKey && !event.metaKey) {
      docRoot.setAttribute('data-keyboard-focus', '');
    }
  },
  true,
);

function usePointerFocus() {
  docRoot.removeAttribute('data-keyboard-focus');
  clearPreservedFocus();
}

document.addEventListener('pointerdown', usePointerFocus, { capture: true, passive: true });
document.addEventListener('touchstart', usePointerFocus, { capture: true, passive: true });

document.addEventListener('focusout', (event) => {
  if (document.hasFocus() && event.target instanceof Element) {
    event.target.removeAttribute('data-focus-preserved');
  }
});

window.addEventListener('focus', () => {
  if (!docRoot.hasAttribute('data-keyboard-focus')) return;
  const active = document.activeElement;
  if (active instanceof HTMLElement && active !== document.body) {
    active.setAttribute('data-focus-preserved', '');
  }
});

function preserveFocusOn(element) {
  if (!(element instanceof HTMLElement)) return;
  if (docRoot.hasAttribute('data-keyboard-focus')) {
    element.setAttribute('data-focus-preserved', '');
  }
  element.focus();
}

function initPanelStartup() {
  const startup = document.getElementById('panel-startup');
  if (!startup) return;

  const appRoot = document.getElementById('root');
  const loadingBox = startup.querySelector('[data-panel-loading]');
  const errorBox = startup.querySelector('[data-panel-error]');
  const recoveryBox = startup.querySelector('[data-panel-recovery]');
  const retryControl = document.getElementById('panel-retry');
  const actionsBox = startup.querySelector('[data-panel-actions]');

  let settled = false;
  let retrying = false;
  let startupTimer = null;
  let observer = null;

  function clearStartupTimer() {
    if (startupTimer !== null) {
      window.clearTimeout(startupTimer);
      startupTimer = null;
    }
  }

  function completeStartup() {
    if (settled) return;
    settled = true;
    clearStartupTimer();
    if (observer) {
      observer.disconnect();
      observer = null;
    }
    window.removeEventListener('error', onWindowError, true);
    window.removeEventListener('unhandledrejection', onUnhandledRejection);
    window.removeEventListener('pageshow', resetRetryState);
    window.removeEventListener('hashchange', syncRetryHash);
    document.removeEventListener('keydown', onEscapeKey);
    docRoot.setAttribute('data-panel-ready', '');
    startup.remove();
  }

  function showStartupError() {
    if (settled || retrying) return;
    clearStartupTimer();
    if (startup.getAttribute('data-panel-state') === 'error') return;
    const focusWasInLoading = Boolean(
      loadingBox && document.activeElement && loadingBox.contains(document.activeElement),
    );
    startup.setAttribute('data-panel-state', 'error');
    if (loadingBox) loadingBox.hidden = true;
    if (errorBox) errorBox.hidden = false;
    if (recoveryBox) recoveryBox.hidden = false;
    if (focusWasInLoading && retryControl) {
      preserveFocusOn(retryControl);
    }
  }

  function onWindowError(event) {
    if (settled) return;
    const sourceElement = event.target;
    if (sourceElement instanceof Element) {
      if (
        sourceElement.id === 'panel-entry' ||
        (sourceElement.tagName === 'SCRIPT' && sourceElement.getAttribute('type') === 'module')
      ) {
        showStartupError();
      }
      return;
    }
    if (typeof ErrorEvent !== 'undefined' && event instanceof ErrorEvent) {
      showStartupError();
    }
  }

  function onUnhandledRejection() {
    if (!settled) showStartupError();
  }

  function triggerRetry() {
    if (retrying) return;
    retrying = true;
    if (retryControl) retryControl.setAttribute('aria-disabled', 'true');
    if (startup.getAttribute('data-panel-state') === 'error' && loadingBox) {
      startup.setAttribute('data-panel-state', 'loading');
      if (errorBox) errorBox.hidden = true;
      loadingBox.hidden = false;
    }
    window.location.reload();
  }

  function resetRetryState() {
    if (!retrying) return;
    retrying = false;
    if (retryControl) retryControl.removeAttribute('aria-disabled');
    if (errorBox && recoveryBox && !recoveryBox.hidden) {
      startup.setAttribute('data-panel-state', 'error');
      if (loadingBox) loadingBox.hidden = true;
      errorBox.hidden = false;
    }
  }

  function syncRetryHash() {
    if (retryControl instanceof HTMLAnchorElement) {
      retryControl.href = window.location.pathname + window.location.search + window.location.hash;
    }
  }

  function onEscapeKey(event) {
    if (event.key === 'Escape') resetRetryState();
  }

  if (retryControl) {
    if (window.location.hash) {
      syncRetryHash();
    }
    window.addEventListener('hashchange', syncRetryHash);
    retryControl.addEventListener('click', (event) => {
      if (
        event.button !== 0 ||
        event.metaKey ||
        event.ctrlKey ||
        event.shiftKey ||
        event.altKey
      ) {
        return;
      }
      event.preventDefault();
      triggerRetry();
    });
    retryControl.addEventListener('keydown', (event) => {
      if (event.key === ' ' || event.key === 'Spacebar') {
        event.preventDefault();
        triggerRetry();
      }
    });
  }

  window.addEventListener('pageshow', resetRetryState);
  document.addEventListener('keydown', onEscapeKey);

  if (actionsBox) {
    actionsBox.addEventListener('keydown', (event) => {
      if (!docRoot.hasAttribute('data-keyboard-focus')) return;
      if (event.key !== 'ArrowRight' && event.key !== 'ArrowLeft') return;
      const controls = Array.from(actionsBox.querySelectorAll('a[href]')).filter(
        (control) => control instanceof HTMLElement && !control.hidden,
      );
      if (controls.length < 2) return;
      const currentIndex = controls.indexOf(document.activeElement);
      if (currentIndex < 0) return;
      event.preventDefault();
      const step = event.key === 'ArrowRight' ? 1 : -1;
      const nextIndex = (currentIndex + step + controls.length) % controls.length;
      preserveFocusOn(controls[nextIndex]);
    });
  }

  if (!appRoot) return;

  if (appRoot.childNodes.length > 0) {
    completeStartup();
    return;
  }

  if (typeof MutationObserver !== 'undefined') {
    observer = new MutationObserver(() => {
      if (appRoot.childNodes.length > 0) completeStartup();
    });
    observer.observe(appRoot, { childList: true });
  }

  if (startup.getAttribute('data-panel-state') !== 'loading') return;

  window.addEventListener('error', onWindowError, true);
  window.addEventListener('unhandledrejection', onUnhandledRejection);

  const configuredTimeout = Number(startup.getAttribute('data-timeout-ms'));
  const timeoutMs =
    Number.isFinite(configuredTimeout) && configuredTimeout > 0
      ? configuredTimeout
      : DEFAULT_STARTUP_TIMEOUT_MS;
  startupTimer = window.setTimeout(showStartupError, timeoutMs);

  function bindEntryScript() {
    if (settled) return;
    if (appRoot.childNodes.length > 0) {
      completeStartup();
      return;
    }
    const entryScript = document.getElementById('panel-entry');
    if (!entryScript) {
      showStartupError();
      return;
    }
    entryScript.addEventListener('error', showStartupError, { once: true });
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', bindEntryScript, { once: true });
  } else {
    bindEntryScript();
  }
}

initPanelStartup();
