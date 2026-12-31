(function () {
  'use strict';

  document.addEventListener('submit', function (event) {
    var form = event.target;
    if (form && form.matches && form.matches('form[data-confirm]') && !window.confirm(form.getAttribute('data-confirm'))) {
      event.preventDefault();
    }
  });

  var fileInput = document.getElementById('restore-file');
  var picked = document.getElementById('restore-picked');
  var dropzone = document.getElementById('restore-dropzone');
  if (fileInput && picked) {
    fileInput.addEventListener('change', function () {
      var file = fileInput.files && fileInput.files[0];
      picked.textContent = file ? file.name + ' (' + formatSize(file.size) + ')' : 'No file chosen yet.';
    });
  }
  if (dropzone && fileInput) {
    ['dragenter', 'dragover'].forEach(function (name) {
      dropzone.addEventListener(name, function (event) {
        event.preventDefault();
        dropzone.classList.add('is-dragover');
      });
    });
    ['dragleave', 'drop'].forEach(function (name) {
      dropzone.addEventListener(name, function (event) {
        event.preventDefault();
        dropzone.classList.remove('is-dragover');
      });
    });
    dropzone.addEventListener('drop', function (event) {
      if (event.dataTransfer && event.dataTransfer.files.length) {
        fileInput.files = event.dataTransfer.files;
        fileInput.dispatchEvent(new Event('change'));
      }
    });
  }

  var projectNode = document.getElementById('restore-project');
  if (!projectNode) return;

  var project = JSON.parse(projectNode.textContent);
  var defaults = JSON.parse(document.getElementById('restore-defaults').textContent);
  var form = document.getElementById('restore-controls');
  var previewBtn = document.getElementById('restore-preview-btn');
  var processBtn = document.getElementById('restore-process-btn');
  var statusText = document.getElementById('restore-status');
  var errorText = document.getElementById('restore-error');
  var progressWrap = document.getElementById('restore-progress');
  var progressBar = document.getElementById('restore-progress-bar');
  var progressLabel = document.getElementById('restore-progress-text');
  var beforeImg = document.getElementById('restore-before');
  var afterImg = document.getElementById('restore-after');
  var afterWrap = document.getElementById('restore-after-wrap');
  var afterTag = document.getElementById('restore-after-tag');
  var handle = document.getElementById('restore-handle');
  var range = document.getElementById('restore-range');
  var rangeLabel = document.getElementById('restore-range-label');
  var filesList = document.getElementById('restore-files');
  var fullNote = document.getElementById('restore-full-note');
  var csrfInput = document.querySelector('input[name="csrfmiddlewaretoken"]');
  var pollTimer = null;
  var shownAfterVersion = null;

  function formatSize(bytes) {
    if (bytes < 1024) return bytes + ' B';
    if (bytes < 1024 * 1024) return (bytes / 1024).toFixed(0) + ' KB';
    return (bytes / 1024 / 1024).toFixed(1) + ' MB';
  }

  function applySettings(settings) {
    var s = settings || defaults;
    form.elements.colorize_enabled.checked = !!s.colorize.enabled;
    form.elements.colorize_strength.value = s.colorize.strength;
    form.elements.denoise_enabled.checked = !!s.denoise.enabled;
    form.elements.denoise_strength.value = s.denoise.strength;
    form.elements.denoise_mode.value = s.denoise.mode;
    form.elements.upscale_enabled.checked = !!s.upscale.enabled;
    form.elements.upscale_scale.value = String(s.upscale.scale);
    form.elements.upscale_mode.value = s.upscale.mode;
    syncControls();
  }

  function readSettings() {
    var f = form.elements;
    return {
      colorize: { enabled: f.colorize_enabled.checked, strength: Number(f.colorize_strength.value) },
      denoise: { enabled: f.denoise_enabled.checked, strength: Number(f.denoise_strength.value), mode: f.denoise_mode.value },
      upscale: { enabled: f.upscale_enabled.checked, scale: Number(f.upscale_scale.value), mode: f.upscale_mode.value },
    };
  }

  function syncControls() {
    form.querySelectorAll('output[data-for]').forEach(function (output) {
      output.textContent = form.elements[output.getAttribute('data-for')].value + '%';
    });
    form.querySelectorAll('.restore-step').forEach(function (step) {
      var toggle = step.querySelector('legend input[type="checkbox"]');
      step.classList.toggle('is-off', !toggle.checked);
      step.querySelectorAll('.restore-slider input, .segmented input').forEach(function (input) {
        input.disabled = !toggle.checked;
      });
    });
  }

  function fileByKind(kind) {
    for (var i = 0; i < project.files.length; i += 1) {
      if (project.files[i].kind === kind) return project.files[i];
    }
    return null;
  }

  function setCompare(value) {
    afterWrap.style.clipPath = 'inset(0 0 0 ' + value + '%)';
    handle.style.left = value + '%';
  }

  function renderImages() {
    var thumb = fileByKind('thumb');
    if (thumb && beforeImg.getAttribute('src') !== thumb.url) beforeImg.src = thumb.url;
    var restored = fileByKind('thumb_restored');
    var hasAfter = !!restored;
    afterWrap.hidden = !hasAfter;
    afterTag.hidden = !hasAfter;
    handle.hidden = !hasAfter;
    rangeLabel.hidden = !hasAfter;
    if (hasAfter && shownAfterVersion !== restored.url) {
      shownAfterVersion = restored.url;
      afterImg.src = restored.url;
      setCompare(range.value);
    }
  }

  function renderFiles() {
    filesList.textContent = '';
    project.files.forEach(function (file) {
      var item = document.createElement('li');
      item.className = 'torrent-file';
      var info = document.createElement('div');
      info.className = 'torrent-file__info';
      var name = document.createElement('span');
      name.className = 'torrent-file__name';
      name.textContent = file.label;
      name.title = file.name;
      var size = document.createElement('span');
      size.className = 'torrent-file__size';
      size.textContent = formatSize(file.size);
      info.append(name, size);
      var actions = document.createElement('div');
      actions.className = 'torrent-file__actions';
      var open = document.createElement('a');
      open.className = 'btn btn--sm btn--ghost';
      open.href = file.url;
      open.target = '_blank';
      open.rel = 'noopener';
      open.textContent = 'Open';
      open.setAttribute('aria-label', 'Open ' + file.label);
      var download = document.createElement('a');
      download.className = 'btn btn--sm btn--red';
      download.href = file.download_url;
      download.setAttribute('download', file.name);
      download.textContent = 'Download';
      download.setAttribute('aria-label', 'Download ' + file.label);
      actions.append(open, download);
      item.append(info, actions);
      filesList.append(item);
    });
    var full = project.full;
    if (full.status === 'done' && project.full_width) {
      fullNote.textContent = 'Restored photo: ' + project.full_width + '×' + project.full_height + ' px.' + (full.notes ? ' ' + full.notes : '');
    } else if (full.status === 'failed') {
      fullNote.textContent = 'Full-size processing failed: ' + full.error;
    } else if (full.busy) {
      fullNote.textContent = 'The full-size photo is being processed. It appears here when ready.';
    } else {
      fullNote.textContent = 'Press "Process full size" to create the restored photo.';
    }
  }

  function activeJob() {
    if (project.full.busy) return { label: 'Full-size photo', job: project.full };
    if (project.preview.busy) return { label: 'Preview', job: project.preview };
    return null;
  }

  function renderStatus() {
    var active = activeJob();
    previewBtn.disabled = !!active;
    processBtn.disabled = !!active;
    if (active) {
      var percent = Math.round(active.job.progress);
      progressWrap.hidden = false;
      progressBar.value = percent;
      progressLabel.textContent = percent + '%';
      statusText.textContent = active.label + ': ' + active.job.status_text.toLowerCase() + '…';
      return;
    }
    progressWrap.hidden = true;
    var preview = project.preview;
    if (preview.status === 'failed') {
      statusText.textContent = 'Preview failed: ' + preview.error;
    } else if (preview.status === 'done') {
      statusText.textContent = 'Drag the slider to compare. Press "Process full size" if you like the result.' + (preview.notes ? ' ' + preview.notes : '');
    } else {
      statusText.textContent = 'Choose settings and press Preview.';
    }
  }

  function render() {
    renderImages();
    renderFiles();
    renderStatus();
    schedulePoll();
  }

  function schedulePoll() {
    window.clearTimeout(pollTimer);
    if (activeJob()) pollTimer = window.setTimeout(poll, 1500);
  }

  function poll() {
    fetch(project.status_url, { headers: { Accept: 'application/json' }, credentials: 'same-origin' })
      .then(function (response) {
        if (!response.ok) throw new Error('status ' + response.status);
        return response.json();
      })
      .then(function (data) {
        project = data;
        render();
      })
      .catch(function () {
        pollTimer = window.setTimeout(poll, 5000);
      });
  }

  function run(url) {
    errorText.textContent = '';
    previewBtn.disabled = true;
    processBtn.disabled = true;
    fetch(url, {
      method: 'POST',
      credentials: 'same-origin',
      headers: {
        'Content-Type': 'application/json',
        Accept: 'application/json',
        'X-CSRFToken': csrfInput ? csrfInput.value : '',
      },
      body: JSON.stringify({ settings: readSettings() }),
    })
      .then(function (response) {
        return response.json().then(function (data) {
          if (!response.ok) throw new Error(data.error || 'Request failed.');
          return data;
        });
      })
      .then(function (data) {
        project = data;
        render();
      })
      .catch(function (error) {
        errorText.textContent = error.message;
        renderStatus();
      });
  }

  form.addEventListener('input', syncControls);
  form.addEventListener('change', syncControls);
  form.addEventListener('submit', function (event) { event.preventDefault(); });
  previewBtn.addEventListener('click', function () { run(project.preview_url); });
  processBtn.addEventListener('click', function () { run(project.process_url); });
  range.addEventListener('input', function () { setCompare(range.value); });

  applySettings(project.full.settings || project.preview.settings || defaults);
  render();
})();
