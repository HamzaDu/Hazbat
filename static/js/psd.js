// PSD tab (templates/_psd.html): live previews while matching columns, the submit button
// that waits for both variability checks, and the frequency graphs (log size axis).
(function () {
    function readJson(id) {
        const el = document.getElementById(id);
        return el ? JSON.parse(el.textContent) : null;
    }

    // Step 2: show the first record's value for the chosen column
    const preview = readJson('psdPreview');
    if (preview) {
        document.querySelectorAll('select[data-psd-preview]').forEach(function (select) {
            select.addEventListener('change', function () {
                const out = document.getElementById(select.dataset.psdPreview);
                out.textContent = select.value === '' ? '—' : (preview[select.value] || '—');
            });
        });
    }

    // Step 3: submit only when both variability checks are ticked
    const submit = document.getElementById('psdSubmitButton');
    if (submit) {
        const boxes = Array.from(document.querySelectorAll('input[data-psd-check]'));
        const note = document.getElementById('psdMissing');
        const names = { iso13320: 'ISO 13320', usp429: 'USP <429>' };
        const update = function () {
            const missing = boxes.filter(function (b) { return !b.checked; })
                .map(function (b) { return names[b.name]; });
            submit.disabled = missing.length > 0;
            note.hidden = missing.length === 0;
            note.textContent = '⚠ Tick the ' + missing.join(' and ') + ' variability check' +
                (missing.length > 1 ? 's' : '') + ' to submit.';
        };
        boxes.forEach(function (b) { b.addEventListener('change', update); });
        update();
    }

    const QC_TEXT = {
        bimodal: 'Bimodal: the instrument reports a mode count of 2. Check the curve for a second peak (often agglomerates or a coarse tail) before using this lot.',
        multimodal: 'Multimodal: the instrument reports a mode count of 3 or more. Check dispersion and sonication before using this lot.',
    };

    function points(series) {
        // Trim the empty bins at either end so the curve fills the axis
        let first = series.freq.findIndex(function (f) { return f > 0; });
        let last = series.freq.length - 1;
        while (last > 0 && !(series.freq[last] > 0)) { last--; }
        if (first < 0) { first = 0; last = series.freq.length - 1; }
        first = Math.max(0, first - 2);
        last = Math.min(series.freq.length - 1, last + 2);
        const out = [];
        for (let i = first; i <= last; i++) { out.push({ x: series.sizes[i], y: series.freq[i] }); }
        return out;
    }

    function drawChart(canvas, series) {
        if (typeof Chart === 'undefined' || !canvas) { return null; }
        return new Chart(canvas, {
            type: 'line',
            data: { datasets: [{
                data: points(series), borderColor: '#2e5fa3', backgroundColor: 'rgba(46,95,163,0.08)',
                fill: true, pointRadius: 0, borderWidth: 2, tension: 0.3,
            }] },
            options: {
                maintainAspectRatio: false, animation: false,
                plugins: { legend: { display: false } },
                scales: {
                    x: { type: 'logarithmic', title: { display: true, text: 'Particle size (µm, log scale)' },
                         ticks: { autoSkip: false, maxRotation: 0,
                                 callback: function (v) { return [0.1, 1, 10, 100, 1000].includes(v) ? v : ''; } } },
                    y: { beginAtZero: true, title: { display: true, text: 'Volume density (%)' } },
                },
            },
        });
    }

    // Step 3 preview
    const fresh = readJson('psdNewSeries');
    if (fresh && fresh.new0) { drawChart(document.getElementById('psdPreviewChart'), fresh.new0); }

    // Sample log: click a row or run to plot it; the caret shows the runs
    const series = readJson('psdSeries');
    const canvas = document.getElementById('psdLogChart');
    if (!series || !canvas) { return; }
    let chart = null;
    const title = document.getElementById('psdGraphTitle');
    const note = document.getElementById('psdGraphNote');
    function plot(id) {
        const s = series[id];
        if (!s) { return; }
        if (chart) { chart.destroy(); }
        chart = drawChart(canvas, s);
        title.textContent = s.label;
        note.hidden = !QC_TEXT[s.qc];
        note.textContent = QC_TEXT[s.qc] || '';
        document.querySelectorAll('[data-psd-plot]').forEach(function (row) {
            row.classList.toggle('cur', row.dataset.psdPlot === String(id));
        });
    }
    document.querySelectorAll('[data-psd-plot]').forEach(function (row) {
        row.addEventListener('click', function (e) {
            if (e.target.closest('form, button')) { return; }
            plot(row.dataset.psdPlot);
        });
    });
    document.querySelectorAll('[data-psd-toggle]').forEach(function (button) {
        button.addEventListener('click', function () {
            const runs = document.querySelectorAll('[data-psd-run-of="' + button.dataset.psdToggle + '"]');
            const open = button.textContent === '▸';
            runs.forEach(function (r) { r.hidden = !open; });
            button.textContent = open ? '▾' : '▸';
        });
    });
    const firstRow = document.querySelector('.psd-row');
    if (firstRow) { plot(firstRow.dataset.psdPlot); }
})();
