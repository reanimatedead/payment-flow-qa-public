// k6 load test for the HR app, shaped like the UI's real use during the evaluation period.
// Run (see perf/README.md):  k6 run -e BASE_URL=http://localhost:8000 -e ACTORS=out/actors.json -e OUT=results/run.json perf/hr_load.js
//
// Who does what (rates are ASSUMPTIONS, derived in perf/README.md):
//   manager_list   a manager opens the screen -> GET /api/employees (the UI calls this at login)
//   manager_view   ...then opens one direct report's evaluations
//   update         ...and saves it (PUT, as that manager, on their own report)
//   hr_search      hr types the first characters of a name
//   hr_list        hr opens the screen -> GET /api/employees for the whole company
// Before 2026-12-16 this file only sent hr searches and hr updates, and the seed had no managers,
// so it never measured what the screen actually loads (finding K2 of the 2026-12-14 review).
import http from 'k6/http';
import { check } from 'k6';
import { Trend } from 'k6/metrics';

const BASE = __ENV.BASE_URL || 'http://localhost:8000';
const actors = JSON.parse(open(__ENV.ACTORS || './out/actors.json'));
const MANAGER_RPS = Number(__ENV.MANAGER_RPS || 35);  // see perf/README.md; measured at 70
const UPDATE_RPS = Number(__ENV.UPDATE_RPS || 10);
const HR_SEARCH_RPS = Number(__ENV.HR_SEARCH_RPS || 10);
const HR_LIST_RPS = Number(__ENV.HR_LIST_RPS || 1);
const DURATION = __ENV.DURATION || '60s';

const listBytes = new Trend('list_bytes');  // size of the employee list the screen downloads

const rate = (exec, r, pre, max) => ({
  executor: 'constant-arrival-rate', exec, rate: r, timeUnit: '1s', duration: DURATION,
  preAllocatedVUs: pre, maxVUs: max,
});

export const options = {
  scenarios: {
    manager_open: rate('managerOpen', MANAGER_RPS, 50, 300),
    update: rate('update', UPDATE_RPS, 20, 150),
    hr_search: rate('hrSearch', HR_SEARCH_RPS, 10, 100),
    hr_list: rate('hrList', HR_LIST_RPS, 5, 60),
  },
  thresholds: {
    'http_req_duration{endpoint:manager_list}': ['p(95)<500'],
    'http_req_duration{endpoint:manager_view}': ['p(95)<500'],
    'http_req_duration{endpoint:update}': ['p(95)<500'],
    'http_req_duration{endpoint:hr_search}': ['p(95)<500'],
    'http_req_duration{endpoint:hr_list}': ['p(95)<500'],
    'list_bytes{who:hr}': ['p(95)<200000'],  // the first screen must stay well under 200 KB
    'list_bytes{who:manager}': ['p(95)<200000'],  // also makes k6 report this sub-metric at all
    http_req_failed: ['rate<0.01'],
  },
  summaryTrendStats: ['avg', 'med', 'p(90)', 'p(95)', 'p(99)', 'max'],
};

const auth = (token) => ({ Authorization: `Bearer ${token}`, 'Content-Type': 'application/json' });
const pickManager = () => actors.managers[Math.floor(Math.random() * actors.managers.length)];

export function managerOpen() {
  const m = pickManager();
  const list = http.get(`${BASE}/api/employees`, { headers: auth(m.token), tags: { endpoint: 'manager_list' } });
  listBytes.add(list.body ? list.body.length : 0, { who: 'manager' });
  check(list, {
    'manager list 200': (r) => r.status === 200,
    'manager sees self + 9 reports': (r) => r.status === 200 && r.json('employees').length === 10,
  });
  const i = Math.floor(Math.random() * m.reports.length);
  const view = http.get(`${BASE}/api/employees/${m.reports[i]}/evaluations`,
    { headers: auth(m.token), tags: { endpoint: 'manager_view' } });
  check(view, { 'manager view 200': (r) => r.status === 200 });
}

export function update() {
  const m = pickManager();
  const id = m.evaluations[Math.floor(Math.random() * m.evaluations.length)];
  const body = JSON.stringify({ score: 1 + Math.floor(Math.random() * 5), comment: `k6 ${Date.now()}` });
  const res = http.put(`${BASE}/api/evaluations/${id}`, body, { headers: auth(m.token), tags: { endpoint: 'update' } });
  check(res, { 'update 200': (r) => r.status === 200 });
}

export function hrSearch() {
  // "Type the first few characters of a name": 4 digits -> 100 hits, 5 digits -> 10 hits.
  const digits = Math.random() < 0.5 ? 4 : 5;
  const n = Math.floor(Math.random() * Math.min(actors.big_tenant_size, 10 ** 6) / 10 ** (6 - digits));
  const q = '社員' + String(n).padStart(digits, '0');
  const res = http.get(`${BASE}/api/employees?q=${encodeURIComponent(q)}`,
    { headers: auth(actors.hr_token), tags: { endpoint: 'hr_search' } });
  check(res, { 'hr search 200': (r) => r.status === 200 });
}

export function hrList() {
  const res = http.get(`${BASE}/api/employees`, { headers: auth(actors.hr_token), tags: { endpoint: 'hr_list' } });
  listBytes.add(res.body ? res.body.length : 0, { who: 'hr' });
  check(res, { 'hr list 200': (r) => r.status === 200 });
}

// Keep only numbers (no tokens, no IDs) in the saved result.
export function handleSummary(data) {
  const pick = (m) => (data.metrics[m] ? data.metrics[m].values : null);
  const endpoints = ['manager_list', 'manager_view', 'update', 'hr_search', 'hr_list'];
  const out = {
    config: { base_url: BASE, manager_rps: MANAGER_RPS, update_rps: UPDATE_RPS, hr_search_rps: HR_SEARCH_RPS,
              hr_list_rps: HR_LIST_RPS, duration: DURATION, big_tenant_size: actors.big_tenant_size,
              load_test_managers: actors.managers.length },
    ms: Object.fromEntries(endpoints.map((e) => [e, pick(`http_req_duration{endpoint:${e}}`)])),
    list_bytes_hr: pick('list_bytes{who:hr}'),
    list_bytes_manager: pick('list_bytes{who:manager}'),
    http_req_failed: pick('http_req_failed'),
    http_reqs: pick('http_reqs'),
    dropped_iterations: pick('dropped_iterations'),
    checks: pick('checks'),
    thresholds: Object.fromEntries(Object.entries(data.metrics)
      .filter(([, m]) => m.thresholds)
      .map(([name, m]) => [name, Object.fromEntries(Object.entries(m.thresholds).map(([t, v]) => [t, v.ok]))])),
  };
  const line = (k, v) => `${k}: ${v ? `p95=${v['p(95)'].toFixed(1)}ms p99=${v['p(99)'].toFixed(1)}ms avg=${v.avg.toFixed(1)}ms max=${v.max.toFixed(1)}ms` : 'n/a'}`;
  const bytes = (k, v) => `${k}: ${v ? `p95=${Math.round(v['p(95)'])} bytes max=${Math.round(v.max)}` : 'n/a'}`;
  const text = [...endpoints.map((e) => line(e, out.ms[e])),
    bytes('hr list size', out.list_bytes_hr), bytes('manager list size', out.list_bytes_manager),
    `failed rate: ${out.http_req_failed ? out.http_req_failed.rate : 'n/a'}  checks passed: ${out.checks ? out.checks.rate : 'n/a'}`,
    `requests: ${out.http_reqs ? out.http_reqs.count : 'n/a'}  dropped: ${out.dropped_iterations ? out.dropped_iterations.count : 0}`,
    `thresholds: ${JSON.stringify(out.thresholds)}`].join('\n') + '\n';
  const files = { stdout: text };
  if (__ENV.OUT) files[__ENV.OUT] = JSON.stringify(out, null, 2);
  return files;
}
