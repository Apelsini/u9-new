(function () {
  'use strict';

  document.addEventListener('submit', function (event) {
    var form = event.target;
    if (!form || !form.matches || !form.matches('form[data-confirm]')) return;
    if (!window.confirm(form.getAttribute('data-confirm'))) {
      event.preventDefault();
    }
  });

  var zone = document.getElementById('fileshare-dropzone');
  var form = document.getElementById('fileshare-form');
  if (!zone || !form) return;

  var input = document.getElementById('fileshare-files');
  var picked = document.getElementById('fileshare-picked');
  var submit = document.getElementById('fileshare-submit');
  var idleLabel = picked ? picked.textContent : '';

  function describe() {
    if (!picked) return;
    var files = input.files;
    if (!files || !files.length) {
      picked.textContent = idleLabel;
      return;
    }
    var names = [];
    for (var i = 0; i < files.length; i++) names.push(files[i].name);
    picked.textContent = files.length === 1
      ? 'Ready: ' + names[0]
      : 'Ready (' + files.length + ' files): ' + names.join(', ');
  }

  function send() {
    if (!input.files || !input.files.length) {
      if (picked) picked.textContent = 'Choose or drop a file first.';
      return;
    }
    if (submit) {
      submit.disabled = true;
      submit.textContent = 'Uploading…';
    }
    form.requestSubmit();
  }

  input.addEventListener('change', function () {
    describe();
    if (input.files && input.files.length) send();
  });

  ['dragenter', 'dragover'].forEach(function (name) {
    zone.addEventListener(name, function (event) {
      event.preventDefault();
      event.stopPropagation();
      zone.classList.add('is-dragover');
    });
  });

  ['dragleave', 'dragend'].forEach(function (name) {
    zone.addEventListener(name, function (event) {
      event.preventDefault();
      zone.classList.remove('is-dragover');
    });
  });

  zone.addEventListener('drop', function (event) {
    event.preventDefault();
    event.stopPropagation();
    zone.classList.remove('is-dragover');
    var dropped = event.dataTransfer && event.dataTransfer.files;
    if (!dropped || !dropped.length) return;
    try {
      input.files = dropped;
    } catch (error) {
      return;
    }
    describe();
    send();
  });

  form.addEventListener('submit', function (event) {
    if (!input.files || !input.files.length) {
      event.preventDefault();
      if (picked) picked.textContent = 'Choose or drop a file first.';
      return;
    }
    if (submit) {
      submit.disabled = true;
      submit.textContent = 'Uploading…';
    }
  });

  // Clicking the empty part of the zone opens the file picker too.
  zone.addEventListener('click', function (event) {
    if (event.target.closest('label, button, a, input')) return;
    input.click();
  });
})();
