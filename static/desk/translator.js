(function () {
    'use strict';

    var app = document.getElementById('translator-app');
    if (!app) return;

    var LANG = { en: 'English', ru: 'Russian' };
    var csrf = app.querySelector('input[name="csrfmiddlewaretoken"]').value;

    function post(url, body, json) {
        var headers = { 'X-CSRFToken': csrf, 'X-Requested-With': 'fetch' };
        if (json) headers['Content-Type'] = 'application/json';
        return fetch(url, { method: 'POST', headers: headers, body: body, credentials: 'same-origin' })
            .then(function (response) {
                return response.json().catch(function () { return {}; }).then(function (data) {
                    if (!response.ok) throw new Error(data.error || 'The server did not answer (' + response.status + ').');
                    return data;
                });
            });
    }

    /* Tabs */
    var tabs = Array.prototype.slice.call(app.querySelectorAll('[role="tab"]'));
    function selectTab(tab, focus) {
        tabs.forEach(function (other) {
            var active = other === tab;
            other.setAttribute('aria-selected', active ? 'true' : 'false');
            other.tabIndex = active ? 0 : -1;
            document.getElementById(other.getAttribute('aria-controls')).hidden = !active;
        });
        if (focus) tab.focus();
        var url = new URL(window.location.href);
        url.searchParams.set('tab', tab.id.replace('tr-tab-', ''));
        history.replaceState(null, '', url);
    }
    tabs.forEach(function (tab, index) {
        tab.addEventListener('click', function () { selectTab(tab, false); });
        tab.addEventListener('keydown', function (event) {
            if (event.key !== 'ArrowRight' && event.key !== 'ArrowLeft') return;
            event.preventDefault();
            var step = event.key === 'ArrowRight' ? 1 : -1;
            selectTab(tabs[(index + step + tabs.length) % tabs.length], true);
        });
    });

    /* Text tab: translate after each finished word, on paste and after a short pause */
    var input = document.getElementById('tr-input');
    var output = document.getElementById('tr-output');
    var targetSelect = document.getElementById('tr-text-target');
    var state = document.getElementById('tr-state');
    var count = document.getElementById('tr-count');
    var copyButton = document.getElementById('tr-copy');
    var sourceLabel = document.getElementById('tr-source-label');
    var targetLabel = document.getElementById('tr-target-label');
    var WORD_END = /[\s.,;:!?\)\]»"'…—-]$/;
    var pauseTimer = null;
    var requestId = 0;
    var lastSent = null;

    function translateNow() {
        clearTimeout(pauseTimer);
        var text = input.value;
        var key = targetSelect.value + '\u0000' + text;
        if (key === lastSent) return;
        lastSent = key;
        var id = ++requestId;
        if (!text.trim()) {
            output.value = '';
            copyButton.disabled = true;
            sourceLabel.textContent = 'Auto-detect';
            targetLabel.textContent = '\u2014';
            state.textContent = '';
            return;
        }
        state.textContent = 'Translating\u2026';
        post(app.dataset.textUrl, JSON.stringify({ text: text, target: targetSelect.value }), true)
            .then(function (data) {
                if (id !== requestId) return;
                output.value = data.translation || '';
                copyButton.disabled = !output.value;
                sourceLabel.textContent = data.source ? LANG[data.source] : 'Unknown language';
                targetLabel.textContent = data.target ? LANG[data.target] : '\u2014';
                state.textContent = data.source ? '' : 'Write a few words in English or Russian.';
            })
            .catch(function (error) {
                if (id !== requestId) return;
                lastSent = null;
                state.textContent = error.message;
            });
    }

    input.addEventListener('input', function (event) {
        count.textContent = input.value.length;
        clearTimeout(pauseTimer);
        var pasted = event.inputType === 'insertFromPaste' || event.inputType === 'insertFromDrop';
        var removed = event.inputType && event.inputType.indexOf('delete') === 0;
        if (pasted || WORD_END.test(input.value)) {
            translateNow();
        } else {
            pauseTimer = setTimeout(translateNow, removed ? 500 : 900);
        }
    });
    targetSelect.addEventListener('change', function () { lastSent = null; translateNow(); });
    copyButton.addEventListener('click', function () {
        navigator.clipboard.writeText(output.value).then(function () {
            copyButton.textContent = 'Copied';
            setTimeout(function () { copyButton.textContent = 'Copy'; }, 1500);
        });
    });

    /* Documents tab */
    var form = document.getElementById('tr-upload');
    var fileInput = document.getElementById('tr-file');
    var dropzone = document.getElementById('tr-dropzone');
    var picked = document.getElementById('tr-picked');
    var submit = document.getElementById('tr-submit');
    var uploadState = document.getElementById('tr-upload-state');
    var list = document.getElementById('tr-jobs');
    var empty = document.getElementById('tr-jobs-empty');
    var jobs = JSON.parse(document.getElementById('tr-jobs-data').textContent);
    var pollTimer = null;

    function showPicked() {
        var file = fileInput.files[0];
        picked.textContent = file ? file.name + ' \u00b7 ' + (file.size / 1048576).toFixed(1) + ' MB' : 'No file chosen yet.';
    }
    fileInput.addEventListener('change', showPicked);
    ['dragenter', 'dragover'].forEach(function (name) {
        dropzone.addEventListener(name, function (event) { event.preventDefault(); dropzone.classList.add('is-dragover'); });
    });
    ['dragleave', 'drop'].forEach(function (name) {
        dropzone.addEventListener(name, function (event) { event.preventDefault(); dropzone.classList.remove('is-dragover'); });
    });
    dropzone.addEventListener('drop', function (event) {
        if (!event.dataTransfer.files.length) return;
        fileInput.files = event.dataTransfer.files;
        showPicked();
    });

    form.addEventListener('submit', function (event) {
        event.preventDefault();
        var file = fileInput.files[0];
        if (!file) { picked.textContent = 'Choose a document first.'; return; }
        if (file.size > Number(app.dataset.maxUpload) * 1048576) {
            uploadState.textContent = 'The file is larger than ' + app.dataset.maxUpload + ' MB.';
            return;
        }
        submit.disabled = true;
        uploadState.textContent = 'Uploading ' + file.name + '\u2026';
        post(app.dataset.uploadUrl, new FormData(form), false)
            .then(function (data) {
                jobs.unshift(data.job);
                render();
                form.reset();
                showPicked();
                uploadState.textContent = data.job.name + ' is queued for translation.';
                schedulePoll();
            })
            .catch(function (error) { uploadState.textContent = error.message; })
            .then(function () { submit.disabled = false; });
    });

    function el(tag, className, text) {
        var node = document.createElement(tag);
        if (className) node.className = className;
        if (text) node.textContent = text;
        return node;
    }

    function render() {
        list.textContent = '';
        empty.hidden = jobs.length > 0;
        jobs.forEach(function (job) {
            var item = el('li', 'tr-job tr-job--' + job.status);
            var head = el('div', 'tr-job__head');
            head.appendChild(el('strong', 'tr-job__name', job.name));
            head.appendChild(el('span', 'chip', '\u2192 ' + job.target_name));
            item.appendChild(head);

            if (job.status === 'queued' || job.status === 'running') {
                var bar = el('div', 'progress progress--blue');
                bar.setAttribute('role', 'progressbar');
                bar.setAttribute('aria-valuemin', '0');
                bar.setAttribute('aria-valuemax', '100');
                bar.setAttribute('aria-valuenow', String(job.progress));
                bar.setAttribute('aria-label', 'Translation of ' + job.name);
                var fill = el('span');
                fill.style.width = job.progress + '%';
                bar.appendChild(fill);
                item.appendChild(bar);
                item.appendChild(el('p', 'hint', job.status === 'queued' ? 'Waiting in the queue' : 'Translating \u00b7 ' + Math.round(job.progress) + '%'));
            } else if (job.status === 'failed') {
                item.appendChild(el('p', 'tr-job__error', job.error || 'The translation failed.'));
            } else if (job.status === 'done') {
                var meta = el('p', 'tr-job__meta');
                if (job.short_path) {
                    var link = el('a', 'tr-job__link', window.location.origin + job.short_path);
                    link.href = job.short_path;
                    meta.appendChild(link);
                }
                meta.appendChild(el('span', 'hint', job.auto_delete ? 'Deleted on ' + job.expires : 'Kept until you delete it'));
                item.appendChild(meta);
            }

            var actions = el('div', 'tr-job__actions');
            if (job.status === 'done' && job.short_path) {
                var download = el('a', 'btn btn--sm', 'Download ' + job.result_name.split('.').pop().toUpperCase());
                download.href = job.short_path;
                actions.appendChild(download);
                var manage = el('a', 'btn btn--sm btn--ghost', 'Auto-delete in Fileshare');
                manage.href = app.dataset.fileshareUrl;
                actions.appendChild(manage);
            }
            var remove = el('button', 'btn btn--sm btn--ghost', job.status === 'running' ? 'Cancel' : 'Remove');
            remove.type = 'button';
            remove.addEventListener('click', function () {
                var question = job.status === 'done'
                    ? 'Remove this entry? The translated file stays in Fileshare.'
                    : 'Remove ' + job.name + ' from the translator?';
                if (!window.confirm(question)) return;
                remove.disabled = true;
                post(app.dataset.deleteUrl.replace('/0/', '/' + job.id + '/'), null, false)
                    .then(function () {
                        jobs = jobs.filter(function (other) { return other.id !== job.id; });
                        render();
                    })
                    .catch(function (error) { remove.disabled = false; window.alert(error.message); });
            });
            actions.appendChild(remove);
            item.appendChild(actions);
            list.appendChild(item);
        });
    }

    function busy() {
        return jobs.some(function (job) { return job.status === 'queued' || job.status === 'running'; });
    }

    function schedulePoll() {
        clearTimeout(pollTimer);
        if (!busy()) return;
        pollTimer = setTimeout(function () {
            fetch(app.dataset.statusUrl, { credentials: 'same-origin' })
                .then(function (response) { return response.json(); })
                .then(function (data) {
                    if (data.jobs) { jobs = data.jobs; render(); }
                })
                .catch(function () {})
                .then(schedulePoll);
        }, document.hidden ? 8000 : 2000);
    }

    render();
    schedulePoll();

    /* Website tab: show the shareable link to the translated page as the form changes */
    var siteForm = document.getElementById('tr-site');
    var siteUrl = document.getElementById('tr-site-url');
    var siteLinkRow = document.getElementById('tr-site-link-row');
    var siteLink = document.getElementById('tr-site-link');
    var siteCopy = document.getElementById('tr-site-copy');

    function updateSiteLink() {
        var address = siteUrl.value.trim();
        siteLinkRow.hidden = !address;
        if (!address) return;
        if (!/^[a-z][a-z0-9+.-]*:\/\//i.test(address)) address = 'https://' + address.replace(/^\/+/, '');
        var params = new URLSearchParams();
        params.set('url', address);
        params.set('tl', siteForm.querySelector('input[name="tl"]:checked').value);
        if (document.getElementById('tr-site-panel').checked) params.set('panel', '1');
        siteLink.value = window.location.origin + siteForm.getAttribute('action') + '?' + params.toString();
    }
    siteForm.addEventListener('input', updateSiteLink);
    siteForm.addEventListener('change', updateSiteLink);
    siteForm.addEventListener('submit', function (event) {
        if (!siteUrl.value.trim()) return;
        event.preventDefault();
        updateSiteLink();
        window.open(siteLink.value, '_blank', 'noopener');
    });
    siteCopy.addEventListener('click', function () {
        navigator.clipboard.writeText(siteLink.value).then(function () {
            siteCopy.textContent = 'Copied';
            setTimeout(function () { siteCopy.textContent = 'Copy'; }, 1500);
        });
    });
    updateSiteLink();
})();
