document.addEventListener('alpine:init', () => {
    Alpine.data('prevalenceSettings', () => ({
        enabled: false, locationField: '', resultField: '', unitField: '', positive: '', negative: '', doubtful: '',
        choices: {locations: [], results: [], units: []}, loading: false, error: '',
        resultControls: [{name: 'positive', label: 'Positive value'}, {name: 'negative', label: 'Negative value'}, {name: 'doubtful', label: 'Doubtful value (optional)'}],
        get resultOptions() { return this.choices.results.find(field => field.name === this.resultField)?.options || []; },
        init() {
            this.choices = JSON.parse(document.getElementById('prevalence-fields-initial').textContent);
            const initial = JSON.parse(document.getElementById('prevalence-settings-initial').textContent);
            Object.assign(this, {enabled: initial.enabled, locationField: initial.location_field, resultField: initial.result_field, unitField: initial.unit_field, positive: initial.positive, negative: initial.negative, doubtful: initial.doubtful});
            const upload = this.$el.closest('form').querySelector('[name=xlsform]');
            this._fileChanged = () => this.previewFile();
            upload.addEventListener('change', this._fileChanged);
            this._removeListener = () => upload.removeEventListener('change', this._fileChanged);
            this.$watch('enabled', () => this.previewFile());
        },
        async previewFile() {
            const form = this.$el.closest('form');
            const upload = form.querySelector('[name=xlsform]');
            this._controller?.abort();
            this._controller = null;
            this.loading = false;
            if (!this.enabled) return;
            if (!upload.files.length) {
                this.choices = JSON.parse(document.getElementById('prevalence-fields-initial').textContent);
                this.error = '';
                this.reconcileChoices();
                return;
            }
            const file = upload.files[0];
            const controller = new AbortController();
            this._controller = controller;
            this.loading = true;
            this.error = '';
            const body = new FormData();
            body.append('xlsform', file);
            body.append('title', form.querySelector('[name=title]').value);
            body.append('csrfmiddlewaretoken', form.querySelector('[name=csrfmiddlewaretoken]').value);
            try {
                const response = await fetch(this.$el.dataset.previewUrl, {method: 'POST', body, signal: controller.signal, credentials: 'same-origin'});
                const data = await response.json();
                if (this._controller !== controller || !this.enabled || upload.files[0] !== file) return;
                if (!response.ok) throw new Error(data.error || 'The form definition could not be read.');
                this.choices = data;
                this.reconcileChoices();
            } catch (error) {
                if (this._controller === controller && error.name !== 'AbortError') this.error = error.message || 'The form definition could not be read.';
            } finally { if (this._controller === controller) this.loading = false; }
        },
        reconcileChoices() {
            if (!this.choices.locations.some(field => field.name === this.locationField)) this.locationField = '';
            if (!this.choices.results.some(field => field.name === this.resultField)) { this.resultField = ''; this.positive = ''; this.negative = ''; this.doubtful = ''; }
            if (!this.choices.units.some(field => field.name === this.unitField)) this.unitField = '';
            if (this.resultOptions.length) for (const key of ['positive', 'negative', 'doubtful']) if (!this.resultOptions.some(option => option.value === this[key])) this[key] = '';
        },
        destroy() { this._controller?.abort(); this._removeListener?.(); },
    }));
});
