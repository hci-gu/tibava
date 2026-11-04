const assert = require('node:assert/strict');
const { test } = require('node:test');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

function setup() {
  const pending = [];
  const timers = new Map();
  let id = 0;
  const source = fs.readFileSync(path.join(__dirname, '../src/components/ModalVisualizationExport.vue'), 'utf8')
    .match(/<script>([\s\S]*?)<\/script>/)[1].replace(/^import .*;\r?\n/gm, '').replace('export default', 'module.exports =');
  const request = (method, url, payload) => new Promise((resolve, reject) => pending.push({ method, url, payload, resolve, reject }));
  const context = { module: { exports: {} }, config: { API_LOCATION: '/api' },
    axios: { get: (url, payload) => request('get', url, payload), post: (url, payload) => request('post', url, payload) },
    setTimeout(fn) { timers.set(++id, fn); return id; }, clearTimeout(id) { timers.delete(id); } };
  vm.runInNewContext(source, context);
  const component = context.module.exports;
  const dialog = { ...component.data(), value: true, videoId: 'video-one', $set: (array, index, value) => { array[index] = value; } };
  Object.entries(component.methods).forEach(([key, fn]) => { dialog[key] = fn.bind(dialog); });
  Object.entries(component.computed).forEach(([key, fn]) => {
    if (typeof fn === 'function') Object.defineProperty(dialog, key, { get: fn.bind(dialog) });
  });
  return { dialog, component, pending, timers };
}
const data = () => ({ data: { video: { name: 'Demo', duration: 8 }, plugins: [{ id: 'ocr', name: 'OCR' }], jobs: [] } });
test('loads only plugin choices for the chosen video', async () => {
  const { dialog, pending } = setup();
  const request = dialog.load();
  assert.equal(pending[0].payload.params.simple, 1);
  assert.equal(pending[0].payload.params.video_id, 'video-one');
  pending[0].resolve(data()); await request;
  assert.equal(dialog.plugins[0].name, 'OCR');
  assert.equal(dialog.canSubmit, false);
  dialog.selectedPlugins = ['ocr'];
  assert.equal(dialog.canSubmit, true);
});
test('preview submits plugins without timeline, range or display settings', async () => {
  const { dialog, pending, timers } = setup();
  dialog.selectedPlugins = ['ocr'];
  const request = dialog.createExport(true);
  assert.deepEqual(JSON.parse(JSON.stringify(pending[0].payload)), { video_id: 'video-one', preview: true, plugins: ['ocr'] });
  pending[0].resolve({ data: { entry: { id: 'job', preview: true, status: 'queued', configuration: { layers: [] } } } });
  await request;
  assert.equal(timers.size, 1);
  const poll = dialog.poll();
  pending[1].resolve({ data: { entry: { ...dialog.jobs[0], status: 'complete' } } });
  await poll;
  assert.equal(dialog.viewedJob.id, 'job');
  assert.equal(timers.size, 0);
});
test('switching videos discards slow responses and old selections', async () => {
  const { dialog, component, pending } = setup();
  const old = dialog.load();
  dialog.selectedPlugins = ['ocr']; dialog.videoId = 'video-two';
  component.watch.videoId.call(dialog);
  pending[1].resolve({ data: { video: { name: 'Second' }, plugins: [], jobs: [] } });
  await new Promise(resolve => setImmediate(resolve));
  pending[0].resolve(data()); await old;
  assert.equal(dialog.video.name, 'Second');
  assert.equal(dialog.selectedPlugins.length, 0);
});
test('closing the dialog invalidates a pending submission and stops polling', async () => {
  const { dialog, component, pending, timers } = setup();
  dialog.selectedPlugins = ['ocr'];
  const request = dialog.createExport(false);
  dialog.value = false; component.watch.value.handler.call(dialog, false);
  pending[0].resolve({ data: { entry: { id: 'old', status: 'queued' } } }); await request;
  assert.equal(dialog.jobs.length, 0);
  assert.equal(timers.size, 0);
});
test('loading errors can be retried and two active jobs prevent another submission', async () => {
  const { dialog, pending } = setup();
  const failed = dialog.load(); pending[0].reject(new Error('offline')); await failed;
  assert.equal(dialog.loadFailed, true);
  const retry = dialog.load(); pending[1].resolve(data()); await retry;
  assert.equal(dialog.loadFailed, false);
  dialog.selectedPlugins = ['ocr'];
  dialog.jobs = [{ status: 'queued' }, { status: 'running' }];
  await dialog.createExport(false);
  assert.equal(pending.length, 2);
});

test('missing overlays can be selected and preparation keeps polling until the video is ready', async () => {
  const { dialog, pending, timers } = setup();
  const load = dialog.load();
  pending[0].resolve({ data: { video: { name: 'Demo' }, plugins: [{ id: 'body_pose', name: 'Body pose', needs_analysis: true }], jobs: [] } });
  await load;
  dialog.selectedPlugins = ['body_pose'];
  assert.equal(dialog.canSubmit, true);
  const create = dialog.createExport(false);
  const job = { id: 'auto', status: 'queued', configuration: { plugins: ['body_pose'], preparation: { message: 'Running Body pose' } } };
  pending[1].resolve({ data: { entry: job } }); await create;
  const preparing = dialog.poll();
  pending[2].resolve({ data: { entry: job } }); await preparing;
  assert.equal(dialog.activeJobs.length, 1);
  assert.equal(dialog.jobs[0].configuration.preparation.message, 'Running Body pose');
  assert.equal(timers.size, 1);
  const ready = dialog.poll();
  pending[3].resolve({ data: { entry: { ...job, status: 'complete' } } }); await ready;
  assert.equal(dialog.viewedJob.id, 'auto');
  assert.equal(timers.size, 0);
});
