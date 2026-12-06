function formDataTableOptions() {
    return {
        pageLength: 25,
        lengthMenu: [[10, 25, 50, 100, -1], [10, 25, 50, 100, 'All']],
        dom: '<"form-data-table-toolbar"lfp>t',
        info: false,
        language: {
            lengthMenu: 'Rows per page _MENU_',
            search: 'Search:',
            searchPlaceholder: 'Search items...',
            emptyTable: 'No data available',
            zeroRecords: 'No matching items',
        },
    };
}

function formDataActions(options) {
    return {
        canDeleteData: options.canDelete,
        selectedDataIds: [], deletingData: false, deletionError: '', deletionNotice: '',
        clearDataSelection() { this.selectedDataIds = []; this.syncDataSelection(); },
        resetDataSelection() { this.selectedDataIds = []; this.syncDataSelection(); },
        prepareDataDeletion(formId) {
            this.resetDataSelection();
            if (String(formId) !== String(this.activeFormId)) {
                this.deletionError = ''; this.deletionNotice = '';
                if (this.dt) this.dt.clear().draw();
            }
        },
        dataTableHeader(value) {
            const label = document.createElement('span');
            label.textContent = String(value ?? '');
            return label.innerHTML;
        },
        deletionTableHeaders() {
            return this.canDeleteData ? '<th><input type="checkbox" class="fd-select-page h-4 w-4" aria-label="Select all submissions on this page"></th>' : '';
        },
        deletionTableColumns(columns) {
            if (!this.canDeleteData) return columns;
            return [{
                data: null, orderable: false, searchable: false, width: '32px',
                render: (_, type, row) => {
                    if (type !== 'display') return '';
                    const input = document.createElement('input');
                    input.type = 'checkbox'; input.className = 'fd-row-select h-4 w-4';
                    input.dataset.submissionId = String(row[0]);
                    input.setAttribute('aria-label', 'Select submission ' + row[0]);
                    return input.outerHTML;
                },
            }, ...columns, {
                data: null, orderable: false, searchable: false, width: '36px',
                render: (_, type, row) => {
                    if (type !== 'display') return '';
                    const button = document.createElement('button');
                    button.type = 'button'; button.className = 'fd-delete-row inline-flex h-8 w-8 items-center justify-center rounded text-red-700 hover:bg-red-50';
                    button.dataset.submissionId = String(row[0]);
                    button.title = 'Delete submission'; button.setAttribute('aria-label', 'Delete submission');
                    button.innerHTML = '<i class="bx bx-trash" aria-hidden="true"></i>';
                    return button.outerHTML;
                },
            }];
        },
        bindDataDeletion($table) {
            const self = this;
            $table.off('.formDataActions');
            if (!this.canDeleteData) return;
            $table.on('change.formDataActions', '.fd-row-select', function () {
                const id = this.dataset.submissionId;
                self.selectedDataIds = this.checked ? [...new Set([...self.selectedDataIds, id])] : self.selectedDataIds.filter(value => value !== id);
                self.syncDataSelection();
            });
            $table.on('change.formDataActions', '.fd-select-page', function () {
                const ids = self.visibleDataIds();
                self.selectedDataIds = this.checked ? [...new Set([...self.selectedDataIds, ...ids])] : self.selectedDataIds.filter(id => !ids.includes(id));
                self.syncDataSelection();
            });
            $table.on('click.formDataActions', '.fd-delete-row', function (event) {
                event.preventDefault(); event.stopPropagation();
                self.deleteSubmissions([this.dataset.submissionId]);
            });
            $table.on('draw.dt.formDataActions', () => self.syncDataSelection());
            this.syncDataSelection();
        },
        visibleDataIds() {
            return this.dt ? this.dt.rows({page: 'current', search: 'applied'}).data().toArray().map(row => String(row[0])) : [];
        },
        syncDataSelection() {
            if (!this.canDeleteData || !this.dt) return;
            const selected = new Set(this.selectedDataIds);
            const pageIds = this.visibleDataIds();
            const selectedOnPage = pageIds.filter(id => selected.has(id)).length;
            const table = this.dt.table().node();
            table.querySelectorAll('.fd-row-select').forEach(input => { input.checked = selected.has(input.dataset.submissionId); input.disabled = this.deletingData; });
            table.querySelectorAll('.fd-select-page').forEach(input => {
                input.checked = pageIds.length > 0 && selectedOnPage === pageIds.length;
                input.indeterminate = selectedOnPage > 0 && selectedOnPage < pageIds.length;
                input.disabled = this.deletingData || !pageIds.length;
            });
            table.querySelectorAll('.fd-delete-row').forEach(button => { button.disabled = this.deletingData; });
        },
        async deleteSubmissions(ids) {
            if (!this.canDeleteData || this.deletingData || !ids.length) return;
            const formId = this.activeFormId;
            const selected = [...new Set(ids)];
            this.deletingData = true; this.deletionError = ''; this.deletionNotice = '';
            this.syncDataSelection();
            try {
                const title = selected.length === 1 ? 'Delete this submission?' : `Delete ${selected.length} submissions?`;
                const text = 'These submissions will be removed from active data. Records with child submissions cannot be deleted.';
                const confirmed = window.Swal ? (await Swal.fire({title, text, icon: 'warning', showCancelButton: true, confirmButtonText: 'Delete', cancelButtonText: 'Cancel', confirmButtonColor: '#b91c1c'})).isConfirmed : window.confirm(title + '\n' + text);
                if (!confirmed || String(this.activeFormId) !== String(formId)) return;
                const payload = {ids: selected};
                if (this.parentId) payload.parent_id = this.parentId;
                const response = await fetch(`/projects/forms/${formId}/data/delete`, {method: 'POST', headers: {'Content-Type': 'application/json', 'X-CSRFToken': this.csrfToken}, body: JSON.stringify(payload)});
                const data = await response.json().catch(() => ({}));
                if (response.redirected) throw new Error('Your session expired. Reload and sign in before deleting.');
                if (!response.ok) throw new Error(data.error || (response.status === 403 ? 'You do not have permission to delete submissions.' : 'Unable to delete submissions. Please reload and try again.'));
                if (data.deleted_count !== selected.length) throw new Error('Unable to confirm deletion. Reload the table before trying again.');
                if (String(this.activeFormId) !== String(formId)) return;
                this.form_data = this.form_data.filter(row => !selected.includes(String(row[0])));
                const form = this.forms.find(item => String(item.id) === String(formId));
                if (form) form.submission_count = this.form_data.length;
                this.deletionNotice = `${data.deleted_count} submission${data.deleted_count === 1 ? '' : 's'} deleted.`;
                if (this.viewMode !== 'table') return;
                this.rebuildDataTable();
                await this.loadTable(formId);
            } catch (error) {
                if (String(this.activeFormId) === String(formId)) this.deletionError = error.message || 'Unable to delete submissions.';
            } finally { this.deletingData = false; this.syncDataSelection(); }
        },
    };
}
