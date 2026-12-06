const initial = new URL(location.href);
let token = initial.searchParams.get('token') || '';
try {
  token ||= sessionStorage.getItem('nk_token') || localStorage.getItem('nk_token') || '';
  if (token) {
    sessionStorage.setItem('nk_token', token);
    localStorage.removeItem('nk_token');
  }
} catch (_) { /* Storage can be disabled. */ }
if (initial.searchParams.has('token')) {
  initial.searchParams.delete('token');
  history.replaceState(null, '', initial);
}

function qs(params) {
  const query = new URLSearchParams();
  Object.entries(params || {}).forEach(([key, value]) => {
    if (value !== undefined && value !== null && value !== '') query.set(key, value);
  });
  return query.size ? '?' + query.toString() : '';
}

async function request(path, options = {}) {
  const headers = { Accept: 'application/json' };
  if (token) headers.Authorization = 'Bearer ' + token;
  if (options.body) headers['Content-Type'] = 'application/json';
  const response = await fetch(path, { ...options, headers });
  if (!response.ok) throw new Error(path + ' HTTP ' + response.status);
  return response.json();
}

export function get(path, params) {
  return request(path + qs(params));
}

export function post(path, body) {
  return request(path, { method: 'POST', body: JSON.stringify(body || {}) });
}

export function connect(onEvent, onState) {
  let stream;
  let retry;
  let tries = 0;
  let stopped = false;
  const events = ['symbol', 'plan', 'settings', 'llm'];
  function open() {
    if (stopped) return;
    try {
      stream = new EventSource('/api/stream' + qs({ token }));
    } catch (_) {
      onState(false);
      return;
    }
    stream.addEventListener('hello', () => { tries = 0; onState(true); });
    events.forEach(event => stream.addEventListener(event, message => {
      try { onEvent(event, JSON.parse(message.data)); } catch (error) { console.error(error); }
    }));
    stream.onerror = () => {
      stream.close();
      if (stopped) return;
      onState(false);
      const delay = Math.min(20_000, 1000 * 2 ** Math.min(++tries, 5));
      retry = setTimeout(open, delay + Math.random() * 400);
    };
  }
  open();
  return () => {
    stopped = true;
    clearTimeout(retry);
    stream?.close();
  };
}
