'use strict';
(() => {
  const $ = id => document.getElementById(id);
  const token = document.querySelector('meta[name="app-token"]')?.content || '';

  let tbState = null;
  let formDraft = null;
  let shellBuilt = false;
  let pollTimer = null;
  let draftSaveTimer = null;
  let deployingNow = false;
  let lastDeployedUrl = '';
  let assetCacheBust = Date.now();
  let requestingPrompts = false;

  function showToast(msg) {
    const t = $('toast');
    if (!t) return;
    t.textContent = msg;
    t.hidden = false;
    clearTimeout(window.__catToastTimer);
    window.__catToastTimer = setTimeout(() => { t.hidden = true; }, 7000);
  }

  async function tbApi(path, body = null) {
    const opts = body !== null
      ? { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-App-Token': token }, body: JSON.stringify(body) }
      : {};
    const res = await fetch('/api/theme/' + path, opts);
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || 'Lỗi thao tác Tạo Chủ đề.');
    return data;
  }

  async function deployCatalogApi() {
    const res = await fetch('/api/catalog/deploy', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-App-Token': token },
      body: JSON.stringify({}),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || 'Lỗi Deploy Firebase Hosting.');
    return data;
  }

  function el(tag, cls, text) {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text !== undefined && text !== null) node.textContent = text;
    return node;
  }

  function btn(text, cls, onClick, disabled = false) {
    const b = el('button', cls, text);
    b.type = 'button';
    b.disabled = disabled;
    if (onClick) b.onclick = onClick;
    return b;
  }

  function slugifyClientTag(raw) {
    return String(raw || '')
      .trim()
      .replace(/đ/g, 'd')
      .replace(/Đ/g, 'D')
      .normalize('NFKD')
      .replace(/[\u0300-\u036f]/g, '')
      .replace(/[^A-Za-z0-9_-]+/g, '_')
      .replace(/^[_-]+|[_-]+$/g, '')
      .toLowerCase()
      .slice(0, 64);
  }

  function cleanPastedLine(line) {
    return String(line || '')
      .trim()
      .replace(/^(?:prompt\s*#?\d+\s*[:.-]\s*|\d+\s*[.)\-:]\s*|[-•*]\s+)/i, '')
      .trim();
  }

  function ensureDraftInitialized(serverDraft) {
    if (formDraft) return;
    const d = serverDraft || {};
    const count = Math.max(1, Math.min(100, Number(d.count || 5)));
    const prompts = Array.isArray(d.prompts) ? d.prompts.slice(0, count).map(x => String(x || '')) : [];
    while (prompts.length < count) prompts.push('');
    formDraft = {
      theme: String(d.theme || ''),
      displayEn: String(d.displayEn || ''),
      displayVn: String(d.displayVn || ''),
      count,
      prompts,
      promptTemplate: String(d.promptTemplate || ''),
      priceType: Number(d.priceType || 0),
      price: Math.max(0, Number(d.price || 0)),
      lineThreshold: d.lineThreshold !== undefined ? Number(d.lineThreshold) : 70,
      colorMergeThreshold: d.colorMergeThreshold !== undefined ? Number(d.colorMergeThreshold) : 1.1,
      mergeSingletonColors: d.mergeSingletonColors !== undefined ? Boolean(d.mergeSingletonColors) : true,
      singletonMergeThreshold: d.singletonMergeThreshold !== undefined ? Number(d.singletonMergeThreshold) : 2.5,
      maxRetries: d.maxRetries !== undefined ? Number(d.maxRetries) : 2,
    };
  }

  function scheduleSaveDraft() {
    if (!formDraft) return;
    clearTimeout(draftSaveTimer);
    draftSaveTimer = setTimeout(() => {
      tbApi('draft', formDraft).catch(() => {});
    }, 650);
  }

  async function loadThemeBuilderState() {
    try {
      const prevStatus = tbState?.job?.status;
      tbState = await tbApi('state');
      ensureDraftInitialized(tbState.draft);
      if (tbState.job?.status === 'running' || prevStatus === 'running') {
        const incoming = tbState.draft?.prompts;
        if (Array.isArray(incoming) && JSON.stringify(incoming) !== JSON.stringify(formDraft.prompts)) {
          formDraft.prompts = incoming.slice();
          formDraft.count = tbState.draft.count;
          rebuildPromptRows();
        }
      }

      if (!shellBuilt) {
        buildShell();
        shellBuilt = true;
      }

      const nowStatus = tbState.job?.status;
      if (nowStatus === 'running') {
        schedulePoll();
      } else {
        stopPoll();
        if (prevStatus === 'running' && nowStatus !== 'running') {
          assetCacheBust = Date.now();
          if (nowStatus === 'done') {
            showToast(`🎉 Đã tạo & PUSH xong ${tbState.job.doneCount}/${tbState.job.total} tranh chủ đề "${tbState.job.tag}"! Nhấn Deploy Hosting để đưa lên game.`);
          } else if (nowStatus === 'partial') {
            showToast(`⚠️ Đã xong ${tbState.job.doneCount}/${tbState.job.total} tranh (${tbState.job.errorCount} lỗi). Bạn có thể Chạy lại tranh lỗi hoặc Deploy.`);
          }
          if (window.reloadCatalogState) window.reloadCatalogState();
        }
      }

      updateDynamicUI();
    } catch (e) {
      showToast(e.message);
    }
  }
  window.loadThemeBuilderState = loadThemeBuilderState;

  function schedulePoll() {
    if (pollTimer) return;
    pollTimer = setInterval(loadThemeBuilderState, 900);
  }

  function stopPoll() {
    if (pollTimer) {
      clearInterval(pollTimer);
      pollTimer = null;
    }
  }

  function resolveClientThemeInfo() {
    const raw = (formDraft?.theme || '').trim();
    const existing = tbState?.existingThemes || [];
    if (!raw) return { valid: false, tag: '', isExisting: false, count: 0, vn: '' };
    const slug = slugifyClientTag(raw);
    const match = existing.find(t => t.tag.toLowerCase() === raw.toLowerCase() || (slug && t.tag.toLowerCase() === slug.toLowerCase()));
    if (match) {
      return { valid: true, tag: match.tag, isExisting: true, count: match.count, vn: match.vn || '' };
    }
    if (!slug) return { valid: false, tag: '', isExisting: false, count: 0, vn: '' };
    return { valid: true, tag: slug, isExisting: false, count: 0, vn: '' };
  }

  function buildShell() {
    const shell = $('theme-shell');
    if (!shell) return;
    shell.replaceChildren();

    // 1. Header
    const top = el('div', 'cat-top-title');
    const titleWrap = el('div', '');
    titleWrap.append(
      el('div', 'eyebrow', 'AUTO LIBRARY THEME PIPELINE · 1-CLICK TO DEPLOY'),
      el('h1', '', '📚 Library — Tạo / Bổ sung Chủ đề')
    );
    const rightControls = el('div', 'cat-pic-right');
    const focusLbl = el('label', 'tb-focus-toggle');
    const focusCb = document.createElement('input');
    focusCb.type = 'checkbox';
    focusCb.id = 'tb-force-focus';
    focusCb.checked = localStorage.getItem('force-focus') !== 'false';
    focusCb.onchange = () => {
      const enabled = focusCb.checked;
      localStorage.setItem('force-focus', enabled ? 'true' : 'false');
      ['toggle-force-focus', 'toggle-force-focus-bar', 'setting-force-focus'].forEach(id => {
        const node = $(id);
        if (node) node.checked = enabled;
      });
      window.postMessage({ type: 'studio-toggle-force-focus', forceFocus: enabled }, '*');
    };
    focusLbl.append(focusCb, el('span', '', '🎯 Buộc Focus tab AI'));
    rightControls.append(focusLbl);
    top.append(titleWrap, rightControls);
    shell.append(top);

    // Overview box
    const introBox = el('div', 'cat-box');
    const connRow = el('div', 'cat-mode-row');
    const connBadge = el('span', 'cat-mode-badge', '');
    connBadge.id = 'tb-conn-badge';
    connRow.append(connBadge);
    introBox.append(connRow);
    const flow = el('div', 'tb-flow-steps');
    flow.append(
      el('span', '', '1. AI Studio (Tranh gốc)'), el('b', '', '→'),
      el('span', '', '2. Canva (Line nét)'), el('b', '', '→'),
      el('span', '', '3. Gemini (Vá kín nét)'), el('b', '', '→'),
      el('span', '', '4. AI Studio (Tô màu)'), el('b', '', '→'),
      el('span', '', '5. Xóa nền (line_final)'), el('b', '', '→'),
      el('span', '', '6. Tạo .bytes + Thumbnail + PUSH ServerData'), el('b', '', '→'),
      el('span', '', '🚀 Nhấn Deploy!')
    );
    introBox.append(flow);
    shell.append(introBox);

    // 2. Deploy Box (Prominent at top when ready, and always accessible)
    const deployCard = el('div', 'tb-deploy-card pending');
    deployCard.id = 'tb-deploy-card';
    const deployInfo = el('div', 'tb-deploy-info');
    const deployTitle = el('strong', '');
    deployTitle.id = 'tb-deploy-title';
    const deploySub = el('span', '');
    deploySub.id = 'tb-deploy-sub';
    deployInfo.append(deployTitle, deploySub);
    const deployActions = el('div', 'cat-pic-right');
    deployActions.id = 'tb-deploy-actions';
    deployCard.append(deployInfo, deployActions);
    shell.append(deployCard);

    // 3. Theme & Count Configuration Box
    const cfgBox = el('div', 'cat-box');
    cfgBox.append(el('h3', 'cat-section-title', '1. Thông tin Chủ đề & Số lượng tranh'));

    const topGrid = el('div', 'tb-top-grid');

    const themeField = el('div', 'tb-field');
    const themeLblRow = el('div', 'cat-sub-top');
    themeLblRow.append(el('label', '', 'Tên chủ đề (Tag trong Tab Library)'));
    const themeBadge = el('span', 'cat-pill', '');
    themeBadge.id = 'tb-theme-badge';
    themeLblRow.append(themeBadge);

    const themeInp = document.createElement('input');
    themeInp.type = 'text';
    themeInp.id = 'tb-theme-input';
    themeInp.placeholder = 'Nhập chủ đề mới (vd: ocean, space, lễ hội) hoặc chọn chủ đề sẵn có bên dưới…';
    themeInp.setAttribute('list', 'tb-existing-datalist');
    themeInp.value = formDraft.theme;
    themeInp.oninput = () => {
      formDraft.theme = themeInp.value;
      updateFormBadgesOnly();
      scheduleSaveDraft();
    };

    const datalist = document.createElement('datalist');
    datalist.id = 'tb-existing-datalist';

    const chipsWrap = el('div', 'tb-theme-chips');
    chipsWrap.id = 'tb-theme-chips';

    themeField.append(themeLblRow, themeInp, datalist, chipsWrap);

    const countField = el('div', 'tb-field');
    countField.append(el('label', '', 'Số lượng tranh tạo ra'));
    const countInp = document.createElement('input');
    countInp.type = 'number';
    countInp.id = 'tb-count-input';
    countInp.min = '1';
    countInp.max = '100';
    countInp.step = '1';
    countInp.value = String(formDraft.count);
    countInp.onchange = () => {
      const next = Math.max(1, Math.min(100, Math.floor(Number(countInp.value || 1))));
      countInp.value = String(next);
      resizePromptRows(next);
      scheduleSaveDraft();
    };
    countField.append(countInp, el('span', 'cat-meta-text', 'Mỗi tranh tương ứng 1 prompt riêng bên dưới.'));

    topGrid.append(themeField, countField);
    cfgBox.append(topGrid);

    // Visible Color Merge & Singleton Color Merge row right on Library tab!
    const colorCfgRow = el('div', 'tb-color-cfg-row');

    const cmField = el('div', 'tb-field');
    cmField.append(el('label', '', 'Color Merge Threshold (Gộp màu tương đồng)'));
    const cmInp = document.createElement('input');
    cmInp.type = 'number';
    cmInp.id = 'tb-color-merge';
    cmInp.min = '0';
    cmInp.max = '20';
    cmInp.step = '0.1';
    cmInp.value = String(formDraft.colorMergeThreshold ?? 1.1);
    cmInp.onchange = () => {
      const next = Math.max(0, Math.min(20, Number(cmInp.value ?? 1.1)));
      cmInp.value = String(next);
      formDraft.colorMergeThreshold = next;
      scheduleSaveDraft();
    };
    cmField.append(cmInp, el('span', 'cat-meta-text', 'Mặc định 1.1 (~20–45 màu/tranh, giữ nguyên chi tiết bóng đổ).'));

    const singleField = el('div', 'tb-field');
    singleField.append(el('label', '', 'Gộp màu chỉ có 1 mảng (Singleton Colors)'));
    const singleInline = el('div', 'tb-single-inline');
    const singleLbl = el('label', 'tb-focus-toggle');
    const singleCb = document.createElement('input');
    singleCb.type = 'checkbox';
    singleCb.id = 'tb-merge-singletons';
    singleCb.checked = formDraft.mergeSingletonColors !== false;
    const singleMaxInp = document.createElement('input');
    singleMaxInp.type = 'number';
    singleMaxInp.id = 'tb-singleton-max';
    singleMaxInp.min = '0';
    singleMaxInp.max = '20';
    singleMaxInp.step = '0.1';
    singleMaxInp.value = String(formDraft.singletonMergeThreshold ?? 2.5);
    singleMaxInp.disabled = !singleCb.checked;
    singleMaxInp.title = 'Ngưỡng khoảng cách màu LAB tối đa cho phép gộp màu 1 mảng vào nhóm màu gần nhất';

    singleCb.onchange = () => {
      formDraft.mergeSingletonColors = singleCb.checked;
      singleMaxInp.disabled = !singleCb.checked;
      scheduleSaveDraft();
    };
    singleMaxInp.onchange = () => {
      const next = Math.max(0, Math.min(20, Number(singleMaxInp.value ?? 2.5)));
      singleMaxInp.value = String(next);
      formDraft.singletonMergeThreshold = next;
      scheduleSaveDraft();
    };

    singleLbl.append(singleCb, el('span', '', 'Tự gom màu 1 mảng vào màu gần nhất'));
    const maxWrap = el('div', 'tb-single-max-wrap');
    maxWrap.append(el('span', 'cat-meta-text', 'Ngưỡng tối đa:'), singleMaxInp);
    singleInline.append(singleLbl, maxWrap);
    singleField.append(singleInline, el('span', 'cat-meta-text', 'Tránh sinh màu lẻ chỉ có 1 vùng nhỏ (mặc định ngưỡng 2.5).'));

    colorCfgRow.append(cmField, singleField);
    cfgBox.append(colorCfgRow);

    // Optional advanced settings (collapsed by default so main flow stays 3 inputs!)
    const adv = el('details', 'tb-adv-details');
    adv.append(el('summary', '', '⚙️ Tùy chọn bổ sung (Tên dịch EN/VN cho chủ đề mới, Giá tranh, Line Threshold — Mặc định đã tối ưu)'));
    const advGrid = el('div', 'tb-adv-grid');

    const mkAdvField = (lbl, inputNode) => {
      const f = el('div', 'tb-field');
      f.append(el('label', '', lbl), inputNode);
      return f;
    };

    const enInp = document.createElement('input');
    enInp.type = 'text';
    enInp.id = 'tb-disp-en';
    enInp.placeholder = 'Tự động theo tên Tag (vd: Ocean)';
    enInp.value = formDraft.displayEn;
    enInp.onchange = () => { formDraft.displayEn = enInp.value; scheduleSaveDraft(); };

    const vnInp = document.createElement('input');
    vnInp.type = 'text';
    vnInp.id = 'tb-disp-vn';
    vnInp.placeholder = 'Tên tiếng Việt (vd: Đại dương)';
    vnInp.value = formDraft.displayVn;
    vnInp.onchange = () => { formDraft.displayVn = vnInp.value; scheduleSaveDraft(); };

    const ptSel = document.createElement('select');
    ptSel.id = 'tb-price-type';
    [[0, 'Free (Miễn phí)'], [1, 'Diamond'], [2, 'Gold'], [3, 'Ads']].forEach(([v, lbl]) => {
      const o = document.createElement('option');
      o.value = String(v);
      o.textContent = lbl;
      o.selected = formDraft.priceType === v;
      ptSel.append(o);
    });
    ptSel.onchange = () => {
      formDraft.priceType = Number(ptSel.value);
      $('tb-price-val').disabled = formDraft.priceType === 0;
      if (formDraft.priceType === 0) { formDraft.price = 0; $('tb-price-val').value = '0'; }
      scheduleSaveDraft();
    };

    const priceInp = document.createElement('input');
    priceInp.type = 'number';
    priceInp.id = 'tb-price-val';
    priceInp.min = '0';
    priceInp.value = String(formDraft.price || 0);
    priceInp.disabled = formDraft.priceType === 0;
    priceInp.onchange = () => { formDraft.price = Math.max(0, Number(priceInp.value || 0)); scheduleSaveDraft(); };

    const ltInp = document.createElement('input');
    ltInp.type = 'number';
    ltInp.id = 'tb-line-thresh';
    ltInp.min = '0';
    ltInp.max = '255';
    ltInp.value = String(formDraft.lineThreshold ?? 70);
    ltInp.onchange = () => { formDraft.lineThreshold = Math.max(0, Math.min(255, Number(ltInp.value || 70))); scheduleSaveDraft(); };

    const retryInp = document.createElement('input');
    retryInp.type = 'number';
    retryInp.id = 'tb-max-retries';
    retryInp.min = '0';
    retryInp.max = '5';
    retryInp.value = String(formDraft.maxRetries ?? 2);
    retryInp.onchange = () => { formDraft.maxRetries = Math.max(0, Math.min(5, Number(retryInp.value ?? 2))); scheduleSaveDraft(); };

    advGrid.append(
      mkAdvField('Tên hiển thị Tiếng Anh (EN)', enInp),
      mkAdvField('Tên hiển thị Tiếng Việt (VN)', vnInp),
      mkAdvField('Loại giá (Price Type)', ptSel),
      mkAdvField('Giá (Price)', priceInp),
      mkAdvField('Line Darkness Threshold (.bytes)', ltInp),
      mkAdvField('Số lần tự thử lại khi AI lỗi', retryInp)
    );
    adv.append(advGrid);
    cfgBox.append(adv);
    shell.append(cfgBox);

    // 4. Prompts List Box
    const prBox = el('div', 'cat-box');
    const prHead = el('div', 'tb-prompts-head');
    prHead.append(el('h3', 'cat-section-title', '2. Danh sách Prompt tương ứng từng tranh (1 tranh = 1 prompt riêng)'));
    const prBadges = el('div', 'tb-prompt-badges');
    prBadges.id = 'tb-prompt-badges';
    prHead.append(prBadges);
    prBox.append(prHead);

    const geminiBox = el('div', 'tb-bulk-body');
    geminiBox.append(el('p', 'cat-meta-text', 'Nhập chủ đề và số lượng ở trên. Gemini sẽ viết đủ prompt, điền vào danh sách rồi tự động tạo level.'));
    const templateDetails = el('details', 'tb-bulk-box');
    templateDetails.append(el('summary', '', '✏️ Sửa prompt gửi Gemini (tự lưu)'));
    const templateInput = document.createElement('textarea');
    templateInput.id = 'tb-prompt-template';
    templateInput.rows = 4;
    templateInput.value = formDraft.promptTemplate;
    templateInput.oninput = () => {
      formDraft.promptTemplate = templateInput.value;
      scheduleSaveDraft();
    };
    templateDetails.append(el('p', 'cat-meta-text', 'Dùng {count} cho số lượng tranh và {theme} cho tên chủ đề.'), templateInput);
    const geminiBtn = btn('✨ Lấy prompt từ Gemini → Tạo level luôn', 'cat-btn tb-btn-start', handleGeneratePrompts);
    geminiBtn.id = 'tb-gemini-prompts-btn';
    geminiBox.append(templateDetails, geminiBtn);
    prBox.append(geminiBox);

    // Bulk paste helper
    const bulkDetails = el('details', 'tb-bulk-box');
    bulkDetails.id = 'tb-bulk-details';
    bulkDetails.append(el('summary', '', '📋 Dán nhanh nhiều Prompt (mảng JSON từ Gemini hoặc mỗi dòng = 1 tranh)'));
    const bulkBody = el('div', 'tb-bulk-body');
    const bulkTa = document.createElement('textarea');
    bulkTa.id = 'tb-bulk-textarea';
    bulkTa.rows = 5;
    bulkTa.placeholder = 'Dán danh sách prompt tại đây (mỗi dòng 1 prompt).\nVí dụ:\n1. A cozy Japanese ramen shop in autumn, cute anime cel shading\n2. A sunny Mediterranean harbor with colorful fishing boats, cute anime style\n3. A magical treehouse library in a glowing forest, cute vector cel shading';
    const bulkBtns = el('div', 'cat-toolbar-grid');
    bulkBtns.append(
      btn('📥 Điền vào danh sách Prompt & Cập nhật số lượng tranh', 'cat-btn cat-btn-pull', () => {
        let lines;
        const raw = bulkTa.value.trim().replace(/^```(?:json)?\s*\n/i, '').replace(/\n```\s*$/, '');
        if (raw.startsWith('[')) {
          try {
            lines = JSON.parse(raw);
            if (!Array.isArray(lines) || lines.some(p => typeof p !== 'string' || !p.trim())) throw new Error();
            lines = lines.map(p => p.trim());
          } catch (_) {
            showToast('Mảng JSON chưa hợp lệ. Hãy sao chép đầy đủ từ dấu [ đến dấu ].');
            return;
          }
        } else {
          lines = raw.split(/\r?\n/).map(cleanPastedLine).filter(Boolean);
        }
        if (!lines.length) {
          showToast('Hãy dán ít nhất 1 dòng prompt.');
          return;
        }
        const capped = lines.slice(0, 100);
        formDraft.count = capped.length;
        formDraft.prompts = capped;
        $('tb-count-input').value = String(capped.length);
        rebuildPromptRows();
        updateFormBadgesOnly();
        scheduleSaveDraft();
        bulkDetails.open = false;
        showToast(`✅ Đã điền ${capped.length} prompt riêng biệt cho ${capped.length} tranh.`);
      }),
      btn('🧹 Xóa trắng tất cả Prompt', 'cat-btn cat-btn-clear', () => {
        if (!confirm('Xóa nội dung tất cả các ô prompt hiện tại?')) return;
        formDraft.prompts = Array.from({ length: formDraft.count }, () => '');
        rebuildPromptRows();
        updateFormBadgesOnly();
        scheduleSaveDraft();
      })
    );
    bulkBody.append(bulkTa, bulkBtns);
    bulkDetails.append(bulkBody);
    prBox.append(bulkDetails);

    const prList = el('div', 'tb-prompts-list');
    prList.id = 'tb-prompts-list';
    prBox.append(prList);

    // Primary Start / Stop / Retry Actions
    const actBar = el('div', 'tb-action-bar');
    actBar.id = 'tb-action-bar';
    prBox.append(actBar);

    shell.append(prBox);

    // 5. Live Batch Progress & Generated Items Box
    const jobBox = el('div', 'cat-box');
    jobBox.id = 'tb-job-box';
    shell.append(jobBox);

    rebuildPromptRows();
  }

  function resizePromptRows(nextCount) {
    formDraft.count = nextCount;
    while (formDraft.prompts.length < nextCount) formDraft.prompts.push('');
    if (formDraft.prompts.length > nextCount) formDraft.prompts.length = nextCount;
    rebuildPromptRows();
    updateFormBadgesOnly();
  }

  function rebuildPromptRows() {
    const list = $('tb-prompts-list');
    if (!list || !formDraft) return;
    list.replaceChildren();
    const isRunning = tbState?.job?.status === 'running';

    formDraft.prompts.forEach((val, idx) => {
      const row = el('div', 'tb-prompt-row');
      row.dataset.idx = String(idx);
      const badge = el('div', 'tb-prompt-idx', `#${String(idx + 1).padStart(2, '0')}`);

      const inp = document.createElement('textarea');
      inp.className = 'tb-prompt-input';
      inp.rows = 2;
      inp.placeholder = `Nhập prompt riêng cho tranh #${idx + 1} (mô tả bối cảnh, vật thể, phong cách…)`;
      inp.value = val || '';
      inp.disabled = isRunning;

      inp.oninput = () => {
        formDraft.prompts[idx] = inp.value;
        updateFormBadgesOnly();
        scheduleSaveDraft();
      };

      // Smart multi-line paste: pasting multiple lines distributes them across #idx, #idx+1, ...
      inp.onpaste = e => {
        const text = e.clipboardData?.getData('text') || '';
        if (!text.includes('\n')) return;
        const lines = text.split(/\r?\n/).map(cleanPastedLine).filter(Boolean);
        if (lines.length <= 1) return;
        e.preventDefault();
        const needed = Math.min(100, idx + lines.length);
        if (needed > formDraft.count) {
          formDraft.count = needed;
          while (formDraft.prompts.length < needed) formDraft.prompts.push('');
          if ($('tb-count-input')) $('tb-count-input').value = String(needed);
        }
        for (let k = 0; k < lines.length && (idx + k) < 100; k++) {
          formDraft.prompts[idx + k] = lines[k];
        }
        rebuildPromptRows();
        updateFormBadgesOnly();
        scheduleSaveDraft();
        showToast(`📋 Đã tự động phân bổ ${lines.length} dòng prompt từ tranh #${idx + 1} đến #${Math.min(100, idx + lines.length)}.`);
      };

      row.append(badge, inp);
      list.append(row);
    });
  }

  function updateFormBadgesOnly() {
    if (!formDraft) return;

    // 1. Theme resolution badge & active chip highlight
    const tInfo = resolveClientThemeInfo();
    const tBadge = $('tb-theme-badge');
    if (tBadge) {
      if (!formDraft.theme.trim()) {
        tBadge.textContent = 'Chưa nhập chủ đề';
        tBadge.className = 'cat-pill warn';
      } else if (!tInfo.valid) {
        tBadge.textContent = 'Tên chủ đề chưa hợp lệ';
        tBadge.className = 'cat-pill warn';
      } else if (tInfo.isExisting) {
        tBadge.textContent = `🟢 Bổ sung vào tag "${tInfo.tag}" (đang có ${tInfo.count} tranh)`;
        tBadge.className = 'cat-pill ok';
      } else {
        tBadge.textContent = `✨ Tạo chủ đề mới: tag "${tInfo.tag}"`;
        tBadge.className = 'cat-pill paid';
      }
    }

    document.querySelectorAll('.tb-theme-chip').forEach(chip => {
      chip.classList.toggle('active', tInfo.valid && chip.dataset.tag?.toLowerCase() === tInfo.tag.toLowerCase());
    });

    // 2. Prompt filled count & duplicate check
    const normMap = new Map();
    const dupIndices = new Set();
    let filled = 0;
    formDraft.prompts.forEach((p, i) => {
      const clean = String(p || '').trim();
      if (!clean) return;
      filled++;
      const key = clean.toLowerCase();
      if (normMap.has(key)) {
        dupIndices.add(normMap.get(key));
        dupIndices.add(i);
      } else {
        normMap.set(key, i);
      }
    });

    const rows = document.querySelectorAll('#tb-prompts-list .tb-prompt-row');
    rows.forEach((row, i) => {
      const clean = String(formDraft.prompts[i] || '').trim();
      row.classList.toggle('dup', dupIndices.has(i));
      row.classList.toggle('empty', !clean);
    });

    const badgesHost = $('tb-prompt-badges');
    if (badgesHost) {
      badgesHost.replaceChildren();
      const total = formDraft.count;
      badgesHost.append(
        el('span', 'cat-pill ' + (filled === total ? 'ok' : 'warn'), `Đã nhập ${filled}/${total} prompt`)
      );
      if (dupIndices.size > 0) {
        const nums = [...dupIndices].sort((a, b) => a - b).map(i => `#${i + 1}`).join(', ');
        badgesHost.append(el('span', 'cat-pill warn', `⚠️ Trùng prompt ở ${nums}`));
      } else if (filled === total && total > 1) {
        badgesHost.append(el('span', 'cat-pill ok', '✓ Tất cả prompt đều khác nhau'));
      }
    }

    // Update start button label count if idle
    const startBtn = $('tb-start-btn');
    if (startBtn && tbState?.job?.status !== 'running') {
      const targetTag = tInfo.valid ? `"${tInfo.tag}"` : 'Chủ đề';
      startBtn.textContent = `⚡ Tự động Tạo ${formDraft.count} Tranh cho ${targetTag} & Đóng gói từ A → Z`;
    }
  }

  function updateDynamicUI() {
    if (!tbState || !formDraft) return;
    const job = tbState.job || { status: 'idle' };
    const isRunning = job.status === 'running';

    // 1. Connection status
    const connBadge = $('tb-conn-badge');
    if (connBadge) {
      if (tbState.aiMode === 'browser') {
        connBadge.textContent = tbState.browserConnected
          ? '🟢 Chrome Bridge đã kết nối · Sẵn sàng chạy tự động AI Studio → Canva → Gemini → .bytes → ServerData'
          : '🟡 Chưa kết nối tiện ích Chrome — Hãy mở trang này trên Chrome đã cài FillColoring Browser Bridge';
        connBadge.className = 'cat-mode-badge ' + (tbState.browserConnected ? 'ok' : 'warn');
      } else {
        connBadge.textContent = tbState.aiReady
          ? '🟢 Chế độ Gemini API đã sẵn sàng'
          : '🟡 Chưa nhập Gemini API key trong Cài đặt xử lý';
        connBadge.className = 'cat-mode-badge ' + (tbState.aiReady ? 'ok' : 'warn');
      }
    }

    // 2. Existing Themes Chips & Datalist
    const dl = $('tb-existing-datalist');
    const chipsHost = $('tb-theme-chips');
    if (dl && chipsHost) {
      dl.replaceChildren();
      chipsHost.replaceChildren();
      const themes = tbState.existingThemes || [];
      if (themes.length > 0) {
        chipsHost.append(el('span', 'tb-chip-lbl', 'Chủ đề hiện có:'));
        themes.forEach(item => {
          const opt = document.createElement('option');
          opt.value = item.tag;
          opt.label = `${item.tag} (${item.count} tranh${item.vn ? ' · ' + item.vn : ''})`;
          dl.append(opt);

          const cBtn = btn(
            `${item.tag}${item.vn ? ` (${item.vn})` : ''} · ${item.count}`,
            'tb-theme-chip',
            () => {
              if (isRunning) return;
              formDraft.theme = item.tag;
              if ($('tb-theme-input')) $('tb-theme-input').value = item.tag;
              updateFormBadgesOnly();
              scheduleSaveDraft();
            },
            isRunning
          );
          cBtn.dataset.tag = item.tag;
          chipsHost.append(cBtn);
        });
      }
    }

    // Toggle input disabled states when running vs idle
    ['tb-prompt-template', 'tb-gemini-prompts-btn'].forEach(id => {
      if ($(id)) $(id).disabled = isRunning || requestingPrompts || deployingNow;
    });
    document.querySelectorAll('#tb-bulk-details button, #tb-bulk-details textarea').forEach(node => {
      node.disabled = isRunning || requestingPrompts;
    });
    ['tb-theme-input', 'tb-count-input', 'tb-color-merge', 'tb-merge-singletons', 'tb-disp-en', 'tb-disp-vn', 'tb-price-type', 'tb-line-thresh', 'tb-max-retries'].forEach(id => {
      const node = $(id);
      if (node) node.disabled = isRunning || requestingPrompts;
    });
    if ($('tb-singleton-max')) $('tb-singleton-max').disabled = isRunning || !formDraft.mergeSingletonColors;
    if ($('tb-price-val')) $('tb-price-val').disabled = isRunning || formDraft.priceType === 0;
    document.querySelectorAll('#tb-prompts-list .tb-prompt-input').forEach(ta => {
      ta.disabled = isRunning;
    });

    updateFormBadgesOnly();

    // 3. Action Bar
    const actBar = $('tb-action-bar');
    if (actBar) {
      actBar.replaceChildren();
      if (isRunning) {
        actBar.append(
          btn('🛑 Dừng tiến trình đang chạy', 'cat-btn cat-btn-clear', async () => {
            try {
              tbState = await tbApi('stop', {});
              showToast('🛑 Đang dừng tiến trình Tạo Chủ đề…');
              updateDynamicUI();
            } catch (e) { showToast(e.message); }
          })
        );
      } else {
        const tInfo = resolveClientThemeInfo();
        const targetTag = tInfo.valid ? `"${tInfo.tag}"` : 'Chủ đề';
        const startBtn = btn(
          `⚡ Tự động Tạo ${formDraft.count} Tranh cho ${targetTag} & Đóng gói từ A → Z`,
          'cat-btn tb-btn-start',
          handleStartBatch,
          deployingNow || requestingPrompts
        );
        startBtn.id = 'tb-start-btn';
        actBar.append(startBtn);

        const unfinished = (job.items || []).filter(it => it.status !== 'done');
        if (job.items?.length > 0 && unfinished.length > 0) {
          actBar.append(
            btn(`🔄 Chạy lại ${unfinished.length} tranh chưa xong`, 'cat-btn cat-btn-pull', handleRetryFailed, deployingNow)
          );
        }

        const rebuildable = (job.items || []).filter(it => it.projectName && it.pictureId);
        if (rebuildable.length > 0) {
          actBar.append(
            btn(
              `♻️ Tạo lại .bytes & PUSH theo ngưỡng màu mới (${rebuildable.length} tranh)`,
              'cat-btn cat-btn-neutral',
              handleRebuildResources,
              deployingNow
            )
          );
        }
      }
    }

    // 4. Deploy Card
    const deployCard = $('tb-deploy-card');
    const deployTitle = $('tb-deploy-title');
    const deploySub = $('tb-deploy-sub');
    const deployActions = $('tb-deploy-actions');
    const catSettings = tbState.catalogSettings || {};
    const hasServerCatalog = !!catSettings.catalog_json_exists;
    if (deployCard && deployTitle && deploySub && deployActions) {
      deployActions.replaceChildren();
      const highlightReady = !!job.readyToDeploy;
      deployCard.className = 'tb-deploy-card' + (highlightReady ? '' : ' pending');

      if (deployingNow) {
        deployTitle.textContent = '🚀 Đang Deploy ServerData/Pictures lên Firebase Hosting…';
        deploySub.textContent = 'Vui lòng chờ khoảng 15–45 giây trong khi tải các file mới và versions.json lên CDN.';
      } else if (lastDeployedUrl) {
        deployTitle.textContent = `🎉 Đã Deploy thành công lên Firebase Hosting!`;
        deploySub.textContent = `Live URL: ${lastDeployedUrl} · Toàn bộ tranh và versions.json đã sẵn sàng trên game.`;
      } else if (highlightReady && job.pushResult) {
        deployTitle.textContent = `✅ Đã đóng gói & PUSH thành công chủ đề "${job.tag}" (${job.doneCount}/${job.total} tranh mới · tổng ${job.pushResult.exportedCount} tranh trong ServerData)!`;
        deploySub.textContent = `Đã tạo đủ colored_final, line_final, regions.bytes, thumbnail 256×256, catalog.json & versions.json (rev ${job.pushResult.catalogRevision}). Việc còn lại của bạn chỉ là nhấn nút Deploy bên phải!`;
      } else {
        deployTitle.textContent = '3. Bước cuối cùng: Deploy lên Firebase Hosting';
        deploySub.textContent = hasServerCatalog
          ? `ServerData hiện đã có catalog.json${catSettings.versions_json_exists ? ' & versions.json' : ''} (${tbState.catalogSummary?.libraryCount || 0} tranh Library). Sau khi chạy tạo chủ đề xong, nhấn nút Deploy tại đây.`
          : 'Sau khi hệ thống tự động tạo tranh và đóng gói tài nguyên xong, bạn chỉ cần nhấn nút Deploy tại đây.';
      }

      if (job.tag && (job.doneCount || 0) > 0 && window.openCatalogForTag) {
        deployActions.append(
          btn(`🗂️ Xem "${job.tag}" trong Library`, 'cat-btn cat-btn-neutral', () => window.openCatalogForTag(job.tag), isRunning || deployingNow)
        );
      }

      deployActions.append(
        btn(
          deployingNow ? '⏳ Đang Deploy…' : '🚀 Deploy Hosting',
          'tb-btn-deploy-big',
          handleDeployClick,
          isRunning || deployingNow || !hasServerCatalog
        )
      );
    }

    // 5. Job Progress & Per-Picture Results
    renderJobPanel(job);
  }

  function renderJobPanel(job) {
    const box = $('tb-job-box');
    if (!box) return;
    box.replaceChildren();

    if (!job || job.status === 'idle') {
      box.hidden = true;
      return;
    }
    box.hidden = false;

    const head = el('div', 'cat-sub-top');
    const statusMap = {
      running: '🔄 Đang chạy tự động',
      done: '✅ Đã hoàn tất 100%',
      partial: '⚠️ Hoàn tất một phần',
      cancelled: '🛑 Đã tạm dừng',
      error: '❌ Gặp lỗi',
    };
    head.append(
      el('h3', 'cat-section-title', `${statusMap[job.status] || 'Tiến trình'} · Chủ đề "${job.tag || job.themeRaw}" (${job.doneCount || 0}/${job.total || 0} tranh hoàn chỉnh)`),
      el('span', 'cat-pill ' + (job.status === 'done' ? 'ok' : job.status === 'running' ? 'paid' : 'warn'), `${Math.round((job.progress || 0) * 100)}%`)
    );
    box.append(head);

    const prog = document.createElement('progress');
    prog.className = 'tb-progress-native';
    prog.max = 100;
    prog.value = Math.round((job.progress || 0) * 100);
    box.append(prog);

    if (job.message) {
      box.append(el('p', 'cat-meta-note', job.message));
    }

    const list = el('div', 'cat-list-wrap');
    (job.items || []).forEach(it => {
      const card = el('div', `tb-job-item ${it.status || ''}`);
      const idxBadge = el('div', 'tb-prompt-idx', `#${String(it.index).padStart(2, '0')}`);

      const main = el('div', 'tb-job-main');
      main.append(
        el('div', 'tb-job-prompt', it.prompt || ''),
        el('div', 'tb-job-sub', it.message || it.stepLabel || '')
      );

      const badges = el('div', 'cat-pic-badges');
      if (it.status === 'done') {
        badges.append(el('span', 'cat-pill ok', `${it.pictureId}`));
        const singleNote = it.singletonColorCount !== undefined ? ` (${it.singletonColorCount} lẻ)` : '';
        badges.append(el('span', 'cat-pill dim', `${it.regionCount} vùng · ${it.colorCount} màu${singleNote}`));
      } else if (it.status === 'running') {
        badges.append(el('span', 'cat-pill paid', it.stepLabel || 'Đang chạy…'));
      } else if (it.status === 'error') {
        badges.append(el('span', 'cat-pill warn', 'Lỗi'));
      } else if (it.status === 'cancelled') {
        badges.append(el('span', 'cat-pill', 'Đã dừng'));
      } else {
        badges.append(el('span', 'cat-pill', 'Chờ lượt'));
      }

      card.append(idxBadge, main, badges);

      if (it.status === 'done' && it.pictureId) {
        const thumb = document.createElement('img');
        thumb.className = 'cat-card-thumb';
        thumb.src = `/api/catalog/asset/${encodeURIComponent(it.pictureId)}/color?v=${assetCacheBust}`;
        thumb.alt = it.pictureId;
        card.append(thumb);
      }

      list.append(card);
    });
    box.append(list);
  }

  async function handleGeneratePrompts() {
    if (!formDraft || requestingPrompts || tbState?.job?.status === 'running') return;
    if (!formDraft.theme.trim()) {
      showToast('Hãy nhập tên chủ đề trước khi bắt đầu.');
      $('tb-theme-input')?.focus();
      return;
    }
    requestingPrompts = true;
    clearTimeout(draftSaveTimer);
    updateDynamicUI();
    try {
      tbState = await tbApi('generate-prompts', { ...formDraft });
      lastDeployedUrl = '';
      showToast(`Đang lấy ${formDraft.count} prompt từ Gemini. Nhận đủ prompt sẽ tự động tạo level.`);
      schedulePoll();
    } catch (e) {
      showToast('❌ ' + e.message);
    } finally {
      requestingPrompts = false;
      updateDynamicUI();
    }
  }

  async function handleStartBatch() {
    if (!formDraft) return;
    const rawTheme = formDraft.theme.trim();
    if (!rawTheme) {
      showToast('Hãy nhập tên chủ đề trước khi bắt đầu.');
      $('tb-theme-input')?.focus();
      return;
    }

    const cleanedPrompts = formDraft.prompts.slice(0, formDraft.count).map(p => String(p || '').trim());
    const emptyIdx = cleanedPrompts.findIndex(p => !p);
    if (emptyIdx !== -1) {
      showToast(`Prompt ở tranh #${emptyIdx + 1} đang để trống. Hãy nhập đủ ${formDraft.count} prompt.`);
      const rows = document.querySelectorAll('#tb-prompts-list .tb-prompt-input');
      rows[emptyIdx]?.focus();
      return;
    }

    const uniqueCheck = new Set(cleanedPrompts.map(p => p.toLowerCase()));
    if (uniqueCheck.size < cleanedPrompts.length) {
      if (!confirm('Có một số prompt đang bị trùng nội dung. Bạn vẫn muốn tiếp tục chạy chứ?')) {
        return;
      }
    }

    lastDeployedUrl = '';
    try {
      clearTimeout(draftSaveTimer);
      tbState = await tbApi('start', {
        ...formDraft,
        prompts: cleanedPrompts,
      });
      showToast(`🚀 Đã bắt đầu tạo tự động ${formDraft.count} tranh cho chủ đề "${tbState.job.tag}"!`);
      updateDynamicUI();
      schedulePoll();
    } catch (e) {
      showToast('❌ ' + e.message);
    }
  }

  async function handleRetryFailed() {
    if (!formDraft) return;
    lastDeployedUrl = '';
    try {
      tbState = await tbApi('retry-failed', {
        prompts: formDraft.prompts.slice(0, formDraft.count).map(p => String(p || '').trim()),
      });
      showToast('🔄 Đang chạy lại các tranh chưa hoàn tất…');
      updateDynamicUI();
      schedulePoll();
    } catch (e) {
      showToast('❌ ' + e.message);
    }
  }

  async function handleRebuildResources() {
    if (!formDraft) return;
    lastDeployedUrl = '';
    try {
      clearTimeout(draftSaveTimer);
      tbState = await tbApi('rebuild-resources', {
        lineThreshold: formDraft.lineThreshold,
        colorMergeThreshold: formDraft.colorMergeThreshold,
        mergeSingletonColors: formDraft.mergeSingletonColors,
        singletonMergeThreshold: formDraft.singletonMergeThreshold,
      });
      showToast('♻️ Đang tính lại bảng màu, sinh .bytes mới và PUSH vào ServerData…');
      updateDynamicUI();
      schedulePoll();
    } catch (e) {
      showToast('❌ ' + e.message);
    }
  }

  async function handleDeployClick() {
    if (deployingNow) return;
    const tagInfo = tbState?.job?.tag ? ` (bao gồm chủ đề "${tbState.job.tag}")` : '';
    if (!confirm(`Deploy toàn bộ ServerData/Pictures${tagInfo} lên Firebase Hosting (coloruniverse-baa07)?`)) return;
    deployingNow = true;
    updateDynamicUI();
    showToast('🚀 Đang Deploy lên Firebase Hosting… Vui lòng chờ trong giây lát.');
    try {
      const res = await deployCatalogApi();
      lastDeployedUrl = res.baseUrl || 'https://coloruniverse-baa07.web.app/';
      showToast(`🎉 Deploy Firebase Hosting thành công! (${lastDeployedUrl})`);
    } catch (e) {
      showToast('❌ Lỗi Deploy: ' + e.message);
    } finally {
      deployingNow = false;
      await loadThemeBuilderState();
      if (window.reloadCatalogState) window.reloadCatalogState();
    }
  }

  if (localStorage.getItem('studio-view-mode') === 'theme') {
    loadThemeBuilderState();
  }
})();
