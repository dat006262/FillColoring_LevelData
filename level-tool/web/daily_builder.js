'use strict';
(() => {
  const $ = id => document.getElementById(id);
  const token = document.querySelector('meta[name="app-token"]')?.content || '';
  const WEEKDAYS = ['CN', 'T2', 'T3', 'T4', 'T5', 'T6', 'T7'];

  let dbState = null;
  let formDraft = null;
  let shellBuilt = false;
  let pollTimer = null;
  let draftSaveTimer = null;
  let deployingNow = false;
  let repackagingNow = false;
  let dayActionBusy = false;
  let lastDeployedUrl = '';
  let assetCacheBust = Date.now();
  let requestingPrompts = false;

  let viewedYear = 0;
  let viewedMonth = 0;
  let selectedInspectorKey = ''; // 'default' or 'YYYY-MM-DD'

  function showToast(msg) {
    const t = $('toast');
    if (!t) return;
    t.textContent = msg;
    t.hidden = false;
    clearTimeout(window.__catToastTimer);
    window.__catToastTimer = setTimeout(() => { t.hidden = true; }, 7000);
  }

  async function dbApi(path, body = null) {
    const opts = body !== null
      ? { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-App-Token': token }, body: JSON.stringify(body) }
      : {};
    const res = await fetch('/api/daily/' + path, opts);
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || 'Lỗi thao tác Tab Daily.');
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

  function pad2(n) {
    return String(n).padStart(2, '0');
  }

  function formatIso(y, m, d) {
    return `${y}-${pad2(m)}-${pad2(d)}`;
  }

  function parseIsoParts(iso) {
    const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(String(iso || '').trim());
    if (!m) return null;
    const year = Number(m[1]);
    const month = Number(m[2]);
    const day = Number(m[3]);
    const dt = new Date(year, month - 1, day);
    if (dt.getFullYear() !== year || dt.getMonth() !== month - 1 || dt.getDate() !== day) return null;
    return { year, month, day, dateObj: dt };
  }

  function addDaysIso(iso, deltaDays) {
    const parsed = parseIsoParts(iso);
    const base = parsed ? parsed.dateObj : new Date();
    const next = new Date(base.getFullYear(), base.getMonth(), base.getDate() + deltaDays);
    return formatIso(next.getFullYear(), next.getMonth() + 1, next.getDate());
  }

  function daysInMonth(year, month) {
    return new Date(year, month, 0).getDate();
  }

  function cleanPastedLine(line) {
    return String(line || '')
      .trim()
      .replace(/^(?:prompt\s*#?\d+\s*[:.-]\s*|\d{4}-\d{2}-\d{2}\s*[:.\-–]\s*|\d+\s*[.)\-:]\s*|[-•*]\s+)/i, '')
      .trim();
  }

  function assetPreviewUrl(pic) {
    if (!pic?.id) return '';
    if (pic.hasColor) return `/api/catalog/asset/${encodeURIComponent(pic.id)}/color?v=${assetCacheBust}`;
    if (pic.hasThumbnail) return `/api/catalog/asset/${encodeURIComponent(pic.id)}/thumbnail?v=${assetCacheBust}`;
    return '';
  }

  function getEntryMap() {
    const map = new Map();
    for (const e of (dbState?.schedule?.entries || [])) {
      if (e.year > 0 && e.month > 0 && e.day > 0) {
        const key = formatIso(e.year, e.month, e.day);
        if (!map.has(key)) map.set(key, e);
      }
    }
    return map;
  }

  function ensureViewedMonthInitialized() {
    if (viewedYear > 0 && viewedMonth >= 1 && viewedMonth <= 12) return;
    const nextCont = parseIsoParts(dbState?.schedule?.nextContinuationDate);
    if (nextCont) {
      viewedYear = nextCont.year;
      viewedMonth = nextCont.month;
      return;
    }
    const now = new Date();
    if (now.getFullYear() < 2026 || (now.getFullYear() === 2026 && now.getMonth() + 1 < 11)) {
      viewedYear = 2026;
      viewedMonth = 11;
    } else {
      viewedYear = now.getFullYear();
      viewedMonth = now.getMonth() + 1;
    }
  }

  function ensureDraftInitialized(serverDraft) {
    if (formDraft) return;
    const d = serverDraft || {};
    const count = Math.max(1, Math.min(100, Number(d.count || 7)));
    const fallbackStart = dbState?.schedule?.nextContinuationDate || formatIso(2026, 11, 1);
    const startDate = parseIsoParts(d.startDate) ? d.startDate : fallbackStart;

    const dates = Array.isArray(d.dates) ? d.dates.slice(0, count).map(x => String(x || '').trim()) : [];
    for (let i = 0; i < count; i++) {
      if (!parseIsoParts(dates[i])) {
        dates[i] = i === 0 ? startDate : addDaysIso(dates[i - 1], 1);
      }
    }

    const prompts = Array.isArray(d.prompts) ? d.prompts.slice(0, count).map(x => String(x || '')) : [];
    while (prompts.length < count) prompts.push('');

    formDraft = {
      themeHint: String(d.themeHint || ''),
      tag: String(d.tag || ''),
      alsoAddToLibrary: Boolean(d.alsoAddToLibrary),
      startDate: dates[0] || startDate,
      count,
      dates,
      prompts,
      promptTemplate: String(d.promptTemplate || ''),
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
      dbApi('draft', formDraft).catch(() => {});
    }, 650);
  }

  async function loadDailyBuilderState() {
    try {
      const prevStatus = dbState?.job?.status;
      dbState = await dbApi('state');
      ensureViewedMonthInitialized();
      ensureDraftInitialized(dbState.draft);

      if (dbState.job?.status === 'running' || prevStatus === 'running') {
        const incomingPrompts = dbState.draft?.prompts;
        const incomingDates = dbState.draft?.dates;
        if (
          Array.isArray(incomingPrompts) &&
          (JSON.stringify(incomingPrompts) !== JSON.stringify(formDraft.prompts) ||
            JSON.stringify(incomingDates) !== JSON.stringify(formDraft.dates))
        ) {
          formDraft.prompts = incomingPrompts.slice();
          if (Array.isArray(incomingDates)) formDraft.dates = incomingDates.slice();
          formDraft.count = dbState.draft.count;
          if (formDraft.dates[0]) formDraft.startDate = formDraft.dates[0];
          rebuildPromptRows();
        }
      }

      if (!shellBuilt) {
        buildShell();
        shellBuilt = true;
      }

      const nowStatus = dbState.job?.status;
      if (nowStatus === 'running') {
        schedulePoll();
      } else {
        stopPoll();
        if (prevStatus === 'running' && nowStatus !== 'running') {
          assetCacheBust = Date.now();
          if (nowStatus === 'done') {
            showToast(`🎉 Đã tạo & PUSH xong ${dbState.job.doneCount}/${dbState.job.total} ngày Daily! Nhấn Deploy Hosting để đưa lên game.`);
          } else if (nowStatus === 'partial') {
            showToast(`⚠️ Đã xong ${dbState.job.doneCount}/${dbState.job.total} ngày (${dbState.job.errorCount} lỗi). Bạn có thể Chạy lại hoặc Deploy.`);
          }
          if (window.reloadCatalogState) window.reloadCatalogState();
        }
      }

      updateDynamicUI();
    } catch (e) {
      showToast(e.message);
    }
  }
  window.loadDailyBuilderState = loadDailyBuilderState;

  function schedulePoll() {
    if (pollTimer) return;
    pollTimer = setInterval(loadDailyBuilderState, 900);
  }

  function stopPoll() {
    if (pollTimer) {
      clearInterval(pollTimer);
      pollTimer = null;
    }
  }

  function shiftViewedMonth(delta) {
    let totalMonths = viewedYear * 12 + (viewedMonth - 1) + delta;
    if (totalMonths < 12) totalMonths = 12;
    viewedYear = Math.floor(totalMonths / 12);
    viewedMonth = (totalMonths % 12) + 1;
    renderCalendarSection();
  }

  function setBatchDatesFromList(dateList, toastMsg = '') {
    if (!dateList.length) {
      showToast('Không có ngày nào để chọn.');
      return;
    }
    const capped = dateList.slice(0, 100);
    const oldMap = new Map();
    formDraft.dates.forEach((d, idx) => {
      if (d && formDraft.prompts[idx]) oldMap.set(d, formDraft.prompts[idx]);
    });

    formDraft.count = capped.length;
    formDraft.dates = capped;
    formDraft.startDate = capped[0];
    formDraft.prompts = capped.map((d, idx) => oldMap.get(d) ?? formDraft.prompts[idx] ?? '');

    if ($('db-start-date')) $('db-start-date').value = formDraft.startDate;
    if ($('db-count-input')) $('db-count-input').value = String(formDraft.count);

    rebuildPromptRows();
    updateFormBadgesOnly();
    renderCalendarSection();
    scheduleSaveDraft();
    if (toastMsg) showToast(toastMsg);
  }

  function buildShell() {
    const shell = $('daily-shell');
    if (!shell) return;
    shell.replaceChildren();

    // 1. Header
    const top = el('div', 'cat-top-title');
    const titleWrap = el('div', '');
    titleWrap.append(
      el('div', 'eyebrow', 'AUTO DAILY SCHEDULE PIPELINE · CALENDAR EDITOR & 1-CLICK DEPLOY'),
      el('h1', '', '📅 Daily — Quản lý Lịch Ngày & Tạo Tranh Tự Động')
    );
    const rightControls = el('div', 'cat-pic-right');
    const focusLbl = el('label', 'tb-focus-toggle');
    const focusCb = document.createElement('input');
    focusCb.type = 'checkbox';
    focusCb.id = 'db-force-focus';
    focusCb.checked = localStorage.getItem('force-focus') !== 'false';
    focusCb.onchange = () => {
      const enabled = focusCb.checked;
      localStorage.setItem('force-focus', enabled ? 'true' : 'false');
      ['toggle-force-focus', 'toggle-force-focus-bar', 'setting-force-focus', 'tb-force-focus'].forEach(id => {
        const node = $(id);
        if (node) node.checked = enabled;
      });
      window.postMessage({ type: 'studio-toggle-force-focus', forceFocus: enabled }, '*');
    };
    focusLbl.append(focusCb, el('span', '', '🎯 Buộc Focus tab AI'));
    rightControls.append(focusLbl);
    top.append(titleWrap, rightControls);
    shell.append(top);

    // Overview & Pipeline Flow Box
    const introBox = el('div', 'cat-box');
    const connRow = el('div', 'cat-mode-row');
    const connBadge = el('span', 'cat-mode-badge', '');
    connBadge.id = 'db-conn-badge';
    connRow.append(connBadge, el('span', 'cat-pill free', 'Chuẩn Daily: Mọi tranh đều Free (0)'));
    introBox.append(connRow);

    const flow = el('div', 'tb-flow-steps');
    flow.append(
      el('span', '', '1. Chọn Ngày Lịch / Sửa Nhanh'), el('b', '', '→'),
      el('span', '', '2. AI Studio (Tranh gốc)'), el('b', '', '→'),
      el('span', '', '3. Canva (Line nét)'), el('b', '', '→'),
      el('span', '', '4. Gemini (Vá nét)'), el('b', '', '→'),
      el('span', '', '5. AI Studio (Tô màu) + Xóa nền'), el('b', '', '→'),
      el('span', '', '6. Sinh .bytes + Gán Ngày Daily + PUSH ServerData'), el('b', '', '→'),
      el('span', '', '🚀 Deploy!')
    );
    introBox.append(flow);
    shell.append(introBox);

    // 2. Deploy & Packaging Card
    const deployCard = el('div', 'tb-deploy-card pending');
    deployCard.id = 'db-deploy-card';
    const deployInfo = el('div', 'tb-deploy-info');
    const deployTitle = el('strong', '');
    deployTitle.id = 'db-deploy-title';
    const deploySub = el('span', '');
    deploySub.id = 'db-deploy-sub';
    deployInfo.append(deployTitle, deploySub);
    const deployActions = el('div', 'cat-pic-right');
    deployActions.id = 'db-deploy-actions';
    deployCard.append(deployInfo, deployActions);
    shell.append(deployCard);

    // 3. Visual Calendar & Direct Day Editor Box
    const calBox = el('div', 'cat-box');
    calBox.id = 'db-calendar-box';
    shell.append(calBox);

    // 4. Batch Schedule & Color Merge Configuration Box
    const cfgBox = el('div', 'cat-box');
    cfgBox.append(el('h3', 'cat-section-title', '1. Cấu hình Lịch Tạo Tranh Daily Hàng Loạt & Gộp Màu (.bytes)'));

    const topGrid = el('div', 'db-schedule-grid');

    // Start date
    const startField = el('div', 'tb-field');
    startField.append(el('label', '', 'Ngày bắt đầu (YYYY-MM-DD)'));
    const startInp = document.createElement('input');
    startInp.type = 'date';
    startInp.id = 'db-start-date';
    startInp.value = formDraft.startDate;
    startInp.onchange = () => {
      if (!parseIsoParts(startInp.value)) return;
      formDraft.startDate = startInp.value;
      const list = Array.from({ length: formDraft.count }, (_, i) => addDaysIso(formDraft.startDate, i));
      setBatchDatesFromList(list, `📅 Đã đặt dải ${list.length} ngày liên tiếp từ ${formDraft.startDate}.`);
    };
    startField.append(startInp, el('span', 'cat-meta-text', 'Đổi ngày bắt đầu sẽ tự cập nhật dải ngày liên tiếp.'));

    // Count
    const countField = el('div', 'tb-field');
    countField.append(el('label', '', 'Số lượng ngày tạo ra'));
    const countInp = document.createElement('input');
    countInp.type = 'number';
    countInp.id = 'db-count-input';
    countInp.min = '1';
    countInp.max = '100';
    countInp.step = '1';
    countInp.value = String(formDraft.count);
    countInp.onchange = () => {
      const next = Math.max(1, Math.min(100, Math.floor(Number(countInp.value || 1))));
      countInp.value = String(next);
      resizeDraftRows(next);
      renderCalendarSection();
      scheduleSaveDraft();
    };
    countField.append(countInp, el('span', 'cat-meta-text', 'Mỗi ngày tương ứng 1 prompt riêng bên dưới.'));

    // Theme Hint (for Gemini prompt generation / seasonal theme)
    const hintField = el('div', 'tb-field');
    const hintLblRow = el('div', 'cat-sub-top');
    hintLblRow.append(el('label', '', 'Chủ đề gợi ý / Cảm hứng (dùng cho Gemini hoặc ghi chú)'));
    const schedBadge = el('span', 'cat-pill', '');
    schedBadge.id = 'db-schedule-badge';
    hintLblRow.append(schedBadge);

    const hintInp = document.createElement('input');
    hintInp.type = 'text';
    hintInp.id = 'db-theme-hint';
    hintInp.placeholder = 'Để trống (đa dạng chủ đề) hoặc nhập vd: Giáng sinh ấm áp, Tết mùa xuân, Làng quê yên bình…';
    hintInp.value = formDraft.themeHint;
    hintInp.oninput = () => {
      formDraft.themeHint = hintInp.value;
      scheduleSaveDraft();
    };
    hintField.append(hintLblRow, hintInp, el('span', 'cat-meta-text', 'Tranh Daily không bắt buộc có Tag; Gemini sẽ dựa vào gợi ý này để viết prompt theo mùa/lịch.'));

    topGrid.append(startField, countField, hintField);
    cfgBox.append(topGrid);

    // Quick Date Range Fillers
    const quickRow = el('div', 'cat-toolbar-grid');
    quickRow.id = 'db-quick-date-btns';
    cfgBox.append(quickRow);

    // Color Merge & Singleton Merge (same ergonomic defaults as Library)
    const colorCfgRow = el('div', 'tb-color-cfg-row');

    const cmField = el('div', 'tb-field');
    cmField.append(el('label', '', 'Color Merge Threshold (Gộp màu tương đồng)'));
    const cmInp = document.createElement('input');
    cmInp.type = 'number';
    cmInp.id = 'db-color-merge';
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
    singleCb.id = 'db-merge-singletons';
    singleCb.checked = formDraft.mergeSingletonColors !== false;
    const singleMaxInp = document.createElement('input');
    singleMaxInp.type = 'number';
    singleMaxInp.id = 'db-singleton-max';
    singleMaxInp.min = '0';
    singleMaxInp.max = '20';
    singleMaxInp.step = '0.1';
    singleMaxInp.value = String(formDraft.singletonMergeThreshold ?? 2.5);
    singleMaxInp.disabled = !singleCb.checked;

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

    // Advanced Options
    const adv = el('details', 'tb-adv-details');
    adv.append(el('summary', '', '⚙️ Tùy chọn bổ sung (Tag kèm theo, Thêm đồng thời vào Library, Line Threshold, Số lần thử lại)'));
    const advGrid = el('div', 'tb-adv-grid');
    const mkAdvField = (lbl, inputNode) => {
      const f = el('div', 'tb-field');
      f.append(el('label', '', lbl), inputNode);
      return f;
    };

    const tagInp = document.createElement('input');
    tagInp.type = 'text';
    tagInp.id = 'db-opt-tag';
    tagInp.placeholder = 'Tùy chọn (vd: daily, winter, animal)';
    tagInp.setAttribute('list', 'db-tags-datalist');
    tagInp.value = formDraft.tag || '';
    tagInp.onchange = () => { formDraft.tag = tagInp.value.trim(); scheduleSaveDraft(); };

    const tagsDl = document.createElement('datalist');
    tagsDl.id = 'db-tags-datalist';

    const alsoLibLbl = el('label', 'tb-focus-toggle');
    const alsoLibCb = document.createElement('input');
    alsoLibCb.type = 'checkbox';
    alsoLibCb.id = 'db-also-lib';
    alsoLibCb.checked = Boolean(formDraft.alsoAddToLibrary);
    alsoLibCb.onchange = () => { formDraft.alsoAddToLibrary = alsoLibCb.checked; scheduleSaveDraft(); };
    alsoLibLbl.append(alsoLibCb, el('span', '', 'Đưa tranh vào cả Tab Library'));

    const ltInp = document.createElement('input');
    ltInp.type = 'number';
    ltInp.id = 'db-line-thresh';
    ltInp.min = '0';
    ltInp.max = '255';
    ltInp.value = String(formDraft.lineThreshold ?? 70);
    ltInp.onchange = () => { formDraft.lineThreshold = Math.max(0, Math.min(255, Number(ltInp.value || 70))); scheduleSaveDraft(); };

    const retryInp = document.createElement('input');
    retryInp.type = 'number';
    retryInp.id = 'db-max-retries';
    retryInp.min = '0';
    retryInp.max = '5';
    retryInp.value = String(formDraft.maxRetries ?? 2);
    retryInp.onchange = () => { formDraft.maxRetries = Math.max(0, Math.min(5, Number(retryInp.value ?? 2))); scheduleSaveDraft(); };

    advGrid.append(
      mkAdvField('Tag gắn kèm (tùy chọn)', tagInp),
      mkAdvField('Phạm vi hiển thị', alsoLibLbl),
      mkAdvField('Line Darkness Threshold (.bytes)', ltInp),
      mkAdvField('Số lần tự thử lại khi AI lỗi', retryInp),
      tagsDl
    );
    adv.append(advGrid);
    cfgBox.append(adv);
    shell.append(cfgBox);

    // 5. Prompts List Box (1 Date = 1 Prompt)
    const prBox = el('div', 'cat-box');
    const prHead = el('div', 'tb-prompts-head');
    prHead.append(el('h3', 'cat-section-title', '2. Danh sách Ngày & Prompt tương ứng (1 Ngày Lịch = 1 Prompt riêng)'));
    const prBadges = el('div', 'tb-prompt-badges');
    prBadges.id = 'db-prompt-badges';
    prHead.append(prBadges);
    prBox.append(prHead);

    const geminiBox = el('div', 'tb-bulk-body');
    geminiBox.append(el('p', 'cat-meta-text', 'Chọn các ngày cần tạo ở trên. Gemini sẽ viết đủ prompt cho từng ngày, điền vào danh sách rồi tự động chạy 5 bước tạo tranh & gán lịch Daily.'));
    const templateDetails = el('details', 'tb-bulk-box');
    templateDetails.append(el('summary', '', '✏️ Sửa prompt mẫu gửi Gemini (tự lưu)'));
    const templateInput = document.createElement('textarea');
    templateInput.id = 'db-prompt-template';
    templateInput.rows = 4;
    templateInput.value = formDraft.promptTemplate;
    templateInput.oninput = () => {
      formDraft.promptTemplate = templateInput.value;
      scheduleSaveDraft();
    };
    templateDetails.append(
      el('p', 'cat-meta-text', 'Hỗ trợ {count} (số ngày), {dates} (danh sách ngày YYYY-MM-DD), {theme} / {theme_clause} (chủ đề gợi ý).'),
      templateInput
    );
    const geminiBtn = btn('✨ Lấy prompt từ Gemini → Tạo level Daily luôn', 'cat-btn tb-btn-start', handleGeneratePrompts);
    geminiBtn.id = 'db-gemini-prompts-btn';
    geminiBox.append(templateDetails, geminiBtn);
    prBox.append(geminiBox);

    // Bulk paste helper
    const bulkDetails = el('details', 'tb-bulk-box');
    bulkDetails.id = 'db-bulk-details';
    bulkDetails.append(el('summary', '', '📋 Dán nhanh nhiều Prompt (mảng JSON từ Gemini hoặc mỗi dòng = 1 ngày)'));
    const bulkBody = el('div', 'tb-bulk-body');
    const bulkTa = document.createElement('textarea');
    bulkTa.id = 'db-bulk-textarea';
    bulkTa.rows = 5;
    bulkTa.placeholder = 'Dán mảng JSON hoặc danh sách prompt tại đây (mỗi dòng 1 ngày, tự động nối ngày từ Ngày bắt đầu).\nVí dụ:\n1. A cozy winter cabin with snowmen and pine trees, square 1024x1024, cel shading\n2. A lively morning bakery table with croissants and hot cocoa, square 1024x1024, cel shading';
    const bulkBtns = el('div', 'cat-toolbar-grid');
    bulkBtns.append(
      btn('📥 Điền vào danh sách Ngày & Cập nhật số lượng', 'cat-btn cat-btn-pull', () => {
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
        resizeDraftRows(capped.length);
        formDraft.prompts = capped;
        if ($('db-count-input')) $('db-count-input').value = String(capped.length);
        rebuildPromptRows();
        updateFormBadgesOnly();
        renderCalendarSection();
        scheduleSaveDraft();
        bulkDetails.open = false;
        showToast(`✅ Đã điền ${capped.length} prompt cho ${capped.length} ngày Daily.`);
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
    prList.id = 'db-prompts-list';
    prBox.append(prList);

    const actBar = el('div', 'tb-action-bar');
    actBar.id = 'db-action-bar';
    prBox.append(actBar);

    shell.append(prBox);

    // 6. Live Job Progress & Per-Day Results Box
    const jobBox = el('div', 'cat-box');
    jobBox.id = 'db-job-box';
    shell.append(jobBox);

    // Shared datalist of known picture IDs for Day Inspector
    let picDl = $('db-known-pics-datalist');
    if (!picDl) {
      picDl = document.createElement('datalist');
      picDl.id = 'db-known-pics-datalist';
      document.body.append(picDl);
    }

    rebuildPromptRows();
  }

  function resizeDraftRows(nextCount) {
    formDraft.count = nextCount;
    while (formDraft.dates.length < nextCount) {
      const prev = formDraft.dates.length > 0 ? formDraft.dates[formDraft.dates.length - 1] : formDraft.startDate;
      formDraft.dates.push(formDraft.dates.length === 0 ? formDraft.startDate : addDaysIso(prev, 1));
    }
    if (formDraft.dates.length > nextCount) formDraft.dates.length = nextCount;
    if (formDraft.dates[0]) formDraft.startDate = formDraft.dates[0];

    while (formDraft.prompts.length < nextCount) formDraft.prompts.push('');
    if (formDraft.prompts.length > nextCount) formDraft.prompts.length = nextCount;
    rebuildPromptRows();
    updateFormBadgesOnly();
  }

  function rebuildPromptRows() {
    const list = $('db-prompts-list');
    if (!list || !formDraft) return;
    list.replaceChildren();
    const isRunning = dbState?.job?.status === 'running';
    const entryMap = getEntryMap();

    formDraft.prompts.forEach((val, idx) => {
      const curDate = formDraft.dates[idx] || '';
      const existing = entryMap.get(curDate);
      const row = el('div', 'db-prompt-row');
      row.dataset.idx = String(idx);

      const leftCol = el('div', 'db-prompt-date-col');
      const topMeta = el('div', 'db-prompt-date-top');
      topMeta.append(el('span', 'tb-prompt-idx db-idx-mini', `#${pad2(idx + 1)}`));
      const existPill = el(
        'span',
        'cat-pill ' + (existing ? 'paid' : 'ok'),
        existing ? `Đè: ${existing.picture?.id || 'đã có'}` : 'Ngày trống'
      );
      existPill.dataset.role = 'date-occ-pill';
      topMeta.append(existPill);

      const dateInp = document.createElement('input');
      dateInp.type = 'date';
      dateInp.className = 'db-row-date-input';
      dateInp.value = curDate;
      dateInp.disabled = isRunning;
      dateInp.onchange = () => {
        if (!parseIsoParts(dateInp.value)) return;
        formDraft.dates[idx] = dateInp.value;
        if (idx === 0) {
          formDraft.startDate = dateInp.value;
          if ($('db-start-date')) $('db-start-date').value = dateInp.value;
        }
        rebuildPromptRows();
        updateFormBadgesOnly();
        renderCalendarSection();
        scheduleSaveDraft();
      };
      leftCol.append(topMeta, dateInp);

      const inp = document.createElement('textarea');
      inp.className = 'tb-prompt-input';
      inp.rows = 2;
      inp.placeholder = `Prompt cho ngày ${curDate || `#${idx + 1}`} (mô tả chủ thể, bối cảnh rõ nét, mảng lớn, không có chữ…)`;
      inp.value = val || '';
      inp.disabled = isRunning;

      inp.oninput = () => {
        formDraft.prompts[idx] = inp.value;
        updateFormBadgesOnly();
        scheduleSaveDraft();
      };

      inp.onpaste = e => {
        const text = e.clipboardData?.getData('text') || '';
        if (!text.includes('\n')) return;
        const lines = text.split(/\r?\n/).map(cleanPastedLine).filter(Boolean);
        if (lines.length <= 1) return;
        e.preventDefault();
        const needed = Math.min(100, idx + lines.length);
        if (needed > formDraft.count) {
          resizeDraftRows(needed);
          if ($('db-count-input')) $('db-count-input').value = String(needed);
        }
        for (let k = 0; k < lines.length && (idx + k) < 100; k++) {
          formDraft.prompts[idx + k] = lines[k];
        }
        rebuildPromptRows();
        updateFormBadgesOnly();
        renderCalendarSection();
        scheduleSaveDraft();
        showToast(`📋 Đã tự động phân bổ ${lines.length} dòng prompt từ ngày ${formDraft.dates[idx]} đến ${formDraft.dates[Math.min(100, idx + lines.length) - 1]}.`);
      };

      row.append(leftCol, inp);
      list.append(row);
    });
  }

  // ---------- Visual Month Calendar & Direct Day Inspector ----------
  function renderCalendarSection() {
    const box = $('db-calendar-box');
    if (!box || !dbState) return;
    box.replaceChildren();
    ensureViewedMonthInitialized();

    const sched = dbState.schedule || {};
    const entryMap = getEntryMap();
    const batchDateSet = new Set(formDraft?.dates || []);
    const isRunning = dbState.job?.status === 'running';

    // Heading + Month Navigation
    const head = el('div', 'cat-sub-top');
    const totalDaysInViewed = daysInMonth(viewedYear, viewedMonth);
    let assignedInViewed = 0;
    let readyInViewed = 0;
    for (let d = 1; d <= totalDaysInViewed; d++) {
      const e = entryMap.get(formatIso(viewedYear, viewedMonth, d));
      if (e) {
        assignedInViewed++;
        if (e.picture?.hasFileByte && e.picture?.hasColor) readyInViewed++;
      }
    }

    head.append(
      el(
        'h3',
        'cat-section-title',
        `📆 Lịch Daily Tháng ${pad2(viewedMonth)}/${viewedYear} (${assignedInViewed}/${totalDaysInViewed} ngày đã gán · ${readyInViewed} đủ .bytes)`
      )
    );

    const navCtrls = el('div', 'db-cal-nav');
    const ymInp = document.createElement('input');
    ymInp.type = 'month';
    ymInp.className = 'db-month-picker';
    ymInp.value = `${viewedYear}-${pad2(viewedMonth)}`;
    ymInp.onchange = () => {
      const m = /^(\d{4})-(\d{2})$/.exec(ymInp.value || '');
      if (m) {
        viewedYear = Number(m[1]);
        viewedMonth = Number(m[2]);
        renderCalendarSection();
      }
    };
    navCtrls.append(
      btn('◀ Tháng trước', 'cat-btn cat-btn-mini', () => shiftViewedMonth(-1)),
      ymInp,
      btn('Tháng sau ▶', 'cat-btn cat-btn-mini', () => shiftViewedMonth(1)),
      btn('Tháng hiện tại', 'cat-btn cat-btn-mini', () => {
        const now = new Date();
        viewedYear = now.getFullYear();
        viewedMonth = now.getMonth() + 1;
        renderCalendarSection();
      })
    );
    head.append(navCtrls);
    box.append(head);

    // Validation warnings from existing schedule
    if ((sched.duplicateDates || []).length > 0 || (sched.invalidEntryIndices || []).length > 0) {
      const warnParts = [];
      if ((sched.duplicateDates || []).length) warnParts.push(`Trùng ngày trong dữ liệu: ${sched.duplicateDates.join(', ')}`);
      if ((sched.invalidEntryIndices || []).length) warnParts.push(`Dòng ngày lỗi: #${sched.invalidEntryIndices.join(', #')}`);
      box.append(el('div', 'cat-warn-note', `⚠️ Phát hiện cảnh báo lịch: ${warnParts.join(' · ')}. Nhấn "📦 PUSH Daily & ServerData" để tự động khử trùng và chuẩn hóa thứ tự ngày.`));
    }

    // Existing scheduled months chips + Default Picture chip
    const chipsRow = el('div', 'tb-theme-chips');
    chipsRow.append(el('span', 'tb-chip-lbl', 'Các tháng đã lên lịch:'));
    for (const mInfo of (sched.months || [])) {
      const active = mInfo.year === viewedYear && mInfo.month === viewedMonth;
      const fullOk = mInfo.scheduledDays >= mInfo.daysInMonth && mInfo.readyDays >= mInfo.daysInMonth;
      const chip = btn(
        `${mInfo.key} (${mInfo.scheduledDays}/${mInfo.daysInMonth})${fullOk ? ' ✓' : ''}`,
        'tb-theme-chip' + (active ? ' active' : ''),
        () => {
          viewedYear = mInfo.year;
          viewedMonth = mInfo.month;
          renderCalendarSection();
        }
      );
      chipsRow.append(chip);
    }
    const dp = sched.defaultPicture;
    const dpBtn = btn(
      `⭐ Default Picture: ${dp?.id || '(Chưa đặt)'}`,
      'tb-theme-chip' + (selectedInspectorKey === 'default' ? ' active' : ''),
      () => {
        selectedInspectorKey = selectedInspectorKey === 'default' ? '' : 'default';
        renderCalendarSection();
      }
    );
    chipsRow.append(dpBtn);
    box.append(chipsRow);

    // Calendar 7-column Grid (Sunday-first, matching DailyCalendarDates.cs)
    const calGrid = el('div', 'db-cal-grid');
    for (const wd of WEEKDAYS) {
      calGrid.append(el('div', 'db-cal-weekday', wd));
    }

    const firstWeekday = new Date(viewedYear, viewedMonth - 1, 1).getDay(); // 0 = Sunday
    for (let blank = 0; blank < firstWeekday; blank++) {
      calGrid.append(el('div', 'db-cal-cell blank'));
    }

    for (let day = 1; day <= totalDaysInViewed; day++) {
      const iso = formatIso(viewedYear, viewedMonth, day);
      const entry = entryMap.get(iso);
      const pic = entry?.picture;
      const inBatch = batchDateSet.has(iso);
      const isSelected = selectedInspectorKey === iso;
      const isReady = Boolean(pic?.hasFileByte && pic?.hasColor);

      let cls = 'db-cal-cell';
      if (entry) cls += isReady ? ' has-pic' : ' missing-bytes';
      else cls += ' unassigned';
      if (inBatch) cls += ' in-batch';
      if (isSelected) cls += ' selected';

      const cell = el('button', cls);
      cell.type = 'button';
      cell.onclick = () => {
        selectedInspectorKey = selectedInspectorKey === iso ? '' : iso;
        renderCalendarSection();
      };

      const cellTop = el('div', 'db-cal-cell-top');
      cellTop.append(el('strong', 'db-cal-day-num', String(day)));
      const badgesWrap = el('div', 'db-cal-mini-badges');
      if (inBatch) badgesWrap.append(el('span', 'db-dot batch', 'AI'));
      if (entry) {
        badgesWrap.append(el('span', 'db-dot ' + (isReady ? 'ok' : 'warn'), isReady ? '✓' : '!'));
      }
      cellTop.append(badgesWrap);
      cell.append(cellTop);

      const src = assetPreviewUrl(pic);
      if (src) {
        const img = document.createElement('img');
        img.className = 'db-cal-thumb';
        img.src = src;
        img.alt = pic?.id || iso;
        cell.append(img);
      } else {
        cell.append(el('div', 'db-cal-empty-slot', entry ? 'No img' : 'Trống'));
      }

      cell.append(el('span', 'db-cal-pic-id', pic?.id || '—'));
      calGrid.append(cell);
    }

    box.append(calGrid);
    box.append(el('p', 'cat-meta-text', '💡 Mẹo: Bấm vào bất kỳ ô ngày nào trên lịch (hoặc ⭐ Default Picture) để gán tranh có sẵn, biên dịch tranh từ Output, đổi ngày hoặc đưa ngày đó vào danh sách Tạo AI. Viền tím [AI] là các ngày đang nằm trong lô Tạo tự động bên dưới.'));

    // Inline Day Inspector when a day or Default Picture is clicked
    if (selectedInspectorKey) {
      box.append(renderDayInspector(selectedInspectorKey, entryMap, isRunning));
    }
  }

  function renderDayInspector(targetKey, entryMap, isRunning) {
    const isDefault = targetKey === 'default';
    const entry = isDefault ? null : entryMap.get(targetKey);
    const pic = isDefault ? dbState?.schedule?.defaultPicture : entry?.picture;
    const locked = isRunning || dayActionBusy;

    const panel = el('div', 'db-inspector');
    const head = el('div', 'cat-sub-top');
    head.append(
      el(
        'h4',
        'db-inspector-title',
        isDefault
          ? '⭐ Chỉnh sửa Default Picture (Tranh dự phòng cho các ngày chưa gán)'
          : `🛠️ Chỉnh sửa Ngày ${targetKey} ${pic?.id ? `— Đang gán: ${pic.id}` : '— Hiện đang TRỐNG'}`
      )
    );

    const headRight = el('div', 'cat-pic-right');
    if (!isDefault) {
      const alreadyInBatch = formDraft.dates.includes(targetKey);
      headRight.append(
        btn(
          alreadyInBatch ? '✓ Đã có trong danh sách Tạo AI' : '➕ Đưa ngày này vào danh sách Tạo AI',
          'cat-btn cat-btn-mini',
          () => {
            if (!formDraft.dates.includes(targetKey)) {
              // If there is only 1 empty row, replace or append cleanly
              if (formDraft.count === 1 && !formDraft.prompts[0].trim()) {
                setBatchDatesFromList([targetKey], `🎯 Đã chọn ngày ${targetKey} để tạo tranh AI.`);
              } else {
                const nextDates = [...formDraft.dates, targetKey];
                setBatchDatesFromList(nextDates, `➕ Đã thêm ngày ${targetKey} vào danh sách tạo AI (${nextDates.length} ngày).`);
              }
            }
            const idx = formDraft.dates.indexOf(targetKey);
            const rows = document.querySelectorAll('#db-prompts-list .tb-prompt-input');
            rows[idx]?.focus();
          },
          locked || alreadyInBatch
        )
      );
    }
    if (pic) {
      headRight.append(
        btn(
          isDefault ? '🗑️ Xóa Default Picture' : '🗑️ Xóa gán ngày này (Về trống)',
          'cat-btn cat-btn-remove',
          async () => {
            if (!confirm(isDefault ? 'Xóa Default Picture hiện tại?' : `Xóa tranh khỏi ngày ${targetKey}?`)) return;
            dayActionBusy = true;
            updateDynamicUI();
            try {
              dbState = await dbApi('remove-day', isDefault ? { isDefault: true } : { date: targetKey });
              showToast(isDefault ? 'Đã xóa Default Picture.' : `Đã xóa gán tranh ngày ${targetKey}.`);
              if (window.reloadCatalogState) window.reloadCatalogState();
            } catch (e) {
              showToast('❌ ' + e.message);
            } finally {
              dayActionBusy = false;
              updateDynamicUI();
            }
          },
          locked
        )
      );
    }
    headRight.append(
      btn('Đóng ×', 'cat-btn cat-btn-mini', () => {
        selectedInspectorKey = '';
        renderCalendarSection();
      })
    );
    head.append(headRight);
    panel.append(head);

    // Current Picture Summary + Metadata edit if assigned
    if (pic) {
      const curRow = el('div', 'db-inspector-current');
      const src = assetPreviewUrl(pic);
      if (src) {
        const img = document.createElement('img');
        img.className = 'db-inspector-preview';
        img.src = src;
        img.alt = pic.id || '';
        curRow.append(img);
      } else {
        curRow.append(el('div', 'db-inspector-preview empty', 'No img'));
      }

      const metaCol = el('div', 'db-inspector-meta');
      const pills = el('div', 'cat-pic-badges');
      pills.append(
        el('span', 'cat-pill ok', `ID: ${pic.id}`),
        el('span', 'cat-pill dim', `v${pic.version || 1}`),
        el('span', 'cat-pill free', 'Free'),
        ...(pic.cachedTextureWidth ? [el('span', 'cat-pill dim', `${pic.cachedTextureWidth}×${pic.cachedTextureHeight}`)] : []),
        pic.hasFileByte
          ? el('span', 'cat-pill ok', `Đủ .bytes (${pic.regionCount || '?'} vùng)`)
          : el('span', 'cat-pill warn', '⚠️ Thiếu FileByte (.bytes)')
      );
      metaCol.append(pills);

      const editGrid = el('div', 'db-inspector-edit-grid');
      const nameInp = document.createElement('input');
      nameInp.type = 'text';
      nameInp.value = pic.name || '';
      nameInp.placeholder = 'Tên hiển thị (tùy chọn)';

      const tagsInp = document.createElement('input');
      tagsInp.type = 'text';
      tagsInp.value = (pic.tags || []).join(', ');
      tagsInp.placeholder = 'Tags (cách nhau dấu phẩy)';

      const moveDateInp = document.createElement('input');
      moveDateInp.type = 'date';
      moveDateInp.value = isDefault ? '' : targetKey;
      moveDateInp.disabled = isDefault;

      editGrid.append(
        el('label', '', 'Name:'), nameInp,
        el('label', '', 'Tags:'), tagsInp
      );
      if (!isDefault) {
        editGrid.append(el('label', '', 'Chuyển / Đổi chỗ sang ngày:'), moveDateInp);
      }

      editGrid.append(
        el('span', ''),
        btn('💾 Lưu thông tin / Đổi ngày', 'cat-btn cat-btn-push', async () => {
          dayActionBusy = true;
          updateDynamicUI();
          try {
            const nextDate = !isDefault && moveDateInp.value && moveDateInp.value !== targetKey ? moveDateInp.value : '';
            dbState = await dbApi('assign-day', {
              mode: 'metadata',
              isDefault,
              date: isDefault ? '' : targetKey,
              newDate: nextDate,
              swapIfOccupied: true,
              pictureId: pic.id,
              name: nameInp.value.trim(),
              tags: tagsInp.value.split(',').map(s => s.trim()).filter(Boolean),
            });
            if (nextDate) {
              selectedInspectorKey = nextDate;
              const p = parseIsoParts(nextDate);
              if (p) { viewedYear = p.year; viewedMonth = p.month; }
              showToast(`✅ Đã chuyển / hoán đổi tranh sang ngày ${nextDate}.`);
            } else {
              showToast('✅ Đã lưu thông tin tranh Daily.');
            }
            if (window.reloadCatalogState) window.reloadCatalogState();
          } catch (e) {
            showToast('❌ ' + e.message);
          } finally {
            dayActionBusy = false;
            updateDynamicUI();
          }
        }, locked)
      );
      metaCol.append(editGrid);
      curRow.append(metaCol);
      panel.append(curRow);
    }

    // Two Quick Assignment Columns: (A) Assign Existing from Library/Catalog, (B) Compile & Assign from Output/Studio
    const assignGrid = el('div', 'db-assign-cols');

    // Column A: Pick existing picture from Library / Catalog
    const colExist = el('div', 'db-assign-card');
    colExist.append(el('strong', '', '📚 Gán nhanh tranh có sẵn từ Library / Catalog'));
    const existInput = document.createElement('input');
    existInput.type = 'text';
    existInput.placeholder = 'Gõ để tìm ID hoặc tên tranh (vd: anime_1_bytes)…';
    existInput.setAttribute('list', 'db-known-pics-datalist');
    colExist.append(
      existInput,
      btn('🔗 Gán tranh này vào ngày đang chọn', 'cat-btn cat-btn-pull', async () => {
        const pid = existInput.value.trim();
        if (!pid) {
          showToast('Hãy chọn hoặc nhập ID tranh có sẵn.');
          existInput.focus();
          return;
        }
        dayActionBusy = true;
        updateDynamicUI();
        try {
          dbState = await dbApi('assign-day', {
            mode: 'existing',
            isDefault,
            date: isDefault ? '' : targetKey,
            pictureId: pid,
          });
          assetCacheBust = Date.now();
          showToast(`✅ Đã gán tranh "${pid}" cho ${isDefault ? 'Default Picture' : `ngày ${targetKey}`}.`);
          if (window.reloadCatalogState) window.reloadCatalogState();
        } catch (e) {
          showToast('❌ ' + e.message);
        } finally {
          dayActionBusy = false;
          updateDynamicUI();
        }
      }, locked)
    );

    // Column B: Compile .bytes + thumbnail from Output / Studio project & assign in 1 click!
    const colOut = el('div', 'db-assign-card');
    colOut.append(el('strong', '', '🧩 Biên dịch .bytes & Gán từ Output / Studio (1-Click)'));
    const outSel = document.createElement('select');
    const sources = dbState?.outputSources || [];
    if (!sources.length) {
      const o = document.createElement('option');
      o.value = '';
      o.textContent = '(Chưa có cặp _colored_final & _line_final trong Output)';
      outSel.append(o);
    } else {
      sources.forEach((src, i) => {
        const o = document.createElement('option');
        o.value = String(i);
        o.textContent = `${src.name} (${src.width}×${src.height} · ${src.sourceType === 'output' ? 'Output' : 'Studio'})`;
        outSel.append(o);
      });
    }
    colOut.append(
      outSel,
      btn('⚡ Sinh .bytes + Thumbnail 256×256 & Gán ngay', 'cat-btn cat-btn-push', async () => {
        if (!sources.length) {
          showToast('Chưa có tranh nào trong Output hoặc Studio.');
          return;
        }
        const picked = sources[Number(outSel.value || 0)];
        if (!picked) return;
        dayActionBusy = true;
        updateDynamicUI();
        showToast(`⏳ Đang sinh .bytes & thumbnail cho "${picked.name}"…`);
        try {
          dbState = await dbApi('assign-day', {
            mode: 'output',
            isDefault,
            date: isDefault ? '' : targetKey,
            key: picked.sourceType === 'output' ? picked.key : '',
            projectId: picked.projectId || '',
            alsoAddToLibrary: Boolean(formDraft?.alsoAddToLibrary),
            tags: formDraft?.tag ? [formDraft.tag] : [],
          });
          assetCacheBust = Date.now();
          showToast(`🎉 Đã biên dịch .bytes & gán vào ${isDefault ? 'Default Picture' : `ngày ${targetKey}`}! Nhấn PUSH Daily & Deploy để xuất bản.`);
          if (window.reloadCatalogState) window.reloadCatalogState();
        } catch (e) {
          showToast('❌ ' + e.message);
        } finally {
          dayActionBusy = false;
          updateDynamicUI();
        }
      }, locked || !sources.length)
    );

    assignGrid.append(colExist, colOut);
    panel.append(assignGrid);
    return panel;
  }

  function updateFormBadgesOnly() {
    if (!formDraft) return;
    const entryMap = getEntryMap();

    // 1. Schedule conflict / new vs overwrite analysis
    const seenDates = new Map();
    const dupDateIndices = new Set();
    let overwriteCount = 0;
    let newDayCount = 0;

    formDraft.dates.forEach((d, idx) => {
      if (!parseIsoParts(d)) return;
      if (seenDates.has(d)) {
        dupDateIndices.add(seenDates.get(d));
        dupDateIndices.add(idx);
      } else {
        seenDates.set(d, idx);
      }
      if (entryMap.has(d)) overwriteCount++;
      else newDayCount++;
    });

    const sBadge = $('db-schedule-badge');
    if (sBadge) {
      if (dupDateIndices.size > 0) {
        sBadge.textContent = `⚠️ Có ngày bị trùng trong danh sách tạo!`;
        sBadge.className = 'cat-pill warn';
      } else if (overwriteCount > 0 && newDayCount > 0) {
        sBadge.textContent = `🔄 Tạo mới ${newDayCount} ngày + Ghi đè ${overwriteCount} ngày đã có`;
        sBadge.className = 'cat-pill paid';
      } else if (overwriteCount > 0) {
        sBadge.textContent = `🔄 Thay thế tranh cho ${overwriteCount} ngày đã có`;
        sBadge.className = 'cat-pill paid';
      } else {
        sBadge.textContent = `✨ Tạo mới ${newDayCount} ngày chưa có tranh`;
        sBadge.className = 'cat-pill ok';
      }
    }

    // 2. Prompt filled count & duplicate check
    const normMap = new Map();
    const dupPromptIndices = new Set();
    let filled = 0;
    formDraft.prompts.forEach((p, i) => {
      const clean = String(p || '').trim();
      if (!clean) return;
      filled++;
      const key = clean.toLowerCase();
      if (normMap.has(key)) {
        dupPromptIndices.add(normMap.get(key));
        dupPromptIndices.add(i);
      } else {
        normMap.set(key, i);
      }
    });

    const rows = document.querySelectorAll('#db-prompts-list .db-prompt-row');
    rows.forEach((row, i) => {
      const clean = String(formDraft.prompts[i] || '').trim();
      row.classList.toggle('dup', dupPromptIndices.has(i) || dupDateIndices.has(i));
      row.classList.toggle('empty', !clean);
      const pill = row.querySelector('[data-role="date-occ-pill"]');
      if (pill) {
        const d = formDraft.dates[i] || '';
        const existing = entryMap.get(d);
        if (dupDateIndices.has(i)) {
          pill.textContent = '⚠️ Trùng ngày!';
          pill.className = 'cat-pill warn';
        } else if (existing) {
          pill.textContent = `Đè: ${existing.picture?.id || 'đã có'}`;
          pill.className = 'cat-pill paid';
        } else {
          pill.textContent = 'Ngày trống';
          pill.className = 'cat-pill ok';
        }
      }
    });

    const badgesHost = $('db-prompt-badges');
    if (badgesHost) {
      badgesHost.replaceChildren();
      const total = formDraft.count;
      badgesHost.append(
        el('span', 'cat-pill ' + (filled === total ? 'ok' : 'warn'), `Đã nhập ${filled}/${total} prompt`)
      );
      if (dupDateIndices.size > 0) {
        const nums = [...dupDateIndices].sort((a, b) => a - b).map(i => `#${i + 1}`).join(', ');
        badgesHost.append(el('span', 'cat-pill warn', `⚠️ Trùng ngày ở ${nums}`));
      }
      if (dupPromptIndices.size > 0) {
        const nums = [...dupPromptIndices].sort((a, b) => a - b).map(i => `#${i + 1}`).join(', ');
        badgesHost.append(el('span', 'cat-pill warn', `⚠️ Trùng prompt ở ${nums}`));
      } else if (filled === total && total > 1 && dupDateIndices.size === 0) {
        badgesHost.append(el('span', 'cat-pill ok', '✓ Tất cả ngày & prompt đều hợp lệ'));
      }
    }

    const startBtn = $('db-start-btn');
    if (startBtn && dbState?.job?.status !== 'running') {
      const firstD = formDraft.dates[0] || '';
      const lastD = formDraft.dates[formDraft.dates.length - 1] || '';
      const rangeText = formDraft.count === 1 ? firstD : `${firstD} → ${lastD}`;
      startBtn.textContent = `⚡ Tự động Tạo ${formDraft.count} Tranh Daily (${rangeText}) & Đóng gói từ A → Z`;
    }
  }

  function updateDynamicUI() {
    if (!dbState || !formDraft) return;
    const job = dbState.job || { status: 'idle' };
    const isRunning = job.status === 'running';
    const sched = dbState.schedule || {};

    // 1. Connection status
    const connBadge = $('db-conn-badge');
    if (connBadge) {
      if (dbState.aiMode === 'browser') {
        connBadge.textContent = dbState.browserConnected
          ? '🟢 Chrome Bridge đã kết nối · Sẵn sàng chạy tự động AI Studio → Canva → Gemini → .bytes → daily.json'
          : '🟡 Chưa kết nối tiện ích Chrome — Hãy mở trang này trên Chrome đã cài FillColoring Browser Bridge';
        connBadge.className = 'cat-mode-badge ' + (dbState.browserConnected ? 'ok' : 'warn');
      } else {
        connBadge.textContent = dbState.aiReady
          ? '🟢 Chế độ Gemini API đã sẵn sàng'
          : '🟡 Chưa nhập Gemini API key trong Cài đặt xử lý';
        connBadge.className = 'cat-mode-badge ' + (dbState.aiReady ? 'ok' : 'warn');
      }
    }

    // 2. Populate Datalists (Known pictures & Existing tags)
    const picDl = $('db-known-pics-datalist');
    if (picDl) {
      picDl.replaceChildren();
      for (const kp of (dbState.knownPictures || [])) {
        const opt = document.createElement('option');
        opt.value = kp.id;
        opt.label = `${kp.id}${kp.name ? ' · ' + kp.name : ''} (${kp.width}×${kp.height}${kp.tags?.length ? ' · ' + kp.tags.join(',') : ''})`;
        picDl.append(opt);
      }
    }
    const tagsDl = $('db-tags-datalist');
    if (tagsDl) {
      tagsDl.replaceChildren();
      for (const t of (dbState.existingTags || [])) {
        const opt = document.createElement('option');
        opt.value = t;
        tagsDl.append(opt);
      }
    }

    // 3. Quick Date Fill Buttons
    const quickRow = $('db-quick-date-btns');
    if (quickRow) {
      quickRow.replaceChildren();
      const nextCont = sched.nextContinuationDate || formatIso(viewedYear, viewedMonth, 1);
      quickRow.append(
        btn(
          `⏭️ Nối tiếp ${formDraft.count} ngày sau lịch hiện có (từ ${nextCont})`,
          'cat-btn cat-btn-pull',
          () => {
            const list = Array.from({ length: formDraft.count }, (_, i) => addDaysIso(nextCont, i));
            const p = parseIsoParts(nextCont);
            if (p) { viewedYear = p.year; viewedMonth = p.month; }
            setBatchDatesFromList(list, `⏭️ Đã chọn ${list.length} ngày nối tiếp bắt đầu từ ${nextCont}.`);
          },
          isRunning || requestingPrompts
        ),
        btn(
          `📅 Chọn các ngày còn trống của tháng ${pad2(viewedMonth)}/${viewedYear}`,
          'cat-btn cat-btn-neutral',
          () => {
            const entryMap = getEntryMap();
            const totalM = daysInMonth(viewedYear, viewedMonth);
            const missing = [];
            for (let d = 1; d <= totalM; d++) {
              const iso = formatIso(viewedYear, viewedMonth, d);
              if (!entryMap.has(iso)) missing.push(iso);
            }
            if (!missing.length) {
              showToast(`Tháng ${pad2(viewedMonth)}/${viewedYear} đã có đủ ${totalM}/${totalM} ngày!`);
              return;
            }
            setBatchDatesFromList(missing, `📅 Đã chọn ${missing.length} ngày còn trống trong tháng ${pad2(viewedMonth)}/${viewedYear}.`);
          },
          isRunning || requestingPrompts
        ),
        btn(
          `📆 Chọn trọn tháng ${pad2(viewedMonth)}/${viewedYear} (${daysInMonth(viewedYear, viewedMonth)} ngày)`,
          'cat-btn cat-btn-neutral',
          () => {
            const totalM = daysInMonth(viewedYear, viewedMonth);
            const allDays = Array.from({ length: totalM }, (_, i) => formatIso(viewedYear, viewedMonth, i + 1));
            setBatchDatesFromList(allDays, `📆 Đã chọn trọn ${totalM} ngày của tháng ${pad2(viewedMonth)}/${viewedYear}.`);
          },
          isRunning || requestingPrompts
        )
      );
    }

    // 4. Render Calendar + Inspector
    renderCalendarSection();

    // 5. Disable/Enable Form Controls
    ['db-prompt-template', 'db-gemini-prompts-btn', 'db-start-date', 'db-count-input', 'db-theme-hint', 'db-color-merge', 'db-merge-singletons', 'db-opt-tag', 'db-also-lib', 'db-line-thresh', 'db-max-retries'].forEach(id => {
      const node = $(id);
      if (node) node.disabled = isRunning || requestingPrompts || deployingNow;
    });
    if ($('db-singleton-max')) $('db-singleton-max').disabled = isRunning || !formDraft.mergeSingletonColors;
    document.querySelectorAll('#db-bulk-details button, #db-bulk-details textarea').forEach(node => {
      node.disabled = isRunning || requestingPrompts;
    });
    document.querySelectorAll('#db-prompts-list .tb-prompt-input, #db-prompts-list .db-row-date-input').forEach(node => {
      node.disabled = isRunning;
    });

    updateFormBadgesOnly();

    // 6. Action Bar
    const actBar = $('db-action-bar');
    if (actBar) {
      actBar.replaceChildren();
      if (isRunning) {
        actBar.append(
          btn('🛑 Dừng tiến trình Daily đang chạy', 'cat-btn cat-btn-clear', async () => {
            try {
              dbState = await dbApi('stop', {});
              showToast('🛑 Đang dừng tiến trình Tạo Daily…');
              updateDynamicUI();
            } catch (e) { showToast(e.message); }
          })
        );
      } else {
        const firstD = formDraft.dates[0] || '';
        const lastD = formDraft.dates[formDraft.dates.length - 1] || '';
        const rangeText = formDraft.count === 1 ? firstD : `${firstD} → ${lastD}`;
        const startBtn = btn(
          `⚡ Tự động Tạo ${formDraft.count} Tranh Daily (${rangeText}) & Đóng gói từ A → Z`,
          'cat-btn tb-btn-start',
          handleStartBatch,
          deployingNow || requestingPrompts || repackagingNow
        );
        startBtn.id = 'db-start-btn';
        actBar.append(startBtn);

        const unfinished = (job.items || []).filter(it => it.status !== 'done');
        if (job.items?.length > 0 && unfinished.length > 0) {
          actBar.append(
            btn(`🔄 Chạy lại ${unfinished.length} ngày chưa xong`, 'cat-btn cat-btn-pull', handleRetryFailed, deployingNow)
          );
        }

        const rebuildable = (job.items || []).filter(it => it.projectName && it.pictureId);
        if (rebuildable.length > 0) {
          actBar.append(
            btn(
              `♻️ Tạo lại .bytes & PUSH theo ngưỡng màu mới (${rebuildable.length} ngày)`,
              'cat-btn cat-btn-neutral',
              handleRebuildResources,
              deployingNow
            )
          );
        }
      }
    }

    // 7. Deploy & Repackage Card
    const deployCard = $('db-deploy-card');
    const deployTitle = $('db-deploy-title');
    const deploySub = $('db-deploy-sub');
    const deployActions = $('db-deploy-actions');
    const catSettings = dbState.catalogSettings || {};
    const hasServerCatalog = Boolean(catSettings.catalog_json_exists);
    const totalDailyCount = dbState.catalogSummary?.dailyCount || (sched.entries || []).length;

    if (deployCard && deployTitle && deploySub && deployActions) {
      deployActions.replaceChildren();
      const highlightReady = Boolean(job.readyToDeploy);
      deployCard.className = 'tb-deploy-card' + (highlightReady ? '' : ' pending');

      if (deployingNow) {
        deployTitle.textContent = '🚀 Đang Deploy daily.json + ServerData/Pictures lên Firebase Hosting…';
        deploySub.textContent = 'Vui lòng chờ khoảng 15–45 giây trong khi tải các file mới, daily.json và versions.json lên CDN.';
      } else if (lastDeployedUrl) {
        deployTitle.textContent = '🎉 Đã Deploy lịch Daily lên Firebase Hosting thành công!';
        deploySub.textContent = `Live URL: ${lastDeployedUrl} · Toàn bộ lịch Daily (${totalDailyCount} ngày) & versions.json đã sẵn sàng trên game.`;
      } else if (highlightReady && job.pushResult) {
        deployTitle.textContent = `✅ Đã đóng gói & PUSH thành công lịch Daily (${totalDailyCount} ngày · tổng ${job.pushResult.exportedCount} tranh trong ServerData)!`;
        deploySub.textContent = `Đã xuất đủ daily.json, catalog.json & versions.json (rev ${job.pushResult.catalogRevision}). Nhấn nút Deploy bên phải để cập nhật lên game!`;
      } else {
        deployTitle.textContent = `Xuất bản Lịch Daily (${totalDailyCount} ngày đã lên lịch${sched.maxScheduledDate ? ' · đến ' + sched.maxScheduledDate : ''})`;
        deploySub.textContent = 'Khi tạo tranh tự động hệ thống sẽ tự PUSH. Nếu bạn chỉnh sửa lịch trực tiếp trên bảng tháng, nhấn "📦 PUSH Daily & ServerData" rồi nhấn "🚀 Deploy Hosting".';
      }

      deployActions.append(
        btn(
          repackagingNow ? '⏳ Đang PUSH…' : '📦 PUSH Daily & ServerData',
          'cat-btn cat-btn-push',
          handleRepackageClick,
          isRunning || deployingNow || repackagingNow
        )
      );

      if (window.openCatalogForDaily) {
        deployActions.append(
          btn(
            `🗂️ Xem tháng ${pad2(viewedMonth)}/${viewedYear} ở Catalog`,
            'cat-btn cat-btn-neutral',
            () => window.openCatalogForDaily(viewedYear, viewedMonth),
            isRunning || deployingNow
          )
        );
      }

      deployActions.append(
        btn(
          deployingNow ? '⏳ Đang Deploy…' : '🚀 Deploy Hosting',
          'tb-btn-deploy-big',
          handleDeployClick,
          isRunning || deployingNow || repackagingNow || !hasServerCatalog
        )
      );
    }

    // 8. Job Progress Panel
    renderJobPanel(job);
  }

  function renderJobPanel(job) {
    const box = $('db-job-box');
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
      el(
        'h3',
        'cat-section-title',
        `${statusMap[job.status] || 'Tiến trình'} · Lịch Daily ${job.dateRangeLabel || ''} (${job.doneCount || 0}/${job.total || 0} ngày hoàn chỉnh)`
      ),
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
      const dateBadge = el('div', 'tb-prompt-idx db-job-date-badge', it.date || `#${pad2(it.index)}`);

      const main = el('div', 'tb-job-main');
      main.append(
        el('div', 'tb-job-prompt', it.prompt || ''),
        el('div', 'tb-job-sub', it.message || it.stepLabel || '')
      );

      const badges = el('div', 'cat-pic-badges');
      if (it.status === 'done') {
        badges.append(el('span', 'cat-pill ok', it.pictureId));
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

      card.append(dateBadge, main, badges);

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

  // ---------- Action Handlers ----------
  function validateClientDatesBeforeStart() {
    const cleanedDates = formDraft.dates.slice(0, formDraft.count).map(d => String(d || '').trim());
    const seen = new Set();
    for (let i = 0; i < cleanedDates.length; i++) {
      if (!parseIsoParts(cleanedDates[i])) {
        showToast(`Ngày ở dòng #${i + 1} không hợp lệ. Hãy chọn đúng ngày YYYY-MM-DD.`);
        return null;
      }
      if (seen.has(cleanedDates[i])) {
        showToast(`Ngày ${cleanedDates[i]} đang bị trùng ở dòng #${i + 1}. Mỗi ngày Daily chỉ có 1 tranh.`);
        return null;
      }
      seen.add(cleanedDates[i]);
    }
    return cleanedDates;
  }

  async function handleGeneratePrompts() {
    if (!formDraft || requestingPrompts || dbState?.job?.status === 'running') return;
    const validDates = validateClientDatesBeforeStart();
    if (!validDates) return;

    requestingPrompts = true;
    clearTimeout(draftSaveTimer);
    updateDynamicUI();
    try {
      dbState = await dbApi('generate-prompts', { ...formDraft, dates: validDates });
      lastDeployedUrl = '';
      showToast(`✨ Đang lấy ${formDraft.count} prompt từ Gemini cho lịch Daily. Nhận đủ sẽ tự động tạo tranh!`);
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
    const validDates = validateClientDatesBeforeStart();
    if (!validDates) return;

    const cleanedPrompts = formDraft.prompts.slice(0, formDraft.count).map(p => String(p || '').trim());
    const emptyIdx = cleanedPrompts.findIndex(p => !p);
    if (emptyIdx !== -1) {
      showToast(`Prompt ở ngày ${validDates[emptyIdx]} (#${emptyIdx + 1}) đang để trống.`);
      const rows = document.querySelectorAll('#db-prompts-list .tb-prompt-input');
      rows[emptyIdx]?.focus();
      return;
    }

    const uniquePrompts = new Set(cleanedPrompts.map(p => p.toLowerCase()));
    if (uniquePrompts.size < cleanedPrompts.length) {
      if (!confirm('Có một số prompt đang bị trùng nội dung. Bạn vẫn muốn tiếp tục chạy chứ?')) return;
    }

    const entryMap = getEntryMap();
    const overwritten = validDates.filter(d => entryMap.has(d));
    if (overwritten.length > 0) {
      if (!confirm(`Lô này sẽ tạo tranh mới và GHI ĐÈ ${overwritten.length} ngày đã có tranh (${overwritten.slice(0, 4).join(', ')}${overwritten.length > 4 ? '…' : ''}). Tiếp tục?`)) {
        return;
      }
    }

    lastDeployedUrl = '';
    try {
      clearTimeout(draftSaveTimer);
      dbState = await dbApi('start', {
        ...formDraft,
        dates: validDates,
        prompts: cleanedPrompts,
      });
      showToast(`🚀 Đã bắt đầu tạo tự động ${formDraft.count} ngày Daily (${dbState.job.dateRangeLabel || ''})!`);
      updateDynamicUI();
      schedulePoll();
    } catch (e) {
      showToast('❌ ' + e.message);
    }
  }

  async function handleRetryFailed() {
    if (!formDraft) return;
    const validDates = validateClientDatesBeforeStart();
    if (!validDates) return;
    lastDeployedUrl = '';
    try {
      dbState = await dbApi('retry-failed', {
        dates: validDates,
        prompts: formDraft.prompts.slice(0, formDraft.count).map(p => String(p || '').trim()),
      });
      showToast('🔄 Đang chạy lại các ngày Daily chưa hoàn tất…');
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
      dbState = await dbApi('rebuild-resources', {
        lineThreshold: formDraft.lineThreshold,
        colorMergeThreshold: formDraft.colorMergeThreshold,
        mergeSingletonColors: formDraft.mergeSingletonColors,
        singletonMergeThreshold: formDraft.singletonMergeThreshold,
      });
      showToast('♻️ Đang tính lại bảng màu, sinh .bytes mới và PUSH lịch Daily vào ServerData…');
      updateDynamicUI();
      schedulePoll();
    } catch (e) {
      showToast('❌ ' + e.message);
    }
  }

  async function handleRepackageClick() {
    if (repackagingNow) return;
    repackagingNow = true;
    lastDeployedUrl = '';
    updateDynamicUI();
    showToast('📦 Đang đóng gói & PUSH daily.json, catalog.json, versions.json sang ServerData/Pictures…');
    try {
      dbState = await dbApi('repackage', {});
      showToast(dbState.job?.message || '✅ Đã PUSH Daily sang ServerData/Pictures!');
      if (window.reloadCatalogState) window.reloadCatalogState();
    } catch (e) {
      showToast('❌ Lỗi PUSH: ' + e.message);
    } finally {
      repackagingNow = false;
      updateDynamicUI();
    }
  }

  async function handleDeployClick() {
    if (deployingNow) return;
    const totalDays = dbState?.catalogSummary?.dailyCount || 0;
    if (!confirm(`Deploy toàn bộ ServerData/Pictures & lịch Daily (${totalDays} ngày) lên Firebase Hosting (coloruniverse-baa07)?`)) return;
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
      await loadDailyBuilderState();
      if (window.reloadCatalogState) window.reloadCatalogState();
    }
  }

  if (localStorage.getItem('studio-view-mode') === 'daily') {
    loadDailyBuilderState();
  }
})();
