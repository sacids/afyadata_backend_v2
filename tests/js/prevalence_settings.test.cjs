const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const source = fs.readFileSync(path.join(__dirname, '../../assets/js/surveys/prevalence_settings.js'), 'utf8');

function editor() {
    let register;
    let factory;
    const pending = [];
    const original = {locations: [{name: 'district'}], results: [{name: 'lab', options: []}], units: []};
    const upload = {files: [{}]};
    const form = {querySelector: selector => selector === '[name=xlsform]' ? upload : {value: 'test'}};
    const context = {
        document: {addEventListener: (_, listener) => { register = listener; }, getElementById: () => ({textContent: JSON.stringify(original)})},
        Alpine: {data: (_, callback) => { factory = callback; }},
        AbortController,
        FormData: class { append() {} },
        fetch: () => new Promise(resolve => pending.push(resolve)),
    };
    vm.runInNewContext(source, context);
    register();
    const state = factory();
    state.enabled = true;
    state.$el = {closest: () => form, dataset: {previewUrl: '/preview'}};
    return {state, upload, pending, original};
}

const response = choices => ({ok: true, json: async () => choices});

test('a late response cannot overwrite a newer XLSForm preview', async () => {
    const {state, upload, pending} = editor();
    const oldRequest = state.previewFile();
    upload.files = [{}];
    const newRequest = state.previewFile();
    const latest = {locations: [{name: 'region'}], results: [], units: []};
    pending[1](response(latest));
    await newRequest;
    pending[0](response({locations: [{name: 'old'}], results: [], units: []}));
    await oldRequest;
    assert.equal(state.choices.locations[0].name, 'region');
    assert.equal(state.loading, false);
});

test('clearing the replacement file restores stored-definition choices', async () => {
    const {state, upload, pending} = editor();
    const oldRequest = state.previewFile();
    upload.files = [];
    await state.previewFile();
    pending[0](response({locations: [{name: 'obsolete'}], results: [], units: []}));
    await oldRequest;
    assert.equal(state.choices.locations[0].name, 'district');
    assert.equal(state.loading, false);
});

test('disabling prevalence cancels preview state without applying its result', async () => {
    const {state, pending} = editor();
    const oldRequest = state.previewFile();
    state.enabled = false;
    await state.previewFile();
    pending[0](response({locations: [{name: 'obsolete'}], results: [], units: []}));
    await oldRequest;
    assert.equal(state.choices.locations.length, 0);
    assert.equal(state.loading, false);
    assert.equal(state.error, '');
});
