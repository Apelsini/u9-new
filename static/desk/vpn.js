(function () {
    'use strict';

    document.querySelectorAll('[data-copy-target]').forEach(function (button) {
        var label = button.querySelector('span');
        button.addEventListener('click', function () {
            var input = document.getElementById(button.getAttribute('data-copy-target'));
            if (!input) return;
            var done = function () {
                label.textContent = 'Copied';
                setTimeout(function () { label.textContent = 'Copy'; }, 1600);
            };
            if (navigator.clipboard && window.isSecureContext) {
                navigator.clipboard.writeText(input.value).then(done, function () {
                    input.select();
                });
            } else {
                input.select();
                if (document.execCommand('copy')) done();
            }
        });
    });
})();
