// dom_shim.mjs -- minimal browser surface for strudel modules under Node.
// Covers ONLY the module-load-time touches found by the spike's DOM probe
// (C:\forge\music\spike\probe_strudel_dom.mjs). Six touchpoints, all leaf helpers.
globalThis.window = globalThis;
if (typeof globalThis.addEventListener !== 'function') {
  globalThis.addEventListener = () => {};
  globalThis.removeEventListener = () => {};
}
try {
  if (!globalThis.navigator) {
    Object.defineProperty(globalThis, 'navigator', { value: { userAgent: 'node' }, configurable: true, writable: true });
  }
} catch {}
globalThis.localStorage = globalThis.localStorage || {
  getItem: () => null, setItem: () => {}, removeItem: () => {}, clear: () => {},
};
const fakeEl = () => ({
  style: {}, setAttribute() {}, appendChild(x) { return x; }, removeChild(x) { return x; },
  remove() {}, addEventListener() {}, removeEventListener() {}, click() {},
  getContext: () => null, dataset: {},
});
globalThis.document = globalThis.document || {
  getElementById: () => null,
  createElement: fakeEl,
  createElementNS: fakeEl,
  body: fakeEl(),
  head: fakeEl(),
  documentElement: fakeEl(),
  addEventListener() {}, removeEventListener() {},
  dispatchEvent() { return true; },
  createEvent: () => ({ initEvent() {}, initCustomEvent() {} }),
  createTextNode: (v) => ({ textContent: v }),
  createDocumentFragment: fakeEl,
  appendChild(x) { return x; }, removeChild(x) { return x; },
  querySelector: () => null, querySelectorAll: () => [],
  fonts: { ready: Promise.resolve() },
};
globalThis.URL.createObjectURL = globalThis.URL.createObjectURL || (() => 'blob:node');
globalThis.URL.revokeObjectURL = globalThis.URL.revokeObjectURL || (() => {});
export {};
