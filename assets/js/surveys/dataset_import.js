document.addEventListener('alpine:init', () => {
    Alpine.data('datasetImport', () => ({
        mode: 'create', mapping: {}, fields: [], columns: [], search: '', unmappedOnly: false,
        showIdentifiers: false, mappingChanged: false, reviewTab: 'preview', submitting: false,
        fileName: '', fileSize: '', fileError: '', dragging: false, maxBytes: 5 * 1024 * 1024,
        init() {
            const config = JSON.parse(document.getElementById('dataset-import-config').textContent);
            this.mode = config.mode;
            this.mapping = Object.assign(Object.create(null), config.mapping);
            this.fields = config.fields;
            this.columns = config.columns;
            this.maxBytes = config.maxBytes;
            this.reviewTab = config.hasErrors ? 'errors' : 'preview';
            this.showIdentifiers = this.mode !== 'create' || this.fields.some(field => field.metadata && this.isMapped(field.name));
            this.$watch('mode', mode => { if (mode !== 'create') this.showIdentifiers = true; });
            this._pageShow = () => { this.submitting = false; };
            window.addEventListener('pageshow', this._pageShow);
            if (config.showReview) this.$nextTick(() => {
                const heading = document.getElementById('di-review-heading');
                heading?.focus({preventScroll: true});
                heading?.scrollIntoView({block: 'start'});
            });
        },
        get fieldCount() { return this.fields.filter(field => !field.metadata).length; },
        get mappedCount() { return this.fields.filter(field => !field.metadata && this.isMapped(field.name)).length; },
        get visibleCount() { return this.fields.filter(field => this.showField(field.name)).length; },
        isMapped(name) { return this.mapping[name] !== undefined && this.mapping[name] !== null && String(this.mapping[name]) !== ''; },
        showField(name) {
            const field = this.fields.find(field => field.name === name);
            if (!field || (field.metadata && !this.showIdentifiers) || (this.unmappedOnly && this.isMapped(name))) return false;
            return (field.label + ' ' + field.name).toLowerCase().includes(this.search.trim().toLowerCase());
        },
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
            this.fileSize = file ? (file.size < 1024 * 1024 ? Math.max(1, Math.round(file.size / 1024)) + ' KB' : (file.size / (1024 * 1024)).toFixed(1) + ' MB') : '';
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
        selectReviewTab(tab) {
            const button = document.getElementById('di-' + tab + '-tab');
            if (!button) return;
            this.reviewTab = tab;
            button.focus();
        },
        reviewKeydown(event) {
            const tabs = ['preview', 'errors'].filter(tab => document.getElementById('di-' + tab + '-tab'));
            const index = tabs.indexOf(this.reviewTab);
            const next = {ArrowRight: tabs[(index + 1) % tabs.length], ArrowLeft: tabs[(index + tabs.length - 1) % tabs.length], Home: tabs[0], End: tabs[tabs.length - 1]}[event.key];
            if (next) { event.preventDefault(); this.selectReviewTab(next); }
        },
        destroy() { window.removeEventListener('pageshow', this._pageShow); },
    }));
});
