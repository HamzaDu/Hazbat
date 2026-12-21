// BET / Porosity tab (templates/_bet.html): the isotherm, BET and Rouquerol plots, the DFT
// goodness of fit and the cumulative pore volume, from the JSON in #betChart.
(function () {
    const el = document.getElementById('betChart');
    if (!el) { return; }
    const d = JSON.parse(el.textContent);
    const blue = '#2e5fa3';
    const red = '#c62828';
    const navy = '#1b3a6b';

    // Shades an x range behind the points
    const shade = {
        id: 'betShade',
        beforeDatasetsDraw: function (chart) {
            const r = chart.options.plugins.betShade;
            if (!r || r.lo == null || r.hi == null) { return; }
            const x = chart.scales.x;
            const area = chart.chartArea;
            const left = Math.max(area.left, x.getPixelForValue(r.lo));
            const right = Math.min(area.right, x.getPixelForValue(r.hi));
            if (right <= left) { return; }
            chart.ctx.save();
            chart.ctx.fillStyle = r.colour;
            chart.ctx.fillRect(left, area.top, right - left, area.bottom - area.top);
            chart.ctx.restore();
        },
    };

    function xy(points) { return points.map(function (pt) { return { x: pt[0], y: pt[1] }; }); }
    function zip(a, b) { return a.map(function (v, i) { return [v, b[i]]; }); }
    function upTo(points, max) { return points.filter(function (pt) { return pt[0] > 0 && pt[0] <= max; }); }

    let poreMethod = (document.querySelector('input[name="pore_method"]:checked') || {}).value || 'd10_d90';
    const fitShade = { lo: d.fit_lo, hi: d.fit_hi, colour: 'rgba(46,95,163,0.12)' };

    function config(kind) {
        const q = 'Q (' + d.q_unit + ')';
        if (kind === 'iso') {
            return { x: [0, 1, 'Relative pressure p/p°'], y: q, legend: true, datasets: [
                { label: 'Adsorption', data: xy(d.ads), borderColor: blue, backgroundColor: blue,
                  showLine: true, pointRadius: 1.8, borderWidth: 1.5 },
                { label: 'Desorption', data: xy(d.des), borderColor: red, backgroundColor: '#fff',
                  showLine: true, pointRadius: 2, borderWidth: 1.1, borderDash: [4, 2] },
            ] };
        }
        if (kind === 'bet') {
            const pts = upTo(d.ads, 0.35).map(function (pt) { return [pt[0], pt[0] / (pt[1] * (1 - pt[0]))]; });
            const inFit = function (pt) { return d.fit_lo != null && pt[0] >= d.fit_lo - 1e-9 && pt[0] <= d.fit_hi + 1e-9; };
            const sets = [
                { label: 'Fitted', data: xy(pts.filter(inFit)), backgroundColor: blue, pointRadius: 2.8 },
                { label: 'Not fitted', data: xy(pts.filter(function (pt) { return !inFit(pt); })), backgroundColor: '#c5cde0', pointRadius: 2.4 },
            ];
            if (d.slope != null) {
                sets.push({ label: 'BET line', data: [0, 0.35].map(function (x) { return { x: x, y: d.intercept + d.slope * x }; }),
                            showLine: true, pointRadius: 0, borderColor: navy, borderDash: [5, 3], borderWidth: 1.1 });
            }
            return { x: [0, 0.35, 'Relative pressure p/p°'], y: '1/[Q(p°/p − 1)]', legend: true, shade: fitShade, datasets: sets };
        }
        if (kind === 'rouq') {
            const pts = upTo(d.ads, 0.4).map(function (pt) { return [pt[0], pt[1] * (1 - pt[0])]; });
            return { x: [0, 0.4, 'Relative pressure p/p°'], y: 'Q(1 − p/p°)', legend: false, shade: fitShade, zero: false, datasets: [
                { label: 'Q(1 − p/p°)', data: xy(pts), borderColor: '#9cb8e0', backgroundColor: blue,
                  showLine: true, pointRadius: 2.4, borderWidth: 1 },
            ] };
        }
        if (kind === 'gof') {
            return { x: [0, null, 'Relative pressure p/p°'], y: q, legend: true, zero: false, datasets: [
                { label: 'Experimental', data: xy(zip(d.dft_p, d.dft_exp)), backgroundColor: blue, pointRadius: 2.2 },
                { label: 'DFT model', data: xy(zip(d.dft_p, d.dft_fit)), borderColor: red, backgroundColor: red,
                  showLine: true, pointRadius: 0, borderWidth: 1.4 },
            ] };
        }
        const range = d.ranges[poreMethod] || [];
        return { x: [null, null, 'Pore width (Å)'], y: 'Pore volume (cm³/g)', legend: true,
                 shade: { lo: range[0], hi: range[1], colour: 'rgba(46,125,50,0.13)' }, datasets: [
            { label: 'Cumulative', data: xy(zip(d.width, d.cum)), borderColor: blue, backgroundColor: blue,
              showLine: true, stepped: 'before', pointRadius: 0, borderWidth: 2 },
            { label: 'Incremental', type: 'bar', data: xy(zip(d.width, d.inc)), backgroundColor: '#c5cde0',
              barThickness: 2 },
        ] };
    }

    const charts = {};
    function draw(canvas) {
        const kind = canvas.dataset.betChart;
        if (typeof Chart === 'undefined' || canvas.offsetParent === null) { return; }
        if (charts[kind]) { charts[kind].destroy(); }
        const c = config(kind);
        charts[kind] = new Chart(canvas, {
            type: 'scatter',
            data: { datasets: c.datasets },
            plugins: [shade],
            options: {
                maintainAspectRatio: false, animation: false,
                plugins: { legend: { display: c.legend, labels: { boxWidth: 8, font: { size: 10 } } }, betShade: c.shade || null },
                scales: {
                    x: { type: 'linear', min: c.x[0] == null ? undefined : c.x[0], max: c.x[1] == null ? undefined : c.x[1],
                         title: { display: true, text: c.x[2] } },
                    y: { beginAtZero: c.zero !== false, title: { display: true, text: c.y } },
                },
            },
        });
    }
    function drawAll() { document.querySelectorAll('[data-bet-chart]').forEach(draw); }

    // Porosity range: D10–D90 or min–max. On the stored result the choice is saved.
    document.querySelectorAll('input[name="pore_method"]').forEach(function (radio) {
        radio.addEventListener('change', function () {
            poreMethod = radio.value;
            document.querySelectorAll('input[name="pore_method"]').forEach(function (r) {
                r.parentElement.classList.toggle('on', r === radio);
            });
            const out = document.getElementById('betRange');
            if (out) { out.textContent = radio.dataset.range; }
            if (radio.getAttribute('form') === 'betMethod') {
                document.getElementById('betMethod').submit();
                return;
            }
            const pore = document.querySelector('[data-bet-chart="pore"]');
            if (pore) { draw(pore); }
        });
    });

    // Stored result: BET or porosity graphs
    const toggles = document.querySelectorAll('[data-bet-show]');
    function show(group) {
        document.querySelectorAll('[data-bet-group]').forEach(function (g) { g.hidden = g.dataset.betGroup !== group; });
        toggles.forEach(function (b) { b.classList.toggle('on', b.dataset.betShow === group); });
        drawAll();
    }
    toggles.forEach(function (b) { b.addEventListener('click', function () { show(b.dataset.betShow); }); });
    if (toggles.length) { show('bet'); } else { drawAll(); }
})();
