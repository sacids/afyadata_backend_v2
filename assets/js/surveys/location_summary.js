document.addEventListener('alpine:init', () => {
    Alpine.data('locationSummary', () => ({
        measure: 'percentage', loading: true, error: '', legend: [], selectedId: '',
        summary: {rows: [], counts: {}, total: 0, mapped: 0, axis_max: 100},
        analysisMode: 'distribution', filterMeasure: 'percentage', applyingFilters: false,
        colors: ['#fff3d4', '#fed7a0', '#fdb36d', '#f97316', '#c2410c', '#7c2d12'],
        format(value) { return Number(value).toFixed(1); },
        percentage(count) { return this.summary.total ? count * 100 / this.summary.total : 0; },
        axisLabel(fraction) {
            const percentage = fraction * this.summary.axis_max;
            return this.measure === 'percentage' ? Math.round(percentage) + '%' : Math.round(percentage * this.summary.total / 100).toLocaleString();
        },
        intervalStyle(index) {
            const row = this.summary.rows[index];
            if (!row) return {};
            return {left: row.ci_lower / this.summary.axis_max * 100 + '%', width: (row.ci_upper - row.ci_lower) / this.summary.axis_max * 100 + '%'};
        },
        pointStyle(index) {
            const row = this.summary.rows[index];
            return row ? {left: row.percentage / this.summary.axis_max * 100 + '%', backgroundColor: this.colorFor(row.count, row.percentage)} : {};
        },
        colorFor(count, percentage = null) {
            if (!count) return '#e8edf2';
            const value = this.measure === 'percentage' ? (percentage ?? this.percentage(count)) : count;
            const step = this.measure === 'percentage' ? 10 : Math.max(1, Math.ceil(Math.max(0, ...Object.values(this.summary.counts)) / 6));
            return this.colors[Math.min(5, Math.max(0, Math.ceil(value / step) - 1))];
        },
        async init() {
            const configurationElement = document.getElementById('location-result-config');
            const configuration = configurationElement ? JSON.parse(configurationElement.textContent) || {} : {};
            this.analysisMode = configuration.mode || 'distribution';
            this.measure = configuration.measure || 'percentage';
            this.filterMeasure = this.measure;
            this.$watch('analysisMode', mode => { if (mode === 'prevalence') this.filterMeasure = 'percentage'; });
            this._pageShow = () => { this.applyingFilters = false; };
            window.addEventListener('pageshow', this._pageShow);
            const element = document.getElementById('location-summary-data');
            if (!element) { this.loading = false; return; }
            this.summary = JSON.parse(element.textContent);
            try {
                if (!window.L) throw new Error('Map library unavailable');
                const response = await fetch(document.getElementById('location-summary-config').dataset.boundaryUrl);
                if (!response.ok) throw new Error('Boundaries unavailable');
                const geometry = await response.json();
                const map = L.map('location-summary-map', {scrollWheelZoom: false});
                this._cleanup = () => map.remove();
                const basemap = L.tileLayer('https://tile.openstreetmap.org/{z}/{x}/{y}.png', {
                    maxZoom: 19, attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors',
                }).addTo(map);
                L.control.layers({}, {'Street map': basemap}, {position: 'topright'}).addTo(map);
                let layer;
                const polygons = new Map();
                const style = feature => {
                    const id = feature.properties.shapeID;
                    const count = this.summary.counts[id] || 0;
                    return {color: id === this.selectedId ? '#991b1b' : count ? '#374151' : '#9ca3af', weight: id === this.selectedId ? 3 : count ? 1.2 : 0.6, fillColor: this.colorFor(count, this.summary.values?.[id]), fillOpacity: count ? 0.8 : 0.35};
                };
                const fit = bounds => map.fitBounds(bounds, {padding: [28, 28], maxZoom: 10});
                this.focusCountry = () => { this.selectedId = ''; layer.setStyle(style); fit(layer.getBounds()); };
                this.focusStudyArea = () => {
                    this.selectedId = '';
                    layer.setStyle(style);
                    const bounds = L.latLngBounds([]);
                    polygons.forEach((polygon, id) => { if (this.summary.counts[id]) bounds.extend(polygon.getBounds()); });
                    fit(bounds.isValid() ? bounds : layer.getBounds());
                };
                this.focusLocation = id => {
                    const polygon = polygons.get(id);
                    if (!polygon) return;
                    this.selectedId = id;
                    layer.setStyle(style);
                    fit(polygon.getBounds());
                    polygon.openTooltip();
                };
                this.renderMap = () => {
                    if (layer) layer.remove();
                    polygons.clear();
                    const step = Math.max(1, Math.ceil(Math.max(0, ...Object.values(this.summary.counts)) / 6));
                    this.legend = this.colors.map((color, index) => ({color, label: this.measure === 'percentage' ? (index === 5 ? '50+' : String(index * 10)) : (index === 5 ? String(step * 5 + 1) + '+' : String(index * step + 1))}));
                    layer = L.geoJSON(geometry, {
                        style,
                        onEachFeature: (feature, polygon) => {
                            const id = feature.properties.shapeID;
                            const count = this.summary.counts[id] || 0;
                            const row = this.summary.rows.find(row => row.shape_id === id);
                            const label = document.createElement('div');
                            const title = document.createElement('strong');
                            const detail = document.createElement('span');
                            title.textContent = row ? row.label : feature.properties.shapeName;
                            const percentage = this.summary.values?.[id] ?? this.percentage(count);
                            const fraction = this.summary.mode === 'prevalence' ? (row?.positive || 0) + '/' + count : count.toLocaleString() + '/' + this.summary.total.toLocaleString();
                            detail.textContent = count ? (this.measure === 'percentage' ? this.format(percentage) + '% (' + fraction + ')' : count.toLocaleString() + ' submissions') : this.summary.mode === 'prevalence' ? 'Not tested' : 'No submissions';
                            label.append(title, detail);
                            polygon.bindTooltip(label, {className: 'location-map-tooltip'});
                            polygon.on('click', () => this.focusLocation(id));
                            polygons.set(id, polygon);
                        },
                    }).addTo(map);
                };
                this.renderMap();
                this.focusStudyArea();
                this._resizeObserver = new ResizeObserver(() => map.invalidateSize());
                this._resizeObserver.observe(document.getElementById('location-summary-map'));
            } catch (error) {
                this.error = 'The map could not be loaded. Location rankings are still available.';
            } finally { this.loading = false; }
        },
        renderMap() {}, focusCountry() {}, focusStudyArea() {}, focusLocation() {},
        destroy() { this._resizeObserver?.disconnect(); this._cleanup?.(); window.removeEventListener('pageshow', this._pageShow); },
    }));
});
