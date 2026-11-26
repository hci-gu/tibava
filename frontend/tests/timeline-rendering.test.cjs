const assert = require('node:assert/strict');
const { test } = require('node:test');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const Vue = require('vue');

function setup() {
  const frames = new Map();
  let id = 0;
  const source = fs.readFileSync(path.join(__dirname, '../src/components/Timeline.vue'), 'utf8')
    .match(/<script>([\s\S]*?)<\/script>/)[1]
    .replace(/import[\s\S]*?from\s+["'][^"']+["'];/g, '')
    .replace('export default', 'module.exports =');
  const context = { module: { exports: {} }, TimeMixin: {},
    mapStores: () => ({}),
    requestAnimationFrame(fn) { frames.set(++id, fn); return id; },
    cancelAnimationFrame(id) { frames.delete(id); } };
  for (const name of source.match(/\b(?:use\w+Store|Modal\w+|DraggableTree)\b/g)) context[name] = {};
  vm.runInNewContext(source, context);
  const component = context.module.exports;
  const instance = new Vue({ data: component.data, created: component.created,
    methods: { requestRender: component.methods.requestRender } });
  const calls = [];
  instance.enabled = true;
  instance.app = { render: () => calls.push('render'), destroy: (...args) => calls.push(args) };
  instance.updateScene = () => calls.push('update');
  const flush = () => { const pending = [...frames.values()]; frames.clear(); pending.forEach(fn => fn()); };
  return { instance, component, frames, calls, flush };
}

test('PIXI scene graph and child arrays stay outside Vue observation', () => {
  const { instance } = setup();
  const sprite = { children: [], texture: { width: 8192 } };
  instance.timelineObjects.push(sprite);
  assert.equal(instance.app.__ob__, undefined);
  assert.equal(instance.timelineObjects.__ob__, undefined);
  assert.equal(sprite.__ob__, undefined);
  assert.equal(instance.$data.enabled, true);
});

test('changes coalesce into one frame and an idle timeline schedules no work', () => {
  const { instance, frames, calls, flush } = setup();
  for (let i = 0; i < 100; i++) instance.requestRender();
  assert.equal(frames.size, 1);
  flush();
  assert.deepEqual(calls, ['update', 'render']);
  assert.equal(frames.size, 0);
  instance.enabled = false;
  instance.requestRender();
  assert.equal(frames.size, 0);
});

test('playhead, zoom, selection and result changes invalidate the canvas', () => {
  const { component } = setup();
  for (const field of ['time', 'startTime', 'endTime', 'selectedRangeStart',
    'selectedRangeEnd', 'timelinesAdded', 'timelinesChanged', 'timelinesDeleted']) {
    assert.equal(component.watch[field], 'requestRender');
  }
});

test('leaving the page cancels the pending frame and destroys the renderer', () => {
  const { instance, component, frames, calls } = setup();
  instance.resizeObserver = { disconnect: () => calls.push('disconnect') };
  instance.requestRender();
  component.beforeDestroy.call(instance);
  assert.equal(frames.size, 0);
  assert.equal(instance.app, null);
  assert.equal(instance.enabled, false);
  assert.equal(calls[0], 'disconnect');
  assert.deepEqual(JSON.parse(JSON.stringify(calls[1])), [false, { children: true, texture: true, baseTexture: true }]);
});
