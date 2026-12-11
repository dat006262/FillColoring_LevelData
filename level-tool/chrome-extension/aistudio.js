/* Operates visible Google AI Studio prompt UI.
 * Connects with FillColoring Studio on the local machine.
 */
(() => {
  'use strict';
  if (window.__fillColoringAiStudioBridgeLoaded) return;
  window.__fillColoringAiStudioBridgeLoaded = true;

  let task = null, cancelled = false, phase = 'Đang mở Google AI Studio…', heartbeat = null;
  const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));
  const visible = el => !!el && !!(el.offsetWidth || el.offsetHeight || el.getClientRects().length);
  const label = el => [el.getAttribute('aria-label'), el.getAttribute('title'), el.textContent].filter(Boolean).join(' ').trim();

  function querySelectorAllDeep(selector, root = document) {
    let results = [];
    try {
      if (root.querySelectorAll) results.push(...root.querySelectorAll(selector));
    } catch (_) {}
    const all = root.querySelectorAll ? [...root.querySelectorAll('*')] : [];
    for (const el of all) {
      if (el.shadowRoot) {
        results.push(...querySelectorAllDeep(selector, el.shadowRoot));
      }
    }
    return results;
  }

  const buttons = () => {
    const list = [
      ...document.querySelectorAll('button,[role="button"],[role="menuitem"],.mat-mdc-menu-item,mat-menu-item'),
      ...querySelectorAllDeep('button,[role="button"]', document)
    ];
    return [...new Set(list)].filter(visible);
  };

  const findButton = regex => buttons().find(el => regex.test(label(el)));

  const editor = () => {
    const list = querySelectorAllDeep('textarea, [contenteditable="true"], [contenteditable="plaintext-only"], [role="textbox"], .prompt-textarea')
      .filter(el => visible(el) && !el.disabled && el.getAttribute('aria-disabled') !== 'true');
    return list.find(el => /enter a prompt|start typing a prompt/i.test([el.getAttribute('aria-label'), el.getAttribute('placeholder')].filter(Boolean).join(' ')))
      || list.find(el => el.closest('ms-prompt-input')) || list.at(-1) || null;
  };

  const isExcludedChromeUi = el => !!el?.closest?.('nav, aside, header, .nav-pane, .side-bar, .run-settings, ms-run-settings, #fillcoloring-aistudio-status');

  const cleanButtonText = el => {
    if (typeof el?.cloneNode === 'function' && typeof el?.querySelectorAll === 'function') {
      try {
        const clone = el.cloneNode(true);
        clone.querySelectorAll('[aria-hidden="true"], mat-icon, svg, .material-symbols-outlined, .material-symbols-rounded, .material-icons, .google-symbols')
          .forEach(node => node.remove?.());
        const text = (clone.textContent || '').replace(/\s+/g, ' ').trim();
        if (text) return text;
      } catch (_) {}
    }
    return (el?.innerText || el?.textContent || '').replace(/\s+/g, ' ').trim();
  };

  const isStopButtonElement = el => {
    if (!el || isExcludedChromeUi(el)) return false;
    const aria = (el.getAttribute?.('aria-label') || '').trim().toLowerCase();
    const clean = cleanButtonText(el).toLowerCase();
    const raw = label(el).toLowerCase();
    if (/stop sequence/i.test(raw)) return false;
    if (/^(?:stop|dừng)(?:\s|$)|stop prompt|stop response|stop generating|cancel/i.test(aria)) return true;
    if (/^(?:stop|dừng)(?:\s*(?:prompt|response|generating|running|generation))?$/i.test(clean)) return true;
    if (/^(?:stop|dừng)(?:\s|$)|stop prompt|stop response|stop generating|cancel/i.test(raw)) return true;
    if (el.classList?.contains('stoppable') || el.closest?.('ms-run-button')?.classList?.contains('stoppable')) return true;
    const inRunControl = !!(el.closest?.('ms-run-button, .run-button, ms-prompt-input, ms-composer, footer') || el.classList?.contains('run-button'));
    if (inRunControl && /\b(?:stop|dừng)\b/i.test(clean)) return true;
    const icons = querySelectorAllDeep('mat-icon, svg, .material-symbols-outlined, .material-symbols-rounded, .material-icons, .google-symbols', el);
    for (const icon of icons) {
      const txt = (icon.textContent || '').trim().toLowerCase();
      if (/^(?:stop|stop_circle|stop_circle_outline|cancel|pause)$/i.test(txt)) return true;
      const iconName = (icon.getAttribute?.('data-mat-icon-name') || icon.getAttribute?.('aria-label') || '').toLowerCase();
      if (iconName.includes('stop') || iconName.includes('cancel')) return true;
    }
    return false;
  };

  const runButton = () => {
    return buttons().find(el => {
      if (isExcludedChromeUi(el) || isStopButtonElement(el)) return false;
      const l = label(el).toLowerCase();
      const clean = cleanButtonText(el).toLowerCase();
      return /^(?:run|chạy)(?:\s|$)|run prompt/i.test(l) || clean === 'run' || clean === 'chạy';
    });
  };

  const stopButton = () => buttons().find(isStopButtonElement);

  const isGeneratingStatus = () => {
    if (stopButton()) return true;
    const spinners = querySelectorAllDeep('mat-progress-spinner, mat-spinner, ms-progress-bar, mat-progress-bar, .spinner, [role="progressbar"], [aria-busy="true"], ms-loading-chunk', document);
    const active = spinners.find(el => visible(el) && !isExcludedChromeUi(el));
    if (active) return true;
    const statusNodes = querySelectorAllDeep('[role="status"], ms-thought-chunk, .thinking-progress, .thought-header, ms-run-button', document);
    const activeStatus = statusNodes.find(el => {
      if (!visible(el) || isExcludedChromeUi(el)) return false;
      if (el.closest?.('textarea, [contenteditable="true"], .user-turn, [data-turn-role="user"], [data-role="user"]')) return false;
      const txt = (el.innerText || el.textContent || '').replace(/\s+/g, ' ').trim();
      if (!txt || txt.length > 200) return false;
      return /\b(?:thinking|running|generating)\s*(?:\.{3}|…)/i.test(txt)
        || /^(?:thinking|running|generating|đang suy nghĩ|đang chạy|đang tạo)\s*(?:\.{1,3}|…)?$/i.test(txt);
    });
    if (activeStatus) return true;
    const runBtn = runButton();
    if (runBtn) {
      const runTxt = label(runBtn).toLowerCase();
      if (/running|đang chạy|generating|đang tạo|thinking|đang xử lý/i.test(runTxt) || runBtn.querySelector?.('mat-spinner, mat-progress-spinner')) {
        return true;
      }
    }
    return false;
  };

  async function message(type, extra = {}) {
    const answer = await chrome.runtime.sendMessage({ type, id: task?.id, ...extra });
    if (answer?.cancelled) cancelled = true;
    if (answer?.error) throw new Error(answer.error);
    return answer;
  }

  async function forceFocus() {
    try {
      window.focus();
      await chrome.runtime.sendMessage({ type: 'force-focus', id: task?.id }).catch(() => {});
    } catch (_) {}
  }


  function check() {
    if (cancelled) throw new Error('Đã dừng tác vụ.');
  }

  async function waitFor(fn, seconds, error) {
    const end = Date.now() + seconds * 1000;
    while (Date.now() < end) {
      check();
      const result = fn();
      if (result) return result;
      await sleep(400);
    }
    throw new Error(error);
  }

  function showStatus(text) {
    phase = text;
    const banner = document.getElementById('fillcoloring-aistudio-status');
    if (banner) banner.textContent = 'FillColoring · ' + text;
  }

  function accountLabel() {
    return [...document.querySelectorAll('a[aria-label],button[aria-label]')]
      .map(el => el.getAttribute('aria-label') || '').filter(t => /google account|tài khoản google/i.test(t)).join(' ');
  }

  function findEmails() {
    const text = (document.body ? document.body.innerText : '') + ' ' +
      [...document.querySelectorAll('*')].map(el => [el.getAttribute('aria-label'), el.getAttribute('title'), el.getAttribute('alt')].filter(Boolean).join(' ')).join(' ');
    const matches = text.match(/[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}/g) || [];
    return [...new Set(matches.map(e => e.toLowerCase()))];
  }

  async function verifyAccount() {
    if (!task.email) return;

    await waitFor(() => document.body && (accountLabel() || findEmails().length || editor()), 15, 'Trang AI Studio chưa tải xong.');

    const emailLower = task.email.toLowerCase();
    const foundEmails = findEmails();
    if (foundEmails.includes(emailLower)) return;

    const pageHtml = document.documentElement ? document.documentElement.innerHTML.toLowerCase() : '';
    if (pageHtml.includes(emailLower)) return;

    const known = accountLabel().toLowerCase();
    if (known.includes(emailLower)) return;

    const otherEmails = foundEmails.filter(e => !e.includes('google.com') && !e.includes('gstatic.com') && !e.includes('googleapis.com'));
    if (editor()) {
      return;
    }
    if (otherEmails.length > 0 && !otherEmails.includes(emailLower)) {
      console.warn(`Tab AI Studio đang mở tài khoản ${otherEmails[0]} (cài đặt: ${task.email}).`);
      return;
    }

    if (accountLabel()) {
      return;
    }

    throw new Error('Chưa đăng nhập Google trên AI Studio. Hãy đăng nhập tài khoản ' + task.email + ' rồi thử lại.');
  }

  const IMAGE_MODEL_SLUG_RE = /\b(gemini-[a-z0-9][a-z0-9.-]*|imagen-[a-z0-9][a-z0-9.-]*)\b/i;
  const DEFAULT_IMAGE_MODELS = [
    'gemini-nano-banana-2.1',
    'gemini-nano-banana-3',
    'gemini-3.1-flash-image',
    'gemini-3.1-flash-lite-image'
  ];
  let activeModelId = '';

  function findModelSelectionDrawer() {
    const searchBoxes = querySelectorAllDeep('input[placeholder*="Search for a model" i], input[aria-label*="Search for a model" i]')
      .filter(visible);
    if (searchBoxes.length) {
      return closestDeep(searchBoxes[0], 'ms-model-selector-panel, ms-model-carousel, [role="dialog"], aside, .model-selection, .side-panel, .drawer')
        || searchBoxes[0].parentElement?.parentElement || document.body;
    }
    const headings = querySelectorAllDeep('h1, h2, h3, h4, [role="heading"], .panel-title, .header-title')
      .filter(el => visible(el) && /^Model selection$/i.test((el.innerText || el.textContent || '').trim()));
    if (headings.length) {
      return closestDeep(headings[0], 'ms-model-selector-panel, [role="dialog"], aside, .model-selection, .side-panel, .drawer')
        || headings[0].parentElement?.parentElement || document.body;
    }
    return null;
  }

  function getCurrentModelId() {
    const drawer = findModelSelectionDrawer();
    const containers = querySelectorAllDeep('ms-model-selector, .model-selector, ms-run-settings, .run-settings, aside')
      .filter(el => visible(el) && (!drawer || (el !== drawer && !drawer.contains?.(el))));
    for (const box of containers) {
      const txt = (box.innerText || box.textContent || '').trim();
      const m = txt.match(IMAGE_MODEL_SLUG_RE);
      if (m) return m[1].toLowerCase();
    }
    const urlModel = new URLSearchParams((typeof location !== 'undefined' && location.search) || '').get('model') || '';
    if (IMAGE_MODEL_SLUG_RE.test(urlModel)) return urlModel.trim().toLowerCase();
    return '';
  }

  function isActionIconControl(el) {
    if (!el) return false;
    const raw = [el.getAttribute?.('aria-label'), el.getAttribute?.('title'), el.textContent].filter(Boolean).join(' ').toLowerCase();
    return /\b(?:star|favorite|favourite|bookmark|copy|content_copy|open_in_new|documentation|docs|learn more|compare)\b/.test(raw);
  }

  async function closeModelSelectionDrawer() {
    const drawer = findModelSelectionDrawer();
    if (!drawer) return;
    const closeBtn = querySelectorAllDeep('button, [role="button"]', drawer).find(el => {
      if (!visible(el)) return false;
      const aria = (el.getAttribute?.('aria-label') || el.getAttribute?.('title') || '').toLowerCase();
      const clean = cleanButtonText(el).toLowerCase();
      return /^(?:close|đóng|×|✕|x)$/i.test(clean) || /\b(?:close|đóng)\b/.test(aria);
    });
    if (closeBtn) {
      try { closeBtn.click(); } catch (_) {}
      await sleep(300);
    }
    if (findModelSelectionDrawer()) {
      try {
        document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', code: 'Escape', keyCode: 27, bubbles: true }));
      } catch (_) {}
      await sleep(250);
    }
  }

  async function ensureModelSelected() {
    const urlModel = new URLSearchParams((typeof location !== 'undefined' && location.search) || '').get('model') || '';
    const requested = String(task?.model || urlModel || '').trim().toLowerCase();
    const exhausted = new Set((task?.exhausted_models || []).map(m => String(m || '').trim().toLowerCase()).filter(Boolean));
    const current = getCurrentModelId();
    if (current) activeModelId = current;

    const needsSwitch = (requested && current !== requested) || (current && exhausted.has(current));
    if (!needsSwitch) {
      if (findModelSelectionDrawer()) await closeModelSelectionDrawer();
      activeModelId = getCurrentModelId() || requested || activeModelId;
      return activeModelId;
    }

    const desiredCandidates = [];
    if (requested && !exhausted.has(requested)) desiredCandidates.push(requested);
    for (const m of DEFAULT_IMAGE_MODELS) {
      if (!exhausted.has(m) && !desiredCandidates.includes(m)) desiredCandidates.push(m);
    }
    const target = desiredCandidates[0] || requested;
    if (!target) return activeModelId;

    showStatus(`Đang chọn model AI Studio (${target})…`);

    if (!findModelSelectionDrawer()) {
      const findSelectorTrigger = () => {
        const roots = querySelectorAllDeep('ms-model-selector, ms-run-settings, .run-settings, aside').filter(visible);
        for (const r of roots) {
          const clickables = [
            ...querySelectorAllDeep('button, [role="button"], .model-selector-card, ms-model-selector-card, [tabindex="0"]', r),
            r
          ].filter(el => visible(el) && !isActionIconControl(el));
          const hit = clickables.find(el => {
            const t = (el.innerText || el.textContent || '').trim();
            return t.length > 0 && t.length < 400 && (IMAGE_MODEL_SLUG_RE.test(t) || /nano banana|flash image|imagen/i.test(t));
          });
          if (hit) return hit;
        }
        return null;
      };

      let trigger = findSelectorTrigger();
      if (!trigger) {
        const runSettingsToggle = buttons().find(el => /run settings|cài đặt chạy|tune/i.test(label(el)));
        if (runSettingsToggle) {
          try { runSettingsToggle.click(); } catch (_) {}
          await sleep(600);
          trigger = findSelectorTrigger();
        }
      }
      if (trigger) {
        try { trigger.click(); } catch (_) {}
        await sleep(600);
      }
    }

    const drawer = findModelSelectionDrawer();
    if (!drawer) {
      activeModelId = getCurrentModelId() || target;
      return activeModelId;
    }

    const imagesChip = querySelectorAllDeep('button, [role="tab"], [role="button"], mat-chip, mat-chip-option, .chip', drawer)
      .find(el => visible(el) && /^(?:Images|Hình ảnh)$/i.test(cleanButtonText(el)));
    if (imagesChip) {
      const pressed = imagesChip.getAttribute?.('aria-selected') === 'true'
        || imagesChip.getAttribute?.('aria-pressed') === 'true'
        || imagesChip.classList?.contains?.('selected');
      if (!pressed) {
        try { imagesChip.click(); } catch (_) {}
        await sleep(450);
      }
    }

    const findCardForSlug = slug => {
      const allNodes = querySelectorAllDeep('*', drawer).filter(el => visible(el) && !isActionIconControl(el));
      const exactLeaf = allNodes.find(el => (el.innerText || el.textContent || '').trim().toLowerCase() === slug);
      const node = exactLeaf || allNodes.find(el => {
        const t = (el.innerText || el.textContent || '').trim().toLowerCase();
        return t.length <= 260 && t.split(/\s+/).includes(slug);
      });
      if (!node) return null;
      const card = closestDeep(node, 'ms-model-card, .model-card, [role="option"], [role="listitem"], mat-card, button, [role="button"], [tabindex="0"]');
      if (card && card !== drawer && !isActionIconControl(card) && (!drawer.contains || drawer.contains(card))) {
        return { card, node };
      }
      return { card: node, node };
    };

    let match = null;
    let chosenSlug = target;
    for (const cand of desiredCandidates) {
      match = findCardForSlug(cand);
      if (match) { chosenSlug = cand; break; }
    }

    if (!match) {
      const searchInput = querySelectorAllDeep('input[placeholder*="Search for a model" i], input[aria-label*="Search for a model" i], input[type="search"]', drawer)
        .find(visible);
      if (searchInput) {
        for (const cand of desiredCandidates) {
          try {
            searchInput.focus();
            searchInput.value = cand;
            searchInput.dispatchEvent(new Event('input', { bubbles: true }));
            searchInput.dispatchEvent(new Event('change', { bubbles: true }));
          } catch (_) {}
          await sleep(500);
          match = findCardForSlug(cand);
          if (match) { chosenSlug = cand; break; }
        }
      }
    }

    if (!match) {
      const drawerText = (drawer.innerText || drawer.textContent || '');
      const discovered = [...drawerText.matchAll(/\b(gemini-[a-z0-9][a-z0-9.-]*|imagen-[a-z0-9][a-z0-9.-]*)\b/gi)]
        .map(m => m[1].toLowerCase());
      for (const slug of discovered) {
        if (!exhausted.has(slug) && /banana|image|imagen/i.test(slug)) {
          match = findCardForSlug(slug);
          if (match) { chosenSlug = slug; break; }
        }
      }
    }

    if (match) {
      try { match.card.scrollIntoView?.({ block: 'center', inline: 'nearest' }); } catch (_) {}
      await sleep(150);
      try { match.node.click(); } catch (_) {}
      if (match.card !== match.node) {
        await sleep(100);
        if (findModelSelectionDrawer()) {
          try { match.card.click(); } catch (_) {}
        }
      }
      const closeDeadline = Date.now() + 3500;
      while (Date.now() < closeDeadline) {
        if (!findModelSelectionDrawer() || getCurrentModelId() === chosenSlug) break;
        await sleep(250);
      }
    }

    if (findModelSelectionDrawer()) {
      await closeModelSelectionDrawer();
    }
    activeModelId = getCurrentModelId() || chosenSlug;
    showStatus(`Đã chọn model ${activeModelId}.`);
    return activeModelId;
  }

  function findFileInput(root = document) {
    const inputs = querySelectorAllDeep('input[type="file"]', root);
    return inputs.find(visible) || inputs[0] || null;
  }

  async function attach() {
    const oldImages = new Set([...document.images].map(img => img.currentSrc || img.src));
    const oldTiles = new Set(document.querySelectorAll('ms-media-chunk, .media-chunk, .file-chip, [role="figure"]'));
    const bytes = Uint8Array.from(atob(task.image), c => c.charCodeAt(0));
    const file = new File([bytes], task.filename, { type: 'image/png' });
    const dt = new DataTransfer();
    dt.items.add(file);

    showStatus('Đang mở ô tải ảnh AI Studio…');

    let input = findFileInput();
    if (!input) {
      // Find Insert / Add media button in AI Studio
      const insertBtn = findButton(/insert|thêm|đính kèm|tải lên|upload|\bfile\b|\bmedia\b|add files/i);
      if (insertBtn) {
        insertBtn.click();
        await sleep(500);
        input = findFileInput();
        if (!input) {
          const fileOption = findButton(/file|tệp|upload from computer|tải từ máy/i);
          if (fileOption) {
            let capturedInput = null;
            const onCaptureClick = (e) => {
              if (e.target && (e.target.tagName === 'INPUT' || e.target instanceof HTMLInputElement) && e.target.type === 'file') {
                e.preventDefault();
                e.stopPropagation();
                capturedInput = e.target;
              }
            };
            window.addEventListener('click', onCaptureClick, true);
            try {
              fileOption.click();
              await sleep(400);
            } finally {
              window.removeEventListener('click', onCaptureClick, true);
            }
            if (capturedInput) input = capturedInput;
          }
        }
      }
      if (!input) input = findFileInput();
    }

    let attached = false;
    if (input) {
      try {
        input.files = dt.files;
        input.dispatchEvent(new Event('change', { bubbles: true }));
        input.dispatchEvent(new Event('input', { bubbles: true }));
        attached = true;
      } catch (err) {
        console.warn('Set input.files failed, trying drag/paste fallback:', err);
      }
    }

    const box = editor();
    const promptArea = box?.closest('form, [role="region"], .prompt-box, ms-prompt-input, .input-area') || box?.parentElement;

    if (!attached && box) {
      try {
        const dropTarget = promptArea || box;
        dropTarget.dispatchEvent(new DragEvent('dragenter', { bubbles: true, cancelable: true, dataTransfer: dt }));
        dropTarget.dispatchEvent(new DragEvent('dragover', { bubbles: true, cancelable: true, dataTransfer: dt }));
        dropTarget.dispatchEvent(new DragEvent('drop', { bubbles: true, cancelable: true, dataTransfer: dt }));
      } catch (_) {}

      try {
        box.focus();
        box.dispatchEvent(new ClipboardEvent('paste', { bubbles: true, cancelable: true, clipboardData: dt }));
      } catch (_) {}
    }

    showStatus('Đang chờ AI Studio nhận ảnh đính kèm…');
    await waitFor(() => {
      const thumbnails = [...document.querySelectorAll('img')].filter(img =>
        visible(img) && img.naturalWidth >= 80 && !oldImages.has(img.currentSrc || img.src)
      );
      const filename = [...document.querySelectorAll('[title],[aria-label]')].some(el =>
        (el.getAttribute('title') || el.getAttribute('aria-label') || '').includes(task.filename)
      );
      const mediaTiles = [...document.querySelectorAll('ms-media-chunk, .media-chunk, .file-chip, [role="figure"]')].filter(el => visible(el) && !oldTiles.has(el));
      return thumbnails.length || filename || mediaTiles.length;
    }, 60, 'AI Studio chưa nhận ảnh đính kèm. Kiểm tra tab AI Studio.');

    if (box) box.focus();
  }

  function closestDeep(el, selector) {
    let cur = el;
    while (cur && cur !== document) {
      if (typeof cur.closest === 'function') {
        const hit = cur.closest(selector);
        if (hit) return hit;
      }
      const root = typeof cur.getRootNode === 'function' ? cur.getRootNode() : null;
      cur = root && root.host ? root.host : cur.parentElement;
    }
    return null;
  }

  function isModelOutput(el) {
    if (closestDeep(el, 'ms-prompt-input, .prompt-box, .input-area, ms-composer, .user-turn, [data-role="user"], [data-turn-role="user"]')) {
      return false;
    }
    if (closestDeep(el, 'nav, aside, header, .user-avatar, ms-user-avatar, [role="banner"], .history, ms-history-panel, #fillcoloring-aistudio-status, [role="dialog"], mat-snack-bar-container')) {
      return false;
    }
    return true;
  }

  const TURN_SELECTOR = 'ms-chat-turn, ms-model-turn, .model-turn, [data-role="model"], [data-turn-role="model"]';

  function scrollLatestOutputIntoView() {
    try {
      const turns = querySelectorAllDeep(TURN_SELECTOR).filter(el => visible(el) && isModelOutput(el));
      const latestTurn = turns.at(-1);
      if (latestTurn && typeof latestTurn.scrollIntoView === 'function') {
        latestTurn.scrollIntoView({ block: 'end', inline: 'nearest' });
      }
      const mediaChunks = querySelectorAllDeep('ms-image-chunk, ms-media-chunk, img', latestTurn || document)
        .filter(el => isModelOutput(el));
      const latestMedia = mediaChunks.at(-1);
      if (latestMedia && typeof latestMedia.scrollIntoView === 'function') {
        latestMedia.scrollIntoView({ block: 'nearest', inline: 'nearest' });
      }
    } catch (_) {}
  }

  function getGeneratedImages(beforeElements, beforeSrcs, beforeTurns, beforeCanvases) {
    const allTurns = querySelectorAllDeep(TURN_SELECTOR);
    const latestTurn = allTurns.at(-1) || null;
    const allImgs = querySelectorAllDeep('img');
    const matchedImgs = allImgs.filter(img => {
      if (!visible(img) || !isModelOutput(img)) return false;
      const w = img.naturalWidth || img.width || 0;
      const h = img.naturalHeight || img.height || 0;
      if (!img.complete || w < 180 || h < 180) return false;
      const src = img.currentSrc || img.src || img.getAttribute?.('src') || '';
      if (!src) return false;
      if (beforeSrcs && beforeSrcs.has(src)) return false;
      if (beforeElements && beforeElements.has(img) && beforeSrcs && beforeSrcs.has(src)) return false;
      if (beforeTurns && beforeTurns.size > 0) {
        const turn = closestDeep(img, TURN_SELECTOR);
        // Never reject a brand-new image inside the newest/last turn even if AI Studio pre-mounted its turn container
        if (turn && turn !== latestTurn && beforeTurns.has(turn)) return false;
      }
      return true;
    });
    if (matchedImgs.length > 0) return matchedImgs;

    // Fallback: check if AI Studio rendered the generated image onto a <canvas> inside the model output
    const allCanvases = querySelectorAllDeep('canvas');
    return allCanvases.filter(cv => {
      if (!visible(cv) || !isModelOutput(cv)) return false;
      if ((cv.width || 0) < 200 || (cv.height || 0) < 200) return false;
      if (beforeCanvases && beforeCanvases.has(cv)) return false;
      if (beforeTurns && beforeTurns.size > 0) {
        const turn = closestDeep(cv, TURN_SELECTOR);
        if (turn && turn !== latestTurn && beforeTurns.has(turn)) return false;
      }
      return true;
    });
  }

  const AI_STUDIO_ERROR_PATTERNS = [
    /model (?:isn't|is not|isn’t) available[^\n]*/i,
    /service (?:is )?(?:currently |temporarily )?unavailable[^\n]*/i,
    /(?:model|service|server) (?:is )?(?:currently |temporarily )?(?:unavailable|overloaded)[^\n]*/i,
    /(?:rate limit|quota exceeded|too many requests|resource has been exhausted|limit reached|you(?:'ve| have) reached[^.\n]{0,120})/i,
    /(?:failed to generate|permission denied|blocked by safety|content blocked|violates our policies)/i,
    /(?:cannot generate|unable to generate|can't generate)[^.\n]{0,120}/i,
    /(?:đã đạt (?:đến )?giới hạn|quá nhiều yêu cầu|không thể tạo (?:thêm )?ảnh)[^.\n]{0,120}/i
  ];

  function cleanErrorText(raw) {
    const lines = String(raw || '').split(/\r?\n/).map(line => line.trim()).filter(Boolean);
    while (lines.length > 1 && /^(?:error|error_outline|warning|report|info)$/i.test(lines[0])) lines.shift();
    while (lines.length > 1 && /^(?:close|dismiss|đóng)$/i.test(lines[lines.length - 1])) lines.pop();
    return lines.join(' ').trim();
  }

  function isGenericFailureText(text) {
    return /^Failed to generate(?:\s+content)?[.!:]?$/i.test(String(text || '').trim());
  }

  function detectFatalError(previousErrors = new Set()) {
    let genericFailure = null;
    const candidates = querySelectorAllDeep('[role="alert"], mat-snack-bar-container, .mat-mdc-snack-bar-label, ms-error-chunk, ms-text-chunk, .error-message, .error-banner, ms-chat-turn, ms-model-turn');
    for (const el of candidates) {
      if (previousErrors.has(el) || !visible(el)) continue;
      if (el.closest?.('textarea, [contenteditable="true"], #fillcoloring-aistudio-status, ms-prompt-input, .user-turn, [data-turn-role="user"], [data-role="user"]')) continue;
      if (el.matches?.('.user-turn, [data-turn-role="user"], [data-role="user"]')) continue;
      const raw = (el.innerText || el.textContent || '').trim();
      if (!raw) continue;
      const text = cleanErrorText(raw);
      if (!text || /^An internal error has occurred\.?$/i.test(text)) continue;
      if (text.length > 600) {
        const lines = raw.split(/\r?\n/).map(l => cleanErrorText(l)).filter(l => l && l.length <= 400);
        for (const line of lines) {
          if (/^An internal error has occurred\.?$/i.test(line)) continue;
          if (AI_STUDIO_ERROR_PATTERNS.some(pattern => pattern.test(line))) {
            if (isGenericFailureText(line)) genericFailure = genericFailure || line;
            else return line;
          }
        }
        continue;
      }
      for (const pattern of AI_STUDIO_ERROR_PATTERNS) {
        const match = text.match(pattern);
        // Keep the explanation after "Failed to generate" (quota, backend,
        // unsupported options, etc.) instead of discarding the useful cause.
        if (match) {
          if (isGenericFailureText(text)) genericFailure = genericFailure || text;
          else return text;
        }
      }
    }
    return genericFailure;
  }

  function dismissBlockingDialogsOnce() {
    const dialogs = querySelectorAllDeep('[role="dialog"], dialog, mat-dialog-container, .cdk-overlay-pane')
      .filter(el => visible(el) && /Welcome to AI Studio|Terms of Service|What's new/i.test(el.innerText || el.textContent || ''));
    for (const dialog of dialogs) {
      const btn = querySelectorAllDeep('button, [role="button"]', dialog).find(el =>
        visible(el) && !el.disabled && el.getAttribute('aria-disabled') !== 'true' &&
        /^(Continue|Tiếp tục|Got it|Dismiss|Close|Đóng)$/i.test((el.innerText || el.textContent || '').trim()));
      if (btn) {
        try { btn.click(); } catch (_) {}
      }
    }
  }

  function triggerCtrlEnter(target) {
    if (!target) return;
    try {
      target.focus();
      const opts = { key: 'Enter', code: 'Enter', keyCode: 13, which: 13, ctrlKey: true, bubbles: true, cancelable: true };
      target.dispatchEvent(new KeyboardEvent('keydown', opts));
      target.dispatchEvent(new KeyboardEvent('keyup', opts));
    } catch (_) {}
  }

  async function retryInternalError(marker, previousErrors = new Set()) {
    check();
    const internalError = querySelectorAllDeep('*').some(el =>
      !previousErrors.has(el) && visible(el) && !el.closest('textarea, [contenteditable="true"], #fillcoloring-aistudio-status') &&
      /^An internal error has occurred\.?$/i.test((el.innerText || el.textContent || '').trim()));
    const retryKey = marker + '-internal-error-retry';
    if (!internalError) return false;
    if (sessionStorage.getItem(retryKey)) {
      throw new Error('AI Studio báo An internal error has occurred. Đã thử lại 1 lần nhưng vẫn lỗi.');
    }
    showStatus('AI Studio gặp lỗi nội bộ. Đang tự chạy lại (1/1)...');
    // Confirm the lease is still live before authorizing another submission.
    const answer = await message('aistudio-ready');
    check();
    if (!answer?.task || answer.task.id !== task.id) return false;
    sessionStorage.setItem(retryKey, '1');
    sessionStorage.removeItem(marker);
    if (heartbeat) clearInterval(heartbeat);
    heartbeat = null;
    location.replace(task.url);
    return true;
  }

  async function dismissWelcomePopup() {
    const welcomeDialog = () => querySelectorAllDeep('[role="dialog"], dialog, mat-dialog-container, .cdk-overlay-pane')
      .find(el => visible(el) && /Welcome to AI Studio/i.test(el.innerText || el.textContent || ''));
    const deadline = Date.now() + 10000;
    showStatus('Đang chờ kiểm tra popup chào mừng AI Studio (10 giây)...');
    while (Date.now() < deadline) {
      check();
      const dialog = welcomeDialog();
      if (dialog) {
        const button = querySelectorAllDeep('button, [role="button"]', dialog).find(el =>
          visible(el) && !el.disabled && el.getAttribute('aria-disabled') !== 'true' &&
          /^(Continue|Tiếp tục)$/i.test((el.innerText || el.textContent || '').trim()));
        if (button) {
          button.click();
          await waitFor(() => !welcomeDialog(), 10, 'Popup chào mừng AI Studio chưa đóng. Hãy bấm Continue rồi chạy lại.');
        }
      }
      await sleep(250);
    }
    if (welcomeDialog()) throw new Error('Không đóng được popup chào mừng AI Studio. Hãy bấm Continue rồi chạy lại.');
  }

  async function run() {
    if (task.stage === 'origin') {
      // Respect the step-1 chat selected in settings, but never attach an image.
      task.image = '';
    }
    const marker = 'fillcoloring-aistudio-submitted-' + task.id;
    if (sessionStorage.getItem(marker)) {
      throw new Error('Tab đã xử lý yêu cầu này trước đó. Không gửi lại để tránh tạo ảnh trùng.');
    }

    const banner = document.createElement('div');
    banner.id = 'fillcoloring-aistudio-status';
    Object.assign(banner.style, {
      position: 'fixed', bottom: '12px', left: '12px', zIndex: '2147483647',
      background: '#1a73e8', color: 'white', padding: '12px 18px', borderRadius: '10px',
      font: '13px Segoe UI, sans-serif', maxWidth: '520px', pointerEvents: 'none'
    });
    document.body.append(banner);
    await forceFocus();

    heartbeat = setInterval(() => message('aistudio-progress', { message: phase }).catch(() => { /* Retry heartbeat; only explicit cancellation stops work. */ }), 2000);

    showStatus('Đang kiểm tra tài khoản Google…');
    await dismissWelcomePopup();
    await verifyAccount();

    showStatus('Đang chờ ô nhập AI Studio, tối đa 75 giây...');
    try {
      await waitFor(() => {
        dismissBlockingDialogsOnce();
        return editor();
      }, 75, 'Chưa thấy ô nhập AI Studio sau 75 giây.');
    } catch (error) {
      check();
      showStatus('Ô nhập chưa sẵn sàng. Đang mở tab mới để thử lại bước hiện tại...');
      const retry = await message('aistudio-reopen');
      if (retry?.retried) return;
      throw new Error('Đã mở lại AI Studio và chờ thêm 75 giây nhưng vẫn chưa thấy ô nhập. Kiểm tra đăng nhập trong tab AI Studio.');
    }

    await ensureModelSelected();
    check();

    if (task.stage !== 'origin' && task.image) {
      showStatus('Đang tải ảnh vào AI Studio…');
      await attach();
      check();
    } else {
      showStatus('Đang chuẩn bị nhập prompt tạo ảnh mới…');
    }

    const box = editor();
    if (!box) throw new Error('Không tìm thấy ô nhập prompt.');
    box.focus();
    await forceFocus();

    if (box.tagName === 'TEXTAREA' || box.tagName === 'INPUT') {
      box.value = task.prompt;
      box.dispatchEvent(new Event('input', { bubbles: true }));
      box.dispatchEvent(new Event('change', { bubbles: true }));
    } else {
      document.execCommand('selectAll', false, null);
      document.execCommand('insertText', false, task.prompt);
      if (!box.textContent.includes(task.prompt.slice(0, 30))) {
        box.textContent = task.prompt;
        box.dispatchEvent(new Event('input', { bubbles: true }));
        box.dispatchEvent(new Event('change', { bubbles: true }));
      }
    }

    const runBtn = await waitFor(() => {
      const b = runButton();
      return b && !b.disabled && b.getAttribute('aria-disabled') !== 'true' ? b : null;
    }, 40, 'Nút Run chưa sẵn sàng; ảnh có thể chưa tải xong.');

    // Ghi lại toàn bộ ảnh, lượt chat và thông báo lỗi ĐANG CÓ TRƯỚC KHI BẤM RUN
    // Tuyệt đối không lấy nhầm ảnh hoặc lỗi của các lượt tạo trước đó
    const previousErrors = new Set(querySelectorAllDeep('*').filter(el => {
      const txt = (el.innerText || el.textContent || '').trim();
      return /^An internal error has occurred\.?$/i.test(txt) ||
        AI_STUDIO_ERROR_PATTERNS.some(pattern => pattern.test(txt));
    }));
    const beforeRunElements = new Set(querySelectorAllDeep('img'));
    const beforeRunSrcs = new Set(querySelectorAllDeep('img').map(img => img.currentSrc || img.src || img.getAttribute?.('src') || '').filter(Boolean));
    const beforeModelTurns = new Set(querySelectorAllDeep(TURN_SELECTOR));
    const beforeRunCanvases = new Set(querySelectorAllDeep('canvas'));

    check();
    if (task.stage === 'origin') {
      const composer = box.closest('ms-prompt-input, .prompt-box, .input-area') || box.parentElement;
      if (!composer) throw new Error('Không xác định được vùng nhập prompt AI Studio.');
      const media = querySelectorAllDeep('ms-media-chunk, .media-chunk, .file-chip, ms-image-chunk', composer).filter(visible);
      const files = querySelectorAllDeep('input[type="file"]', composer).some(el => el.files?.length);
      if (media.length || files) {
        throw new Error('Bước 1 chỉ gửi chữ nhưng ô nhập hiện tại còn ảnh/tệp đính kèm. Hãy gỡ tệp trong ô nhập rồi chạy lại.');
      }
    }
    sessionStorage.setItem(marker, 'sent');
    runBtn.click();
    await forceFocus();

    showStatus('Đã nhấn Run. Đang chờ AI Studio khởi động xử lý…');

    // Chờ AI Studio bắt đầu tạo ảnh (chuyển sang trạng thái generating)
    const GENERIC_FATAL_GRACE_MS = 2500;
    let genericFatalSince = 0;
    const checkFatalError = () => {
      const fatal = detectFatalError(previousErrors);
      if (!fatal) {
        genericFatalSince = 0;
        return;
      }
      if (!isGenericFailureText(fatal)) {
        throw new Error('AI Studio báo lỗi: ' + fatal);
      }
      if (!genericFatalSince) genericFatalSince = Date.now();
      if (Date.now() - genericFatalSince >= GENERIC_FATAL_GRACE_MS) {
        throw new Error('AI Studio báo lỗi: ' + fatal);
      }
    };

    let generationStarted = false;
    let ctrlEnterRetried = false;
    const startDeadline = Date.now() + 15000;
    while (Date.now() < startDeadline) {
      check();
      if (await retryInternalError(marker, previousErrors)) return;
      checkFatalError();
      if (isGeneratingStatus() || getGeneratedImages(beforeRunElements, beforeRunSrcs, beforeModelTurns, beforeRunCanvases).length > 0) {
        generationStarted = true;
        break;
      }
      if (!ctrlEnterRetried && Date.now() > startDeadline - 5000) {
        const currentBox = editor();
        const currentText = (currentBox?.value ?? currentBox?.textContent ?? '').trim();
        const currentRun = runButton();
        if (currentText && currentRun && !currentRun.disabled && currentRun.getAttribute('aria-disabled') !== 'true') {
          ctrlEnterRetried = true;
          showStatus('Nút Run chưa kích hoạt; thử gửi phím tắt Ctrl+Enter…');
          triggerCtrlEnter(currentBox);
        }
      }
      await sleep(400);
    }

    showStatus('AI Studio đang xử lý và tạo ảnh màu…');

    // Chờ tạo ảnh: TUYỆT ĐỐI không lấy ảnh khi isGeneratingStatus() vẫn đang chạy!
    let stable = '', stableAt = 0, result = null;
    let idleAfterGenSince = 0;
    const maxWaitMs = 210 * 1000; // 3.5 phút thay vì treo 12 phút
    const deadline = Date.now() + maxWaitMs;
    const genStartTime = Date.now();

    while (Date.now() < deadline) {
      check();
      if (await retryInternalError(marker, previousErrors)) return;
      checkFatalError();
      const generating = isGeneratingStatus();
      const elapsedSec = Math.floor((Date.now() - genStartTime) / 1000);

      if (generating) {
        generationStarted = true;
        idleAfterGenSince = 0;
        showStatus(`AI Studio đang tạo ảnh… (${elapsedSec}s)`);
        stable = '';
        stableAt = 0;
      }
      if (elapsedSec % 4 === 0) {
        try { window.focus(); } catch (_) {}
      }
      if (!generating) {
        // AI Studio đã dừng tạo ảnh (không còn nút Stop, không còn spinner)
        if (generationStarted || elapsedSec >= 6) {
          showStatus(`AI Studio đã xử lý xong (${elapsedSec}s). Đang kiểm tra ảnh mới…`);
          scrollLatestOutputIntoView();
          const candidates = getGeneratedImages(beforeRunElements, beforeRunSrcs, beforeModelTurns, beforeRunCanvases);
          const candidate = candidates.at(-1);
          const isCanvasCandidate = candidate && candidate.tagName === 'CANVAS';
          const candW = isCanvasCandidate ? (candidate.width || 0) : (candidate ? (candidate.naturalWidth || candidate.width || 0) : 0);
          const candH = isCanvasCandidate ? (candidate.height || 0) : (candidate ? (candidate.naturalHeight || candidate.height || 0) : 0);
          const candReady = candidate && (isCanvasCandidate || candidate.complete) && candW >= 180 && candH >= 180;

          if (candReady) {
            idleAfterGenSince = 0;
            const src = isCanvasCandidate
              ? `canvas:${candW}x${candH}`
              : (candidate.currentSrc || candidate.src || candidate.getAttribute?.('src') || '');
            if (stable !== src) {
              stable = src;
              stableAt = Date.now();
            }
            // Chỉ khi ảnh mới giữ ổn định 2s SAU KHI tạo xong mới lấy
            if (Date.now() - stableAt >= 2000) {
              result = candidate;
              break;
            }
          } else {
            stable = '';
            stableAt = 0;
            if (generationStarted) {
              if (!idleAfterGenSince) idleAfterGenSince = Date.now();
              if (Date.now() - idleAfterGenSince >= 45000) {
                const latestTurn = querySelectorAllDeep(TURN_SELECTOR).at(-1);
                const turnTxt = ((latestTurn?.innerText || latestTurn?.textContent || '').replace(/\s+/g, ' ').trim()).slice(0, 220);
                const debugImgs = querySelectorAllDeep('img').map(im => {
                  const s = (im.currentSrc || im.src || '').slice(0, 36);
                  return `${im.naturalWidth}x${im.naturalHeight}:vis=${visible(im)}:mod=${isModelOutput(im)}:oldSrc=${beforeRunSrcs.has(im.currentSrc || im.src || '')}:${s}`;
                }).slice(-5).join('; ');
                throw new Error(
                  'AI Studio đã chạy xong nhưng không xuất ảnh sau 45 giây.'
                  + (turnTxt ? ` Phản hồi model: "${turnTxt}".` : '')
                  + (debugImgs ? ` [DOM imgs: ${debugImgs}]` : '')
                );
              }
            }
          }
        }
      }
      await sleep(1000);
    }

    if (!result && await retryInternalError(marker, previousErrors)) return;
    if (!result) throw new Error('AI Studio chưa trả về ảnh sau 3.5 phút. Xem tab AI Studio hoặc để hệ thống chuyển sang Gemini Web.');

    showStatus('Đang đưa ảnh kết quả về Studio…');
    clearInterval(heartbeat);
    heartbeat = null;

    const isCanvasResult = result.tagName === 'CANVAS';
    const url = isCanvasResult ? '' : (result.currentSrc || result.src || result.getAttribute?.('src') || '');
    let imageBase64 = null;
    if (!isCanvasResult && url.startsWith('data:image/') && url.includes(';base64,')) {
      imageBase64 = url.split(',')[1] || null;
    }
    if (!imageBase64) {
      try {
        if (isCanvasResult) {
          imageBase64 = result.toDataURL('image/png').split(',')[1];
        } else {
          const canvas = document.createElement('canvas');
          canvas.width = result.naturalWidth || result.width;
          canvas.height = result.naturalHeight || result.height;
          const ctx = canvas.getContext('2d');
          ctx.drawImage(result, 0, 0);
          imageBase64 = canvas.toDataURL('image/png').split(',')[1];
        }
      } catch (_) {
        imageBase64 = null;
      }
    }
    if (!imageBase64) {
      try {
        const resp = await fetch(url, { credentials: 'include' });
        if (resp.ok) {
          const blob = await resp.blob();
          const reader = new FileReader();
          imageBase64 = await new Promise((resolve, reject) => {
            reader.onload = () => resolve(reader.result.split(',')[1]);
            reader.onerror = reject;
            reader.readAsDataURL(blob);
          });
        }
      } catch (_) {}
    }

    const reportedModel = activeModelId || getCurrentModelId() || '';
    if (imageBase64) {
      await message('aistudio-result', { image: imageBase64, active_model: reportedModel });
    } else {
      await message('aistudio-result', { url, active_model: reportedModel });
    }

    showStatus('Đã lưu ảnh vào Studio. Quay lại công cụ để duyệt kết quả.');
  }

  async function start() {
    for (let i = 0; i < 15; i++) {
      const answer = await chrome.runtime.sendMessage({ type: 'aistudio-ready' }).catch(() => null);
      if (answer?.task) { task = answer.task; break; }
      await sleep(1000);
    }
    if (!task) return;
    await forceFocus();
    try {
      await run();
    } catch (error) {
      showStatus(error.message);
      const reportedModel = activeModelId || getCurrentModelId() || '';
      if (!cancelled) await message('aistudio-error', { error: error.message, active_model: reportedModel }).catch(() => {});
    } finally {
      if (heartbeat) clearInterval(heartbeat);
    }
  }

  start();
})();
