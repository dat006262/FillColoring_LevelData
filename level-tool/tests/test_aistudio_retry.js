const { test } = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const fs = require('node:fs');
const path = require('node:path');
const source = fs.readFileSync(path.join(__dirname, '../chrome-extension/aistudio.js'), 'utf8');
const helper = source.slice(source.indexOf('  async function retryInternalError('), source.indexOf('  async function run()'));
function setup(text, live = true) {
  const storage = new Map([['marker', 'sent']]);
  let navigations = 0;
  const ctx = {
    check() {}, visible: () => true,
    querySelectorAllDeep: () => [{ innerText: text, closest: () => null }],
    showStatus() {}, message: async () => ({ task: live ? { id: 'task' } : null }),
    task: { id: 'task', url: 'https://aistudio.google.com/prompts/test' },
    sessionStorage: { getItem: k => storage.get(k), setItem: (k,v) => storage.set(k,v), removeItem: k => storage.delete(k) },
    heartbeat: null, clearInterval() {},
    location: { replace: url => { assert.equal(url, ctx.task.url); navigations++; } }
  };
  vm.createContext(ctx); vm.runInContext(helper, ctx);
  return { ctx, storage, count: () => navigations };
}
test('internal error retries once and clears submission guard', async () => {
  const { ctx, storage, count } = setup('An internal error has occurred.');
  assert.equal(await ctx.retryInternalError('marker'), true);
  assert.equal(storage.has('marker'), false);
  await assert.rejects(ctx.retryInternalError('marker'), /Đã thử lại 1 lần/);
  assert.equal(count(), 1);
});
test('ordinary timeout does not retry', async () => {
  const { ctx, count } = setup('Something else');
  assert.equal(await ctx.retryInternalError('marker'), false);
  assert.equal(count(), 0);
});
test('expired task cannot retry', async () => {
  const { ctx, storage, count } = setup('An internal error has occurred.', false);
  assert.equal(await ctx.retryInternalError('marker'), false);
  assert.equal(storage.get('marker'), 'sent');
  assert.equal(count(), 0);
});

test('welcome popup appearing during ten-second wait is dismissed', async () => {
  let now = 0, closed = false, clicks = 0;
  const button = { disabled: false, innerText: 'Continue', getAttribute: () => null, click() { clicks++; closed = true; } };
  const dialog = { innerText: 'Welcome to AI Studio' };
  const ctx = {
    Date: { now: () => now }, check() {}, showStatus() {}, visible: () => true,
    sleep: async ms => { now += ms; },
    querySelectorAllDeep: (selector, root) => root ? [button] : (now >= 5000 && !closed ? [dialog] : []),
    waitFor: async fn => { assert.equal(fn(), true); }
  };
  vm.createContext(ctx);
  vm.runInContext(source.slice(source.indexOf('  async function dismissWelcomePopup('), source.indexOf('  async function run()')), ctx);
  await ctx.dismissWelcomePopup();
  assert.equal(clicks, 1);
  assert.ok(now >= 10000);
});

test('detectFatalError catches new quota/safety/overload errors and ignores previous or internal errors', () => {
  const errHelpers = source.slice(source.indexOf('  const AI_STUDIO_ERROR_PATTERNS ='), source.indexOf('  async function retryInternalError('));
  const oldEl = { innerText: 'Rate limit exceeded', closest: () => null };
  const internalEl = { innerText: 'An internal error has occurred.', closest: () => null };
  const newEl = { innerText: 'Model is overloaded, please try again later.', closest: () => null };
  const ctx = {
    visible: () => true,
    querySelectorAllDeep: () => [oldEl, internalEl, newEl]
  };
  vm.createContext(ctx);
  vm.runInContext(errHelpers, ctx);
  assert.match(ctx.detectFatalError(new Set([oldEl])), /model is overloaded/i);
  assert.equal(ctx.detectFatalError(new Set([oldEl, newEl])), null);
});

test('dismissBlockingDialogsOnce closes late Welcome dialog immediately', () => {
  const errHelpers = source.slice(source.indexOf('  const AI_STUDIO_ERROR_PATTERNS ='), source.indexOf('  async function retryInternalError('));
  let clicked = 0;
  const btn = { disabled: false, innerText: 'Continue', getAttribute: () => null, click() { clicked++; } };
  const dialog = { innerText: 'Welcome to AI Studio' };
  const ctx = {
    visible: () => true,
    querySelectorAllDeep: (_sel, root) => (root ? [btn] : [dialog])
  };
  vm.createContext(ctx);
  vm.runInContext(errHelpers, ctx);
  ctx.dismissBlockingDialogsOnce();
  assert.equal(clicked, 1);
});

test('fatal error preserves the explanation after the generic failure heading', () => {
  const text = 'Failed to generate. Resource has been exhausted. Please try again later.';
  const ctx = {
    visible: () => true,
    querySelectorAllDeep: () => [{ innerText: text, closest: () => null }]
  };
  vm.createContext(ctx);
  vm.runInContext(source.slice(source.indexOf('  const AI_STUDIO_ERROR_PATTERNS ='), source.indexOf('  async function retryInternalError(')), ctx);
  assert.equal(ctx.detectFatalError(), text);
});

test('model unavailable explanation takes priority over a generic failure alert', () => {
  const reason = "Model isn't available right now. Please wait a minute and try again.";
  const ctx = {
    visible: () => true,
    querySelectorAllDeep: () => ['Failed to generate', reason].map(innerText => ({ innerText, closest: () => null }))
  };
  vm.createContext(ctx);
  vm.runInContext(source.slice(source.indexOf('  const AI_STUDIO_ERROR_PATTERNS ='), source.indexOf('  async function retryInternalError(')), ctx);
  assert.equal(ctx.detectFatalError(), reason);
});

test('detectFatalError cleans snackbar icon noise, ignores user turns, and handles long model turns', () => {
  const userTurn = { innerText: 'Draw a picture of service is unavailable sign', closest: () => null, matches: sel => sel.includes('.user-turn') };
  const snackbar = { innerText: 'error\nFailed to generate content: service is unavailable. Please try again later.\nclose', closest: () => null };
  const longTurn = { innerText: 'Model thoughts ' + 'x'.repeat(700) + "\nModel isn't available right now. Please wait a minute and try again.", closest: () => null };
  const errSnippet = source.slice(source.indexOf('  const AI_STUDIO_ERROR_PATTERNS ='), source.indexOf('  async function retryInternalError('));
  const ctx1 = { visible: () => true, querySelectorAllDeep: () => [userTurn, snackbar] };
  vm.createContext(ctx1);
  vm.runInContext(errSnippet, ctx1);
  assert.equal(ctx1.detectFatalError(), 'Failed to generate content: service is unavailable. Please try again later.');
  assert.equal(ctx1.isGenericFailureText('Failed to generate'), true);
  assert.equal(ctx1.isGenericFailureText('Failed to generate content: service is unavailable.'), false);

  const ctx2 = { visible: () => true, querySelectorAllDeep: () => [userTurn, longTurn] };
  vm.createContext(ctx2);
  vm.runInContext(errSnippet, ctx2);
  assert.equal(ctx2.detectFatalError(), "Model isn't available right now. Please wait a minute and try again.");
});

test('stopButton and isGeneratingStatus detect AI Studio Stop/Thinking/Running without matching Add stop sequence', () => {
  const statusSnippet = source.slice(source.indexOf('  const isExcludedChromeUi ='), source.indexOf('  async function message('));
  const mkBtn = ({ aria = '', title = '', text = '', cleanText = null, icons = [], inAside = false, inRunControl = false, stoppable = false }) => ({
    textContent: text,
    innerText: cleanText ?? text,
    getAttribute: attr => (attr === 'aria-label' ? aria : attr === 'title' ? title : null),
    closest: sel => {
      if (inAside && /aside|run-settings/.test(sel)) return {};
      if (inRunControl && /ms-run-button/.test(sel)) return { classList: { contains: c => stoppable && c === 'stoppable' } };
      return null;
    },
    classList: { contains: c => (stoppable && c === 'stoppable') || (inRunControl && c === 'run-button') },
    cloneNode: () => ({
      querySelectorAll: () => [],
      textContent: cleanText ?? text
    }),
    querySelectorAll: () => [],
    _icons: icons
  });

  const sidebarStopSeq = mkBtn({ text: 'Add stop sequence', inAside: true });
  const stopBtnWithRunTitle = mkBtn({
    title: 'Run (Ctrl + Enter)',
    text: 'stop_circle Stop',
    cleanText: 'Stop',
    icons: [{ textContent: 'stop_circle', getAttribute: () => '' }],
    inRunControl: true
  });
  const idleRunBtn = mkBtn({ aria: 'Run', text: 'Run', cleanText: 'Run', inRunControl: true });
  const thinkingStatus = { innerText: 'Thinking…\n8:20 PM\n45.9s', closest: () => null };
  const finishedThought = { innerText: 'Thought for 49.3 seconds', closest: () => null };

  const makeCtx = ({ btns, statusNodes = [] }) => {
    const ctx = {
      document: {},
      visible: () => true,
      label: el => [el.getAttribute('aria-label'), el.getAttribute('title'), el.textContent].filter(Boolean).join(' ').trim(),
      buttons: () => btns,
      querySelectorAllDeep: (sel, root) => {
        if (root && root._icons) return root._icons;
        if (sel.includes('[role="status"]')) return statusNodes;
        return [];
      }
    };
    vm.createContext(ctx);
    return vm.runInContext(statusSnippet + '\n({ stopButton, runButton, isGeneratingStatus })', ctx);
  };

  const activeCtx = makeCtx({ btns: [sidebarStopSeq, stopBtnWithRunTitle] });
  assert.equal(activeCtx.stopButton(), stopBtnWithRunTitle);
  assert.equal(activeCtx.runButton(), undefined);
  assert.equal(activeCtx.isGeneratingStatus(), true);

  const thinkingOnlyCtx = makeCtx({ btns: [sidebarStopSeq, idleRunBtn], statusNodes: [thinkingStatus] });
  assert.equal(thinkingOnlyCtx.stopButton(), undefined);
  assert.equal(thinkingOnlyCtx.isGeneratingStatus(), true);

  const idleCtx = makeCtx({ btns: [sidebarStopSeq, idleRunBtn], statusNodes: [finishedThought] });
  assert.equal(idleCtx.stopButton(), undefined);
  assert.equal(idleCtx.runButton(), idleRunBtn);
  assert.equal(idleCtx.isGeneratingStatus(), false);
});

test('getGeneratedImages accepts model turn image with accompanying text, outer form, or pre-mounted turn container', () => {
  const imgSnippet = source.slice(source.indexOf('  function closestDeep('), source.indexOf('  const AI_STUDIO_ERROR_PATTERNS ='));
  const oldTurn = { id: 'old-turn' };
  const latestTurn = { id: 'latest-turn', innerText: 'Here is your sea otter illustration:' };
  const oldImg = {
    complete: true, naturalWidth: 1024, naturalHeight: 1024, currentSrc: 'https://lh3.googleusercontent.com/old',
    closest: sel => (sel.includes('ms-chat-turn') ? oldTurn : null), parentElement: null
  };
  const userImg = {
    complete: true, naturalWidth: 1024, naturalHeight: 1024, currentSrc: 'https://lh3.googleusercontent.com/user',
    closest: sel => (sel.includes('.user-turn') ? {} : null), parentElement: null
  };
  const newImgWithTextAndForm = {
    complete: true, naturalWidth: 1024, naturalHeight: 1024, currentSrc: 'data:image/png;base64,OTTER',
    closest: sel => (sel.includes('ms-chat-turn') ? latestTurn : sel === 'form' ? {} : null), parentElement: null
  };
  const ctx = {
    document: {},
    visible: () => true,
    querySelectorAllDeep: sel => {
      if (sel.includes('ms-chat-turn')) return [oldTurn, latestTurn];
      if (sel === 'img') return [oldImg, userImg, newImgWithTextAndForm];
      return [];
    }
  };
  vm.createContext(ctx);
  vm.runInContext(imgSnippet, ctx);
  // Even if latestTurn was pre-mounted in beforeTurns and wrapped in <form> with text, newImg is returned while oldImg & userImg are excluded
  const found = ctx.getGeneratedImages(
    new Set([oldImg]),
    new Set([oldImg.currentSrc]),
    new Set([oldTurn, latestTurn]),
    new Set()
  );
  assert.equal(found.length, 1);
  assert.equal(found[0], newImgWithTextAndForm);
});
