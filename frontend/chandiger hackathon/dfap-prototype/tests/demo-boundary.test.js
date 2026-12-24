const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const service = require('../backend/cloudDataService');

test('disabled service creates no timer or external data', () => {
    assert.deepEqual(service.init({}, {demoMode: false, schedule: () => assert.fail('timer')}), []);
    assert.equal(service.getCurrentTelemetry().data_mode, 'DISABLED');
});
test('explicit demo emits labelled synthetic data and detached reads', () => {
    let callback;
    const emitted = [];
    service.init({emit: (...event) => emitted.push(event)}, {
        demoMode: true, schedule: fn => {callback = fn; return 1;}
    });
    callback();
    assert.equal(emitted[0][1].data_mode, 'SYNTHETIC_DEMO');
    const copy = service.getCurrentTelemetry();
    copy.nodes = 999;
    assert.equal(service.getCurrentTelemetry().nodes, 4);
});
test('legacy cloud demo contains no third-party fetch or random identity generator', () => {
    const source = fs.readFileSync(path.join(__dirname, '../backend/cloudDataService.js'), 'utf8');
    assert.doesNotMatch(source, /randomuser|axios|Math\.random|fetch\(/);
});
