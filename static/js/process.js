// Process page (templates/process_dataset.html): mixing, drying, calendering and
// what drives porosity, drawn on the dark canvas in the same style as the mixing
// page (same neon colours as graph.html). The rows are in #pdData (JSON).
// Chart.js is loaded by base.html.
(function () {
    // Blues carry the structure; amber is kept for the download button on the page.
    // Drying methods are told apart by shape and by label as well as colour.
    const BLUE = { main: '#4da3ff', soft: '#a9c8f0', slate: '#7d95bf' };
    const METHOD_COLOUR = { hot_plate: BLUE.main, floating_oven: BLUE.soft, vacuum_oven: BLUE.slate };
    const METHOD_SHAPE = { hot_plate: 'circle', floating_oven: 'triangle', vacuum_oven: 'rect' };
    const METHOD_NAME = { hot_plate: 'Hot plate', floating_oven: 'Floating oven', vacuum_oven: 'Vacuum oven' };
    const GRID = 'rgba(255,255,255,0.08)';
    const TICK = '#9aa6c7';

    // What each choice on the "What drives porosity" view means
    const FIELDS = {
        mix_energy_kj: 'Mixing energy (kJ)',
        mix_peak_power_w: 'Mixer peak power (W)',
        active_pct: 'Active material (%)',
        binder_pct: 'Binder (%)',
        drying_setpoint_c: 'Drying temperature (°C)',
        drying_duration_min: 'Drying time (min)',
        calender_gap_um: 'Calender gap (µm)',
        compression_ratio: 'Compression (before ÷ after)',
        coat_weight_gsm: 'Coat weight (g/m²)',
        porosity_pct: 'Porosity (%)',
        density_g_cm3: 'Electrode density (g/cm³)',
        mean_formation_capacity: 'Formation capacity',
    };
    const X_CHOICES = ['mix_energy_kj', 'mix_peak_power_w', 'active_pct', 'binder_pct', 'drying_setpoint_c',
        'drying_duration_min', 'calender_gap_um', 'compression_ratio', 'coat_weight_gsm'];
    const Y_CHOICES = ['porosity_pct', 'density_g_cm3', 'mean_formation_capacity'];

    const CAPTIONS = {
        mixing: 'Mixing energy of the slurry behind each coating (bars) and the mixer\'s peak power (line).',
        drying: 'Drying temperature (bars, method named under each coating) and time (line). A floating oven is set by web speed and zones, so it may have no single temperature.',
        calendering: 'Measured electrode thickness before and after calendering, with the roller gap that was set and the compression it gave.',
        porosity: 'Each point is one coating; the shape and colour show the drying method (circle hot plate, triangle floating oven, square vacuum oven). This shows what was recorded; it is not a fitted model.',
    };

    const rows = JSON.parse(document.getElementById('pdData').textContent);
    const oldestFirst = rows.slice().reverse();  // the page lists the newest coating first
    const charts = {};
    let view = 'mixing';

    Chart.defaults.color = TICK;
    Chart.defaults.font.family = "-apple-system, 'Segoe UI', Arial, sans-serif";

    function draw(id, config) {
        if (charts[id]) charts[id].destroy();
        charts[id] = new Chart(document.getElementById(id), config);
        return charts[id];
    }
    const axis = (title, extra) => ({
        title: { display: !!title, text: title, color: TICK },
        grid: { color: GRID }, ticks: { color: TICK }, border: { color: GRID }, ...(extra || {}),
    });
    const legend = { labels: { color: '#e8e8f0', usePointStyle: true, boxWidth: 8 } };
    const has = (r, key) => r[key] !== null && r[key] !== undefined;
    const label = r => r.coating_id;

    function showEmpty(message) {
        const box = document.getElementById('pdEmpty');
        box.textContent = message || '';
        box.hidden = !message;
    }

    function drawMixing() {
        const data = oldestFirst.filter(r => has(r, 'mix_energy_kj'));
        if (!data.length) return 'No coating has a linked mixing run with energy yet. Link a mix on the Mixing page.';
        draw('cMixing', {
            data: {
                labels: data.map(label),
                datasets: [
                    { type: 'bar', label: 'Mixing energy (kJ)', data: data.map(r => r.mix_energy_kj),
                      backgroundColor: BLUE.main, borderRadius: 6, order: 2, yAxisID: 'y' },
                    { type: 'line', label: 'Peak power (W)', data: data.map(r => r.mix_peak_power_w),
                      borderColor: BLUE.soft, backgroundColor: BLUE.soft, pointRadius: 4, borderWidth: 1.5, order: 1, yAxisID: 'y2' },
                ],
            },
            options: {
                responsive: true, maintainAspectRatio: false,
                scales: { x: axis(), y: axis('Energy (kJ)', { beginAtZero: true }),
                          y2: axis('Peak power (W)', { position: 'right', beginAtZero: true, grid: { drawOnChartArea: false } }) },
                plugins: { legend },
            },
        });
        return '';
    }

    function drawDrying() {
        const data = oldestFirst.filter(r => has(r, 'drying_method'));
        if (!data.length) return 'No drying recorded yet. Open a coating and add drying.';
        draw('cDrying', {
            data: {
                labels: data.map(r => [r.coating_id, METHOD_NAME[r.drying_method]]),
                datasets: [
                    { type: 'bar', label: 'Set temperature (°C)', data: data.map(r => r.drying_setpoint_c),
                      backgroundColor: BLUE.main, borderRadius: 6, order: 2, yAxisID: 'y' },
                    { type: 'line', label: 'Time (min)', data: data.map(r => r.drying_duration_min),
                      borderColor: BLUE.soft, backgroundColor: BLUE.soft, pointRadius: 4, borderWidth: 1.5, order: 1, yAxisID: 'y2' },
                ],
            },
            options: {
                responsive: true, maintainAspectRatio: false,
                scales: { x: axis(), y: axis('Temperature (°C)', { beginAtZero: true }),
                          y2: axis('Time (min)', { position: 'right', beginAtZero: true, grid: { drawOnChartArea: false } }) },
                plugins: { legend, tooltip: { callbacks: { afterBody: items => {
                    const r = data[items[0].dataIndex];
                    const lines = [METHOD_NAME[r.drying_method]];
                    if (has(r, 'drying_web_speed_m_min')) lines.push(r.drying_web_speed_m_min + ' m/min web speed');
                    return lines;
                } } } },
            },
        });
        return '';
    }

    function drawCalendering() {
        const data = oldestFirst.filter(r => has(r, 'thickness_after_um'));
        if (!data.length) return 'No calendering with measured thickness yet. Open a coating and add a pass.';
        draw('cCalendering', {
            data: {
                labels: data.map(label),
                datasets: [
                    { type: 'bar', label: 'Thickness before (µm)', data: data.map(r => r.thickness_before_um),
                      backgroundColor: BLUE.soft, borderRadius: 6, order: 3, yAxisID: 'y' },
                    { type: 'bar', label: 'Thickness after (µm)', data: data.map(r => r.thickness_after_um),
                      backgroundColor: BLUE.main, borderRadius: 6, order: 3, yAxisID: 'y' },
                    { type: 'line', label: 'Roller gap (µm)', data: data.map(r => r.calender_gap_um),
                      borderColor: '#ffffff', backgroundColor: '#ffffff', pointRadius: 4, borderWidth: 1.5, order: 1, yAxisID: 'y' },
                    { type: 'line', label: 'Compression (×)', data: data.map(r => r.compression_ratio),
                      borderColor: BLUE.slate, backgroundColor: BLUE.slate, borderDash: [5, 4], pointRadius: 3, borderWidth: 1.4, order: 2, yAxisID: 'y2' },
                ],
            },
            options: {
                responsive: true, maintainAspectRatio: false,
                scales: { x: axis(), y: axis('Thickness and gap (µm)', { beginAtZero: true }),
                          y2: axis('Compression (×)', { position: 'right', beginAtZero: true, grid: { drawOnChartArea: false } }) },
                plugins: { legend },
            },
        });
        return '';
    }

    function drawScatter() {
        const xKey = document.getElementById('pdX').value;
        const yKey = document.getElementById('pdY').value;
        const data = rows.filter(r => has(r, xKey) && has(r, yKey));
        if (data.length < 2) return 'Two or more coatings need both of these recorded to compare them.';
        const methods = [...new Set(data.map(r => r.drying_method || 'none'))];
        draw('cScatter', {
            type: 'scatter',
            data: { datasets: methods.map(m => ({
                label: METHOD_NAME[m] || 'Drying not recorded',
                data: data.filter(r => (r.drying_method || 'none') === m).map(r => ({ x: r[xKey], y: r[yKey], id: r.coating_id })),
                backgroundColor: METHOD_COLOUR[m] || '#9aa6c7', borderColor: METHOD_COLOUR[m] || '#9aa6c7', pointStyle: METHOD_SHAPE[m] || 'crossRot', pointRadius: 8, pointHoverRadius: 10,
            })) },
            options: {
                responsive: true, maintainAspectRatio: false,
                scales: { x: axis(FIELDS[xKey]), y: axis(FIELDS[yKey]) },
                plugins: { legend, tooltip: { callbacks: { label: item =>
                    `${item.raw.id}: ${item.raw.x} → ${item.raw.y}` } } },
            },
        });
        return '';
    }

    const DRAWERS = { mixing: drawMixing, drying: drawDrying, calendering: drawCalendering, porosity: drawScatter };

    function show(name) {
        view = name;
        document.querySelectorAll('.mx-tab').forEach(t => t.classList.toggle('active', t.dataset.view === name));
        document.querySelectorAll('.mx-view').forEach(v => { v.hidden = v.id !== 'view-' + name; });
        showEmpty(DRAWERS[name]());
        document.getElementById('pdCaption').textContent = CAPTIONS[name];
    }

    function fillSelect(id, keys, chosen) {
        const select = document.getElementById(id);
        keys.forEach(k => {
            const option = document.createElement('option');
            option.value = k; option.textContent = FIELDS[k];
            if (k === chosen) option.selected = true;
            select.appendChild(option);
        });
        select.addEventListener('change', () => show('porosity'));
    }

    fillSelect('pdX', X_CHOICES, 'mix_energy_kj');
    fillSelect('pdY', Y_CHOICES, 'porosity_pct');
    document.querySelectorAll('.mx-tab').forEach(t => t.addEventListener('click', () => show(t.dataset.view)));
    show(view);
})();
