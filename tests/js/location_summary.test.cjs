const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');
const source = fs.readFileSync(path.join(__dirname, '../../assets/js/surveys/location_summary.js'), 'utf8');

function report(configuration) {
    let initialize;
    let factory;
    let onMode;
    let onPageShow;
    vm.runInNewContext(source, {
        document: {addEventListener: (_, listener) => { initialize = listener; }, getElementById: name => name === 'location-result-config' ? {textContent: JSON.stringify(configuration)} : null},
        Alpine: {data: (_, callback) => { factory = callback; }},
        window: {addEventListener: (_, callback) => { onPageShow = callback; }, removeEventListener() {}},
    });
    initialize();
    const state = factory();
    state.$watch = (_, callback) => { onMode = callback; };
    return {state, changeMode: mode => onMode(mode), pageShow: () => onPageShow()};
}

test('count measure is loaded from the report URL configuration', async () => {
    const {state} = report({mode: 'distribution', measure: 'count'});
    await state.init();
    assert.equal(state.analysisMode, 'distribution');
    assert.equal(state.measure, 'count');
    assert.equal(state.filterMeasure, 'count');
});

test('pending prevalence filters cannot select count or alter the displayed report', async () => {
    const {state, changeMode, pageShow} = report({mode: 'distribution', measure: 'count'});
    await state.init();
    changeMode('prevalence');
    assert.equal(state.filterMeasure, 'percentage');
    assert.equal(state.measure, 'count');
    state.applyingFilters = true;
    pageShow();
    assert.equal(state.applyingFilters, false);
});
