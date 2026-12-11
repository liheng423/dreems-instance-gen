// Run with: node interactive_visualizer/check_task_endpoints.js
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const elements = new Map();
const element = () => ({ checked: true, value: 86400, children: [], style: {}, dataset: {},
  classList: { toggle() {} }, addEventListener() {}, append(...items) { this.children.push(...items); },
  replaceChildren(...items) { this.children = items; } });
const document = { getElementById(id) { if (!elements.has(id)) elements.set(id, element()); return elements.get(id); },
  createElement: element, createDocumentFragment: element, querySelectorAll() { return []; } };
const layer = () => ({ addTo(group) { group?.layers?.push(this); return this; }, bindPopup(value) { this.popup = value; return this; }, on() { return this; } });
const layerGroup = () => ({ layers: [], addTo() { return this; }, clearLayers() { this.layers = []; } });
const map = { setView() { return this; }, fitBounds() {}, hasLayer() { return true; }, removeLayer() {} };
const L = { map: () => map, control: { zoom: layer, scale: layer }, tileLayer: layer,
  layerGroup, circleMarker: layer, polyline: layer, latLngBounds: () => ({ pad() { return this; } }) };
const context = vm.createContext({ document, L });
for (const file of ['reqreate.js', 'busline.js'])
  vm.runInContext(fs.readFileSync(path.join(__dirname, file), 'utf8'), context);
const read = (folder) => JSON.parse(fs.readFileSync(path.join(__dirname, '..', 'data', 'requests', folder, 'requests.json')));
const sfbs = read('sfbs_550_0001');
const dar = read('dar_Esch_0001');
context.sfbs = sfbs;
context.dar = dar;
assert.equal(vm.runInContext('read_reqs(sfbs).length', context), 21);
assert.equal(vm.runInContext('read_reqs(dar).length', context), 95);
assert.equal(vm.runInContext('is_sfbs(sfbs.requests[1])', context), true);
assert.equal(vm.runInContext('is_sfbs(Object.values(dar.requests)[0])', context), false);
vm.runInContext('show_req(sfbs.requests[1], false)', context);
assert.match(elements.get('req-details').textContent, /Board at .*Alight at/s);
assert.doesNotMatch(elements.get('req-details').textContent, /drive pickup node/);
const stops = JSON.parse(fs.readFileSync(path.join(__dirname, '..', 'outputs', 'buslines', '550', 'stops.json')));
context.stops = stops;
vm.runInContext('load_busline(stops, "stops_550.json"); show_req(sfbs.requests[1], false)', context);
assert.ok(vm.runInContext('sel_layer.layers.length', context) >= 7);
assert.match(elements.get('req-details').textContent, /Estimated walk:/);
vm.runInContext('show_req(Object.values(dar.requests)[0], false)', context);
assert.match(elements.get('req-details').textContent, /Node \d+.*Node \d+/s);
assert.doesNotMatch(elements.get('req-details').textContent, /Estimated walk:/);
const scheduled_sfbs_request = Object.values(sfbs.requests).find((req) =>
  typeof req.boarding_stop_id === 'string' && typeof req.alighting_stop_id === 'string');
assert.ok(scheduled_sfbs_request);
const unscheduled_request = Object.fromEntries(Object.entries(scheduled_sfbs_request)
  .filter(([field]) => !field.startsWith('boarding_') && !field.startsWith('alighting_')));
const unscheduled_requests = { [unscheduled_request.reqid]: unscheduled_request };
const unscheduled = { 'num_data:': Object.keys(unscheduled_requests).length,
  requests: unscheduled_requests };
context.unscheduled = unscheduled;
context.unscheduled_request = unscheduled_request;
assert.equal(vm.runInContext('read_reqs(unscheduled).length', context), unscheduled['num_data:']);
assert.equal(vm.runInContext('is_sfbs(unscheduled.requests[unscheduled_request.reqid])', context), true);
vm.runInContext('show_req(unscheduled_request, false)', context);
assert.match(elements.get('req-details').textContent, /Passenger pickup → Passenger dropoff/);
console.log('DAR and SFBS endpoint checks passed.');
