'use strict';
const SERVER = 'http://127.0.0.1:8765';
let polling = false;
let agentPromise;
let connectionPromise;

async function reconnect() {
  if (!connectionPromise) connectionPromise = (async () => {
    const response = await fetch(SERVER + '/', { cache: 'no-store', signal: AbortSignal.timeout(10000) });
    if (!response.ok) throw new Error('Studio is unavailable');
    const html = await response.text();
    const token = html.match(/name="app-token" content="([^"]+)"/)?.[1];
    if (!token || token.length < 20) throw new Error('Invalid Studio connection');
    await chrome.storage.session.set({ connection: { token } });
  })().finally(() => { connectionPromise = null; });
  return connectionPromise;
}

async function context() {
  const saved = await chrome.storage.session.get(['connection', 'agent', 'active']);
  if (!saved.agent) {
    // Concurrent startup messages must share one identity.
    if (!agentPromise) agentPromise = (async () => {
      const agent = crypto.randomUUID();
      await chrome.storage.session.set({ agent });
      return agent;
    })().catch(error => { agentPromise = null; throw error; });
    saved.agent = await agentPromise;
  }
  return saved;
}

async function post(route, data, refreshed = false) {
  const { connection } = await context();
  if (!connection) throw new Error('Mở FillColoring Studio trong Chrome để kết nối lại.');
  const response = await fetch(SERVER + '/api/browser/' + route, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', 'X-App-Token': connection.token },
    body: JSON.stringify(data),
    signal: AbortSignal.timeout(15000)
  });
  const result = await response.json();
  // A restarted local server has a new token. A rejected request has not run,
  // so it is safe to refresh credentials and retry it once.
  if (response.status === 403 && !refreshed) {
    await reconnect();
    return post(route, data, true);
  }
  if (!response.ok) {
    const error = new Error(result.error || 'Mất kết nối Studio.');
    error.status = response.status;
    throw error;
  }
  return result;
}

async function report(active, data) {
  const { agent } = await context();
  const res = await post('report', { task_id: active.id, lease: active.lease, agent, ...data });
  if (res?.capture_now) captureAndUploadScreenshot(active?.tabId).catch(() => {});
  return res;
}

async function captureTabPng(preferredTabId) {
  try {
    let tab = null;
    if (preferredTabId) {
      tab = await chrome.tabs.get(preferredTabId).catch(() => null);
    }
    if (!tab) {
      const { active, studioWindowId } = await chrome.storage.session.get(['active', 'studioWindowId']);
      if (active?.tabId) tab = await chrome.tabs.get(active.tabId).catch(() => null);
      if (!tab && studioWindowId && chrome.tabs?.query) {
        const tabs = await chrome.tabs.query({ windowId: studioWindowId, active: true }).catch(() => []);
        tab = tabs[0] || null;
      }
      if (!tab && chrome.tabs?.query) {
        const tabs = await chrome.tabs.query({ active: true, lastFocusedWindow: true }).catch(() => []);
        tab = tabs[0] || null;
      }
    }
    if (!tab || !chrome.tabs?.captureVisibleTab) return null;
    if (!tab.active) {
      await chrome.tabs.update(tab.id, { active: true }).catch(() => {});
    }
    const dataUrl = await chrome.tabs.captureVisibleTab(tab.windowId, { format: 'png' });
    if (!dataUrl || !dataUrl.includes(',')) return null;
    return {
      screenshot: dataUrl.split(',')[1],
      page_url: tab.url || '',
      title: tab.title || ''
    };
  } catch (_) {
    return null;
  }
}

async function captureAndUploadScreenshot(preferredTabId, errorText = '') {
  const snap = await captureTabPng(preferredTabId);
  if (!snap?.screenshot) return null;
  const { agent } = await context();
  await post('screenshot', {
    agent,
    screenshot: snap.screenshot,
    page_url: snap.page_url,
    title: snap.title,
    error: errorText
  }).catch(() => {});
  return snap;
}

async function focusTaskTab(tabId) {
  if (!tabId) return;
  try {
    const { forceFocus = true } = await chrome.storage.session.get('forceFocus');
    if (!forceFocus) return;
    const tab = await chrome.tabs.get(tabId);
    if (!tab) return;
    await chrome.tabs.update(tabId, { active: true, highlighted: true });
    if (tab.windowId) {
      const win = await chrome.windows.get(tab.windowId).catch(() => null);
      const updateInfo = { focused: true };
      if (win && win.state === 'minimized') {
        updateInfo.state = 'normal';
      }
      await chrome.windows.update(tab.windowId, updateInfo);
    }
  } catch (_) {}
}

function isAiStudioPromptUrl(rawUrl) {
  try {
    const u = new URL(rawUrl);
    return u.origin === 'https://aistudio.google.com' && /^\/(?:u\/\d+\/)?(?:prompts|app)(?:\/|$)/.test(u.pathname);
  } catch (_) {
    return false;
  }
}

function matchesTaskTab(value, target) {
  try {
    const candidate = new URL(value);
    if (candidate.origin !== target.origin) return false;
    if (target.origin === 'https://gemini.google.com') {
      return candidate.pathname === target.pathname || candidate.pathname.startsWith(target.pathname + '/');
    }
    if (target.origin === 'https://aistudio.google.com') {
      // AI Studio rewrites /u/N/prompts/new_chat?model=... to /u/N/prompts/<chat_id> after Run.
      return /^\/(?:u\/\d+\/)?(?:prompts|app)(?:\/|$)/.test(candidate.pathname);
    }
    // Canva designs keep their exact pathname and search.
    return candidate.pathname === target.pathname && candidate.search === target.search;
  } catch (_) { return false; }
}

async function untrackAndCloseTab(tabId) {
  if (!tabId) return;
  if (typeof chrome.tabs?.remove === 'function') {
    try { await chrome.tabs.remove(tabId); } catch (_) {}
  }
  try {
    const { taskTabs = {} } = await chrome.storage.session.get('taskTabs');
    let changed = false;
    for (const [k, id] of Object.entries(taskTabs)) {
      if (id === tabId) {
        delete taskTabs[k];
        changed = true;
      }
    }
    if (changed) await chrome.storage.session.set({ taskTabs });
  } catch (_) {}
}

async function finishActiveTask(active, { closeTab = false } = {}) {
  await chrome.storage.session.remove('active');
  if (closeTab && active?.tabId) {
    await untrackAndCloseTab(active.tabId);
  }
}

async function sweepIdleAiStudioTabs(excludeTabId = null) {
  if (typeof chrome.tabs?.query !== 'function' || typeof chrome.tabs?.remove !== 'function') return;
  try {
    const { studioWindowId, active } = await chrome.storage.session.get(['studioWindowId', 'active']);
    if (!studioWindowId) return;
    const tabs = await chrome.tabs.query({ windowId: studioWindowId });
    for (const tab of tabs || []) {
      if (!tab?.id || tab.pinned) continue;
      if (excludeTabId && tab.id === excludeTabId) continue;
      if (active?.tabId && tab.id === active.tabId) continue;
      const tabUrl = tab.url || tab.pendingUrl || '';
      if (isAiStudioPromptUrl(tabUrl)) {
        await chrome.tabs.remove(tab.id).catch(() => {});
      }
    }
  } catch (_) {}
}

async function openTaskTab(task) {
  const target = new URL(task.url);
  const { taskTabs = {}, active } = await chrome.storage.session.get(['taskTabs', 'active']);
  if (active) throw new Error('A browser task is still active');
  const remainingTabs = {};
  // Only clean up tracked tool tabs, never unrelated user tabs.
  for (const [key, tabId] of Object.entries(taskTabs)) {
    const trackedUrl = key.replace(/^\d+#/, '');
    try {
      const old = await chrome.tabs.get(tabId);
      if (matchesTaskTab(old.url || old.pendingUrl || '', new URL(trackedUrl))) {
        await chrome.tabs.remove(tabId);
      }
    } catch (_) { /* Already closed or no longer accessible. */ }
  }
  await sweepIdleAiStudioTabs();
  // Create the task tab in the EXACT window where FillColoring Studio is currently open
  // This guarantees tabs (AI Studio, Canva, Gemini) stay on the same Virtual Desktop (e.g. Desktop 2)
  const { studioWindowId } = await chrome.storage.session.get('studioWindowId');
  const createProps = { url: 'about:blank', active: true };
  if (studioWindowId) {
    try {
      await chrome.windows.get(studioWindowId);
      createProps.windowId = studioWindowId;
    } catch (_) {}
  }
  const page = await chrome.tabs.create(createProps);
  const { image, ...metadata } = task;
  await chrome.storage.session.set({
    taskTabs: { ...remainingTabs, [`${page.id}#${target.href}`]: page.id },
    active: { ...metadata, tabId: page.id, started: Date.now() }
  });
  await chrome.tabs.update(page.id, { url: target.href, active: true, highlighted: true });
  await focusTaskTab(page.id);
  setTimeout(() => focusTaskTab(page.id), 500);
  setTimeout(() => focusTaskTab(page.id), 1500);
  return page;
}

async function tick() {
  if (polling) return;
  polling = true;
  let claimedTask = null;
  try {
    const { agent, connection, active } = await context();
    if (!connection) await reconnect();
    // Never claim a new task while holding an old active snapshot: the server
    // hands out each lease only once, so discarding that response stalls it.
    if (active) {
      if (active.tabId) {
        await focusTaskTab(active.tabId);
      }
      try {
        const payRes = await post('payload', { task_id: active.id, lease: active.lease, agent });
        if (payRes?.capture_now) await captureAndUploadScreenshot(active.tabId);
      } catch (error) {
        if (error.status !== 400) throw error;
        const latest = await context();
        if (latest.active?.id === active.id) {
          await chrome.storage.session.remove('active');
          await chrome.tabs.remove(active.tabId).catch(() => {});
        }
      }
      if ((await context()).active) {
        try {
          await chrome.tabs.get(active.tabId);
          return;
        } catch (_) {
          await report(active, { error: 'Tab tác vụ đã đóng. Hãy chạy lại bước hiện tại.' });
          await chrome.storage.session.remove('active');
        }
      }
    }
    const pollRes = await post('poll', { agent, capabilities: ['theme-prompts', 'gemini-image-hosts-v2', 'aistudio-resilient-v3', 'aistudio-resilient-v4', 'gemini-attach-v3', 'screen-scan-v1', 'aistudio-quota-switch-v1', 'aistudio-tab-cleanup-v1'] });
    if (pollRes?.capture_now) await captureAndUploadScreenshot();
    const { task } = pollRes;
    if (!task) return;
    claimedTask = task;
    const url = new URL(task.url);
    const isGemini = url.origin === 'https://gemini.google.com' && /^\/(?:u\/\d+\/)?app$/.test(url.pathname);
    const isAiStudio = url.origin === 'https://aistudio.google.com';
    const isCanva = (url.origin === 'https://www.canva.com' || url.origin === 'https://canva.com') && url.pathname.includes('/design/');
    if (!isGemini && !isAiStudio && !isCanva) {
      await report(task, { error: 'Địa chỉ Gemini, Google AI Studio hoặc Canva không hợp lệ.' });
      return;
    }
    await openTaskTab(task);
    const siteName = isCanva ? 'Canva' : (isAiStudio ? 'AI Studio' : 'Gemini');
    await report(task, { message: `Đã mở tab ${siteName} riêng. Đang chuẩn bị tải ảnh…` });
  } catch (error) {
    if (claimedTask) {
      await report(claimedTask, { error: 'Không mở được tab tác vụ: ' + error.message }).catch(() => {});
      await chrome.storage.session.remove('active');
    }
  } finally {
    polling = false;
  }
}

function matchesDomain(hostname, domain) {
  return hostname === domain || hostname.endsWith('.' + domain);
}

function hasImageSignature(bytes) {
  if (!bytes || bytes.length < 12) return false;
  // PNG
  if (bytes[0] === 0x89 && bytes[1] === 0x50 && bytes[2] === 0x4e && bytes[3] === 0x47) return true;
  // JPEG
  if (bytes[0] === 0xff && bytes[1] === 0xd8 && bytes[2] === 0xff) return true;
  // GIF
  if (bytes[0] === 0x47 && bytes[1] === 0x49 && bytes[2] === 0x46 && bytes[3] === 0x38) return true;
  // WebP (RIFF....WEBP)
  if (bytes[0] === 0x52 && bytes[1] === 0x49 && bytes[2] === 0x46 && bytes[3] === 0x46 &&
      bytes[8] === 0x57 && bytes[9] === 0x45 && bytes[10] === 0x42 && bytes[11] === 0x50) return true;
  return false;
}

async function imageData(url) {
  if (!url || typeof url !== 'string') return null;
  if (url.startsWith('blob:')) {
    const response = await fetch(url);
    const bytes = new Uint8Array(await response.arrayBuffer());
    let binary = '';
    for (let i = 0; i < bytes.length; i += 16384) binary += String.fromCharCode(...bytes.subarray(i, i + 16384));
    return btoa(binary);
  }
  const parsed = new URL(url);
  const hostname = parsed.hostname.toLowerCase();
  const allowedDomains = [
    'google.com',
    'googleusercontent.com',
    'ggpht.com',
    'gstatic.com',
    'googleapis.com',
    'canva.com',
    'canva-static.com',
    'canvamedia.com'
  ];
  const isAllowedHost = allowedDomains.some(domain => matchesDomain(hostname, domain));
  if (parsed.protocol !== 'https:' || !isAllowedHost) {
    throw new Error(`Ảnh không thuộc Gemini/AI Studio/Canva (${parsed.protocol}//${hostname}). Hãy tải ảnh trong tab và nhập kết quả có sẵn.`);
  }
  const response = await fetch(url, { credentials: 'include', signal: AbortSignal.timeout(60000) });
  if (!response.ok) throw new Error(`Không lấy được ảnh (HTTP ${response.status} từ ${hostname}). Hãy tải ảnh trong tab rồi dùng Nhập kết quả có sẵn.`);
  const type = (response.headers.get('content-type') || '').toLowerCase();
  const bytes = new Uint8Array(await response.arrayBuffer());
  if (!bytes.length) throw new Error(`Trang trả về ảnh rỗng (${hostname}).`);
  if (bytes.length > 18 * 1024 * 1024) throw new Error('Ảnh vượt quá 18 MB.');
  if (!type.startsWith('image/') && !hasImageSignature(bytes)) {
    throw new Error(`Trang chưa trả về file ảnh hợp lệ (${type || 'unknown'} từ ${hostname}).`);
  }
  let binary = '';
  for (let i = 0; i < bytes.length; i += 16384) binary += String.fromCharCode(...bytes.subarray(i, i + 16384));
  return btoa(binary);
}

async function dispatch(msg, sender) {
  if (sender.id !== chrome.runtime.id || !sender.tab) throw new Error('Nguồn yêu cầu không hợp lệ.');
  const origin = new URL(sender.url || sender.tab.url).origin;
  if (msg.type === 'studio-heartbeat') {
    if (origin !== SERVER || typeof msg.token !== 'string' || msg.token.length < 20) throw new Error('Kết nối không hợp lệ.');
    const forceFocus = msg.forceFocus !== false;
    const existing = await context();
    const update = {
      lastStudioTab: Date.now(),
      studioWindowId: sender.tab?.windowId,
      forceFocus
    };
    // Do not overwrite a refreshed token with one from an old Studio tab.
    if (!existing.connection) update.connection = { token: msg.token };
    await chrome.storage.session.set(update);
    if (!existing.active) {
      await sweepIdleAiStudioTabs();
    }
    await tick();
    return { ok: true, forceFocus };
  }
  if (msg.type === 'set-force-focus') {
    if (origin !== SERVER) throw new Error('Chỉ nhận cài đặt từ FillColoring Studio.');
    const forceFocus = msg.forceFocus !== false;
    await chrome.storage.session.set({ forceFocus });
    return { ok: true, forceFocus };
  }
  if (origin !== 'https://gemini.google.com' && origin !== 'https://aistudio.google.com' && origin !== 'https://www.canva.com' && origin !== 'https://canva.com') {
    throw new Error('Chỉ nhận phản hồi từ Gemini, Google AI Studio hoặc Canva.');
  }
  const { active } = await context();
  if (!active || active.tabId !== sender.tab.id) return { task: null, cancelled: true };
  if (msg.type === 'force-focus') {
    const tabId = active?.tabId || sender.tab?.id;
    if (tabId) await focusTaskTab(tabId);
    return { ok: true };
  }
  const shouldAutoCloseOnEnd = origin === 'https://aistudio.google.com' || origin === 'https://gemini.google.com';
  if (msg.type === 'gemini-ready' || msg.type === 'aistudio-ready' || msg.type === 'canva-ready') {
    if (active?.tabId) await focusTaskTab(active.tabId);
    const { agent } = await context();
    const response = await post('payload', { task_id: active.id, lease: active.lease, agent });
    if (response.task?.stage === 'theme-prompts' && !msg.capabilities?.includes('theme-prompts')) {
      const error = 'Tab Gemini đang dùng mã tiện ích cũ. Tải lại FillColoring Browser Bridge và mở lại tác vụ.';
      await report(active, { error, page_url: sender.url });
      await finishActiveTask(active, { closeTab: shouldAutoCloseOnEnd });
      return { error, cancelled: true };
    }
    return response;
  }
  if (msg.id !== active.id) return { cancelled: true };
  if (msg.type === 'aistudio-reopen') {
    if (origin !== 'https://aistudio.google.com') throw new Error('Invalid retry source');
    if (active.editorRetry) return { retried: false };
    const { agent } = await context();
    await post('payload', { task_id: active.id, lease: active.lease, agent });
    const { studioWindowId: reopenWinId } = await chrome.storage.session.get('studioWindowId');
    const reopenProps = { url: 'about:blank', active: true };
    if (reopenWinId) {
      try {
        await chrome.windows.get(reopenWinId);
        reopenProps.windowId = reopenWinId;
      } catch (_) {}
    }
    const page = await chrome.tabs.create(reopenProps);
    await chrome.storage.session.set({
      active: { ...active, tabId: page.id, editorRetry: true },
      taskTabs: { [`${page.id}#${active.url}`]: page.id }
    });
    await chrome.tabs.update(page.id, { url: active.url, active: true, highlighted: true });
    await focusTaskTab(page.id);
    setTimeout(() => focusTaskTab(page.id), 500);
    await chrome.tabs.remove(active.tabId).catch(() => {});
    return { retried: true };
  }
  if (msg.type === 'gemini-progress' || msg.type === 'aistudio-progress' || msg.type === 'canva-progress') {
    if (active?.tabId) await focusTaskTab(active.tabId);
    try {
      const result = await report(active, { message: msg.message, page_url: sender.url });
      if (result.cancelled) await finishActiveTask(active, { closeTab: shouldAutoCloseOnEnd });
      return result;
    } catch (error) {
      // Only a rejected lease ends the task; transport errors can recover.
      if (error.status === 400) {
        await finishActiveTask(active, { closeTab: shouldAutoCloseOnEnd });
        return { cancelled: true };
      }
      return { reconnecting: true };
    }
  }
  if (msg.type === 'gemini-error' || msg.type === 'aistudio-error' || msg.type === 'canva-error') {
    const snap = await captureTabPng(active.tabId);
    await report(active, {
      error: msg.error,
      page_url: sender.url,
      ...(msg.active_model ? { active_model: String(msg.active_model).slice(0, 120) } : {}),
      ...(snap?.screenshot ? { screenshot: snap.screenshot } : {})
    }).catch(() => {});
    await finishActiveTask(active, { closeTab: shouldAutoCloseOnEnd });
    return { ok: true };
  }
  if (msg.type === 'gemini-result' || msg.type === 'aistudio-result' || msg.type === 'canva-result') {
    try {
      const modelExtra = msg.active_model ? { active_model: String(msg.active_model).slice(0, 120) } : {};
      if (msg.text !== undefined) {
        const result = await report(active, { text: msg.text, page_url: sender.url, ...modelExtra });
        await finishActiveTask(active, { closeTab: shouldAutoCloseOnEnd });
        return result;
      }
      let raw = msg.image;
      if (!raw && msg.url) {
        raw = await imageData(msg.url);
      }
      if (raw) {
        if (typeof raw !== 'string' || raw.length > 26 * 1024 * 1024) throw new Error('Ảnh kết quả quá lớn.');
        const result = await report(active, { image: raw, page_url: sender.url, ...modelExtra });
        await finishActiveTask(active, { closeTab: shouldAutoCloseOnEnd });
        return result;
      }
      const result = await report(active, { message: msg.message || 'Đã xuất file tải xuống thành công', page_url: sender.url, ...modelExtra });
      await finishActiveTask(active, { closeTab: shouldAutoCloseOnEnd });
      return result;
    } catch (error) {
      await report(active, { error: error.message, page_url: sender.url }).catch(() => {});
      await finishActiveTask(active, { closeTab: shouldAutoCloseOnEnd });
      throw error;
    }
  }
  throw new Error('Thao tác không hỗ trợ.');
}

chrome.runtime.onMessage.addListener((msg, sender, reply) => {
  dispatch(msg, sender).then(reply).catch(error => reply({ error: error.message }));
  return true;
});

chrome.action.onClicked.addListener(() => chrome.tabs.create({ url: SERVER }));
chrome.alarms.create('heartbeat', { periodInMinutes: 0.5 });
chrome.alarms.onAlarm.addListener(alarm => {
  if (alarm.name === 'heartbeat') tick();
});
// Fast polling while the worker is awake; alarms restore it after suspension.
setInterval(tick, 5000);
// Periodically reinforce task tab focus to prevent background tab throttling during all steps
setInterval(async () => {
  try {
    const { active, forceFocus = true } = await chrome.storage.session.get(['active', 'forceFocus']);
    if (forceFocus && active?.tabId) {
      await focusTaskTab(active.tabId);
    }
  } catch (_) {}
}, 2000);
tick();
