/* Operates visible UI only. No private endpoints, cookie extraction, or API fallback.
 * Gemini selectors may change; unknown UI stops with a recoverable message.
 */
(() => {
  'use strict';
  if (window.__fillColoringBridgeLoaded) return;
  window.__fillColoringBridgeLoaded = true;
  let task = null, cancelled = false, phase = 'Đang mở Gemini…', heartbeat = null;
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

  const buttons = () => [...new Set([
    ...document.querySelectorAll('button,[role="button"],[role="menuitem"],.mat-mdc-menu-item,mat-menu-item'),
    ...querySelectorAllDeep('button,[role="button"],[role="menuitem"]', document)
  ])].filter(visible);

  const findButton = regex => buttons().find(el => regex.test(label(el)));

  const editor = () => querySelectorAllDeep(
    'rich-textarea [contenteditable="true"],div[contenteditable="true"][role="textbox"],.ql-editor[contenteditable="true"]',
    document
  ).find(visible);

  const send = () => findButton(/^(?:send(?: message)?|gửi(?: tin nhắn)?)(?:\s|$)|gửi lời nhắc|^gửi$|^send$/i);
  const stopping = () => findButton(/stop response|stop generating|dừng câu trả lời|dừng tạo|ngừng tạo/i);
  const responseRoots = () => [
    ...querySelectorAllDeep('model-response,[data-message-author-role="model"],.model-response,[aria-label="Gemini"]')
  ].filter(visible);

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
    const banner = document.getElementById('fillcoloring-status');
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

    await waitFor(() => document.body && (accountLabel() || findEmails().length || editor()), 15, 'Trang Gemini chưa tải xong.');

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
      console.warn(`Tab Gemini đang mở tài khoản ${otherEmails[0]} (cài đặt: ${task.email}).`);
      return;
    }

    if (accountLabel()) {
      return;
    }

    throw new Error('Chưa đăng nhập Google trên Gemini. Hãy đăng nhập tài khoản ' + task.email + ' rồi thử lại.');
  }

  function quotaMessage() {
    const text = responseRoots().map(el => el.innerText).join(' ');
    const patterns = [
      /you(?:'ve| have) reached[^.\n]{0,180}/i,
      /đã đạt (?:đến )?giới hạn[^.\n]{0,180}/i,
      /không thể tạo (?:thêm )?ảnh[^.\n]{0,180}/i,
      /can(?:not|'t) generate (?:any more|more) images[^.\n]{0,180}/i
    ];
    return patterns.map(p => text.match(p)?.[0]).find(Boolean);
  }

  function findFileInput(root = document) {
    const inputs = querySelectorAllDeep('input[type="file"]', root);
    return inputs.find(visible) || inputs[0] || null;
  }

  function findPlusButton() {
    const box = editor();
    const all = buttons();

    // 1. Check aria-label / title / text
    const regex = /công cụ|tools?|menu.*công cụ|thêm|add|\+|plus|tải (?:tệp|tập tin)|upload|đính kèm|attachment/i;
    const byLabel = all.find(el => regex.test(label(el)));
    if (byLabel) return byLabel;

    // 2. Button with text '+' or SVG/icon with 'add'
    const byIcon = all.find(el => {
      const txt = (el.textContent || '').trim();
      if (txt === '+' || txt === 'add') return true;
      const icon = el.querySelector('svg, mat-icon');
      return icon && ((icon.textContent || '').trim() === 'add' || (icon.getAttribute('data-icon') || '').includes('add'));
    });
    if (byIcon) return byIcon;

    // 3. Button with popup menu
    const byPopup = all.find(el => el.getAttribute('aria-haspopup') === 'menu' || el.getAttribute('aria-haspopup') === 'true');
    if (byPopup) return byPopup;

    // 4. Fallback: Any button to the left of the editor in the prompt container
    if (box) {
      const boxRect = box.getBoundingClientRect();
      const container = box.closest('form, [role="region"], mat-form-field, .input-area, .chat-input')
        || box.parentElement?.parentElement?.parentElement;
      if (container) {
        const leftBtns = [...container.querySelectorAll('button,[role="button"]')].filter(visible).filter(b => {
          const r = b.getBoundingClientRect();
          return r.left < boxRect.left && r.width > 10 && r.height > 10;
        });
        if (leftBtns.length) return leftBtns[0];
      }
    }
    return null;
  }

  function findUploadMenuItem() {
    const items = buttons();
    return items.find(el => /tải (?:tệp|tập tin) lên|tải (?:tệp|tập tin)|upload (?:file|from computer)/i.test(label(el)));
  }

  function composerRoot(box = editor()) {
    return box?.closest?.('input-area-v2, .input-area-container, .input-area, fieldset, form, [role="region"], mat-form-field')
      || box?.closest?.('rich-textarea')?.parentElement?.parentElement
      || box?.parentElement?.parentElement?.parentElement
      || null;
  }

  function closeOpenMenus(box = editor()) {
    try {
      const backdrops = [...document.querySelectorAll('.cdk-overlay-backdrop')].filter(visible);
      for (const bd of backdrops) bd.click();
      document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', code: 'Escape', keyCode: 27, bubbles: true }));
      if (box) {
        box.focus();
        box.click();
      }
    } catch (_) {}
  }

  function hasReadyComposerAttachment(oldComposerImgs, filenameTarget = task?.filename) {
    const box = editor();
    const root = composerRoot(box);
    const scope = root || document;
    const uploading = querySelectorAllDeep('[role="progressbar"], mat-progress-spinner, mat-spinner, .loading-spinner', scope)
      .some(el => visible(el) && !el.closest?.('model-response'));
    if (uploading) return false;

    if (filenameTarget) {
      const hasName = querySelectorAllDeep('[title],[aria-label]', scope).some(el => {
        if (!visible(el) || el.closest?.('model-response')) return false;
        const t = (el.getAttribute?.('title') || '') + ' ' + (el.getAttribute?.('aria-label') || '');
        return t.includes(filenameTarget);
      });
      if (hasName) return true;
    }

    const chips = querySelectorAllDeep(
      'attachment-chip, .attachment-container, .file-preview, .uploaded-image, .xap-filed-upload-preview, [data-test-id*="attachment"], [data-test-id*="file"]',
      scope
    ).filter(el => visible(el) && !el.closest?.('model-response'));
    if (chips.length) return true;

    // Only count preview <img> inside the composer container, never promotional hero cards floating on the landing page.
    if (root) {
      const thumbs = querySelectorAllDeep('img', root).filter(img => {
        if (!visible(img) || img.closest?.('model-response')) return false;
        const src = img.currentSrc || img.src || '';
        if (!src || (oldComposerImgs && oldComposerImgs.has(src))) return false;
        return (img.naturalWidth >= 32 && img.naturalHeight >= 32) || src.startsWith('blob:') || src.startsWith('data:image/');
      });
      if (thumbs.length) return true;
    }
    return false;
  }

  function dispatchPasteAndDrop(dt) {
    const box = editor();
    if (!box) return;
    const promptContainer = composerRoot(box) || box.parentElement;
    try {
      box.focus();
      box.dispatchEvent(new ClipboardEvent('paste', { bubbles: true, cancelable: true, clipboardData: dt }));
    } catch (_) {}
    try {
      const dropTarget = promptContainer || box;
      dropTarget.dispatchEvent(new DragEvent('dragenter', { bubbles: true, cancelable: true, dataTransfer: dt }));
      dropTarget.dispatchEvent(new DragEvent('dragover', { bubbles: true, cancelable: true, dataTransfer: dt }));
      dropTarget.dispatchEvent(new DragEvent('drop', { bubbles: true, cancelable: true, dataTransfer: dt }));
    } catch (_) {}
  }

  async function attach() {
    // Allow initial landing/promo splash hydration to settle before interacting with the composer
    await sleep(1000);
    const initialRoot = composerRoot(editor());
    const oldComposerImgs = new Set(
      (initialRoot ? querySelectorAllDeep('img', initialRoot) : [])
        .map(img => img.currentSrc || img.src)
        .filter(Boolean)
    );
    const bytes = Uint8Array.from(atob(task.image), c => c.charCodeAt(0));
    const file = new File([bytes], task.filename, { type: 'image/png' });
    const dt = new DataTransfer();
    dt.items.add(file);

    showStatus('Đang mở ô tải ảnh…');

    // 1. Look for existing file input
    let input = findFileInput();

    // 2. If no file input yet, open tools menu if needed
    if (!input) {
      let uploadItem = findUploadMenuItem();
      if (!uploadItem) {
        const plusBtn = findPlusButton();
        if (plusBtn) {
          plusBtn.click();
          await sleep(600);
          uploadItem = findUploadMenuItem();
        }
      }

      // Check again after opening menu
      input = findFileInput();

      // 3. If still no input, try finding inside/around the uploadItem or click it with capture listener
      if (!input && uploadItem) {
        input = uploadItem.querySelector('input[type="file"]')
          || uploadItem.closest('label')?.querySelector('input[type="file"]')
          || uploadItem.parentElement?.querySelector('input[type="file"]');

        if (!input) {
          // Listen during capture phase to catch input.click() and prevent native OS file dialog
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
            uploadItem.click();
            await sleep(400);
          } finally {
            window.removeEventListener('click', onCaptureClick, true);
          }
          if (capturedInput) input = capturedInput;
        }
      }

      // Check one more time anywhere in the document/shadow DOM
      if (!input) input = findFileInput();
    }

    let attached = false;

    // A) If file input is found, set files and fire change/input events
    if (input) {
      try {
        input.files = dt.files;
        input.dispatchEvent(new Event('change', { bubbles: true }));
        input.dispatchEvent(new Event('input', { bubbles: true }));
        attached = true;
      } catch (err) {
        console.warn('Set input.files failed, trying fallback:', err);
      }
    }

    // Close any opened + menu/backdrop BEFORE focusing editor or dispatching paste/drop
    closeOpenMenus(editor());
    await sleep(300);

    // B) If no file input handled it, dispatch Paste + Drag & Drop onto the focused editor/composer
    if (!attached) {
      dispatchPasteAndDrop(dt);
    }

    // Wait for composer-scoped attachment preview (and upload spinner completion), retrying paste if ignored during splash hydration
    showStatus('Đang chờ Gemini nhận ảnh đính kèm…');
    const attachStart = Date.now();
    let pasteRetries = 0;
    await waitFor(() => {
      if (hasReadyComposerAttachment(oldComposerImgs)) return true;
      const elapsed = Date.now() - attachStart;
      if (pasteRetries < 3 && elapsed >= (pasteRetries + 1) * 4500) {
        pasteRetries++;
        closeOpenMenus(editor());
        dispatchPasteAndDrop(dt);
      }
      return false;
    }, 60, 'Gemini chưa nhận ảnh đính kèm. Chưa gửi prompt; kiểm tra tab Gemini.');

    await sleep(400);
    if (editor()) {
      editor().focus();
      editor().click();
    }
  }

  async function run() {
    const marker = 'fillcoloring-submitted-' + task.id;
    const existing = sessionStorage.getItem(marker);
    const banner = document.createElement('div');
    banner.id = 'fillcoloring-status';
    Object.assign(banner.style, {
      position: 'fixed', bottom: '12px', left: '12px', zIndex: '2147483647',
      background: '#443469', color: 'white', padding: '12px 18px', borderRadius: '10px',
      font: '13px Segoe UI, sans-serif', maxWidth: '520px', pointerEvents: 'none'
    });
    document.body.append(banner);
    await forceFocus();
    heartbeat = setInterval(() => message('gemini-progress', { message: phase }).catch(() => { /* Retry heartbeat; only explicit cancellation stops work. */ }), 2000);
    if (!existing) {
    showStatus('Đang kiểm tra tài khoản Google…');
    await verifyAccount();
    await waitFor(editor, 40, 'Chưa thấy ô nhập Gemini. Hãy hoàn tất đăng nhập hoặc thông báo mở đầu trong tab.');
    if (responseRoots().length) throw new Error('Tab không phải cuộc trò chuyện mới. Chưa gửi ảnh để tránh trộn hội thoại.');
    if (task.stage !== 'theme-prompts' && task.stage !== 'origin' && task.image) {
      showStatus(task.stage === 'patch' ? 'Đang tải ảnh line vào Gemini…' : 'Đang tải ảnh vào Gemini…');
      await attach();
    }
    check();
    const box = editor();
    if (!box) throw new Error('Không tìm thấy ô nhập prompt.');
    box.focus();
    await forceFocus();
    const fillEditorText = (targetBox) => {
      if (!targetBox) return;
      targetBox.focus();
      if ((targetBox.textContent || '').trim().length > 0) {
        document.execCommand('selectAll', false, null);
      }
      document.execCommand('insertText', false, task.prompt);
      if (!(targetBox.textContent || '').includes(task.prompt.slice(0, 30))) {
        targetBox.textContent = task.prompt;
        targetBox.dispatchEvent(new Event('input', { bubbles: true }));
      }
    };

    fillEditorText(box);
    const submit = await waitFor(() => {
      const b = send();
      return b && !b.disabled && b.getAttribute('aria-disabled') !== 'true' ? b : null;
    }, 60, 'Nút Gửi chưa sẵn sàng; ảnh có thể chưa tải xong.');
    check();
    sessionStorage.setItem(marker, 'sent');
    submit.click();
    await forceFocus();

    // Confirm the prompt actually launched a turn (do not hang 12 minutes at 0 responses if landing splash swallowed click)
    const hasConversationStarted = () => {
      if (responseRoots().length > 0 || stopping()) return true;
      const queries = querySelectorAllDeep('user-query, .user-query, [data-message-author-role="user"]', document).filter(visible);
      return queries.length > 0;
    };
    const sendStart = Date.now();
    let sendRetried = 0;
    while (Date.now() - sendStart < 25000) {
      check();
      if (hasConversationStarted()) break;
      const elapsed = Date.now() - sendStart;
      if (sendRetried < 2 && elapsed >= (sendRetried + 1) * 6000) {
        sendRetried++;
        const curBox = editor();
        if (curBox && !(curBox.textContent || '').includes(task.prompt.slice(0, 20))) {
          fillEditorText(curBox);
          await sleep(300);
        }
        const curSend = send();
        if (curSend && !curSend.disabled && curSend.getAttribute('aria-disabled') !== 'true') {
          curSend.click();
        } else if (curBox) {
          curBox.focus();
          const enterOpts = { key: 'Enter', code: 'Enter', keyCode: 13, which: 13, bubbles: true, cancelable: true };
          curBox.dispatchEvent(new KeyboardEvent('keydown', enterOpts));
          curBox.dispatchEvent(new KeyboardEvent('keyup', enterOpts));
        }
      }
      await sleep(500);
    }
    if (!hasConversationStarted()) {
      sessionStorage.removeItem(marker);
      throw new Error('Gemini chưa nhận lệnh gửi sau 25 giây (có thể vướng màn hình giới thiệu). Sẽ tự mở lại để thử lại.');
    }
    }
    if (task.stage === 'theme-prompts') {
      showStatus('Gemini đang viết danh sách prompt cho chủ đề…');
      let lastText = '', unchangedSince = 0;
      const end = Date.now() + 12 * 60 * 1000;
      while (Date.now() < end) {
        check();
        const root = responseRoots().at(-1);
        const content = root?.querySelector('.markdown, .model-response-text, message-content') || root;
        const text = (content?.innerText || '').trim();
        if (text && !stopping()) {
          if (text !== lastText) { lastText = text; unchangedSince = Date.now(); }
          const hasCompletion = root?.querySelector('button[aria-label*="Copy"],button[aria-label*="copy"],button[aria-label*="Sao chép"],.response-footer');
          if (hasCompletion && Date.now() - unchangedSince > 4000) {
            await message('gemini-result', { text });
            showStatus('Đã gửi danh sách prompt về Studio để tạo level.');
            return;
          }
        } else { lastText = ''; unchangedSince = 0; }
        await sleep(1000);
      }
      throw new Error('Hết thời gian chờ danh sách prompt Gemini. Hãy kiểm tra tab Gemini.');
    }
    showStatus(task.stage === 'patch' ? 'Gemini đang vá nét…' : task.stage === 'origin' ? 'Gemini đang tạo tranh màu gốc…' : 'Gemini đang tô màu…');
    const waitLabel = task.stage === 'patch' ? 'Gemini đang vá nét…' : task.stage === 'origin' ? 'Gemini đang tạo tranh màu gốc…' : 'Gemini đang tô màu…';
    let stable = '', stableAt = 0, result = null;
    const deadline = Date.now() + 12 * 60 * 1000;
    while (Date.now() < deadline) {
      check();
      const quota = quotaMessage();
      if (quota) throw new Error('Gemini web: ' + quota);
      const roots = responseRoots();
      const images = [...new Set(roots.flatMap(root => querySelectorAllDeep('img', root)))]
        .filter(img => visible(img) && !img.closest?.('user-query,.user-query,[data-message-author-role="user"]') &&
          img.complete && img.naturalWidth >= 256 && img.naturalHeight >= 256);
      showStatus(`${waitLabel} (${roots.length} vùng trả lời, ${images.length} ảnh đã tải)`);
      const candidate = images.at(-1);
      const src = candidate ? (candidate.currentSrc || candidate.src || '') : '';
      if (candidate && src && !stopping()) {
        if (stable !== src) { stable = src; stableAt = Date.now(); }
        if (Date.now() - stableAt > 4000) { result = candidate; break; }
      } else { stable = ''; stableAt = 0; }
      try { window.focus(); } catch (_) {}
      await sleep(1000);
    }
    if (!result) throw new Error('Gemini chưa trả về ảnh sau 12 phút. Xem tab; không tự gửi lại prompt.');
    showStatus('Đang đưa ảnh kết quả về Studio…');
    clearInterval(heartbeat);
    heartbeat = null;
    const url = result.currentSrc || result.src || '';
    let imageBase64 = null;
    if (url.startsWith('data:image/') && url.includes(';base64,')) {
      const encoded = url.split(',')[1] || '';
      if (encoded && encoded.length <= 24 * 1024 * 1024) imageBase64 = encoded;
    }
    if (!imageBase64) {
      try {
        if (typeof result.decode === 'function') await result.decode().catch(() => {});
        const canvas = document.createElement('canvas');
        canvas.width = result.naturalWidth;
        canvas.height = result.naturalHeight;
        canvas.getContext('2d').drawImage(result, 0, 0);
        const dataUrl = canvas.toDataURL('image/png');
        const encoded = dataUrl && dataUrl.includes(',') ? dataUrl.split(',')[1] : '';
        if (encoded && encoded.length <= 24 * 1024 * 1024) imageBase64 = encoded;
      } catch (_) {
        imageBase64 = null;
      }
    }
    if (!imageBase64 && url) {
      try {
        const resp = await fetch(url, { credentials: 'include' });
        const type = (resp.headers.get('content-type') || '').toLowerCase();
        if (resp.ok && (!type || type.startsWith('image/') || type.includes('octet-stream'))) {
          const blob = await resp.blob();
          const encoded = await new Promise((resolve, reject) => {
            const reader = new FileReader();
            reader.onload = () => resolve(String(reader.result || '').split(',')[1] || '');
            reader.onerror = reject;
            reader.readAsDataURL(blob);
          });
          if (encoded && encoded.length <= 24 * 1024 * 1024) imageBase64 = encoded;
        }
      } catch (_) {
        imageBase64 = null;
      }
    }
    if (imageBase64) {
      await message('gemini-result', { image: imageBase64 });
    } else if (url) {
      await message('gemini-result', { url });
    } else {
      throw new Error('Không đọc được dữ liệu ảnh từ Gemini.');
    }
    showStatus('Đã lưu ảnh vào Studio. Quay lại công cụ để duyệt kết quả.');
  }

  async function start() {
    for (let i = 0; i < 15; i++) {
      const answer = await chrome.runtime.sendMessage({ type: 'gemini-ready', capabilities: ['theme-prompts'] }).catch(() => null);
      if (answer?.task) { task = answer.task; break; }
      await sleep(1000);
    }
    if (!task) return;
    await forceFocus();
    try {
      await run();
    } catch (error) {
      showStatus(error.message);
      if (!cancelled) await message('gemini-error', { error: error.message }).catch(() => {});
    } finally {
      if (heartbeat) clearInterval(heartbeat);
    }
  }

  start();
})();
