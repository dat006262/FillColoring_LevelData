const { test } = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const fs = require('node:fs');
const path = require('node:path');

function worker(fetch) {
  const state = { connection: { token: 'test-token' }, active: { id: 'task', lease: 'lease', tabId: 7 } };
  let identities = 0;
  const sandbox = {
    fetch, URL, AbortSignal, btoa, setInterval() {}, setTimeout() {},
    crypto: { randomUUID: () => `agent-${++identities}` },
    chrome: {
      storage: { session: {
        get: async () => ({ ...state }),
        set: async data => Object.assign(state, data),
        remove: async key => { delete state[key]; }
      } },
      runtime: { id: 'extension', onMessage: { addListener() {} } },
      action: { onClicked: { addListener() {} } },
      alarms: { create() {}, onAlarm: { addListener() {} } }
    }
  };
  vm.createContext(sandbox);
  vm.runInContext(fs.readFileSync(path.join(__dirname, '../chrome-extension/background.js'), 'utf8').replace(/\ntick\(\);\s*$/, ''), sandbox);
  return { sandbox, state };
}

const sender = { id: 'extension', tab: { id: 7 }, url: 'https://aistudio.google.com/prompts/test' };
test('old Gemini content script cannot claim a text task', async () => {
  const reports = [];
  const { sandbox, state } = worker(async (url, options) => {
    if (url.endsWith('/payload')) return { ok: true, json: async () => ({ task: { stage: 'theme-prompts' } }) };
    reports.push(JSON.parse(options.body));
    return { ok: true, json: async () => ({ accepted: true }) };
  });
  sandbox.chrome.tabs = { get: async () => ({ id: 7 }), update: async () => {} };
  const result = await sandbox.dispatch({ type: 'gemini-ready' }, { ...sender, url: 'https://gemini.google.com/app' });
  assert.equal(result.cancelled, true);
  assert.match(reports[0].error, /mã tiện ích cũ/);
  assert.equal(state.active, undefined);
});
test('Gemini text result reaches server and releases active task', async () => {
  const reports = [];
  const { sandbox, state } = worker(async (url, options) => {
    reports.push(JSON.parse(options.body));
    return { ok: true, json: async () => ({ accepted: true }) };
  });
  await sandbox.dispatch({ type: 'gemini-result', id: 'task', text: '["Sea", "Sky"]' },
    { ...sender, url: 'https://gemini.google.com/app/chat' });
  assert.equal(reports.length, 1);
  assert.equal(reports[0].text, '["Sea", "Sky"]');
  assert.equal(reports[0].image, undefined);
  assert.equal(state.active, undefined);
});
test('server restart refreshes credentials and retries rejected request once', async () => {
  const token = 'new-server-token-123456789';
  let posts = 0;
  const { sandbox, state } = worker(async (url, options) => {
    if (url.endsWith('/')) return { ok: true, text: async () => `<meta name="app-token" content="${token}">` };
    posts++;
    if (posts === 1) return { ok: false, status: 403, json: async () => ({ error: 'Expired token' }) };
    assert.equal(options.headers['X-App-Token'], token);
    return { ok: true, json: async () => ({ task: null }) };
  });
  await sandbox.post('poll', { agent: 'agent' });
  assert.equal(posts, 2);
  assert.equal(state.connection.token, token);
});

test('background polling connects without a Studio tab heartbeat', async () => {
  let polls = 0;
  const { sandbox, state } = worker(async url => {
    if (url.endsWith('/')) return { ok: true, text: async () => '<meta name="app-token" content="background-token-123456789">' };
    polls++;
    return { ok: true, json: async () => ({ task: null }) };
  });
  delete state.connection;
  delete state.active;
  await sandbox.tick();
  assert.ok(state.connection);
  assert.equal(polls, 1);
});

test('concurrent initialization uses one agent', async () => {
  const { sandbox } = worker();
  const results = await Promise.all(Array.from({ length: 10 }, () => sandbox.context()));
  assert.equal(new Set(results.map(r => r.agent)).size, 1);
});

test('transport failure preserves active task and next heartbeat recovers', async () => {
  let failing = true;
  const { sandbox, state } = worker(async () => {
    if (failing) throw new Error('Network unavailable');
    return { ok: true, json: async () => ({ accepted: true }) };
  });
  const msg = { type: 'aistudio-progress', id: 'task', message: 'working' };
  assert.equal((await sandbox.dispatch(msg, sender)).reconnecting, true);
  assert.ok(state.active);
  failing = false;
  assert.equal((await sandbox.dispatch(msg, sender)).accepted, true);
});

test('invalid lease clears active task', async () => {
  const { sandbox, state } = worker(async () => ({ ok: false, status: 400, json: async () => ({ error: 'Invalid lease' }) }));
  assert.equal((await sandbox.dispatch({ type: 'aistudio-progress', id: 'task' }, sender)).cancelled, true);
  assert.equal(state.active, undefined);
});

test('new run closes idle tracked tabs and creates a fresh tab', async () => {
  const { sandbox, state } = worker();
  delete state.active;
  const url = 'https://aistudio.google.com/prompts/one';
  state.taskTabs = { [url]: 21 };
  const removed = [];
  let created = 0;
  sandbox.chrome.tabs = {
    get: async id => ({ id, url }),
    remove: async id => removed.push(id),
    create: async () => ({ id: 30 + created++, url: 'about:blank' }),
    update: async (id, options) => {
      assert.equal(state.active.tabId, id);
      assert.equal(options.url, url);
    }
  };
  await sandbox.openTaskTab({ id: 'first', url });
  delete state.active;
  await sandbox.openTaskTab({ id: 'second', url });
  assert.deepEqual(removed, [21, 30]);
  assert.equal(created, 2);
  assert.equal(state.active.tabId, 31);
});

test('active work prevents tab cleanup and new task', async () => {
  const { sandbox } = worker();
  await assert.rejects(sandbox.openTaskTab({ url: 'https://aistudio.google.com/prompts/one' }), /still active/);
});

test('closed or repurposed tabs do not block a fresh tab', async () => {
  const { sandbox, state } = worker();
  delete state.active;
  const url = 'https://aistudio.google.com/prompts/one';
  state.taskTabs = { [url]: 21, 'https://gemini.google.com/app': 22 };
  sandbox.chrome.tabs = {
    get: async id => {
      if (id === 21) throw new Error('Closed');
      return { id, url: 'https://example.com/' };
    },
    remove: async () => { throw new Error('Should not remove repurposed tab'); },
    create: async () => ({ id: 23 }),
    update: async () => {}
  };
  await sandbox.openTaskTab({ id: 'new', url });
  assert.equal(state.active.tabId, 23);
});

test('missing editor reopens same task once', async () => {
  const { sandbox, state } = worker(async () => ({ok:true, json:async () => ({task:{id:'task'}})}));
  state.active.url = 'https://aistudio.google.com/prompts/test';
  let created = 0;
  const removed = [];
  sandbox.chrome.tabs = {
    create: async () => { created++; return {id:99}; },
    update: async (id, opts) => { assert.equal(state.active.tabId, id); assert.equal(opts.url, state.active.url); },
    remove: async id => removed.push(id)
  };
  assert.equal((await sandbox.dispatch({type:'aistudio-reopen',id:'task'}, sender)).retried, true);
  assert.deepEqual(removed,[7]);
  assert.equal(state.active.id,'task');
  assert.equal((await sandbox.dispatch({type:'aistudio-reopen',id:'task'}, {...sender,tab:{id:99}})).retried,false);
  assert.equal(created,1);
});

test('stale active task is cleared before claiming the next loop', async () => {
  const calls = [];
  const url = 'https://aistudio.google.com/prompts/new';
  const { sandbox, state } = worker(async route => {
    calls.push(route.split('/').pop());
    if (route.endsWith('/payload')) return {ok:false,status:400,json:async()=>({error:'Finished'})};
    if (route.endsWith('/poll')) {
      assert.equal(state.active, undefined);
      return {ok:true,json:async()=>({task:{id:'next',lease:'next-lease',url}})};
    }
    return {ok:true,json:async()=>({accepted:true})};
  });
  const removed = [];
  sandbox.chrome.tabs = {
    remove: async id => removed.push(id),
    create: async () => ({id:88}),
    update: async () => {}
  };
  await sandbox.tick();
  assert.deepEqual(calls,['payload','poll','report']);
  assert.deepEqual(removed,[7]);
  assert.equal(state.active.id,'next');
  assert.equal(state.active.tabId,88);
});

test('live active task does not claim a queued task', async () => {
  const calls = [];
  const { sandbox } = worker(async route => {
    calls.push(route.split('/').pop());
    return {ok:true,json:async()=>({task:{id:'task'}})};
  });
  sandbox.chrome.tabs = {get:async()=>({id:7})};
  await sandbox.tick();
  assert.deepEqual(calls,['payload']);
});

test('imageData accepts Google/Gemini/Canva image hosts and PNG octet-stream fallback', async () => {
  const pngBytes = new Uint8Array([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a, 0x00, 0x00, 0x00, 0x0d]);
  const allowedUrls = [
    'https://lh3.googleusercontent.com/gg-dl/sample=s1024',
    'https://googleusercontent.com/image_generation_content/0',
    'https://lh3.ggpht.com/sample-image',
    'https://contribution.usercontent.google.com/download?id=1',
    'https://lh3.google.com/u/2/d/sample',
    'https://storage.googleapis.com/bucket/sample.png',
    'https://encrypted-tbn0.gstatic.com/images?q=tbn:1',
    'https://export-download.canva.com/sample.png'
  ];
  for (const url of allowedUrls) {
    const { sandbox } = worker(async () => ({
      ok: true,
      headers: { get: () => 'application/octet-stream' },
      arrayBuffer: async () => pngBytes.buffer
    }));
    const encoded = await sandbox.imageData(url);
    assert.equal(encoded, Buffer.from(pngBytes).toString('base64'), url);
  }
});

test('imageData rejects untrusted hosts, non-https URLs, and non-image HTML payloads with host details', async () => {
  const { sandbox } = worker(async () => ({
    ok: true,
    headers: { get: () => 'text/html; charset=utf-8' },
    arrayBuffer: async () => new TextEncoder().encode('<html>login</html>').buffer
  }));
  for (const badUrl of [
    'http://lh3.googleusercontent.com/sample.png',
    'https://googleusercontent.com.evil.test/sample.png',
    'https://evilgoogle.com/sample.png',
    'https://example.com/sample.png'
  ]) {
    await assert.rejects(sandbox.imageData(badUrl), /Ảnh không thuộc Gemini\/AI Studio\/Canva \(.+?\)/);
  }
  await assert.rejects(
    sandbox.imageData('https://lh3.ggpht.com/login-redirect'),
    /Trang chưa trả về file ảnh hợp lệ \(text\/html; charset=utf-8 từ lh3\.ggpht\.com\)/
  );
});

test('studio-heartbeat from an old Studio tab does not overwrite a refreshed connection token', async () => {
  const { sandbox, state } = worker(async () => ({ ok: true, json: async () => ({ task: null }) }));
  delete state.active;
  state.connection = { token: 'fresh-refreshed-token-1234567890' };
  const studioSender = { id: 'extension', tab: { id: 3, windowId: 12 }, url: 'http://127.0.0.1:8765/' };
  await sandbox.dispatch({ type: 'studio-heartbeat', token: 'stale-old-tab-token-0000000000', forceFocus: true }, studioSender);
  assert.equal(state.connection.token, 'fresh-refreshed-token-1234567890');
  assert.equal(state.studioWindowId, 12);
});

test('aistudio-error automatically captures and attaches visible tab screenshot', async () => {
  const reports = [];
  const { sandbox, state } = worker(async (_url, options) => {
    reports.push(JSON.parse(options.body));
    return { ok: true, json: async () => ({ accepted: true }) };
  });
  sandbox.chrome.tabs = {
    get: async id => ({ id, windowId: 5, active: true, url: 'https://aistudio.google.com/prompts/test', title: 'AI Studio' }),
    captureVisibleTab: async () => 'data:image/png;base64,U0NSRUVOU0hPVA=='
  };
  await sandbox.dispatch({ type: 'aistudio-error', id: 'task', error: 'Quota exceeded' }, sender);
  assert.equal(reports.length, 1);
  assert.equal(reports[0].error, 'Quota exceeded');
  assert.equal(reports[0].screenshot, 'U0NSRUVOU0hPVA==');
  assert.equal(state.active, undefined);
});

test('aistudio-result and aistudio-error immediately close the finished AI Studio tab', async () => {
  const events = [];
  const { sandbox, state } = worker(async (_url, options) => {
    const body = JSON.parse(options.body);
    events.push(body.error ? 'report-error' : 'report-image');
    return { ok: true, json: async () => ({ accepted: true }) };
  });
  state.taskTabs = { '7#https://aistudio.google.com/u/4/prompts/new_chat?model=gemini-nano-banana-3': 7 };
  sandbox.chrome.tabs = {
    get: async id => ({ id, windowId: 5, active: true, url: 'https://aistudio.google.com/u/4/prompts/1AbCdEf', title: 'AI Studio' }),
    captureVisibleTab: async () => {
      events.push('screenshot');
      return 'data:image/png;base64,U0NSRUVOU0hPVA==';
    },
    remove: async id => { events.push(`remove:${id}`); }
  };

  // 1. Success path: reports image first, then closes tab 7 and clears taskTabs
  await sandbox.dispatch({ type: 'aistudio-result', id: 'task', image: 'aGVsbG8=' }, sender);
  assert.deepEqual(events, ['report-image', 'remove:7']);
  assert.equal(state.active, undefined);
  assert.deepEqual(state.taskTabs, {});

  // 2. Error / Quota path: captures screenshot first, reports error, then closes tab 8
  events.length = 0;
  state.active = { id: 'task2', lease: 'lease2', tabId: 8 };
  state.taskTabs = { '8#https://aistudio.google.com/u/4/prompts/new_chat': 8 };
  await sandbox.dispatch({ type: 'aistudio-error', id: 'task2', error: 'Quota exceeded' }, { ...sender, tab: { id: 8 } });
  assert.deepEqual(events, ['screenshot', 'report-error', 'remove:8']);
  assert.equal(state.active, undefined);
  assert.deepEqual(state.taskTabs, {});
});

test('openTaskTab closes tracked AI Studio tab even after URL rewrites from new_chat to prompt ID', async () => {
  const { sandbox, state } = worker();
  delete state.active;
  const initialUrl = 'https://aistudio.google.com/u/4/prompts/new_chat?model=gemini-nano-banana-3';
  const redirectedUrl = 'https://aistudio.google.com/u/4/prompts/1xYzSavedPromptId999';
  state.taskTabs = { [`41#${initialUrl}`]: 41 };
  const removed = [];
  sandbox.chrome.tabs = {
    get: async id => ({ id, url: redirectedUrl }),
    remove: async id => removed.push(id),
    create: async () => ({ id: 42, url: 'about:blank' }),
    update: async () => {}
  };
  await sandbox.openTaskTab({ id: 'next-step', url: 'https://www.canva.com/design/DAHa8kUkuLo/edit' });
  assert.deepEqual(removed, [41]);
  assert.equal(state.active.tabId, 42);
});

test('idle studio-heartbeat sweeps leftover unpinned AI Studio prompt tabs in Studio window only', async () => {
  const { sandbox, state } = worker(async () => ({ ok: true, json: async () => ({ task: null }) }));
  delete state.active;
  const removed = [];
  sandbox.chrome.tabs = {
    query: async ({ windowId }) => {
      assert.equal(windowId, 12);
      return [
        { id: 3, url: 'http://127.0.0.1:8765/', pinned: false },
        { id: 51, url: 'https://aistudio.google.com/u/4/prompts/new_chat?model=gemini-nano-banana-3', pinned: false },
        { id: 52, url: 'https://aistudio.google.com/u/4/prompts/1LeftoverChatId888', pinned: false },
        { id: 53, url: 'https://aistudio.google.com/u/4/prompts/1PinnedKeepMe', pinned: true },
        { id: 54, url: 'https://aistudio.google.com/apikey', pinned: false },
        { id: 55, url: 'https://www.canva.com/design/DAHa8kUkuLo/edit', pinned: false }
      ];
    },
    remove: async id => removed.push(id)
  };
  const studioSender = { id: 'extension', tab: { id: 3, windowId: 12 }, url: 'http://127.0.0.1:8765/' };
  await sandbox.dispatch({ type: 'studio-heartbeat', token: 'fresh-refreshed-token-1234567890', forceFocus: true }, studioSender);
  assert.deepEqual(removed, [51, 52]);
});
