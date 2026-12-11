const { test } = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const fs = require('node:fs');
const path = require('node:path');
const source = fs.readFileSync(path.join(__dirname, '../chrome-extension/gemini.js'), 'utf8');
const start = source.indexOf("    if (task.stage === 'theme-prompts') {");
const end = source.indexOf("    showStatus(task.stage === 'patch'", start);

function setup({ complete = true, cancelAt = Infinity } = {}) {
  let time = 0;
  const results = [];
  const ctx = {
    task: { stage: 'theme-prompts' },
    Date: { now: () => time },
    check() { if (time >= cancelAt) throw new Error('cancelled'); },
    sleep: async ms => { time += ms; },
    showStatus() {},
    stopping: () => time < 3000,
    responseRoots: () => [{ querySelector: selector => selector.startsWith('.markdown')
      ? { innerText: time < 3000 ? '["Sea"' : '["Sea", "Sky"]' }
      : (complete ? {} : null) }],
    message: async (type, payload) => { results.push({ type, payload, time }); },
  };
  vm.createContext(ctx);
  vm.runInContext(`async function collect() { ${source.slice(start, end)} }`, ctx);
  return { ctx, results };
}

test('waits for completed stable text and reports text, not an image', async () => {
  const { ctx, results } = setup();
  await ctx.collect();
  assert.equal(results.length, 1);
  assert.equal(results[0].type, 'gemini-result');
  assert.equal(results[0].payload.text, '["Sea", "Sky"]');
  assert.ok(results[0].time >= 8000);
  assert.equal(results[0].payload.image, undefined);
});

test('does not submit incomplete text without a completion control', async () => {
  const { ctx, results } = setup({ complete: false });
  await assert.rejects(ctx.collect(), /Hết thời gian/);
  assert.equal(results.length, 0);
});

test('cancellation stops collection without returning prompts', async () => {
  const { ctx, results } = setup({ cancelAt: 2000 });
  await assert.rejects(ctx.collect(), /cancelled/);
  assert.equal(results.length, 0);
});

const imgEnd = source.indexOf("    showStatus('Đã lưu ảnh vào Studio.", end);

function setupImage({ src, canvasThrows = false, fetchOk = false, fetchBase64 = 'RkVUQ0g=' } = {}) {
  let time = 0;
  const results = [];
  const img = {
    currentSrc: src,
    src,
    complete: true,
    naturalWidth: 1024,
    naturalHeight: 1024,
    closest: () => null,
    decode: async () => {}
  };
  const ctx = {
    task: { stage: 'patch' },
    heartbeat: 1,
    Date: { now: () => time },
    window: { focus() {} },
    clearInterval() {},
    check() {},
    quotaMessage: () => null,
    sleep: async ms => { time += ms; },
    showStatus() {},
    stopping: () => false,
    visible: () => true,
    responseRoots: () => [{}],
    querySelectorAllDeep: () => [img],
    document: {
      createElement: () => ({
        getContext: () => ({ drawImage() {} }),
        toDataURL: () => {
          if (canvasThrows) throw new Error('SecurityError: tainted canvas');
          return 'data:image/png;base64,Q0FOVkFT';
        }
      })
    },
    fetch: async () => {
      if (!fetchOk) throw new Error('CORS blocked');
      return {
        ok: true,
        headers: { get: () => 'image/png' },
        blob: async () => ({})
      };
    },
    FileReader: class {
      readAsDataURL() {
        this.result = 'data:image/png;base64,' + fetchBase64;
        this.onload();
      }
    },
    message: async (type, payload) => { results.push({ type, payload }); }
  };
  vm.createContext(ctx);
  vm.runInContext(`async function collectImage() { ${source.slice(end, imgEnd)} }`, ctx);
  return { ctx, results };
}

test('patch stage extracts image via canvas when readable', async () => {
  const { ctx, results } = setupImage({ src: 'https://lh3.ggpht.com/sample' });
  await ctx.collectImage();
  assert.deepEqual(JSON.parse(JSON.stringify(results)), [{ type: 'gemini-result', payload: { image: 'Q0FOVkFT' } }]);
});

test('patch stage extracts image via page fetch when canvas is tainted but CORS allows fetch', async () => {
  const { ctx, results } = setupImage({ src: 'https://lh3.googleusercontent.com/sample', canvasThrows: true, fetchOk: true, fetchBase64: 'RkVUQ0g=' });
  await ctx.collectImage();
  assert.deepEqual(JSON.parse(JSON.stringify(results)), [{ type: 'gemini-result', payload: { image: 'RkVUQ0g=' } }]);
});

test('patch stage falls back to background URL fetch when canvas and page fetch are blocked by CORS', async () => {
  const { ctx, results } = setupImage({ src: 'https://contribution.usercontent.google.com/sample', canvasThrows: true, fetchOk: false });
  await ctx.collectImage();
  assert.deepEqual(JSON.parse(JSON.stringify(results)), [{ type: 'gemini-result', payload: { url: 'https://contribution.usercontent.google.com/sample' } }]);
});

test('patch stage uses data URL directly without canvas re-encoding', async () => {
  const { ctx, results } = setupImage({ src: 'data:image/png;base64,RElSRUNU', canvasThrows: true });
  await ctx.collectImage();
  assert.deepEqual(JSON.parse(JSON.stringify(results)), [{ type: 'gemini-result', payload: { image: 'RElSRUNU' } }]);
});

test('hasReadyComposerAttachment ignores outside promo hero images and waits until composer upload progressbar finishes', () => {
  const attachHelpers = source.slice(source.indexOf('  function composerRoot('), source.indexOf('  async function attach()'));
  const root = { tag: 'composer' };
  const box = { closest: () => root };
  const promoImg = { currentSrc: 'https://gstatic.com/promo-banana.png', naturalWidth: 300, naturalHeight: 400, closest: () => null };
  const composerThumb = { currentSrc: 'blob:https://gemini.google.com/preview-1', naturalWidth: 80, naturalHeight: 80, closest: () => null };
  const spinner = { closest: () => null };

  const runCheck = ({ uploading = false, inComposerImgs = [], chips = [] }) => {
    const ctx = {
      document: {},
      task: { filename: 'animal_patch_input.png' },
      visible: () => true,
      editor: () => box,
      querySelectorAllDeep: (sel, scope) => {
        if (sel.includes('progressbar')) return uploading ? [spinner] : [];
        if (sel.includes('[title]')) return [];
        if (sel.includes('attachment-chip')) return chips;
        if (sel === 'img') return scope === root ? inComposerImgs : [promoImg, ...inComposerImgs];
        return [];
      }
    };
    vm.createContext(ctx);
    vm.runInContext(attachHelpers, ctx);
    return ctx.hasReadyComposerAttachment(new Set());
  };

  // Promo cards outside composer must NEVER trigger ready
  assert.equal(runCheck({ uploading: false, inComposerImgs: [] }), false);
  // Active upload spinner inside composer must keep waiting
  assert.equal(runCheck({ uploading: true, inComposerImgs: [composerThumb] }), false);
  // Once upload spinner clears and preview is inside composer, ready = true
  assert.equal(runCheck({ uploading: false, inComposerImgs: [composerThumb] }), true);
});
