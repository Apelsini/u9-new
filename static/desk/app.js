(function () {
  'use strict';

  // Gear menu closes on outside click or Escape.
  var gearMenu = document.querySelector('.gear-menu');
  if (gearMenu) {
    document.addEventListener('click', function (event) {
      if (gearMenu.open && !gearMenu.contains(event.target)) {
        gearMenu.open = false;
      }
    });
    document.addEventListener('keydown', function (event) {
      if (event.key === 'Escape' && gearMenu.open) {
        gearMenu.open = false;
        var summary = gearMenu.querySelector('summary');
        if (summary) summary.focus();
      }
    });
  }

  // Copy-to-clipboard buttons: <button data-copy="text">.
  document.addEventListener('click', function (event) {
    var button = event.target.closest('[data-copy]');
    if (!button || !navigator.clipboard) return;
    var text = button.getAttribute('data-copy');
    navigator.clipboard.writeText(text).then(function () {
      button.classList.add('is-copied');
      var label = button.getAttribute('aria-label') || 'Copy';
      button.setAttribute('aria-label', 'Copied');
      window.setTimeout(function () {
        button.classList.remove('is-copied');
        button.setAttribute('aria-label', label);
      }, 1600);
    }).catch(function () {
      // Clipboard blocked (for example an insecure preview origin): leave the button as is.
    });
  });
})();
