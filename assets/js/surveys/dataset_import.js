document.addEventListener('alpine:init', () => {
    Alpine.data('datasetImport', () => ({
        mode: 'create', mapping: {}, fields: [], columns: [],
        mappingChanged: false, showReview: false, reviewRows: {}, submitting: false,
        fileName: '', fileError: '', dragging: false, maxBytes: 5 * 1024 * 1024,
        datasetRows: [], datasetPage: 1, datasetPageSize: 20,
        init() {
            const config = JSON.parse(document.getElementById('dataset-import-config').textContent);
            this.mode = config.mode;
            this.fields = config.fields;
            this.mapping = Object.assign(Object.create(null), Object.fromEntries(this.fields.map(field => [field.name, ''])), config.mapping);
            this.columns = config.columns;
            this.datasetRows = config.datasetRows || [];
            this.maxBytes = config.maxBytes;
            this.showReview = config.showReview;
            this.reviewRows = Object.assign(Object.create(null), config.reviewRows || {});
            this._pageShow = () => { this.submitting = false; };
            window.addEventListener('pageshow', this._pageShow);
            if (config.showReview) this.$nextTick(() => {
                const heading = document.getElementById(config.hasErrors ? 'di-import-issues' : 'di-preview-heading');
                heading?.focus({preventScroll: true});
                heading?.scrollIntoView({block: 'start'});
            });
        },
        get fieldCount() { return this.fields.filter(field => !field.locked).length; },
        get datasetPages() { return Math.max(1, Math.ceil(this.datasetRows.length / this.datasetPageSize)); },
        get datasetPageRows() { return this.datasetRows.slice((this.datasetPage - 1) * this.datasetPageSize, this.datasetPage * this.datasetPageSize); },
        get mappedCount() { return this.fields.filter(field => !field.locked && this.isMapped(field.name)).length; },
        reviewFor(number) { return this.reviewRows[String(number)] || null; },
        isMapped(name) { return this.mapping[name] !== undefined && this.mapping[name] !== null && String(this.mapping[name]) !== ''; },
        sampleFor(name) {
            if (!this.isMapped(name)) return 'Not mapped';
            return this.columns.find(column => String(column.index) === String(this.mapping[name]))?.sample || 'Empty';
        },
        configurationChanged(event) {
            const name = event.target.name || '';
            if (name.startsWith('map_') || ['mode', 'match_field', 'date_format', 'missing_na'].includes(name)) this.mappingChanged = true;
        },
        startSubmit(event) {
            if (event.submitter?.value === 'errors') return;
            if (this.submitting) { event.preventDefault(); return; }
            this.submitting = true;
        },
        selectFile(file) {
            this.fileError = '';
            this.fileName = file?.name || '';
            if (!file) return;
            if (!/\.(csv|xlsx)$/i.test(file.name)) this.fileError = 'Choose a .csv or .xlsx file.';
            else if (file.size > this.maxBytes) this.fileError = 'The file must be 5 MB or smaller.';
        },
        dropFile(event) {
            this.dragging = false;
            const files = event.dataTransfer?.files;
            if (!files?.length) return;
            if (files.length !== 1) { this.fileError = 'Choose one dataset at a time.'; return; }
            this.$refs.fileInput.files = files;
            this.selectFile(files[0]);
        },
        destroy() { window.removeEventListener('pageshow', this._pageShow); },
    }));
});
