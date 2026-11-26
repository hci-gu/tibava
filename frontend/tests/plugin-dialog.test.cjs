const assert = require('node:assert/strict');
const { test } = require('node:test');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const Vue = require('vue');

function setup(videoIds = ['video-one']) {
  const catalogSource = fs.readFileSync(path.join(__dirname, '../src/plugins/plugin_catalog.js'), 'utf8')
    .replace(/export function/g, 'function');
  const source = fs.readFileSync(path.join(__dirname, '../src/components/ModalPlugin.vue'), 'utf8')
    .match(/<script>([\s\S]*?)<\/script>/)[1]
    .replace(/^import .*;\r?\n/gm, '').replace('export default', 'module.exports =');
  const context = { module: { exports: {} }, mapStores: () => ({}), Parameters: {},
    usePluginRunStore: {}, useVideoBatchStore: {}, usePluginStore: {}, useTimelineStore: {} };
  vm.runInNewContext(catalogSource + '\n' + source, context);
  const component = context.module.exports;
  const catalog = [{ id: 1, name: 'Faces', children: [{ id: 101, name: 'Face Emotion', plugin: 'face_emotion',
    parameters: [{ name: 'shot_timeline_id', field: 'select_timeline', value: null, default_name: 'Shots' }],
    optional_parameters: [] }] }];
  const submissions = [];
  const dialog = new Vue({ ...component, data() { return { ...component.data(),
    videoBatchStore: { pluginCatalog: catalog, fetchPluginCatalog: async () => {} },
    pluginStore: { all: [{ name: 'face_emotion' }], fetchAll: async () => {} },
    timelineStore: { fetchAll: async () => {} },
    pluginRunStore: { submit: async payload => { submissions.push(payload); } },
  }; }, propsData: { videoIds } });
  return { dialog, catalog, submissions };
}

test('selecting Shots updates cached validation and submits the selected timeline', async () => {
  const { dialog, catalog, submissions } = setup();
  await dialog.loadOptions();
  dialog.active = [101];
  assert.equal(dialog.missingShotTimeline, true);
  Vue.set(dialog.selected.parameters[0], 'value', { video_ids: ['video-one'], timeline_ids: ['shots-one'] });
  await Vue.nextTick();
  assert.equal(dialog.missingShotTimeline, false);
  assert.equal(catalog[0].children[0].parameters[0].value, null);
  await dialog.runPlugin(dialog.selected.plugin, dialog.selected.parameters, dialog.selected.optional_parameters);
  assert.equal(submissions.length, 1);
  assert.equal(submissions[0].parameters[0].value, 'shots-one');
  dialog.$destroy();
});

test('multi-video selection requires an actual timeline for each video', async () => {
  const { dialog, submissions } = setup(['video-one', 'video-two']);
  await dialog.loadOptions();
  dialog.active = [101];
  const parameter = dialog.selected.parameters[0];
  Vue.set(parameter, 'value', { video_ids: ['video-one', 'video-two'], timeline_ids: ['shots-one', null] });
  assert.equal(dialog.missingShotTimeline, true);
  await dialog.runPlugin(dialog.selected.plugin, dialog.selected.parameters, []);
  assert.equal(submissions.length, 0);
  Vue.set(parameter, 'value', { video_ids: ['video-two', 'video-one'], timeline_ids: ['shots-two', 'shots-one'] });
  assert.equal(dialog.missingShotTimeline, false);
  await dialog.runPlugin(dialog.selected.plugin, dialog.selected.parameters, []);
  assert.deepEqual(submissions.map(s => s.parameters[0].value), ['shots-one', 'shots-two']);
  dialog.$destroy();
});

test('a fresh dialog load resets selections from the previous video', async () => {
  const { dialog } = setup();
  await dialog.loadOptions();
  dialog.active = [101];
  Vue.set(dialog.selected.parameters[0], 'value', { video_ids: ['video-one'], timeline_ids: ['shots-one'] });
  assert.equal(dialog.missingShotTimeline, false);
  await dialog.loadOptions();
  assert.equal(dialog.missingShotTimeline, true);
  dialog.$destroy();
});

test('analysis menu uses only its current video even when home selection contains other videos', () => {
  const source = fs.readFileSync(path.join(__dirname, '../src/views/VideoAnalysisMenu.vue'), 'utf8')
    .match(/<script>([\s\S]*?)<\/script>/)[1]
    .replace(/^import .*;\r?\n/gm, '').replace('export default', 'module.exports =');
  const context = { module: { exports: {} }, mapStores: () => ({}),
    VideoMenu: {}, ModalPlugin: {}, AnnotationMenu: {}, History: {}, UserMenu: {},
    useUserStore: {}, usePlayerStore: {}, useErrorStore: {}, useVideoStore: {} };
  vm.runInNewContext(source, context);
  const selected = context.module.exports.computed.selectedVideos.call({
    $route: { params: { id: 'video-one' } },
    videoStore: { videoSelected: ['video-one', 'video-two', 'video-one'] },
  });
  assert.deepEqual(Array.from(selected), ['video-one']);
});
