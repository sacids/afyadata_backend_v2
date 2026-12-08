const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');
const source = fs.readFileSync(path.join(__dirname, '../../assets/js/surveys/dataset_import.js'), 'utf8');

function editor(elements = {}) {
    let register;
    let factory;
    const config = {mode: 'create', mapping: {code: '0'}, fields: [{name: 'code', label: 'Farm code', metadata: false}, {name: 'count', label: 'Animal count', metadata: false}, {name: '_source_id', label: 'Source ID', metadata: true}], columns: [{index: 0, sample: 'F001'}], maxBytes: 5 * 1024 * 1024};
    const context = {document: {addEventListener: (_, listener) => { register = listener; }, getElementById: id => id === 'dataset-import-config' ? {textContent: JSON.stringify(config)} : elements[id]}, Alpine: {data: (_, callback) => { factory = callback; }}, window: {addEventListener() {}, removeEventListener() {}}};
    vm.runInNewContext(source, context);
    register();
    const state = factory();
    state.$watch = () => {};
    state.init();
    return state;
}

test('column zero is mapped and its sample remains visible', () => {
    const state = editor();
    assert.equal(state.mappedCount, 1);
    assert.equal(state.fieldCount, 2);
    assert.equal(state.sampleFor('code'), 'F001');
    assert.equal(state.sampleFor('count'), 'Not mapped');
});

test('field search and unmapped filters do not invalidate the preview', () => {
    const state = editor();
    state.search = 'animal';
    assert.equal(state.visibleCount, 1);
    state.configurationChanged({target: {name: ''}});
    assert.equal(state.mappingChanged, false);
    state.search = '';
    state.unmappedOnly = true;
    assert.equal(state.visibleCount, 1);
    assert.equal(state.showField('_source_id'), false);
    state.showIdentifiers = true;
    assert.equal(state.visibleCount, 2);
    state.configurationChanged({target: {name: 'map_code'}});
    assert.equal(state.mappingChanged, true);
});

test('upload validates file type and size before submission', () => {
    const state = editor();
    state.selectFile({name: 'dataset.pdf', size: 100});
    assert.match(state.fileError, /csv or .xlsx/);
    state.selectFile({name: 'dataset.csv', size: 6 * 1024 * 1024});
    assert.match(state.fileError, /5 MB/);
    state.selectFile({name: 'dataset.xlsx', size: 2048});
    assert.equal(state.fileError, '');
    assert.equal(state.fileSize, '2 KB');
    state.selectFile(null);
    assert.equal(state.fileName, '');
});

test('error downloads leave the form usable and repeat submissions are blocked', () => {
    const state = editor();
    let prevented = false;
    const event = value => ({submitter: {value}, preventDefault: () => { prevented = true; }});
    state.startSubmit(event('errors'));
    assert.equal(state.submitting, false);
    state.startSubmit(event('validate'));
    assert.equal(state.submitting, true);
    state.startSubmit(event('validate'));
    assert.equal(prevented, true);
});

test('all import settings invalidate validation but view filters do not', () => {
    for (const name of ['mode', 'match_field', 'date_format', 'missing_na', 'map_count']) {
        const state = editor();
        state.configurationChanged({target: {name}});
        assert.equal(state.mappingChanged, true, name);
    }
    const state = editor();
    state.configurationChanged({target: {name: ''}});
    assert.equal(state.mappingChanged, false);
});

test('review tabs wrap with arrow keys and support Home and End', () => {
    let focused = '';
    const state = editor({'di-preview-tab': {focus: () => { focused = 'preview'; }}, 'di-errors-tab': {focus: () => { focused = 'errors'; }}});
    const key = value => ({key: value, preventDefault() {}});
    state.reviewKeydown(key('ArrowLeft'));
    assert.equal(state.reviewTab, 'errors');
    assert.equal(focused, 'errors');
    state.reviewKeydown(key('ArrowRight'));
    assert.equal(state.reviewTab, 'preview');
    state.reviewKeydown(key('End'));
    assert.equal(state.reviewTab, 'errors');
    state.reviewKeydown(key('Home'));
    assert.equal(state.reviewTab, 'preview');
    state.reviewKeydown(key('Enter'));
    assert.equal(state.reviewTab, 'preview');
});
