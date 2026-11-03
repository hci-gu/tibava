const assert = require("node:assert/strict");
const { test } = require("node:test");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const Vue = require("vue");
const { createPinia, setActivePinia, defineStore } = require("pinia");

// Exercise the real store actions with Pinia/Vue and a controlled HTTP transport.
function setup() {
  setActivePinia(createPinia());
  const pending = [];
  const axios = {
    get(url, options) {
      return new Promise((resolve, reject) => pending.push({ url, options, resolve, reject }));
    },
  };
  const source = fs.readFileSync(path.join(__dirname, "../src/store/video.js"), "utf8")
    .replace(/^import .*;\r?\n/gm, "")
    .replace("export const useVideoStore =", "const useVideoStore =");
  const context = { Vue, axios, config: { API_LOCATION: "/api" }, defineStore, module: { exports: {} } };
  vm.runInNewContext(source + "\nmodule.exports = useVideoStore;", context);
  return { store: context.module.exports(), pending };
}

function response(ids, extra = {}) {
  return { data: { status: "ok", page: 1, pages: 3, page_size: 12, total: 30, total_videos: 100,
    entries: ids.map(id => ({ id, name: id, progress: { total: 0, completed: 0, active: 0 } })), ...extra } };
}

function plain(value) { return JSON.parse(JSON.stringify(value)); }

test("fetches one bounded page without the detail-loading lock", async () => {
  const { store, pending } = setup();
  store.isLoading = true;
  const request = store.fetchPage();
  assert.equal(store.listLoading, true);
  assert.deepEqual(plain(pending[0].options.params), { page: 1, page_size: 12, search: "", sort: "-date" });
  pending[0].resolve(response(["one"]));
  await request;
  assert.equal(store.isLoading, true);
  assert.equal(store.listLoading, false);
  assert.equal(store.totalVideos, 100);
});

test("a slow old search cannot overwrite the newest results", async () => {
  const { store, pending } = setup();
  const old = store.fetchPage({ search: "old" });
  const latest = store.fetchPage({ search: "new" });
  pending[1].resolve(response(["new"]));
  await latest;
  pending[0].resolve(response(["old"]));
  await old;
  assert.deepEqual(plain(store.videoList), ["new"]);
  assert.equal(store.listOptions.search, "new");
});

test("superseded errors do not clear the latest loading state or show an error", async () => {
  const { store, pending } = setup();
  const old = store.fetchPage();
  const latest = store.fetchPage({ page: 2 });
  pending[0].reject(new Error("obsolete failure"));
  await old;
  assert.equal(store.listLoading, true);
  assert.equal(store.listError, "");
  pending[1].resolve(response(["two"], { page: 2 }));
  await latest;
  assert.equal(store.listLoading, false);
});

test("refresh preserves visible selections, but page changes clear them", async () => {
  const { store, pending } = setup();
  store.replaceStore([{ id: "one" }, { id: "two" }]);
  store.videoSelected = ["one", "two"];
  const refresh = store.fetchPage({}, { silent: true });
  pending[0].resolve(response(["two", "three"]));
  await refresh;
  assert.deepEqual(plain(store.videoSelected), ["two"]);
  const page = store.fetchPage({ page: 2 });
  assert.deepEqual(plain(store.videoSelected), []);
  pending[1].resolve(response(["four"], { page: 2 }));
  await page;
  assert.deepEqual(plain(store.videoList), ["four"]);
});

test("logout invalidates in-flight requests and resets library counts", async () => {
  const { store, pending } = setup();
  const request = store.fetchPage();
  store.clearStore();
  pending[0].resolve(response(["private"]));
  await request;
  assert.deepEqual(plain(store.videoList), []);
  assert.equal(store.totalVideos, null);
  assert.equal(store.listLoading, false);
});

test("errors can be retried and a removed last page follows the server's new page", async () => {
  const { store, pending } = setup();
  const failed = store.fetchPage({ page: 3 });
  pending[0].reject(new Error("offline"));
  await failed;
  assert.match(store.listError, /try again/i);
  const retry = store.fetchPage();
  pending[1].resolve(response(["last"], { page: 2, pages: 2 }));
  await retry;
  assert.equal(store.listOptions.page, 2);
  assert.equal(store.listError, "");
});

test("uploads invalidate the page without inserting an unsorted extra card", () => {
  const { store } = setup();
  store.replaceStore([{ id: "one" }]);
  store.totalVideos = 100;
  store.addToStore({ id: "new" });
  assert.deepEqual(plain(store.videoList), ["one"]);
  assert.equal(store.totalVideos, 101);
  assert.equal(store.listRevision, 1);
  store.deleteFromStore(["not-on-this-page"]);
  assert.deepEqual(plain(store.videoList), ["one"]);
});

function homeSetup() {
  const { store, pending } = setup();
  const timers = new Map();
  let timerId = 0;
  const document = { hidden: false, addEventListener() {}, removeEventListener() {} };
  const source = fs.readFileSync(path.join(__dirname, "../src/views/Home.vue"), "utf8")
    .match(/<script>([\s\S]*?)<\/script>/)[1]
    .replace(/^import .*;\r?\n/gm, "")
    .replace("export default", "module.exports =");
  const context = { module: { exports: {} }, TimeMixin: {}, ModalVideoUpload: {}, ModalVideoRename: {}, ModalVisualizationExport: {},
    mapStores: () => ({}), useVideoStore() {}, usePluginRunStore() {}, useUserStore() {}, document,
    setTimeout(fn, delay) { timers.set(++timerId, { fn, delay }); return timerId; },
    clearTimeout(id) { timers.delete(id); } };
  vm.runInNewContext(source, context);
  const component = context.module.exports;
  const home = { ...component.data(), videoStore: store, userStore: { loggedIn: true }, active: true };
  Object.defineProperty(home, "videos", { get: () => store.all });
  Object.entries(component.methods).forEach(([key, method]) => { home[key] = method.bind(home); });
  return { home, pending, timers, document, component };
}

test("polling starts only for visible active jobs and stops when they finish", async () => {
  const { home, pending, timers } = homeSetup();
  const first = home.refresh();
  const running = response(["active"]);
  running.data.entries[0].progress = { total: 2, completed: 1, active: 1 };
  pending[0].resolve(running);
  await first;
  assert.equal(timers.size, 1);
  assert.equal([...timers.values()][0].delay, 5000);
  const next = home.refresh(true);
  assert.equal(timers.size, 0);
  pending[1].resolve(response(["done"]));
  await next;
  assert.equal(timers.size, 0);
});

test("search is debounced and navigation invalidates pending loads", async () => {
  const { home, pending, timers, component } = homeSetup();
  home.searchInput = "n";
  home.queueSearch();
  home.searchInput = "news";
  home.queueSearch();
  assert.equal(timers.size, 1);
  assert.equal(pending.length, 0);
  [...timers.values()][0].fn();
  assert.equal(pending[0].options.params.search, "news");
  component.beforeDestroy.call(home);
  pending[0].resolve(response(["late"]));
  await new Promise(resolve => setImmediate(resolve));
  assert.deepEqual(plain(home.videoStore.videoList), []);
  assert.equal(timers.size, 0);
});

test("hidden tabs do not schedule progress polling", async () => {
  const { home, pending, timers, document } = homeSetup();
  document.hidden = true;
  const request = home.refresh();
  const running = response(["active"]);
  running.data.entries[0].progress.active = 1;
  pending[0].resolve(running);
  await request;
  assert.equal(timers.size, 0);
});

test("scoped timeline requests are not skipped during another load and preserve loaded segments", async () => {
  setActivePinia(createPinia());
  const pending = [];
  const source = fs.readFileSync(path.join(__dirname, "../src/store/timeline.js"), "utf8")
    .replace(/^import .*;\r?\n/gm, "")
    .replace("export const useTimelineStore =", "const useTimelineStore =");
  const context = { Vue, defineStore, module: { exports: {} }, config: { API_LOCATION: "/api" },
    usePluginRunResultStore: () => ({ get: () => null }),
    axios: { get(url, options) {
      return new Promise(resolve => pending.push({ url, options, resolve }));
    } } };
  vm.runInNewContext(source + "\nmodule.exports = useTimelineStore;", context);
  const store = context.module.exports();
  store.isLoading = true;
  store.updateStore([{ id: "timeline-one", timeline_segment_ids: ["segment-one"] }]);
  const first = store.fetchAll({ addResultsType: true, videoIds: ["video-one"] });
  const second = store.fetchAll({ addResultsType: true, videoIds: ["video-two"] });
  await store.fetchAll({ videoIds: [] });
  assert.equal(pending.length, 2);
  assert.equal(pending[1].options.params.video_ids, "video-two");
  pending[1].resolve({ data: { status: "ok", entries: [{ id: "timeline-two" }] } });
  pending[0].resolve({ data: { status: "ok", entries: [{ id: "timeline-one", name: "Loaded" }] } });
  await Promise.all([first, second]);
  assert.deepEqual(plain(store.get("timeline-one").timeline_segment_ids), ["segment-one"]);
  assert.equal(store.get("timeline-one").name, "Loaded");
  assert.ok(store.get("timeline-two"));
  assert.equal(store.isLoading, true);
});
