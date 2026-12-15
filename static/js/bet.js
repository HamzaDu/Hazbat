// BET tab (templates/_bet.html): the isotherm, BET and Rouquerol plots of the step 3 preview
// and of the sample log, with the fit range shaded.
(function () {
    function readJson(id) {
        const el = document.getElementById(id);
        return el ? JSON.parse(el.textContent) : null;
    }

    // Shades the fit range (green) and the instrument's range (red) behind the points
    const rangeShade = {
        id: 'betRange',
        beforeDatasetsDraw: function (chart) {
            const ranges = chart.options.plugins.betRange || [];
            const x = chart.scales.x;
            const area = chart.chartArea;
            const ctx = chart.ctx;
            ranges.forEach(function (r) {
                if (r.lo == null || r.hi == null) { return; }
                const left = Math.max(area.left, x.getPixelForValue(r.lo));
                const right = Math.min(area.right, x.getPixelForValue(r.hi));
                if (right <= left) { return; }
                ctx.save();
                ctx.fillStyle = r.colour;
                ctx.fillRect(left, area.top, right - left, area.bottom - area.top);
                ctx.restore();
            });
        },
    };

    function ranges(s) {
        const red = 'rgba(198,40,40,0.09)';
        const out = [];
        if (s.valid_lo != null) {
            // Step 3 preview: the instrument's range and the valid range
            out.push({ lo: s.inst_lo, hi: s.inst_hi, colour: red });
            out.push({ lo: s.valid_lo, hi: s.valid_hi, colour: 'rgba(46,125,50,0.14)' });
            return out;
        }
        if (s.inst_lo != null && (s.inst_lo !== s.lo || s.inst_hi !== s.hi)) {
            out.push({ lo: s.inst_lo, hi: s.inst_hi, colour: red });
        }
        out.push({ lo: s.lo, hi: s.hi, colour: 'rgba(46,95,163,0.14)' });
        return out;
    }

    function pick(points, lo, hi) {
        return points.filter(function (pt) { return pt[0] >= lo && pt[0] <= hi; });
    }

    function views(s) {
        const blue = '#2e5fa3';
        return {
            iso: {
                datasets: [
                    { label: 'Adsorption', data: s.ads.map(function (pt) { return { x: pt[0], y: pt[1] }; }),
                      borderColor: blue, backgroundColor: blue, showLine: true, pointRadius: 2, borderWidth: 1.5 },
                    { label: 'Desorption', data: s.des.map(function (pt) { return { x: pt[0], y: pt[1] }; }),
                      borderColor: '#c62828', backgroundColor: '#fff', showLine: true, pointRadius: 2.5,
                      borderWidth: 1.2, borderDash: [4, 2] },
                ],
                x: [0, 1, 'Relative pressure p/p°'], y: 'Q (cm³/g STP)', legend: true, shade: false,
            },
            bet: {
                datasets: [
                    { label: 'Points', data: pick(s.ads, 0.004, 0.35).map(function (pt) {
                        return { x: pt[0], y: pt[0] / (pt[1] * (1 - pt[0])) }; }),
                      backgroundColor: blue, pointRadius: 2.5 },
                    { label: 'Fit', data: s.slope == null ? [] : [0, 0.35].map(function (x) {
                        return { x: x, y: s.intercept + s.slope * x }; }),
                      showLine: true, pointRadius: 0, borderColor: '#1b3a6b', borderDash: [5, 3], borderWidth: 1.2 },
                ],
                x: [0, 0.35, 'Relative pressure p/p°'], y: '1/[Q(p°/p − 1)]', legend: false, shade: true,
            },
            rouq: {
                datasets: [
                    { label: 'Q(1−p/p°)', data: pick(s.ads, 0, 0.4).map(function (pt) {
                        return { x: pt[0], y: pt[1] * (1 - pt[0]) }; }),
                      borderColor: '#9cb8e0', backgroundColor: blue, showLine: true, pointRadius: 2.5, borderWidth: 1 },
                ],
                x: [0, 0.4, 'Relative pressure p/p°'], y: 'Q(1−p/p°)', legend: false, shade: true,
            },
        };
    }

    function draw(canvas, s, view) {
        if (typeof Chart === 'undefined' || !canvas) { return null; }
        const v = views(s)[view];
        return new Chart(canvas, {
            type: 'scatter',
            data: { datasets: v.datasets },
            plugins: [rangeShade],
            options: {
                maintainAspectRatio: false, animation: false,
                plugins: { legend: { display: v.legend, labels: { boxWidth: 10 } }, betRange: v.shade ? ranges(s) : [] },
                scales: {
                    x: { type: 'linear', min: v.x[0], max: v.x[1], title: { display: true, text: v.x[2] } },
                    y: { beginAtZero: view !== 'rouq', title: { display: true, text: v.y } },
                },
            },
        });
    }

    // Step 3 preview
    const fresh = readJson('betNewSeries');
    if (fresh) {
        draw(document.getElementById('betPreviewRouq'), fresh, 'rouq');
        draw(document.getElementById('betPreviewIso'), fresh, 'iso');
    }

    // Sample log: click a row to plot it; the buttons switch the plot
    const series = readJson('betSeries');
    const canvas = document.getElementById('betLogChart');
    if (!series || !canvas) { return; }
    let chart = null;
    let current = null;
    let view = 'iso';
    const title = document.getElementById('betGraphTitle');
    function plot(id) {
        const s = series[id];
        if (!s) { return; }
        current = id;
        if (chart) { chart.destroy(); }
        chart = draw(canvas, s, view);
        title.textContent = s.label;
        document.querySelectorAll('[data-bet-plot]').forEach(function (row) {
            row.classList.toggle('cur', row.dataset.betPlot === String(id));
        });
    }
    document.querySelectorAll('[data-bet-plot]').forEach(function (row) {
        row.addEventListener('click', function (e) {
            if (e.target.closest('form, button')) { return; }
            plot(row.dataset.betPlot);
        });
    });
    document.querySelectorAll('[data-bet-view]').forEach(function (button) {
        button.addEventListener('click', function () {
            view = button.dataset.betView;
            document.querySelectorAll('[data-bet-view]').forEach(function (b) { b.classList.toggle('on', b === button); });
            plot(current);
        });
    });
    document.querySelectorAll('[data-bet-toggle]').forEach(function (button) {
        button.addEventListener('click', function () {
            const rows = document.querySelectorAll('[data-bet-row-of="' + button.dataset.betToggle + '"]');
            const open = button.textContent === '▸';
            rows.forEach(function (r) { r.hidden = !open; });
            button.textContent = open ? '▾' : '▸';
        });
    });
    const firstRow = document.querySelector('[data-bet-plot]');
    if (firstRow) { plot(firstRow.dataset.betPlot); }
})();
