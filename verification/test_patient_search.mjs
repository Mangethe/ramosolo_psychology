import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import vm from 'node:vm';

const source = await readFile(new URL('../static/js/patient-search.js', import.meta.url), 'utf8');
const elements = new Map();
const timers = [];
const formListeners = {};
const inputListeners = {};
const regionListeners = {};
let pageButtons = [];
let focusedButton = null;
const form = { action: '/med/patients/search', values: { csrf_token: 'synthetic-csrf' },
  addEventListener: (name, callback) => { formListeners[name] = callback; } };
const input = { value: '', closest: () => null,
  addEventListener: (name, callback) => { inputListeners[name] = callback; } };
const region = { innerHTML: '', attrs: {}, addEventListener: (name, callback) => { regionListeners[name] = callback; },
  setAttribute: (name, value) => { region.attrs[name] = value; }, querySelector: () => null,
  querySelectorAll: () => pageButtons, focus: () => { region.focused = true; } };
const status = { textContent: '' };
elements.set('patient-search-form', form);
elements.set('q', input);
elements.set('patient-search-results', region);
elements.set('patient-search-status', status);
const document = { activeElement: input, getElementById: id => elements.get(id) };
class FormDataMock {
  constructor(sourceForm) { this.values = { ...sourceForm.values }; }
  set(key, value) { this.values[key] = value; }
  get(key) { return this.values[key]; }
}
const fetches = [];
const window = {
  fetch: (url, options) => new Promise(resolve => fetches.push({ url, options, resolve })),
  AbortController,
  setTimeout: (callback, ms) => { timers.push({ callback, ms, cleared: false }); return timers.length - 1; },
  clearTimeout: id => { if (timers[id]) timers[id].cleared = true; }
};
vm.runInNewContext(source, { document, window, FormData: FormDataMock,
  AbortController, fetch: window.fetch });

input.value = 'older'; inputListeners.input();
input.value = 'latest'; inputListeners.input();
assert.equal(timers[0].ms, 300);
assert.equal(timers[0].cleared, true);
timers[1].callback();
await Promise.resolve();
assert.equal(fetches.length, 1);
input.value = 'newest'; inputListeners.input();
assert.equal(fetches[0].options.signal.aborted, true);
fetches[0].resolve({ ok: true, text: async () => '<div>STALE DURING DEBOUNCE</div>' });
await new Promise(resolve => setImmediate(resolve));
assert.doesNotMatch(region.innerHTML, /STALE DURING DEBOUNCE/);
timers[2].callback();
await Promise.resolve();
assert.equal(fetches.length, 2);
assert.equal(fetches[0].options.signal.aborted, true);

fetches[1].resolve({ ok: true, text: async () => '<div>NEWEST RESULT</div>' });
await new Promise(resolve => setImmediate(resolve));
await new Promise(resolve => setImmediate(resolve));
assert.match(region.innerHTML, /NEWEST RESULT/);
assert.doesNotMatch(region.innerHTML, /STALE DURING DEBOUNCE/);
assert.equal(region.attrs['aria-busy'], 'false');

const pageForm = { values: { csrf_token: 'synthetic-csrf', q: 'latest', page: '2' } };
const nextControl = { textContent: 'Next', closest: selector => selector === '.patient-page-form' ? pageForm : null };
document.activeElement = nextControl;
let prevented = false;
regionListeners.submit({ target: { closest: selector => selector === '.patient-page-form' ? pageForm : null },
  preventDefault: () => { prevented = true; } });
await Promise.resolve();
assert.equal(prevented, true);
assert.equal(fetches.length, 3);
const previousAfterPage = { textContent: 'Previous', focus: () => { focusedButton = 'Previous'; } };
const nextAfterPage = { textContent: 'Next', focus: () => { focusedButton = 'Next'; } };
pageButtons = [previousAfterPage, nextAfterPage];
fetches[2].resolve({ ok: true, text: async () => '<nav>Page 2</nav>' });
await new Promise(resolve => setImmediate(resolve));
assert.equal(focusedButton, 'Next');
