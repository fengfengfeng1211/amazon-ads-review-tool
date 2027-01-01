/* AOAS Ads V4 本地工作台前端（T4 Huilan）
 * 纯本地静态资源，无第三方 CDN、无需 Node 构建。
 * 只负责展示与交互/格式化，业务口径与核心指标由后端接口返回（value / na_reason）。
 */
'use strict';
(function () {
  const API_BASE = '/api/v1';
  const PREFIX = 'aoas.v4.';

  // -------------------------------------------------------------------------
  // 文案映射（与契约 03 / 06、T3 实现枚举一致）
  // -------------------------------------------------------------------------
  const NA_REASON_LABELS = {
    missing_field: '缺失字段，无法计算',
    zero_denominator: '分母为 0，无法计算',
    no_data: '无数据',
    currency_unverified: '币种未确认',
    window_unavailable: '窗口不可用',
    no_rank: '窗口内无有效名次',
    no_daily_sif: '当天无 SIF 采集',
    not_in_sif: '当天 SIF 无该词',
  };
  const RANK_CHANGE_LABELS = {
    up: '上升', down: '下降', flat: '持平', new_indexed: '新增',
    not_indexed: '本期未收录', missing_prev: '上期缺采集', missing_cur: '本期缺采集', both_none: '两期均无有效名次',
  };
  const RANK_CHANGE_TITLES = {
    up: '本期名次优于上期（变化值 = 上期名次 - 本期名次，正数=上升）',
    down: '本期名次差于上期（变化值 = 上期名次 - 本期名次，负数=下降）',
    flat: '两期名次相同',
    new_indexed: '上期无有效名次，本期首次有效名次',
    not_indexed: '上期有名次、本期来源记录无有效名次（来源明示未收录/空白/0/非法）；不等同于当天无采集',
    missing_prev: '上期缺采集或上期无该词，无法比较',
    missing_cur: '本期缺采集或本期无该词，无法比较',
    both_none: '两期均无有效名次',
  };
  const RANK_STATUS_LABELS = {
    ranked: '有排名', not_indexed: '来源明示未收录', no_daily_sif: '当天无采集（无 SIF 文件）',
    no_data: '当天无该词', blank: '空白（无排名）', dash: '短横线（无排名）', zero: '0（无有效名次）', invalid: '无法解析',
  };
  const INSERVICE_REASON_LABELS = {
    active: '当天已启用', paused: '已暂停', not_appeared: '当天未出现',
    no_daily_report: '当天无广告报表', no_daily_report_window_only: '当天无单日广告报表（仅多日窗口）', state_unknown: '状态未知',
  };
  const STAGE_LABELS = {
    '': '等待中', reading: '读取文件', parsing: '解析数据', validating: '校验数据', writing: '写入正式数据', indexing: '建立索引', done: '完成',
  };
  const JOB_STATE_LABELS = { queued: '排队中', running: '处理中', ready: '已完成', failed: '失败', cancelled: '已取消' };
  const KIND_LABELS = { ads: '广告报表', sif: 'SIF 自然位' };
  const BATCH_STATE_LABELS = { active: '生效', inactive: '非生效', revoked: '已撤销' };
  const BATCH_STATE_CLASS = { active: 'badge-active', inactive: 'badge-inactive', revoked: 'badge-revoked' };
  const CONFLICT_CHOICE_LABELS = {
    skip: '跳过（默认，不新增生效版本）',
    override: '覆盖为新的生效版本（旧版本保留）',
    save_inactive: '另存为非生效版本（不影响当前生效数据）',
  };
  const CONFLICT_CHOICE_SHORT = { skip: '跳过', override: '覆盖版本', save_inactive: '另存为非生效' };
  const DATE_SOURCE_LABELS = { metadata: '表内日期元数据', filename: '文件名', user: '人工填写', none: '无' };
  const ADS_REASON_LABELS = {
    no_data: '暂无广告数据（未导入广告报表或没有已生效的广告快照）',
    window_unavailable: '广告窗口不可用',
    currency_unverified: '币种未确认',
  };

  const METRIC_SPECS = [
    { key: 'impressions', label: '展示量', kind: 'int' },
    { key: 'clicks', label: '点击量', kind: 'int' },
    { key: 'ctr', label: '点击率', kind: 'pct' },
    { key: 'spend_u', label: '花费', kind: 'money' },
    { key: 'sales_u', label: '销售额', kind: 'money' },
    { key: 'orders', label: '订单数', kind: 'int' },
    { key: 'cvr', label: 'CVR', kind: 'pct' },
    { key: 'acos', label: 'ACOS', kind: 'pct' },
    { key: 'cpc_u', label: 'CPC', kind: 'money' },
    { key: 'roas', label: 'ROAS', kind: 'ratio' },
  ];
  const METRIC_SPEC_BY_KEY = {};
  for (const spec of METRIC_SPECS) METRIC_SPEC_BY_KEY[spec.key] = spec;
  const CHANGE_STATUSES = ['up', 'down', 'flat', 'new_indexed', 'not_indexed', 'missing_prev', 'missing_cur', 'both_none'];

  // -------------------------------------------------------------------------
  // 全局状态
  // -------------------------------------------------------------------------
  const app = {
    token: '',
    health: null,
    healthError: null,
    scopes: [],
    scopeId: null,
    scope: null,
    route: 'overview',
    renderSeq: 0,
    activeView: null,
    charts: [],
    overview: null,
    keywords: null,
    ranks: null,
    data: null,
    queue: [],
    queueFiles: new Map(),
    batches: [],
    batchesError: null,
    batchesLoaded: false,
    backups: [],
    backupsError: null,
    backupsDir: '',
    backupsMeta: { full_backup_supported: false, restore_supported: false },
    restore: { preview: null, previewBusy: null, previewError: null, result: null, confirmError: null },
    overviewChartMetric: 'clicks',
    detailChartMetric: 'clicks',
    lastOverviewData: null,
    lastDetailData: null,
    trackedOpen: false,
    trackedItems: [],
    trackedError: null,
    trackedResult: null,
    trackedEditTerm: null,
    dataDirty: false,
    hashApplied: null,
    shutdown: false,
    lastConfirmChoice: null,
    rulesPage: {
      selectedId: null,
      ownerFilter: '',
      stateFilter: '',
      items: [],
      effective: null,
      globalRulesEnabled: null,
      globalSwitchBusy: false,
      globalSwitchError: null,
      selected: null,
      importOwner: 'common',
      importError: null,
      importResult: null,
      simulateSnapshotId: '',
      simulateResult: null,
      simulateError: null,
      simulateBusy: false,
      busy: false,
      error: null,
    },
    exportsPage: {
      reviewId: '',
      review: null,
      reviewError: null,
      reviewFilters: {
        rule: '', action: '', entity: '', campaign_id: '', match_type: '', selected: '', status: '', q: '',
        sort: 'src_row', order: 'asc', page: 1, page_size: 20,
      },
      snapshots: [],
      snapshotsError: null,
      publishedRulesets: [],
      rulesetsError: null,
      effective: null,
      effectiveError: null,
      globalRulesEnabled: null,
      selectedSnapshotId: '',
      selectedRulesetId: '',
      createError: null,
      preview: null,
      previewStale: false,
      previewError: null,
      previewBusy: false,
      exportJob: null,
      exportJobId: null,
      exportBusy: false,
      exportError: null,
      exportDigest: '',
      exportKey: '',
      exports: [],
      exportsError: null,
      exportsLoading: false,
      detailExportId: '',
      detail: null,
      checks: null,
      detailError: null,
      checksError: null,
      detailBusy: false,
      submittedBusy: false,
      patchBusy: false,
      patchError: null,
      conflictError: null,
      filterData: null,
    },
    settingsPage: {
      data: null,
      baseline: {},
      draft: {},
      error: null,
      saving: false,
      fieldErrors: {},
      saveError: null,
      saveResult: null,
      dirty: false,
    },
  };

  // -------------------------------------------------------------------------
  // 基础工具
  // -------------------------------------------------------------------------
  function lsGet(key, fallback) {
    try {
      const raw = window.localStorage.getItem(PREFIX + key);
      return raw === null ? fallback : JSON.parse(raw);
    } catch (e) { return fallback; }
  }
  function lsSet(key, value) {
    try { window.localStorage.setItem(PREFIX + key, JSON.stringify(value)); } catch (e) { /* 忽略存储不可用 */ }
  }
  function delay(ms) { return new Promise(function (resolve) { setTimeout(resolve, ms); }); }
  function genKey() {
    try {
      if (window.crypto && typeof window.crypto.randomUUID === 'function') return window.crypto.randomUUID();
    } catch (e) { /* 忽略 */ }
    return 'k-' + Date.now().toString(36) + '-' + Math.random().toString(36).slice(2, 10);
  }
  function scopeKey() { return app.scopeId || 'none'; }
  function currentCurrency() {
    if (app.scope && app.scope.currency) return app.scope.currency;
    return '';
  }

  function append(el, children) {
    for (const child of children) {
      if (child === null || child === undefined || child === false || child === true) continue;
      if (Array.isArray(child)) { append(el, child); continue; }
      if (child instanceof Node) { el.appendChild(child); continue; }
      el.appendChild(document.createTextNode(String(child)));
    }
  }
  function h(tag, attrs) {
    const children = Array.prototype.slice.call(arguments, 2);
    let props = attrs;
    if (props === null || typeof props !== 'object' || props instanceof Node || Array.isArray(props)) {
      children.unshift(props);
      props = {};
    }
    const el = document.createElement(tag);
    for (const key of Object.keys(props || {})) {
      const value = props[key];
      if (value === null || value === undefined || value === false) continue;
      if (key === 'class') el.className = value;
      else if (key === 'dataset') Object.assign(el.dataset, value);
      else if (key === 'style' && typeof value === 'object') Object.assign(el.style, value);
      else if (key.startsWith('on') && typeof value === 'function') el.addEventListener(key.slice(2).toLowerCase(), value);
      else if (key === 'value') el.value = value;
      else if (key === 'checked') el.checked = !!value;
      else if (key === 'disabled') { if (value) el.setAttribute('disabled', ''); }
      else if (key === 'selected') { if (value) el.setAttribute('selected', ''); }
      else if (key === 'html') el.innerHTML = value; // 仅用于本文件内静态可信片段
      else if (value === true) el.setAttribute(key, '');
      else el.setAttribute(key, String(value));
    }
    append(el, children);
    return el;
  }
  function mount(container) {
    container.replaceChildren();
    append(container, Array.prototype.slice.call(arguments, 1));
    return container;
  }
  function selectEl(attrs, options, value, onChange) {
    const select = h('select', attrs);
    for (const opt of options) {
      select.appendChild(h('option', { value: opt.value, title: opt.title || null }, opt.label));
    }
    const str = value === null || value === undefined ? '' : String(value);
    let found = false;
    for (const opt of select.options) { if (opt.value === str) { found = true; break; } }
    if (!found && str !== '') select.appendChild(h('option', { value: str }, str));
    select.value = str;
    if (onChange) select.addEventListener('change', function (e) { onChange(e.target.value, e); });
    return select;
  }
  function dateInput(attrs, value, onCommit) {
    const input = h('input', Object.assign({ type: 'date' }, attrs, { value: value || '' }));
    if (onCommit) input.addEventListener('change', function (e) { onCommit(e.target.value, e); });
    return input;
  }
  function textInput(attrs, value, onCommit) {
    const input = h('input', Object.assign({ type: 'text' }, attrs, { value: value || '' }));
    if (onCommit) input.addEventListener('change', function (e) { onCommit(e.target.value, e); });
    return input;
  }
  function field(label, control) {
    return h('div', { class: 'field' }, label ? h('label', null, label) : null, control);
  }

  // ---------- 格式化 ----------
  function fmtNumber(value, digits) {
    if (value === null || value === undefined || value === '') return '—';
    const n = Number(value);
    if (!isFinite(n)) return '—';
    const d = digits || 0;
    return n.toLocaleString('zh-CN', { minimumFractionDigits: d, maximumFractionDigits: d });
  }
  function fmtMoneyMicro(micro, currency) {
    if (micro === null || micro === undefined || micro === '') return '—';
    const n = Number(micro) / 1e6;
    if (!isFinite(n)) return '—';
    const cur = currency === undefined ? currentCurrency() : currency;
    const num = n.toLocaleString('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
    return (cur ? cur + ' ' : '') + num;
  }
  function fmtPct(ratio) {
    if (ratio === null || ratio === undefined || ratio === '') return '—';
    const n = Number(ratio);
    if (!isFinite(n)) return '—';
    return (n * 100).toFixed(2) + '%';
  }
  function fmtRatio(value) {
    if (value === null || value === undefined || value === '') return '—';
    const n = Number(value);
    if (!isFinite(n)) return '—';
    return n.toLocaleString('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  }
  function fmtDateTime(iso) {
    if (!iso) return '—';
    const d = new Date(iso);
    if (isNaN(d.getTime())) return String(iso);
    const p = function (n) { return String(n).padStart(2, '0'); };
    return d.getFullYear() + '-' + p(d.getMonth() + 1) + '-' + p(d.getDate()) + ' ' + p(d.getHours()) + ':' + p(d.getMinutes()) + ':' + p(d.getSeconds());
  }
  function shortHash(hash) { return hash ? String(hash).slice(0, 12) : '—'; }
  function fmtSigned(value, digits) {
    const n = Number(value);
    if (!isFinite(n)) return '—';
    const text = Math.abs(n).toLocaleString('zh-CN', { minimumFractionDigits: digits || 0, maximumFractionDigits: digits || 0 });
    return (n > 0 ? '+' : n < 0 ? '-' : '') + text;
  }
  function formatMetricValue(kind, value, currency) {
    if (value === null || value === undefined) return '—';
    if (kind === 'money') return fmtMoneyMicro(value, currency);
    if (kind === 'pct') return fmtPct(value);
    if (kind === 'ratio') return fmtRatio(value);
    return fmtNumber(value);
  }
  function convertMetricForChart(kind, value) {
    if (value === null || value === undefined) return null;
    const n = Number(value);
    if (!isFinite(n)) return null;
    if (kind === 'money') return n / 1e6;
    if (kind === 'pct') return n * 100;
    return n;
  }
  function formatChartValue(kind, value, currency) {
    if (value === null || value === undefined) return '缺数据';
    const n = Number(value);
    if (!isFinite(n)) return '—';
    if (kind === 'money') return (currency ? currency + ' ' : '') + n.toLocaleString('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
    if (kind === 'pct') return n.toFixed(2) + '%';
    if (kind === 'ratio') return n.toLocaleString('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
    return n.toLocaleString('zh-CN', { maximumFractionDigits: 0 });
  }
  function formatAxis(kind, value, currency) {
    const n = Number(value);
    if (!isFinite(n)) return '';
    if (kind === 'money') return n.toLocaleString('zh-CN', { maximumFractionDigits: n >= 1000 ? 0 : 2 });
    if (kind === 'pct') return n.toLocaleString('zh-CN', { maximumFractionDigits: 1 }) + '%';
    if (kind === 'ratio') return n.toLocaleString('zh-CN', { maximumFractionDigits: 1 });
    if (Math.abs(n) >= 1000) {
      if (Math.abs(n) >= 1000000) return (n / 1000000).toLocaleString('zh-CN', { maximumFractionDigits: 1 }) + 'M';
      if (Math.abs(n) >= 10000) return (n / 1000).toLocaleString('zh-CN', { maximumFractionDigits: 1 }) + 'K';
    }
    return n.toLocaleString('zh-CN', { maximumFractionDigits: 0 });
  }
  function naReasonText(reason) { return NA_REASON_LABELS[reason] || reason || '无数据'; }
  function errorText(err) {
    if (!err) return '操作失败，请重试。';
    const msg = err.message || String(err);
    return err.hint ? msg + '（' + err.hint + '）' : msg;
  }

  // -------------------------------------------------------------------------
  // 错误对象与 API
  // -------------------------------------------------------------------------
  function makeUiError(code, message, hint, status, details) {
    return {
      code: code || 'ERROR',
      message: message || '操作失败。',
      hint: hint || '',
      status: status || 0,
      details: details || null,
    };
  }
  async function parseErrorResponse(resp) {
    let data = null;
    try {
      const ct = resp.headers.get('content-type') || '';
      if (ct.indexOf('json') >= 0) data = await resp.json();
      else data = await resp.text();
    } catch (e) { data = null; }
    const err = data && data.error ? data.error : (typeof data === 'string' && data ? { message: data.slice(0, 300) } : {});
    return makeUiError(err.code || ('HTTP_' + resp.status), err.message || ('请求失败（HTTP ' + resp.status + '）'), err.hint || '请稍后重试。', resp.status, err);
  }
  async function api(path, opts) {
    const options = opts || {};
    const method = options.method || 'GET';
    let url = API_BASE + path;
    if (options.query) {
      const usp = new URLSearchParams();
      for (const key of Object.keys(options.query)) {
        const value = options.query[key];
        if (value === undefined || value === null) continue;
        usp.set(key, String(value));
      }
      const qs = usp.toString();
      if (qs) url += '?' + qs;
    }
    const headers = {};
    if (app.token) headers['X-AOAS-Token'] = app.token;
    let body;
    if (options.json !== undefined && options.json !== null) {
      headers['Content-Type'] = 'application/json';
      body = JSON.stringify(options.json);
    } else if (options.form) {
      body = options.form;
    }
    let resp;
    try {
      resp = await fetch(url, { method: method, headers: headers, body: body, cache: 'no-store', signal: options.signal || null });
    } catch (e) {
      if (e && e.name === 'AbortError') throw e;
      throw makeUiError('NETWORK', '无法连接本地服务，请确认工作台仍在运行。', '请检查启动窗口是否已关闭，然后重试。', 0);
    }
    if (options.raw) {
      if (!resp.ok) throw await parseErrorResponse(resp);
      return resp;
    }
    let data = null;
    const ct = resp.headers.get('content-type') || '';
    try {
      if (ct.indexOf('json') >= 0) data = await resp.json();
      else data = await resp.text();
    } catch (e) { data = null; }
    if (!resp.ok) {
      const err = data && data.error ? data.error : {};
      throw makeUiError(err.code || ('HTTP_' + resp.status), err.message || ('请求失败（HTTP ' + resp.status + '）'), err.hint || '请稍后重试。', resp.status, err);
    }
    return data;
  }

  // -------------------------------------------------------------------------
  // 弹层 / 提示
  // -------------------------------------------------------------------------
  let modalSeq = 0;
  function openModal(options) {
    const root = document.getElementById('modalRoot');
    const title = options.title || '';
    const actions = options.actions || [];
    const overlay = h('div', { class: 'modal-overlay' });
    const dialog = h('div', { class: 'modal' + (options.wide ? ' wide' : ''), role: 'dialog', 'aria-modal': 'true', 'aria-label': title, tabindex: '-1' });
    const errorBoxEl = h('div', { class: 'modal-error', hidden: true });
    const bodyEl = h('div', { class: 'modal-body' });
    append(bodyEl, [options.content || '']);
    const footEl = h('div', { class: 'modal-foot' });
    let busy = false;
    let closed = false;
    const prevFocus = document.activeElement;
    function close() {
      if (closed) return;
      closed = true;
      overlay.remove();
      document.removeEventListener('keydown', onKey);
      if (prevFocus && prevFocus.focus) { try { prevFocus.focus(); } catch (e) { /* 忽略 */ } }
    }
    function setError(err) {
      const lines = errorIssueLines(err);
      errorBoxEl.replaceChildren(alertEl('error', (err && err.message) || String(err), [
        err && err.code ? '错误码：' + err.code : '',
        err && err.hint ? err.hint : '',
      ].filter(Boolean).join(' · '), lines.length ? h('ul', { class: 'issue-list' }, lines.map(function (line) { return h('li', null, line); })) : null));
      errorBoxEl.hidden = false;
    }
    function onKey(e) {
      if (e.key === 'Escape' && !busy) { e.preventDefault(); close(); }
    }
    const closeBtn = h('button', { type: 'button', class: 'icon-btn', 'aria-label': '关闭' }, '×');
    closeBtn.addEventListener('click', function () { if (!busy) close(); });
    dialog.appendChild(h('div', { class: 'modal-head' }, h('h3', null, title), closeBtn));
    dialog.appendChild(bodyEl);
    footEl.appendChild(errorBoxEl);
    for (const action of actions) {
      const btn = h('button', { type: 'button', class: 'btn ' + (action.danger ? 'btn-danger' : action.primary ? 'btn-primary' : 'btn-default') }, action.label);
      btn.addEventListener('click', async function () {
        if (busy) return;
        errorBoxEl.hidden = true;
        errorBoxEl.replaceChildren();
        if (action.danger || action.primary || action.async) {
          busy = true;
          for (const other of footEl.querySelectorAll('button')) other.disabled = true;
        }
        try {
          const result = await action.onClick({ close: close, showError: setError, button: btn });
          if (result === false) {
            busy = false;
            for (const other of footEl.querySelectorAll('button')) other.disabled = false;
          } else if (action.autoClose) {
            close();
          } else if (action.danger || action.primary || action.async) {
            // 由 onClick 自行决定是否关闭；若未关闭则恢复按钮
            if (!closed) {
              busy = false;
              for (const other of footEl.querySelectorAll('button')) other.disabled = false;
            }
          }
        } catch (err) {
          setError(err);
          busy = false;
          for (const other of footEl.querySelectorAll('button')) other.disabled = false;
        }
      });
      footEl.appendChild(btn);
    }
    dialog.appendChild(footEl);
    overlay.appendChild(dialog);
    overlay.addEventListener('mousedown', function (e) { if (e.target === overlay && !busy) close(); });
    root.appendChild(overlay);
    document.addEventListener('keydown', onKey);
    setTimeout(function () {
      const first = dialog.querySelector('input, select, textarea, button');
      (first || dialog).focus();
    }, 0);
    return { close: close, dialog: dialog, body: bodyEl, foot: footEl, overlay: overlay };
  }

  function toast(message, type) {
    const root = document.getElementById('toastRoot');
    if (!root) return;
    const t = h('div', { class: 'toast ' + (type || 'info'), role: type === 'error' ? 'alert' : 'status' }, String(message));
    root.appendChild(t);
    setTimeout(function () { t.remove(); }, 4600);
  }

  function alertEl(kind, message, meta, extra) {
    const icon = kind === 'error' ? '×' : kind === 'warn' ? '!' : kind === 'success' ? '✓' : 'i';
    return h('div', { class: 'alert alert-' + kind },
      h('span', { class: 'alert-icon', 'aria-hidden': 'true' }, icon),
      h('div', { class: 'alert-body' },
        h('div', { class: 'alert-msg' }, message),
        meta ? h('div', { class: 'alert-meta' }, meta) : null,
        extra || null));
  }
  function errorIssueLines(err) {
    const e = err || {};
    const d = e.details || {};
    const lists = [];
    for (const key of ['issues', 'errors', 'blocking_reasons', 'conflicts']) {
      if (Array.isArray(d[key])) lists.push.apply(lists, d[key]);
    }
    if (Array.isArray(d.blocked_rows)) lists.push.apply(lists, d.blocked_rows);
    if (Array.isArray(d.blocked)) lists.push.apply(lists, d.blocked);
    const out = [];
    for (const item of lists) {
      if (!item) continue;
      let text = typeof item === 'string' ? item : (item.message || item.hint || '');
      if (item && item.rule_id && text.indexOf('[' + item.rule_id + ']') < 0) text = '[' + item.rule_id + '] ' + text;
      if (item && item.hint && text.indexOf(item.hint) < 0) text += '（' + item.hint + '）';
      if (item && item.code && text.indexOf(item.code) < 0 && !item.message) text = item.code + ' ' + text;
      if (text) out.push(text);
    }
    return Array.from(new Set(out));
  }
  function errorBox(err, onRetry) {
    const e = err || {};
    const parts = [];
    if (e.code) parts.push('错误码：' + e.code);
    if (e.status) parts.push('HTTP ' + e.status);
    if (e.details && e.details.trace_id) parts.push('追踪号：' + e.details.trace_id);
    if (e.hint) parts.push(e.hint);
    if (e.code === 'UNAUTHORIZED' || e.status === 401) parts.push('页面会话凭据可能已失效，请刷新页面。');
    const lines = errorIssueLines(e);
    const extra = h('div', null,
      lines.length ? h('ul', { class: 'issue-list' }, lines.map(function (line) { return h('li', null, line); })) : null,
      onRetry ? h('div', { class: 'alert-actions' }, h('button', { type: 'button', class: 'btn btn-sm btn-primary', onclick: onRetry }, '重试')) : null);
    return alertEl('error', e.message || '请求失败，请重试。', parts.join(' · '), extra);
  }
  function pageHead(title, subtitle, actions) {
    return h('div', { class: 'page-head' },
      h('div', null, h('h2', null, title), subtitle ? h('div', { class: 'page-sub' }, subtitle) : null),
      actions ? h('div', { class: 'page-head-actions' }, actions) : null);
  }
  function contextLine(items) {
    return h('div', { class: 'context-line' }, items.map(function (item) {
      if (item === null || item === undefined || item === false) return null;
      return h('span', null, item);
    }));
  }

  // -------------------------------------------------------------------------
  // 指标 / 状态小部件
  // -------------------------------------------------------------------------
  function metricEl(obj, kind) {
    if (!obj || obj.value === null || obj.value === undefined) {
      const reason = naReasonText(obj && obj.na_reason);
      return h('span', { class: 'na tip', title: '无值：' + reason, 'data-tip': reason, tabindex: '0', 'aria-label': '无值：' + reason }, '—');
    }
    return h('span', null, formatMetricValue(kind, obj.value));
  }
  function metricCard(spec, obj, delta, opts) {
    const options = opts || {};
    const isNa = !obj || obj.value === null || obj.value === undefined;
    const reason = isNa ? naReasonText(obj && obj.na_reason) : '';
    const currency = options.currency || currentCurrency();
    const label = spec.label + (spec.kind === 'money' && options.showCurrency !== false && currency ? '（' + currency + '）' : '');
    const children = [
      h('div', { class: 'm-label', title: label }, label),
      h('div', { class: 'm-value' }, isNa ? '—' : formatMetricValue(spec.kind, obj.value, currency)),
    ];
    if (isNa) {
      children.push(h('div', { class: 'm-reason' }, '— ' + reason));
    } else if (delta) {
      children.push(h('div', { class: 'm-sub' }, deltaEl(spec.kind, delta, currency)));
    } else {
      children.push(h('div', { class: 'm-sub' }, options.sub || ''));
    }
    const cls = 'metric-card' + (isNa ? ' is-na' : '');
    if (options.href) {
      return h('a', { class: cls, href: options.href, 'aria-label': label + '，点击进入关键词 360', title: options.title || '' }, children);
    }
    return h('div', { class: cls }, children);
  }
  function deltaEl(kind, delta, currency) {
    if (!delta) return null;
    if (delta.value === null || delta.value === undefined) {
      return h('span', { class: 'delta na', title: '无法计算差值：' + naReasonText(delta.na_reason) }, '—');
    }
    const n = Number(delta.value);
    if (!isFinite(n)) return h('span', { class: 'delta na' }, '—');
    const cls = n > 0 ? 'up' : n < 0 ? 'down' : 'flat';
    const arrow = n > 0 ? '↑' : n < 0 ? '↓' : '→';
    let valueText;
    if (kind === 'money') valueText = fmtSigned(n / 1e6, 2) + (currency ? ' ' + currency : '');
    else if (kind === 'pct') valueText = fmtSigned(n * 100, 2) + ' pp';
    else if (kind === 'ratio') valueText = fmtSigned(n, 2);
    else valueText = fmtSigned(n, 0);
    const pctText = delta.pct !== null && delta.pct !== undefined && isFinite(Number(delta.pct))
      ? '（' + fmtSigned(Number(delta.pct) * 100, 1) + '%）' : '';
    return h('span', { class: 'delta ' + cls, title: '相对对比期的差值（正=增加）；pp=百分点' }, arrow + ' ' + valueText + pctText);
  }
  function inserviceEl(ins) {
    if (!ins) return h('span', { class: 'na' }, '—');
    const active = !!ins.active;
    const reasonText = INSERVICE_REASON_LABELS[ins.reason] || ins.reason || '';
    const multi = !!ins.multi_campaign;
    let title = (active ? '在投' : '不在投') + '：' + reasonText + (ins.day ? '（' + ins.day + '）' : '');
    let tipText = reasonText;
    if (multi) {
      const camps = (ins.campaigns || []).map(function (c) {
        return (c.campaign_id || '') + (c.campaign_name ? ' ' + c.campaign_name : '');
      }).filter(Boolean);
      const ids = (ins.campaign_ids || []);
      title += '；在多个广告活动中' + (camps.length ? '：' + camps.join('、') : ids.length ? '：' + ids.join('、') : '');
      tipText = '在多个广告活动中';
    }
    return h('span', {
      class: 'inservice ' + (active ? 'in' : 'out') + ' tip',
      title: title,
      'data-tip': tipText,
      'aria-label': title,
      tabindex: '0',
    },
      active ? '在投' : '不在投',
      reasonText ? h('small', { class: 'sub' }, reasonText) : null,
      multi ? h('span', { class: 'multi-flag tip', title: title, 'data-tip': '在多个广告活动中', tabindex: '0' }, '多活动') : null
    );
  }
  function rankPositionEl(position, status, noDataReason, extraTitle) {
    const st = status || 'no_data';
    if (st === 'ranked' && position !== null && position !== undefined) {
      return h('span', { class: 'rank-pos', title: extraTitle || '' }, '第 ' + position + ' 名');
    }
    const textMap = {
      no_daily_sif: '当天无采集',
      no_data: noDataReason === 'not_in_sif' ? '当天无该词' : '无数据',
      not_indexed: '来源明示未收录',
      blank: '空白（无排名）', dash: '短横线（无排名）', zero: '0（无有效名次）', invalid: '无法解析',
    };
    const label = textMap[st] || RANK_STATUS_LABELS[st] || st;
    return h('span', { class: 'rank-status st-' + st, title: RANK_STATUS_LABELS[st] || st, tabindex: '0' }, label);
  }
  function comparePositionEl(comparePosition, compareStatus) {
    if (comparePosition !== null && comparePosition !== undefined) return h('span', { class: 'rank-pos' }, '第 ' + comparePosition + ' 名');
    const map = {
      no_daily_sif: '上期无采集', no_data: '上期无该词', not_indexed: '上期未收录',
      blank: '上期空白', dash: '上期短横线', zero: '上期 0', invalid: '上期无法解析',
      ranked: '上期有名次',
    };
    const st = compareStatus || '';
    const label = map[st] || '—';
    return h('span', { class: 'rank-status st-' + (st || 'none'), title: RANK_STATUS_LABELS[st] || '', tabindex: '0' }, label);
  }
  function changeStatusEl(status, labelOverride) {
    if (!status) return h('span', { class: 'na' }, '—');
    const label = labelOverride || RANK_CHANGE_LABELS[status] || status;
    const clsMap = {
      up: 'st-up', down: 'st-down', flat: 'st-flat', new_indexed: 'st-new',
      not_indexed: 'st-notindexed', missing_prev: 'st-missing', missing_cur: 'st-missing', both_none: 'st-none',
    };
    return h('span', { class: 'change-status ' + (clsMap[status] || 'st-none'), title: RANK_CHANGE_TITLES[status] || '', tabindex: '0' }, label);
  }
  function changeValueEl(change, changeStatus) {
    if (change === null || change === undefined) {
      return h('span', { class: 'na', title: '无可比名次（' + (RANK_CHANGE_LABELS[changeStatus] || '无变化状态') + '）' }, '—');
    }
    const n = Number(change);
    if (!isFinite(n)) return h('span', { class: 'na' }, '—');
    const cls = n > 0 ? 'up' : n < 0 ? 'down' : 'flat';
    const arrow = n > 0 ? '↑ ' : n < 0 ? '↓ ' : '→ ';
    return h('span', { class: 'change-val ' + cls, title: '变化值 = 上期名次 - 本期名次（正数=上升）' }, arrow + (n > 0 ? '+' : '') + n);
  }
  function sevenDayEl(seven) {
    if (!seven) return h('span', { class: 'na' }, '—');
    const title = '7 天统计窗口：' + (seven.start_day || '—') + ' ~ ' + (seven.end_day || '—') + '（共 ' + (seven.window_days || 7) + ' 个自然日）；缺数据不补零，平均只算有效名次';
    if (seven.na_reason) {
      const reason = naReasonText(seven.na_reason);
      return h('span', { class: 'na tip', title: title + '；' + reason, 'data-tip': reason, tabindex: '0' }, '—', h('small', { class: 'sub' }, reason));
    }
    const line1 = '最优 ' + (seven.best === null || seven.best === undefined ? '—' : seven.best) +
      ' · 最差 ' + (seven.worst === null || seven.worst === undefined ? '—' : seven.worst) +
      ' · 均 ' + (seven.avg === null || seven.avg === undefined ? '—' : Number(seven.avg).toFixed(1));
    const changeText = seven.change === null || seven.change === undefined ? '—' : ((seven.change > 0 ? '+' : '') + seven.change);
    const line2 = '首尾变化 ' + changeText + ' · 有位 ' + seven.ranked_days + '/' + seven.collected_days + ' 天采集 · 缺 ' + seven.missing_days + ' 天';
    return h('div', { class: 'seven-cell', title: title + '；首尾变化=窗口首日名次-末日名次（正=上升）' },
      h('div', null, line1), h('div', { class: 'sub' }, line2));
  }
  function valueTierEl(value) {
    if (!value) return h('span', { class: 'na' }, '—');
    if (value.tier === null || value.tier === undefined) {
      const reason = naReasonText(value.na_reason);
      return h('span', { class: 'tier tier-none tip', title: '价值层级无法计算：' + reason, 'data-tip': reason, tabindex: '0' }, '— ' + reason);
    }
    const cls = value.tier === '高' ? 'tier-high' : value.tier === '中' ? 'tier-mid' : 'tier-low';
    const title = '价值系数 = 自然排名系数 ' + (value.rank_coef === null || value.rank_coef === undefined ? '—' : value.rank_coef) +
      ' + 周 ABA 系数 ' + (value.aba_coef === null || value.aba_coef === undefined ? '—' : value.aba_coef) +
      ' = ' + (value.score === null || value.score === undefined ? '—' : value.score) + '（高价值≥5，中价值3–4，低价值≤2）';
    return h('span', { class: 'tier ' + cls, title: title, tabindex: '0' }, value.tier + '价值（' + (value.score === null || value.score === undefined ? '—' : value.score) + '=' + (value.rank_coef === null || value.rank_coef === undefined ? '—' : value.rank_coef) + '+' + (value.aba_coef === null || value.aba_coef === undefined ? '—' : value.aba_coef) + '）');
  }
  function trackedLabelEl(tracked) {
    if (!tracked || !tracked.is_tracked) return h('span', { class: 'na' }, '—');
    const enabled = !!tracked.enabled;
    const tags = (tracked.tags || []).join('、');
    const title = '重点词标签：' + (tags || '重点') + '；备注：' + (tracked.note || '—') + '；生效期：' + (tracked.since_day || '不限') + ' ~ ' + (tracked.until_day || '不限') + (enabled ? '' : '（已停用）');
    return h('span', { class: 'tracked-badge ' + (enabled ? 'on' : 'off'), title: title, tabindex: '0' }, enabled ? ('重点' + (tags && tags !== '重点' ? '：' + tags : '')) : '重点（已停用）');
  }
  function issueAlert(issue, kind) {
    const locParts = [];
    if (issue.sheet) locParts.push('工作表 ' + issue.sheet);
    if (issue.row !== null && issue.row !== undefined && issue.row !== '') locParts.push('第 ' + issue.row + ' 行');
    if (issue.field) locParts.push('字段 ' + issue.field);
    if (issue.value !== null && issue.value !== undefined && String(issue.value) !== '') locParts.push('值 ' + issue.value);
    if (issue.rows && Array.isArray(issue.rows) && issue.rows.length) locParts.push('行 ' + issue.rows.join('、'));
    if (issue.code) locParts.push('码 ' + issue.code);
    const meta = locParts.join(' · ') + (issue.hint ? (locParts.length ? '；' : '') + issue.hint : '');
    return alertEl(kind, issue.message || '提示', meta, null);
  }
  function badgesForMatchTypes(types) {
    if (!types || !types.length) return h('span', { class: 'na' }, '—');
    return h('span', { class: 'chips' }, types.map(function (t) { return h('span', { class: 'match-chip' }, t); }));
  }

  // -------------------------------------------------------------------------
  // 顶栏：产品选择、数据状态、备份、退出
  // -------------------------------------------------------------------------
  function renderScopeSelector() {
    const sel = document.getElementById('scopeSelect');
    if (!sel) return;
    sel.replaceChildren();
    if (!app.scopes.length) {
      sel.appendChild(h('option', { value: '' }, '暂无产品（请先导入）'));
      sel.disabled = true;
      return;
    }
    sel.disabled = false;
    for (const s of app.scopes) {
      const label = (s.product || '未识别') + ' · ' + (s.store || '—') + ' / ' + (s.market || '—') + (s.currency ? ' / ' + s.currency : '');
      sel.appendChild(h('option', { value: s.scope_id, selected: s.scope_id === app.scopeId }, label));
    }
    sel.value = app.scopeId || '';
  }
  function renderDataStatus() {
    const el = document.getElementById('dataStatus');
    if (!el) return;
    if (!app.scope) {
      el.replaceChildren(h('span', { class: 'ds-item' }, '暂无产品数据'));
      return;
    }
    const scope = app.scope;
    const ad = scope.latest_ad_day || null;
    const sif = scope.latest_sif_day || null;
    const nodes = [];
    nodes.push(h('span', { class: 'ds-item', title: '广告报表最近业务日' }, '广告最近：', h('strong', null, ad || '—')));
    nodes.push(h('span', { class: 'ds-sep' }, '|'));
    nodes.push(h('span', { class: 'ds-item', title: 'SIF 自然位最近采样日' }, '自然位最近：', h('strong', null, sif || '—')));
    if (ad && sif && ad !== sif) {
      const tip = '广告与自然位最近数据日期不一致，页面分别显示，不拼接成同一天';
      nodes.push(h('span', { class: 'ds-warn tip', title: tip, 'data-tip': tip, tabindex: '0' }, '日期不一致'));
    }
    if (!ad && sif) nodes.push(h('span', { class: 'ds-warn' }, '无广告数据'));
    if (ad && !sif) nodes.push(h('span', { class: 'ds-warn' }, '无自然位数据'));
    if (!ad && !sif) nodes.push(h('span', { class: 'ds-warn' }, '暂无数据'));
    el.replaceChildren.apply(el, nodes);
  }
  function updateBrand() {
    const verEl = document.getElementById('appVersion');
    if (verEl) verEl.textContent = 'V' + ((app.health && app.health.app_version) || '4');
    const mb = document.getElementById('modeBadge');
    if (!mb) return;
    if (app.healthError) {
      mb.className = 'mode-badge error';
      mb.textContent = '服务状态异常';
      mb.title = errorText(app.healthError);
      return;
    }
    const mode = (app.health && app.health.mode) || '';
    mb.className = 'mode-badge ' + (mode === 'demo' ? 'demo' : mode === 'test' ? 'test' : '');
    mb.textContent = mode === 'demo' ? '演示模式' : mode === 'test' ? '测试模式' : mode === 'production' ? '生产模式' : (mode || '未知模式');
    mb.title = '当前数据模式：' + (mode || '未知') + (mode === 'demo' ? '（演示模式使用独立临时库，生成文件带「演示」标识，不冒充生产文件）' : '');
  }
  function showTopError(err) {
    const el = document.getElementById('topError');
    if (!el) return;
    if (!err) { el.hidden = true; el.textContent = ''; return; }
    el.hidden = false;
    el.replaceChildren(document.createTextNode('提示：' + errorText(err)));
  }
  function backupIncludesText(includes) {
    const map = { db: '数据库副本（db）', config: '配置/设置（config）', sources: '受管原件（sources/）', exports: '导出文件（exports/）' };
    return (includes || []).map(function (x) { return map[x] || x; }).join('、') || '—';
  }
  function backupTypeInfo(b) {
    const full = Number(b && b.format_version) >= 2 || !!(b && b.sources_included);
    return full
      ? { key: 'full', label: '完整备份', hint: '含数据库、配置/设置、受管原件 sources/ 与导出文件 exports/（含本地业务数据）', badge: 'badge-accent' }
      : { key: 'minimal', label: '普通（最小）备份', hint: '仅含数据库副本与配置/设置；不含 sources/ 原件与 exports/ 导出文件', badge: 'badge-inactive' };
  }
  function backupResultContent(res, full) {
    const includes = backupIncludesText(res.includes);
    const typeInfo = backupTypeInfo(res);
    const content = h('div', { class: 'backup-result' },
      alertEl('success', (full ? '完整备份完成（含数据库、配置/设置、原件与导出文件；请妥善保存，勿上传公开渠道）。' : '普通（最小）备份完成（仅含数据库与配置/设置；恢复时仅替换数据库并保留当前原件/导出，预览会明确提示）。')),
      h('div', { class: 'kv' }, h('span', { class: 'k' }, '备份编号'), h('span', { class: 'v mono' }, res.backup_id || '—')),
      h('div', { class: 'kv' }, h('span', { class: 'k' }, '备份类型'), h('span', { class: 'v' }, typeInfo.label)),
      h('div', { class: 'kv' }, h('span', { class: 'k' }, '创建时间'), h('span', { class: 'v' }, fmtDateTime(res.created_at))),
      h('div', { class: 'kv' }, h('span', { class: 'k' }, '大小'), h('span', { class: 'v' }, fmtNumber(res.size_bytes) + ' 字节')),
      h('div', { class: 'kv' }, h('span', { class: 'k' }, '包含内容'), h('span', { class: 'v' }, includes)),
      h('div', { class: 'kv' }, h('span', { class: 'k' }, '备份文件'), h('span', { class: 'v mono' }, res.file_name || '—')),
      (res.format_version !== undefined) ? h('div', { class: 'kv' }, h('span', { class: 'k' }, '格式版本'), h('span', { class: 'v' }, 'v' + res.format_version)) : null,
      res.file_count !== undefined ? h('div', { class: 'kv' }, h('span', { class: 'k' }, '文件数'), h('span', { class: 'v' }, String(res.file_count))) : null,
      res.source_count !== undefined ? h('div', { class: 'kv' }, h('span', { class: 'k' }, '原件批次'), h('span', { class: 'v' }, String(res.source_count))) : null,
      res.sha256 ? h('div', { class: 'kv' }, h('span', { class: 'k' }, 'SHA256'), h('span', { class: 'v mono', style: { wordBreak: 'break-all' } }, res.sha256)) : null,
      res.warning ? alertEl('warn', res.warning) : null,
      alertEl('info', '可在「数据中心 → 备份与恢复」列表中对有效备份点击「恢复…」查看恢复预览；需明确确认后才会恢复，当前有数据时会先自动完整备份当前数据。'));
    return content;
  }
  async function doBackup(button, full) {
    const isFull = !!full;
    if (button) { button.disabled = true; button.dataset.orig = button.textContent; button.textContent = isFull ? '完整备份中…' : '备份中…'; }
    try {
      const res = await api('/backups', { method: 'POST', json: { full: isFull } });
      openModal({ title: (isFull ? '完整备份结果' : '普通备份结果'), content: backupResultContent(res, isFull), actions: [{ label: '关闭', autoClose: true, onClick: function () { return true; } }] });
      toast((isFull ? '完整备份完成：' : '普通备份完成：') + (res.backup_id || ''), 'success');
      await reloadBackups();
      if (app.route === 'data') refreshDataView(true);
    } catch (err) {
      toast('备份失败：' + errorText(err), 'error');
      showTopError(err);
      app.restore.previewError = null;
    } finally {
      if (button) { button.disabled = false; if (button.dataset.orig) button.textContent = button.dataset.orig; }
    }
  }
  async function confirmFullBackup() {
    openModal({
      title: '确认完整备份',
      content: h('div', null,
        alertEl('warn', '完整备份包含本地业务数据（数据库、设置、受管原件 sources/ 与导出文件 exports/），文件保存在本地受管 backups/ 目录；请妥善保存，勿上传公开渠道或发送给不可信人员。'),
        h('div', { class: 'sub' }, '完整备份可用于完整恢复（含原件与导出）；普通（最小）备份仅含数据库与配置/设置。备份不会上传到外部网络。')),
      actions: [
        { label: '取消', onClick: function (ctx) { ctx.close(); } },
        { label: '确认完整备份', primary: true, onClick: async function (ctx) {
          ctx.close();
          const btn = document.getElementById('backupFullBtn');
          await doBackup(btn, true);
          return true;
        } },
      ],
    });
  }
  function askShutdown() {
    if (app.shutdown) return;
    const content = h('div', null,
      alertEl('warn', '退出工作台将停止本地服务、释放端口与文件句柄，并结束运行中的可取消任务。'),
      h('p', null, '注意：直接关闭浏览器标签页不会停止本地服务；需要停止服务请使用本按钮，或关闭启动窗口（Ctrl+C）。本操作不会结束其他 Python 进程。'),
      h('p', { class: 'sub', style: { marginTop: '6px' } }, '退出后如需继续使用，请重新双击「启动AOAS工作台.bat」或运行 python -m aoas_ads。')
    );
    openModal({
      title: '退出工作台',
      content: content,
      actions: [
        { label: '取消', onClick: function (ctx) { ctx.close(); } },
        {
          label: '确认退出', danger: true,
          onClick: async function (ctx) {
            try {
              await api('/shutdown', { method: 'POST', json: {} });
              ctx.close();
              app.shutdown = true;
              showShutdownOverlay();
            } catch (err) {
              ctx.showError(err);
            }
          },
        },
      ],
    });
  }
  function showShutdownOverlay() {
    const overlay = h('div', { class: 'shutdown-overlay', role: 'alertdialog', 'aria-label': '工作台已停止' },
      h('div', { class: 'shutdown-card' },
        h('h2', null, '工作台已停止'),
        h('p', null, '本地服务已关闭并释放端口与文件句柄，可以关闭此浏览器页面。'),
        h('p', { style: { marginTop: '6px' } }, '如需继续使用，请重新双击「启动AOAS工作台.bat」或运行 python -m aoas_ads。')
      ));
    document.body.appendChild(overlay);
    const backupBtn = document.getElementById('backupBtn');
    const shutdownBtn = document.getElementById('shutdownBtn');
    const scopeSel = document.getElementById('scopeSelect');
    if (backupBtn) backupBtn.disabled = true;
    if (shutdownBtn) shutdownBtn.disabled = true;
    if (scopeSel) scopeSel.disabled = true;
  }

  // -------------------------------------------------------------------------
  // 筛选持久化（按产品范围分别保存草稿）
  // -------------------------------------------------------------------------
  function defaultsOverview() { return { day: '', window_days: '1', compare_day: '', compare_window_days: 'same' }; }
  function defaultsKeywords() {
    return {
      day: '', window_days: '1', compare_day: '', entity: 'keyword', q: '', match_type: '', tracked: '',
      inservice: '', rank_change: '', sort: '', order: '', page: 1, page_size: 20,
      term: '', view: 'product', variant: '',
    };
  }
  function defaultsRanks() {
    return {
      day: '', compare_day: '', view: 'product', variant: '', q: '', tracked: '', inservice: '',
      rank_change: '', aba_enabled: true, aba_max: '1000000', value_tier: '', sort: '', order: '',
      page: 1, page_size: 20,
    };
  }
  function defaultsData() { return { batch_kind: '', batch_state: '', batch_product: '' }; }
  function loadFilters(name, defaults) {
    const stored = lsGet('filters.' + name + '.' + scopeKey(), {});
    const out = Object.assign({}, defaults);
    if (stored && typeof stored === 'object') {
      for (const key of Object.keys(defaults)) {
        if (stored[key] !== undefined) out[key] = stored[key];
      }
    }
    return out;
  }
  function saveFilters(name) {
    if (app[name]) lsSet('filters.' + name + '.' + scopeKey(), app[name]);
  }
  function initFilters() {
    app.overview = loadFilters('overview', defaultsOverview());
    app.keywords = loadFilters('keywords', defaultsKeywords());
    app.ranks = loadFilters('ranks', defaultsRanks());
    app.trackedOpen = false;
    app.trackedItems = [];
    app.trackedResult = null;
    app.trackedEditTerm = null;
  }
  function initDataFilters() {
    const stored = lsGet('filters.data', {});
    app.data = Object.assign({}, defaultsData());
    if (stored && typeof stored === 'object') {
      for (const key of Object.keys(app.data)) if (stored[key] !== undefined) app.data[key] = stored[key];
    }
  }
  function saveDataFilters() { lsSet('filters.data', app.data); }

  // -------------------------------------------------------------------------
  // 路由
  // -------------------------------------------------------------------------
  function parseHash(raw) {
    const text = (raw || '').replace(/^#\/?/, '');
    const idx = text.indexOf('?');
    const path = (idx >= 0 ? text.slice(0, idx) : text).replace(/\/+$/, '') || 'overview';
    const params = {};
    if (idx >= 0) {
      const usp = new URLSearchParams(text.slice(idx + 1));
      for (const pair of usp.entries()) params[pair[0]] = pair[1];
    }
    return { path: path, params: params };
  }
  function buildHash(path, params) {
    let hash = '#/' + path;
    if (params) {
      const usp = new URLSearchParams();
      for (const key of Object.keys(params)) {
        const value = params[key];
        if (value === undefined || value === null || value === '') continue;
        usp.set(key, String(value));
      }
      const qs = usp.toString();
      if (qs) hash += '?' + qs;
    }
    return hash;
  }
  function navigate(path, params) {
    const target = buildHash(path, params || {});
    if (location.hash === target) {
      app.hashApplied = null;
      handleRoute();
    } else {
      location.hash = target;
    }
  }
  function applyRouteParams(route, params) {
    if (!params || !Object.keys(params).length) return;
    if (route === 'overview') {
      const f = app.overview;
      let resetPage = false;
      if ('day' in params) { f.day = params.day || ''; }
      if ('window_days' in params) { f.window_days = params.window_days || '1'; }
      if ('compare_day' in params) { f.compare_day = params.compare_day || ''; }
      if ('compare_window_days' in params) { f.compare_window_days = params.compare_window_days || 'same'; }
      saveFilters('overview');
    } else if (route === 'keywords') {
      const f = app.keywords;
      const hasPage = 'page' in params;
      if ('term' in params) { f.term = params.term || ''; if (f.term) { f.entity = 'keyword'; } }
      if ('day' in params) f.day = params.day || '';
      if ('window_days' in params) f.window_days = params.window_days || '1';
      if ('compare_day' in params) f.compare_day = params.compare_day || '';
      if ('entity' in params && ['keyword', 'auto', 'targeting'].indexOf(params.entity) >= 0) f.entity = params.entity;
      if ('q' in params) f.q = params.q || '';
      if ('tracked' in params) f.tracked = params.tracked || '';
      if ('inservice' in params) f.inservice = params.inservice || '';
      if ('rank_change' in params) f.rank_change = params.rank_change || '';
      if ('view' in params) f.view = params.view || 'product';
      if ('variant' in params) f.variant = params.variant || '';
      if ('sort' in params) f.sort = params.sort || '';
      if ('order' in params) f.order = params.order || '';
      f.page = hasPage ? (parseInt(params.page, 10) || 1) : 1;
      saveFilters('keywords');
    } else if (route === 'ranks') {
      const f = app.ranks;
      const hasPage = 'page' in params;
      if ('day' in params) f.day = params.day || '';
      if ('compare_day' in params) f.compare_day = params.compare_day || '';
      if ('view' in params) f.view = params.view === 'variant' ? 'variant' : 'product';
      if ('variant' in params) f.variant = params.variant || '';
      if ('q' in params) f.q = params.q || '';
      if ('tracked' in params) f.tracked = params.tracked || '';
      if ('inservice' in params) f.inservice = params.inservice || '';
      if ('rank_change' in params) f.rank_change = params.rank_change || '';
      if ('value_tier' in params) f.value_tier = params.value_tier || '';
      if ('aba_max' in params) {
        if (params.aba_max === '') { f.aba_enabled = false; } else { f.aba_enabled = true; f.aba_max = params.aba_max; }
      }
      if ('sort' in params) f.sort = params.sort || '';
      if ('order' in params) f.order = params.order || '';
      f.page = hasPage ? (parseInt(params.page, 10) || 1) : 1;
      saveFilters('ranks');
    } else if (route === 'data') {
      const f = app.data;
      if ('kind' in params) f.batch_kind = params.kind || '';
      if ('state' in params) f.batch_state = params.state || '';
      if ('product' in params) f.batch_product = params.product || '';
      saveDataFilters();
    } else if (route === 'rules') {
      if ('ruleset' in params) app.rulesPage.selectedId = params.ruleset || null;
      if ('owner' in params) app.rulesPage.ownerFilter = params.owner || '';
      if ('state' in params) app.rulesPage.stateFilter = params.state || '';
    } else if (route === 'exports') {
      if ('review' in params) app.exportsPage.reviewId = params.review || '';
    }
  }
  function updateNav(route) {
    const tabs = document.querySelectorAll('.main-nav .nav-tab');
    for (const tab of tabs) {
      const active = tab.getAttribute('data-route') === route;
      tab.classList.toggle('active', active);
      if (active) tab.setAttribute('aria-current', 'page'); else tab.removeAttribute('aria-current');
    }
  }
  function destroyCharts() {
    for (const chart of app.charts) {
      try { chart.destroy(); } catch (e) { /* 忽略 */ }
    }
    app.charts = [];
  }
  async function handleRoute() {
    if (app.shutdown) return;
    destroyCharts();
    const rawHash = location.hash || '#/overview';
    const parsed = parseHash(rawHash);
    const route = ['overview', 'data', 'keywords', 'ranks', 'rules', 'exports', 'settings'].indexOf(parsed.path) >= 0 ? parsed.path : 'overview';
    app.route = route;
    if (app.hashApplied !== rawHash) {
      applyRouteParams(route, parsed.params);
      app.hashApplied = rawHash;
      const canonical = '#/' + route;
      if (rawHash !== canonical) {
        try {
          history.replaceState(null, '', location.pathname + location.search + canonical);
          app.hashApplied = canonical;
        } catch (e) { /* 保留原 hash 行为 */ }
      }
    }
    updateNav(route);
    const view = document.getElementById('view');
    app.activeView = view;
    view.setAttribute('aria-busy', 'true');
    mount(view, h('div', { class: 'loading' }, '加载中…'));
    const seq = ++app.renderSeq;
    try {
      if (route === 'overview') await renderOverview(view, seq);
      else if (route === 'data') await renderData(view, seq);
      else if (route === 'keywords') await renderKeywords(view, seq);
      else if (route === 'ranks') await renderRanks(view, seq);
      else if (route === 'rules') await renderRules(view, seq);
      else if (route === 'exports') await renderExports(view, seq);
      else if (route === 'settings') await renderSettings(view, seq);
    } catch (err) {
      if (seq === app.renderSeq) {
        mount(view, errorBox(err, function () { handleRoute(); }));
      }
    } finally {
      if (seq === app.renderSeq) view.removeAttribute('aria-busy');
    }
  }

  // -------------------------------------------------------------------------
  // 产品范围加载
  // -------------------------------------------------------------------------
  async function loadHealth() {
    try {
      app.health = await api('/health');
      app.healthError = null;
    } catch (err) {
      app.health = null;
      app.healthError = err;
    }
    updateBrand();
  }
  async function refreshScopes(options) {
    const opts = options || {};
    try {
      const data = await api('/scopes');
      app.scopes = data.scopes || [];
      const ids = app.scopes.map(function (s) { return s.scope_id; });
      const stored = lsGet('scope_id', null);
      if (!app.scopeId || ids.indexOf(app.scopeId) < 0) {
        app.scopeId = (stored && ids.indexOf(stored) >= 0) ? stored : (ids[0] || null);
      }
      app.scope = app.scopes.find(function (s) { return s.scope_id === app.scopeId; }) || null;
      if (app.scopeId) lsSet('scope_id', app.scopeId); else lsSet('scope_id', null);
      renderScopeSelector();
      renderDataStatus();
      return app.scopes;
    } catch (err) {
      if (!opts.silent) showTopError(err);
      return app.scopes;
    }
  }
  function setScope(id) {
    if (!id || id === app.scopeId) return;
    saveFilters('overview'); saveFilters('keywords'); saveFilters('ranks');
    app.scopeId = id;
    app.scope = app.scopes.find(function (s) { return s.scope_id === id; }) || null;
    lsSet('scope_id', id);
    initFilters();
    renderScopeSelector();
    renderDataStatus();
    showTopError(null);
    app.hashApplied = null;
    handleRoute();
  }

  // -------------------------------------------------------------------------
  // 通用辅助：日期选项、空态、链接、kv
  // -------------------------------------------------------------------------
  function kv(key, value) {
    return h('div', { class: 'kv' }, h('span', { class: 'k' }, key), h('span', { class: 'v' }, value === null || value === undefined || value === '' ? '—' : value));
  }
  function queryString(params) {
    const usp = new URLSearchParams();
    if (params) {
      for (const key of Object.keys(params)) {
        const value = params[key];
        if (value === undefined || value === null || value === '') continue;
        usp.set(key, String(value));
      }
    }
    const qs = usp.toString();
    return qs ? '?' + qs : '';
  }
  function hrefWith(path, params) { return '#/' + path + queryString(params); }
  function btnLink(label, href, cls) {
    return h('a', { class: 'btn ' + (cls || 'btn-default'), href: href }, label);
  }
  function windowLabel(days) {
    const n = Number(days);
    if (!isFinite(n)) return '—';
    return n === 1 ? '单日' : n + ' 日窗口';
  }
  function adEndDays(scope) {
    const set = new Set();
    if (scope && scope.latest_ad_day) set.add(scope.latest_ad_day);
    for (const w of (scope && scope.ad_windows) || []) { if (w && w.end_day) set.add(w.end_day); }
    return Array.from(set).sort().reverse();
  }
  function windowDaysOptions(scope) {
    const set = new Set([1, 7, 30]);
    for (const w of (scope && scope.ad_windows) || []) { if (w && w.days) set.add(Number(w.days)); }
    return Array.from(set).filter(function (n) { return n > 0; }).sort(function (a, b) { return a - b; });
  }
  function sifDaysAsc(scope) { return ((scope && scope.sif_days) || []).slice().sort(); }
  function hasAdsData(scope) { return !!((scope && scope.latest_ad_day) || (scope && scope.ad_windows && scope.ad_windows.length)); }
  function hasSifData(scope) { return !!((scope && scope.latest_sif_day) || (scope && scope.sif_days && scope.sif_days.length)); }
  function importEntrances(text) {
    return h('div', { class: 'empty-actions' },
      btnLink('前往数据中心 · 导入广告报表', '#/data', 'btn-primary'),
      btnLink('前往数据中心 · 导入 SIF 自然位', '#/data', 'btn-default'));
  }
  function emptyNoProduct() {
    return h('div', { class: 'empty-state' },
      h('h3', null, '尚未导入任何数据'),
      h('p', null, '当前本地库为空。请到「数据中心」拖入或选择广告报表（.xlsx）与 SIF 自然位文件；导入前会先预览摘要并人工确认，正式数据不会被静默写入。'),
      importEntrances());
  }
  function emptyBothData() {
    return h('div', { class: 'empty-state' },
      h('h3', null, '当前产品暂无广告报表与 SIF 自然位数据'),
      h('p', null, '广告复盘与自然位追踪可独立进行：只有广告报表时可做复盘（自然位显示无数据），只有 SIF 时仍可追踪自然位（广告指标显示无数据），不互相填充为 0。'),
      importEntrances());
  }

  // -------------------------------------------------------------------------
  // 总览 / 日报
  // -------------------------------------------------------------------------
  function setOverviewFilter(key, value) {
    app.overview[key] = value;
    saveFilters('overview');
    handleRoute();
  }
  function buildOverviewFilters(scope, f) {
    const adsInScope = hasAdsData(scope);
    const sifDaysDesc = sifDaysAsc(scope).slice().reverse();
    let dayOpts;
    let winOpts;
    let compareOpts;
    let cwOpts;
    if (adsInScope) {
      const endDays = adEndDays(scope);
      dayOpts = [{ value: '', label: '最近广告日（' + (scope.latest_ad_day || '—') + '）' }].concat(endDays.map(function (d) { return { value: d, label: d }; }));
      winOpts = windowDaysOptions(scope).map(function (n) { return { value: String(n), label: windowLabel(n) }; });
      compareOpts = [{ value: '', label: '未选择对比期' }].concat(endDays.map(function (d) { return { value: d, label: d }; }));
      cwOpts = [{ value: 'same', label: '同本期窗口' }].concat([1, 7, 30].map(function (n) { return { value: String(n), label: windowLabel(n) }; }));
    } else {
      dayOpts = [{ value: '', label: '最近 SIF 采样日（' + (scope.latest_sif_day || '—') + '）' }].concat(sifDaysDesc.map(function (d) { return { value: d, label: d }; }));
      winOpts = [{ value: String(f.window_days || '1'), label: '无广告窗口（不适用）' }];
      compareOpts = [{ value: '', label: '暂无广告数据（不适用对比）' }];
      cwOpts = [{ value: 'same', label: '暂无广告数据（不适用）' }];
    }
    return h('div', { class: 'panel' },
      h('div', { class: 'filters' },
        field('产品范围', h('div', { class: 'field-inline' }, h('strong', null, (scope.product || '未识别') + ' · ' + (scope.store || '—') + ' / ' + (scope.market || '—') + (scope.currency ? ' · ' + scope.currency : '')))),
        field('本期日（day）', selectEl({ id: 'ovDay', 'aria-label': '本期日' }, dayOpts, f.day, function (v) { setOverviewFilter('day', v); })),
        field('窗口', selectEl({ id: 'ovWindow', 'aria-label': '广告窗口天数', disabled: !adsInScope }, winOpts, adsInScope ? f.window_days : String(f.window_days || '1'), function (v) { setOverviewFilter('window_days', v); })),
        field('对比日（可选）', selectEl({ id: 'ovCompareDay', 'aria-label': '对比日', disabled: !adsInScope }, compareOpts, adsInScope ? f.compare_day : '', function (v) { setOverviewFilter('compare_day', v); })),
        field('对比窗口', selectEl({ id: 'ovCompareWindow', 'aria-label': '对比窗口天数', disabled: !adsInScope }, cwOpts, adsInScope ? f.compare_window_days : 'same', function (v) { setOverviewFilter('compare_window_days', v); })),
        h('div', { class: 'field' }, h('label', null, '\u00a0'), h('button', { type: 'button', class: 'btn', onclick: function () { handleRoute(); } }, '刷新'))
      ),
      h('div', { class: 'panel-sub', style: { marginTop: '8px' } },
        adsInScope
          ? '窗口按 end_day = 本期日、覆盖天数 = 所选窗口选择生效广告快照；单日与多日窗口会在下方明确标注。对比窗口与本期不同时会提示口径不一致。'
          : '当前范围暂无广告报表数据：日期可选 SIF 采样日；广告窗口与广告对比不适用（后端返回 200 无广告空态）。下方展示「暂无广告数据」说明，并保留 SIF 重点词升降数、SIF 覆盖与趋势。')
    );
  }
  function buildNoAdsPanel(data, scope, f, moves) {
    const adsInfo = data.ads || {};
    const reasonText = ADS_REASON_LABELS[adsInfo.reason] || naReasonText(adsInfo.reason) || '暂无广告数据';
    const noAdsWarning = (data.warnings || []).find(function (x) { return x.code === 'NO_ADS_DATA'; });
    const sifLatest = (scope && scope.latest_sif_day) || data.day || '—';
    const ranksHref = hrefWith('ranks', { day: data.day || '', compare_day: moves.compare_day || '' });
    return h('div', { class: 'panel empty-ad-panel', id: 'overviewNoAdsPanel' },
      h('div', { class: 'panel-title-row' },
        h('div', null, h('div', { class: 'panel-title' }, '广告指标'),
          h('div', { class: 'panel-sub' }, '广告合计为空（totals 均为 value:null / na_reason:no_data），不显示为 0；自然位与重点词数据独立展示。')),
        h('span', { class: 'badge badge-warn' }, '暂无广告数据')),
      alertEl('info', '当前产品暂无广告报表数据，但有 SIF 自然位数据。广告指标（花费、点击、订单、CVR、ACOS、CPC 等）显示为「无广告数据」，不以 0 顶替；自然位可独立追踪。',
        '后端空态原因：' + (adsInfo.reason || 'no_data') + '（' + reasonText + '）' +
        (noAdsWarning ? ' · ' + (noAdsWarning.message || '') + (noAdsWarning.hint ? '；' + noAdsWarning.hint : '') : '')),
      h('div', { class: 'kv-grid' },
        kv('广告报表', '无（暂无广告数据）'),
        kv('空态原因', reasonText),
        kv('SIF 最近采样日', sifLatest),
        kv('重点词', '已启用 ' + (moves.total || 0) + ' 个（自然位升降见下方）'),
        kv('汇总层级', '无广告数据（layer=none）'),
        kv('对比期', '暂无广告数据，不对比'),
        kv('广告合计', '均显示「无广告数据 / —」，不伪造 0')),
      h('div', { class: 'inline-actions' },
        btnLink('前往自然位追踪', ranksHref, 'btn-primary'),
        btnLink('导入广告报表', '#/data'),
        btnLink('前往数据中心', '#/data')));
  }
  function buildOverviewWindowError(err, scope, f) {
    const details = err.details || {};
    const availW = details.available_windows || [];
    const availD = details.available_days || [];
    const items = [];
    if (availW.length) {
      items.push(h('div', { class: 'panel-sub', style: { marginBottom: '4px' } }, '可用广告窗口（点击切换）：'));
      items.push(h('div', { class: 'candidate-btns' }, availW.map(function (w) {
        const label = w.start_day + ' ~ ' + w.end_day + '（' + w.days + ' 天）';
        return h('button', { type: 'button', class: 'btn btn-sm', onclick: function () {
          app.overview.window_days = String(w.days);
          app.overview.day = w.end_day || '';
          saveFilters('overview');
          handleRoute();
        } }, label);
      })));
    } else {
      items.push(h('div', { class: 'panel-sub' }, '当前范围没有可用的生效广告窗口快照，请先到数据中心导入广告报表。'));
    }
    if (availD.length) {
      items.push(h('div', { class: 'panel-sub', style: { marginTop: '8px', marginBottom: '4px' } }, '可用日期（点击切换为单日）：'));
      items.push(h('div', { class: 'candidate-btns' }, availD.map(function (d) {
        return h('button', { type: 'button', class: 'btn btn-sm', onclick: function () {
          app.overview.day = d; app.overview.window_days = '1'; saveFilters('overview'); handleRoute();
        } }, d);
      })));
    }
    const extra = h('div', { class: 'alert-actions' },
      btnLink('导入广告报表', '#/data'),
      h('button', { type: 'button', class: 'btn btn-sm', onclick: function () { handleRoute(); } }, '重试'));
    return h('div', { class: 'panel' },
      alertEl('warn', err.message || '未找到对应的广告窗口快照。', [err.code ? '错误码：' + err.code : '', err.hint || ''].filter(Boolean).join(' · '), extra),
      items);
  }
  async function renderOverview(view, seq) {
    const scope = app.scope;
    if (!scope) {
      mount(view, pageHead('总览 / 日报', '产品选择、本期/对比期/窗口选择、核心指标、重点词自然位升降数、数据覆盖与趋势。'), emptyNoProduct());
      return;
    }
    const f = app.overview;
    const filtersEl = buildOverviewFilters(scope, f);
    const headActions = btnLink('导入 / 数据中心', '#/data');
    if (!hasAdsData(scope) && !hasSifData(scope)) {
      mount(view, pageHead('总览 / 日报', '当前产品暂无广告报表与 SIF 自然位数据。', headActions), emptyBothData());
      return;
    }
    const adsInScope = hasAdsData(scope);
    const dayParam = adsInScope
      ? (f.day || scope.latest_ad_day || adEndDays(scope)[0] || '')
      : (f.day || scope.latest_sif_day || sifDaysAsc(scope)[sifDaysAsc(scope).length - 1] || '');
    const params = { scope_id: scope.scope_id, day: dayParam, window_days: f.window_days || '1' };
    if (adsInScope && f.compare_day) {
      params.compare_day = f.compare_day;
      if (f.compare_window_days && f.compare_window_days !== 'same') params.compare_window_days = f.compare_window_days;
    }
    let data = null;
    let err = null;
    try { data = await api('/overview', { query: params }); } catch (e) { err = e; }
    if (seq !== app.renderSeq) return;
    if (err) {
      if (err.code === 'window_unavailable' || err.status === 422) {
        mount(view, pageHead('总览 / 日报', '当前产品：' + (scope.product || '—') + '。窗口不存在时可就近选择可用窗口。', headActions), filtersEl, buildOverviewWindowError(err, scope, f));
      } else {
        mount(view, pageHead('总览 / 日报', '当前产品：' + (scope.product || '—'), headActions), filtersEl, errorBox(err, handleRoute));
      }
      return;
    }
    app.lastOverviewData = data;
    const noAds = !!(data.ads && data.ads.available === false);
    const subtitle = noAds
      ? '当前范围暂无广告报表数据：总览按 /api/v1/overview 返回的无广告空态展示「暂无广告数据」，并保留 SIF 重点词升降数、SIF 覆盖与趋势；不以 0 顶替广告指标。'
      : '核心指标按窗口汇总；重点词自然位升降数与数据覆盖、日趋势并列展示，单日与多日窗口明确区分。';
    mount(view, pageHead('总览 / 日报', subtitle, headActions),
      filtersEl, buildOverviewContent(data, scope, f));
    initOverviewChart(data);
  }

  function buildOverviewContent(data, scope, f) {
    const currency = (data.scope && data.scope.currency) || currentCurrency();
    const w = data.window || {};
    const cw = data.compare_window;
    const adsInfo = data.ads || {};
    const noAds = adsInfo.available === false;
    const moves = data.tracked_rank_moves || {};
    const cov = data.coverage || {};
    const asOf = data.data_as_of || {};
    const trend = data.trend || { x: [], ad_metrics: {}, tracked_moves: {}, gaps: [] };
    const fParams = { day: data.day || f.day || '', window_days: (w && w.days) || f.window_days || '1' };
    if (cw && cw.end_day) fParams.compare_day = cw.end_day; else if (f.compare_day) fParams.compare_day = f.compare_day;
    const kwHref = hrefWith('keywords', Object.assign({ entity: 'keyword' }, fParams));
    const ranksBase = { day: data.day || '', compare_day: moves.compare_day || '', tracked: 'true' };

    const contextItems = [
      h('span', null, h('strong', null, '范围'), '：' + (data.scope.product || '—') + '（' + (data.scope.store || '—') + ' / ' + (data.scope.market || '—') + ' · ' + (data.scope.currency || '币种未确认') + '）'),
      h('span', null, h('strong', null, '本期日'), '：' + (data.day || '—')),
    ];
    if (noAds) {
      contextItems.push(
        h('span', null, h('strong', null, 'SIF 最近采样日'), '：' + ((scope && scope.latest_sif_day) || data.day || '—')),
        h('span', null, h('strong', null, '本期窗口'), '：无（暂无广告数据）'),
        h('span', null, h('strong', null, '广告报表'), '：无（暂无广告数据）'),
        h('span', null, h('strong', null, '自然位重点词'), '：已启用 ' + (moves.total || 0) + ' 个'),
        h('span', null, h('strong', null, '汇总层级'), '：暂无广告数据（layer=none）'),
        asOf.sif_imported_at ? h('span', null, h('strong', null, '自然位导入时点'), '：' + fmtDateTime(asOf.sif_imported_at)) : null
      );
    } else {
      contextItems.push(
        h('span', null, h('strong', null, '本期窗口'), '：' + (w.label || windowLabel(w.days)) + '（' + (w.start_day || '—') + ' ~ ' + (w.end_day || '—') + '，' + (w.days === null || w.days === undefined ? '—' : w.days) + ' 天）'),
        cw ? h('span', null, h('strong', null, '对比期'), '：' + (cw.label || windowLabel(cw.days)) + '（' + (cw.start_day || '—') + ' ~ ' + (cw.end_day || '—') + '，' + cw.days + ' 天）') : h('span', null, h('strong', null, '对比期'), '：未选择对比期'),
        data.window_mismatch ? h('span', { class: 'badge badge-warn', title: '本期与对比期窗口天数不一致，对比口径不同' }, '窗口不一致（window_mismatch）') : null,
        h('span', null, h('strong', null, '汇总层级'), '：' + ({ campaign: '广告活动层', group: '广告组层', keyword_fallback: '关键词层（替代）', none: '无可用数据' }[data.layer] || data.layer || '—')),
        asOf.ads_imported_at ? h('span', null, h('strong', null, '广告导入时点'), '：' + fmtDateTime(asOf.ads_imported_at)) : null,
        asOf.sif_imported_at ? h('span', null, h('strong', null, '自然位导入时点'), '：' + fmtDateTime(asOf.sif_imported_at)) : null
      );
    }
    const context = contextLine(contextItems);

    const warningNodes = [];
    for (const warning of (data.warnings || [])) {
      if (noAds && warning.code === 'NO_ADS_DATA') continue; // 由无广告空态面板展示说明
      warningNodes.push(alertEl('warn', warning.message || '提示', [warning.code || '', warning.hint || ''].filter(Boolean).join(' · ')));
    }

    // 指标卡：花费、点击、订单、CVR、ACOS、CPC + 销售额/CTR/ROAS（无广告数据时改为明确空态面板，不渲染 0 指标卡）
    const order = ['spend_u', 'sales_u', 'clicks', 'orders', 'impressions', 'ctr', 'cvr', 'acos', 'cpc_u', 'roas'];
    const cards = noAds ? [] : order.map(function (key) {
      const spec = METRIC_SPEC_BY_KEY[key];
      const obj = data.totals ? data.totals[key] : null;
      const delta = data.delta ? data.delta[key] : null;
      const sub = cw ? '对比期：' + (data.compare_totals ? formatMetricValue(spec.kind, data.compare_totals[key] ? data.compare_totals[key].value : null, currency) : '—') : '未选择对比期';
      return metricCard(spec, obj, delta, { href: kwHref, currency: currency, sub: sub, title: '点击查看关键词 360（保持相同日期/窗口/对比期）' });
    });
    const noAdsPanel = noAds ? buildNoAdsPanel(data, scope, f, moves) : null;

    // 重点词自然位升降
    const sifMissingToday = (data.warnings || []).some(function (x) { return x.code === 'SIF_DAY_UNAVAILABLE'; });
    let movesPanel;
    if (sifMissingToday || !hasSifData(scope)) {
      movesPanel = h('div', { class: 'panel' },
        h('div', { class: 'panel-title-row' }, h('div', { class: 'panel-title' }, '重点词自然位升降数'), h('span', { class: 'badge badge-warn' }, '无自然位数据')),
        alertEl('info', '当前产品/日期没有可用的 SIF 自然位数据，重点词升降数无法计算（不会显示为 0 变化）。',
          '可前往数据中心导入 SIF 文件，或到自然位追踪页查看已有采样日。', h('div', { class: 'alert-actions' }, btnLink('导入 SIF 自然位', '#/data'), btnLink('前往自然位追踪', hrefWith('ranks', { day: scope.latest_sif_day || '' })))));
    } else {
      const countDefs = [
        ['improved', '上升', 'up'], ['declined', '下降', 'down'], ['flat', '持平', 'flat'],
        ['new_indexed', '新增', 'new_indexed'], ['not_indexed', '本期未收录', 'not_indexed'],
        ['missing_prev', '上期缺采集', 'missing_prev'], ['missing_cur', '本期缺采集', 'missing_cur'], ['both_none', '两期无有效', 'both_none'],
      ];
      const chips = countDefs.map(function (def) {
        const count = moves[def[0]];
        const val = count === null || count === undefined ? 0 : count;
        const href = hrefWith('ranks', Object.assign({}, ranksBase, { rank_change: def[2] }));
        return h('a', { class: 'move-chip', href: href, title: '点击查看自然位追踪：' + def[1] + '（rank_change=' + def[2] + '）',
          style: { display: 'inline-flex', alignItems: 'center', gap: '5px', padding: '4px 9px', borderRadius: '999px', border: '1px solid #cbd5e1', background: val ? '#ffffff' : '#f8fafc', color: '#0f172a', textDecoration: 'none', fontSize: '12px' } },
          h('span', { class: 'change-status ' + ({ up: 'st-up', down: 'st-down', flat: 'st-flat', new_indexed: 'st-new', not_indexed: 'st-notindexed', missing_prev: 'st-missing', missing_cur: 'st-missing', both_none: 'st-none' }[def[2]]) }, def[1]),
          h('strong', null, String(val)));
      });
      const totalHref = hrefWith('ranks', ranksBase);
      movesPanel = h('div', { class: 'panel' },
        h('div', { class: 'panel-title-row' },
          h('div', null, h('div', { class: 'panel-title' }, '重点词自然位升降数'),
            h('div', { class: 'panel-sub' }, '统计已启用重点词：本期日 ' + (moves.day || data.day || '—') + ' · 对比日 ' + (moves.compare_day || f.compare_day || '无') + (moves.total ? ' · 共 ' + moves.total + ' 个已启用重点词' : '') + (moves.compare_day_available === false ? ' · 对比日无 SIF 采集，无法比较升降（记为缺采集）' : ''))),
          h('div', { class: 'chips' }, chips, h('a', { class: 'move-chip', href: totalHref, title: '查看全部重点词自然位', style: { display: 'inline-flex', alignItems: 'center', gap: '5px', padding: '4px 9px', borderRadius: '999px', border: '1px solid #93c5fd', background: '#eff6ff', color: '#1d4ed8', textDecoration: 'none', fontSize: '12px', fontWeight: '650' } }, '全部重点词（' + (moves.total || 0) + '）'))),
        moves.total ? null : alertEl('info', '当前没有已启用的重点词，因此升降数为 0。可到自然位追踪页的「重点词维护」添加关键词（添加后两条链路共用同一重点词表，刷新后仍保留）。', '', h('div', { class: 'alert-actions' }, btnLink('前往重点词维护', hrefWith('ranks', { day: data.day || '' })))),
        h('div', { class: 'panel-sub', style: { marginTop: '6px' } }, '变化状态含义：上升/下降=两期均有有效名次；新增=上期无有效名次；本期未收录=本期来源记录无有效名次（不等同于掉榜）；上期/本期缺采集=对应期无 SIF 快照或无该词；两期无有效=两期均无有效名次。'));
    }

    // 数据覆盖
    const covWarnings = (cov.warnings || []).filter(function (x) { return !(noAds && x.code === 'ADS_DAYS_MISSING'); });
    const coveragePanel = h('div', { class: 'panel' },
      h('div', { class: 'panel-title-row' }, h('div', { class: 'panel-title' }, '数据覆盖与口径'), h('span', { class: 'panel-sub' }, '覆盖为近 7 个自然日口径')),
      h('div', { class: 'kv-grid' },
        kv('广告单日快照覆盖（近 7 天）', noAds
          ? '0 / 7 天（暂无广告数据）'
          : ((cov.ad_days_available === null || cov.ad_days_available === undefined ? '—' : cov.ad_days_available) + ' / 7 天')),
        kv('SIF 自然位覆盖（近 7 天）', (cov.sif_days_available === null || cov.sif_days_available === undefined ? '—' : cov.sif_days_available) + ' / 7 天'),
        kv('缺失 SIF 日期', (cov.missing_days && cov.missing_days.length) ? cov.missing_days.join('、') : '无'),
        kv('汇总层级说明', (data.layer_note || '—')),
        kv('广告数据时点', noAds ? '暂无广告数据' : fmtDateTime(asOf.ads_imported_at)),
        kv('SIF 数据时点', fmtDateTime(asOf.sif_imported_at)),
        kv('广告观测时间', noAds ? '暂无广告数据' : fmtDateTime(asOf.ads_observed_at)),
        kv('SIF 观测时间', fmtDateTime(asOf.sif_observed_at)),
        kv('可用广告窗口', noAds
          ? '无（暂无广告数据）'
          : (((data.available && data.available.windows) || []).map(function (x) { return x.start_day + '~' + x.end_day + '（' + x.days + ' 天）'; }).join('；') || '无')),
        kv('可用日期', ((data.available && data.available.days) || []).join('、') || '无')
      ),
      (cov.ads_layer_gap ? alertEl('warn', '广告活动层缺失或不完整，当前使用替代层：' + ({ group: '广告组层', keyword_fallback: '关键词层' }[cov.ads_layer_gap.used] || cov.ads_layer_gap.used) + '；不同层级不会相加。', data.layer_note) : null),
      ...covWarnings.map(function (x) { return alertEl('warn', x.message || '提示', [x.code || '', x.hint || ''].filter(Boolean).join(' · ')); })
    );

    // 趋势图
    let trendPanel;
    if (noAds) {
      trendPanel = h('div', { class: 'panel' },
        h('div', { class: 'panel-title-row' },
          h('div', null, h('div', { class: 'panel-title' }, '近 7 自然日 SIF 重点词升降趋势'),
            h('div', { class: 'panel-sub' }, '暂无广告数据：不绘制广告单日指标；下方按日展示已启用重点词的自然位升降数（来源为 SIF 单日快照），缺 SIF 日期留空不连线，不把多日窗口画成单日。')),
          h('span', { class: 'badge badge-accent' }, 'SIF 趋势')),
        h('div', { class: 'chart-box' }, h('canvas', { id: 'overviewTrendChart', role: 'img', 'aria-label': '近 7 自然日 SIF 重点词升降趋势图，缺数据点留空不连线' })),
        h('div', { class: 'chart-caption' }, '横轴：' + ((trend.x || []).join('、') || '—')),
        h('div', { class: 'chart-caption' }, '缺 SIF 快照日期（留空不连线）：' + ((trend.gaps || []).length ? (trend.gaps || []).join('、') : '无') + '。广告单日指标暂无数据，不绘制也不以 0 填充。' + (trend.note || ''))
      );
    } else {
      const metricOptions = METRIC_SPECS.map(function (spec) { return { value: spec.key, label: spec.label }; });
      const metricSelect = selectEl({ id: 'ovChartMetric', 'aria-label': '趋势图指标' }, metricOptions, app.overviewChartMetric, function (v) {
        app.overviewChartMetric = v;
        lsSet('ui.overviewChartMetric', v);
        initOverviewChart(app.lastOverviewData);
      });
      const adGaps = [];
      const currentSeries = (trend.ad_metrics || {})[app.overviewChartMetric];
      if (currentSeries && Array.isArray(trend.x)) {
        for (let i = 0; i < trend.x.length; i++) {
          if (currentSeries.values && (currentSeries.values[i] === null || currentSeries.values[i] === undefined)) adGaps.push(trend.x[i]);
        }
      }
      trendPanel = h('div', { class: 'panel' },
        h('div', { class: 'panel-title-row' },
          h('div', null, h('div', { class: 'panel-title' }, '近 7 自然日日趋势'),
            h('div', { class: 'panel-sub' }, (w.label || windowLabel(w.days)) + '（' + (w.start_day || '—') + ' ~ ' + (w.end_day || '—') + '，' + (w.days === null || w.days === undefined ? '—' : w.days) + ' 天）的指标卡为窗口合计；下方趋势为近 7 自然日单日快照，不把多日窗口画成单日，缺数据点留空不连线。')),
          h('div', { class: 'chart-toolbar' }, h('label', { class: 'field-inline' }, '趋势指标', metricSelect), (Number(w.days) > 1 ? h('span', { class: 'badge badge-warn' }, '指标卡：' + w.days + ' 日窗口（非单日）') : h('span', { class: 'badge badge-accent' }, '指标卡：单日')))),
        h('div', { class: 'chart-box' }, h('canvas', { id: 'overviewTrendChart', role: 'img', 'aria-label': '近 7 自然日单日广告指标趋势图，缺数据点留空不连线' })),
        h('div', { class: 'chart-caption' }, '横轴：' + ((trend.x || []).join('、') || '—')),
        h('div', { class: 'chart-caption' }, '缺 SIF 快照日期（不画升降趋势）：' + ((trend.gaps || []).length ? (trend.gaps || []).join('、') : '无') + '；当前指标缺广告单日数据日期：' + (adGaps.length ? adGaps.join('、') : '无') + '。' + (trend.note || ''))
      );
    }

    const metricBlock = noAds
      ? noAdsPanel
      : [
        h('div', { class: 'metric-grid', role: 'list', 'aria-label': '核心指标' }, cards),
        h('div', { class: 'panel-sub', style: { marginTop: '6px' } }, '指标缺失统一显示「—」并给出原因（缺失字段 / 分母为 0 / 无数据 / 币种未确认），不以 0 顶替；金额单位为 ' + (currency || '币种未确认') + '，比率显示为百分比。点击指标卡进入关键词 360 并保持相同筛选。'),
      ];
    return [context, warningNodes.length ? h('div', null, warningNodes) : null,
      metricBlock,
      movesPanel,
      h('div', { class: 'chart-grid' }, coveragePanel, trendPanel)];
  }

  function initOverviewChart(data) {
    if (!data) return;
    destroyCharts();
    const canvas = document.getElementById('overviewTrendChart');
    if (!canvas) return;
    if (!window.Chart) {
      const box = canvas.parentElement;
      if (box) box.replaceChildren(alertEl('warn', '图表库未加载（应为本地 /static/chart.umd.min.js）；页面数据仍可用。'));
      return;
    }
    if (data.ads && data.ads.available === false) {
      initSifMovesChart(data, canvas);
      return;
    }
    const spec = METRIC_SPEC_BY_KEY[app.overviewChartMetric] || METRIC_SPEC_BY_KEY.clicks;
    const currency = (data.scope && data.scope.currency) || currentCurrency();
    const series = ((data.trend && data.trend.ad_metrics) || {})[spec.key];
    const raw = (series && series.values) || [];
    const values = raw.map(function (v) { return convertMetricForChart(spec.kind, v); });
    const x = (data.trend && data.trend.x) || [];
    const label = spec.label + '（单日' + (spec.kind === 'money' && currency ? '，' + currency : '') + '）';
    const chart = new window.Chart(canvas.getContext('2d'), {
      type: 'line',
      data: {
        labels: x,
        datasets: [{
          label: label, data: values, borderColor: '#2563eb', backgroundColor: 'rgba(37,99,235,.08)',
          pointBackgroundColor: '#2563eb', spanGaps: false, tension: 0.15, pointRadius: 3, pointHoverRadius: 6, borderWidth: 2, fill: false,
        }],
      },
      options: {
        responsive: true, maintainAspectRatio: false, interaction: { mode: 'index', intersect: false },
        plugins: {
          legend: { position: 'top', labels: { boxWidth: 12, usePointStyle: true, font: { size: 11 } } },
          tooltip: {
            callbacks: {
              label: function (ctx) {
                const v = ctx.raw;
                if (v === null || v === undefined) return spec.label + '：缺数据（不连线）';
                return spec.label + '：' + formatChartValue(spec.kind, v, currency);
              },
            },
          },
        },
        scales: {
          x: { ticks: { maxRotation: 0, autoSkip: false, font: { size: 11 } }, grid: { color: '#eef2f7' } },
          y: {
            beginAtZero: spec.kind !== 'ratio',
            ticks: { callback: function (v) { return formatAxis(spec.kind, v, currency); }, font: { size: 11 } },
            grid: { color: '#eef2f7' },
            title: { display: true, text: spec.label + (spec.kind === 'money' && currency ? '（' + currency + '）' : ''), font: { size: 11 } },
          },
        },
      },
    });
    app.charts.push(chart);
  }

  function initSifMovesChart(data, canvas) {
    const x = (data.trend && data.trend.x) || [];
    const moves = (data.trend && data.trend.tracked_moves) || {};
    const defs = [
      { code: 'improved', label: '上升（重点词数）', color: '#15803d' },
      { code: 'declined', label: '下降（重点词数）', color: '#b91c1c' },
      { code: 'flat', label: '持平（重点词数）', color: '#64748b' },
    ];
    const datasets = defs.map(function (def) {
      const raw = (moves[def.code] && moves[def.code].values) || [];
      return {
        label: def.label,
        data: raw.map(function (v) { return v === null || v === undefined ? null : Number(v); }),
        borderColor: def.color, backgroundColor: def.color, pointBackgroundColor: def.color,
        spanGaps: false, tension: 0.1, pointRadius: 3, pointHoverRadius: 5, borderWidth: 2, fill: false,
      };
    });
    const chart = new window.Chart(canvas.getContext('2d'), {
      type: 'line',
      data: { labels: x, datasets: datasets },
      options: {
        responsive: true, maintainAspectRatio: false, interaction: { mode: 'index', intersect: false },
        plugins: {
          legend: { position: 'top', labels: { boxWidth: 12, usePointStyle: true, font: { size: 11 } } },
          tooltip: {
            callbacks: {
              label: function (ctx) {
                if (ctx.raw === null || ctx.raw === undefined) return ctx.dataset.label + '：缺 SIF 快照（不连线）';
                return ctx.dataset.label + '：' + ctx.raw;
              },
            },
          },
        },
        scales: {
          x: { ticks: { maxRotation: 0, autoSkip: false, font: { size: 11 } }, grid: { color: '#eef2f7' } },
          y: {
            beginAtZero: true, ticks: { precision: 0, font: { size: 11 } }, grid: { color: '#eef2f7' },
            title: { display: true, text: '重点词数量（当日升降）', font: { size: 11 } },
          },
        },
      },
    });
    app.charts.push(chart);
  }

  // -------------------------------------------------------------------------
  // 关键词 360 与详情走势
  // -------------------------------------------------------------------------
  function setKwFilter(key, value) {
    app.keywords[key] = value;
    app.keywords.page = 1;
    saveFilters('keywords');
    handleRoute();
  }
  function resetKeywordFilters() {
    const f = app.keywords;
    f.q = ''; f.match_type = ''; f.tracked = ''; f.inservice = ''; f.rank_change = '';
    f.sort = ''; f.order = ''; f.page = 1; f.term = ''; f.view = 'product'; f.variant = '';
    saveFilters('keywords');
    handleRoute();
  }
  function keywordHasFilters(f, isKeyword) {
    return !!(f.q || (isKeyword && (f.match_type || f.tracked || f.inservice || f.rank_change)));
  }
  function buildKeywordFilters(scope, f, entity, isKeyword) {
    const entityTabs = h('div', { class: 'field' },
      h('label', null, '实体视图'),
      h('div', { class: 'field-row', role: 'tablist', 'aria-label': '实体视图切换' },
        [['keyword', '手动关键词'], ['auto', '自动广告'], ['targeting', '商品定向']].map(function (pair) {
          const active = entity === pair[0];
          return h('button', {
            type: 'button', role: 'tab', 'aria-selected': active ? 'true' : 'false',
            class: 'btn btn-sm ' + (active ? 'btn-primary' : 'btn-default'),
            onclick: function () {
              if (active) return;
              const k = app.keywords;
              k.entity = pair[0]; k.term = ''; k.page = 1; k.rank_change = ''; k.tracked = ''; k.inservice = '';
              k.sort = ''; k.order = ''; k.view = 'product'; k.variant = '';
              saveFilters('keywords');
              handleRoute();
            },
          }, pair[1]);
        })));

    const searchForm = h('form', { class: 'field grow', onsubmit: function (e) {
      e.preventDefault();
      const input = document.getElementById('kwSearch');
      app.keywords.q = input ? input.value.trim() : '';
      app.keywords.page = 1;
      saveFilters('keywords');
      handleRoute();
    } },
      h('label', { for: 'kwSearch' }, '搜索（关键词 / 展示标签）'),
      h('div', { class: 'field-row' },
        h('input', { type: 'search', id: 'kwSearch', value: f.q, placeholder: '输入关键词或展示标签，回车搜索', 'aria-label': '搜索关键词或展示标签', style: { minWidth: '210px' } }),
        h('button', { type: 'submit', class: 'btn btn-primary' }, '搜索'),
        h('button', { type: 'button', class: 'btn', onclick: resetKeywordFilters }, '重置')));

    const dateField = field('本期日（day）', h('div', { class: 'field-row' },
      dateInput({ id: 'kwDay', 'aria-label': '本期日', title: '留空则取后端最近数据日' }, f.day, function (v) { setKwFilter('day', v); }),
      h('button', { type: 'button', class: 'btn btn-sm', title: '清除日期，使用最近数据日', onclick: function () { setKwFilter('day', ''); } }, '最近')));

    const winField = field('广告窗口', selectEl({ id: 'kwWindow', 'aria-label': '广告窗口天数' },
      [1, 7, 30].map(function (n) { return { value: String(n), label: windowLabel(n) }; }), f.window_days || '1', function (v) { setKwFilter('window_days', v); }));

    const compareField = isKeyword ? field('对比日（可选）', h('div', { class: 'field-row' },
      dateInput({ id: 'kwCompareDay', 'aria-label': '对比日' }, f.compare_day, function (v) { setKwFilter('compare_day', v); }),
      h('button', { type: 'button', class: 'btn btn-sm', title: '清除对比日（后端默认取上一可用 SIF 采样日）', onclick: function () { setKwFilter('compare_day', ''); } }, '自动'))) : null;

    const matchOpts = [{ value: '', label: '全部' }];
    for (const m of ['精准', '词组', '广泛']) matchOpts.push({ value: m, label: m });
    if (f.match_type && matchOpts.every(function (o) { return o.value !== f.match_type; })) matchOpts.push({ value: f.match_type, label: f.match_type });

    const filters = [entityTabs, searchForm, dateField, winField, compareField];
    if (isKeyword) {
      filters.push(field('匹配类型', selectEl({ 'aria-label': '匹配类型' }, matchOpts, f.match_type, function (v) { setKwFilter('match_type', v); })));
      filters.push(field('重点词', selectEl({ 'aria-label': '重点词筛选' }, [{ value: '', label: '全部' }, { value: 'true', label: '仅重点词' }, { value: 'false', label: '非重点词' }], f.tracked, function (v) { setKwFilter('tracked', v); })));
      filters.push(field('在投状态', selectEl({ 'aria-label': '在投状态筛选' }, [{ value: '', label: '全部' }, { value: 'active', label: '在投' }, { value: 'inactive', label: '不在投' }], f.inservice, function (v) { setKwFilter('inservice', v); })));
      const rcOpts = [{ value: '', label: '全部' }].concat(CHANGE_STATUSES.map(function (c) { return { value: c, label: RANK_CHANGE_LABELS[c] }; }));
      filters.push(field('排名变化', selectEl({ 'aria-label': '排名变化筛选' }, rcOpts, f.rank_change, function (v) { setKwFilter('rank_change', v); })));
    }
    const sortOpts = [{ value: '', label: '默认（花费降序）' }];
    if (isKeyword) {
      sortOpts.push({ value: 'term', label: '关键词' });
      sortOpts.push({ value: 'position', label: '本期自然位' });
      sortOpts.push({ value: 'change', label: '排名变化值' });
      sortOpts.push({ value: 'seven_day_avg', label: '7 天自然位均值' });
      sortOpts.push({ value: 'tracked', label: '重点词' });
      sortOpts.push({ value: 'inservice', label: '在投状态' });
    } else {
      sortOpts.push({ value: 'term', label: '定向/表达式' });
    }
    for (const spec of METRIC_SPECS) sortOpts.push({ value: spec.key, label: spec.label });
    if (f.sort && sortOpts.every(function (o) { return o.value !== f.sort; })) sortOpts.push({ value: f.sort, label: f.sort });
    filters.push(field('排序', selectEl({ 'aria-label': '排序字段' }, sortOpts, f.sort, function (v) { setKwFilter('sort', v); })));
    filters.push(field('次序', selectEl({ 'aria-label': '排序方向' }, [{ value: '', label: '默认' }, { value: 'asc', label: '升序' }, { value: 'desc', label: '降序' }], f.order, function (v) { setKwFilter('order', v); })));
    filters.push(field('每页', selectEl({ 'aria-label': '每页条数' }, [20, 50, 100, 200].map(function (n) { return { value: String(n), label: n + ' 条' }; }), String(f.page_size || 20), function (v) { app.keywords.page_size = parseInt(v, 10) || 20; setKwFilter('page_size', String(app.keywords.page_size)); })));

    return h('div', { class: 'panel' },
      h('div', { class: 'filters' }, filters),
      h('div', { class: 'panel-sub', style: { marginTop: '8px' } }, '筛选、排序、分页均由后端接口执行（不在前端全量过滤）。关键词 360 展示广告指标、自然位、7 天统计、重点标记、每日在投状态与价值层级；自然位默认产品级（子体最优汇总，非父体排名）。'));
  }

  function kwSortBy(key) {
    const f = app.keywords;
    if (f.sort === key) f.order = f.order === 'asc' ? 'desc' : 'asc';
    else { f.sort = key; f.order = (key === 'term' || key === 'label') ? 'asc' : 'desc'; }
    f.page = 1;
    saveFilters('keywords');
    handleRoute();
  }
  function thSort(label, key, sort, order, onSort, isNum) {
    const active = sort === key;
    const aria = active ? (order === 'asc' ? 'ascending' : 'descending') : 'none';
    const arrow = active ? (order === 'asc' ? '▲' : '▼') : '↕';
    return h('th', { class: isNum ? 'num' : '', scope: 'col', 'aria-sort': aria },
      h('button', { type: 'button', class: 'th-sort', 'aria-sort': aria, title: '点击按「' + label + '」排序', onclick: function () { onSort(key); } },
        label, h('span', { class: 'sort-arrow', 'aria-hidden': 'true' }, arrow)));
  }
  function openKeywordDetail(term) {
    const f = app.keywords;
    f.term = term; f.view = 'product'; f.variant = '';
    saveFilters('keywords');
    handleRoute();
  }
  function closeKeywordDetail() {
    const f = app.keywords;
    f.term = ''; f.view = 'product'; f.variant = '';
    saveFilters('keywords');
    handleRoute();
  }
  function toggleTrackedQuick(term, label, tracked, enabled) {
    const payload = {
      scope_id: app.scopeId, term: term, label: label || term, tag: '重点', enabled: enabled,
      note: (tracked && tracked.note) || '', since_day: (tracked && tracked.since_day) || null, until_day: (tracked && tracked.until_day) || null,
    };
    return api('/tracked', { method: 'PUT', json: payload }).then(function () {
      toast(enabled ? '已加入/启用重点词：' + term : '已停用重点词：' + term, 'success');
      return reloadTrackedItems().then(function () { handleRoute(); });
    }).catch(function (err) {
      toast('重点词操作失败：' + errorText(err), 'error');
      throw err;
    });
  }
  async function reloadTrackedItems() {
    if (!app.scopeId) { app.trackedItems = []; return; }
    try {
      const data = await api('/tracked', { query: { scope_id: app.scopeId, include_disabled: 'true' } });
      app.trackedItems = data.items || [];
      app.trackedError = null;
    } catch (err) {
      app.trackedError = err;
    }
  }
  function openTrackedEditModal(options) {
    const opts = options || {};
    const term = opts.term || '';
    const isNew = !!opts.isNew;
    const entry = opts.entry || {};
    const content = h('form', { class: 'form-grid', onsubmit: function (e) { e.preventDefault(); } },
      field('关键词（term，必填）', h('input', { type: 'text', id: 'trkTerm', value: term, disabled: !isNew, placeholder: '输入关键词', 'aria-label': '关键词' })),
      field('展示标签（可选）', h('input', { type: 'text', id: 'trkLabel', value: entry.label || term, placeholder: '原词展示标签', 'aria-label': '展示标签' })),
      field('启停', h('label', { class: 'field-inline' }, h('input', { type: 'checkbox', id: 'trkEnabled', checked: entry.enabled === undefined ? true : !!entry.enabled }), '启用')),
      field('生效开始（可选）', h('input', { type: 'date', id: 'trkSince', value: entry.since_day || '', 'aria-label': '生效开始日期' })),
      field('生效结束（可选）', h('input', { type: 'date', id: 'trkUntil', value: entry.until_day || '', 'aria-label': '生效结束日期' })),
      h('div', { class: 'field', style: { flexBasis: '100%' } }, h('label', null, '备注（可选，≤500 字）'), h('textarea', { id: 'trkNote', rows: '2', placeholder: '备注说明', 'aria-label': '备注' }, entry.note || '')),
      h('div', { class: 'panel-sub', style: { flexBasis: '100%' } }, '按 (产品范围, 归一化关键词, 标签) 保存；人工重点词标签不会覆盖/改变自动在投状态。')
    );
    openModal({
      title: isNew ? '新增重点词' : '编辑重点词：' + term,
      content: content,
      actions: [
        { label: '取消', onClick: function (ctx) { ctx.close(); } },
        {
          label: '保存', primary: true,
          onClick: async function (ctx) {
            const termVal = (document.getElementById('trkTerm').value || '').trim();
            if (!termVal) { ctx.showError(makeUiError('TERM_REQUIRED', '关键词不能为空。', '请填写关键词后再保存。')); return false; }
            const payload = {
              scope_id: app.scopeId, term: termVal,
              label: (document.getElementById('trkLabel').value || '').trim() || termVal,
              tag: '重点',
              enabled: !!document.getElementById('trkEnabled').checked,
              note: document.getElementById('trkNote').value || '',
              since_day: document.getElementById('trkSince').value || null,
              until_day: document.getElementById('trkUntil').value || null,
            };
            try {
              await api('/tracked', { method: 'PUT', json: payload });
              ctx.close();
              toast('已保存重点词：' + termVal, 'success');
              await reloadTrackedItems();
              if (opts.onSaved) opts.onSaved();
              handleRoute();
            } catch (err) { ctx.showError(err); return false; }
          },
        },
      ],
    });
  }
  function buildKeywordDetailPanel(detail, f) {
    const rank = detail.ranks || {};
    const ads = detail.ads || {};
    const ins = detail.inservice || {};
    const tracked = detail.tracked || {};
    const seven = rank.seven_day;
    const variants = rank.variants || [];
    const viewText = (rank.view === 'variant') ? ('子体口径：' + (rank.variant || '—') + '（仅该子体名次）') : '产品级（子体最优汇总，非父体排名）';
    const variantOptions = [{ value: 'product', label: '产品级（默认，子体最优汇总）' }].concat(variants.map(function (v) {
      return { value: 'variant|' + v.variant, label: (v.label || v.variant || '子体') + '（' + (v.variant || '—') + '）' };
    }));
    const currentVariantValue = rank.view === 'variant' ? ('variant|' + (rank.variant || '')) : 'product';
    const variantControl = field('自然位口径 / 子体切换', selectEl({ id: 'kwVariantView', 'aria-label': '自然位口径与子体切换' }, variantOptions, currentVariantValue, function (val) {
      if (val === 'product') { f.view = 'product'; f.variant = ''; }
      else { f.view = 'variant'; f.variant = val.slice('variant|'.length); }
      saveFilters('keywords');
      handleRoute();
    }));

    const metricOpts = METRIC_SPECS.map(function (spec) { return { value: spec.key, label: spec.label }; });
    const metricSelect = selectEl({ id: 'kwDetailMetric', 'aria-label': '广告趋势指标' }, metricOpts, app.detailChartMetric, function (v) {
      app.detailChartMetric = v;
      lsSet('ui.detailChartMetric', v);
      initDetailChart(app.lastDetailData);
    });

    const insPanel = h('div', { class: 'subpanel' },
      h('h4', null, '每日在投状态（当前日）'),
      h('div', null, inserviceEl(ins), ins && ins.day ? h('span', { class: 'sub' }, ' 判定日：' + ins.day) : null),
      (ins.campaigns && ins.campaigns.length) ? h('div', { class: 'sub', style: { marginTop: '4px' } }, '参与判定广告活动：' + ins.campaigns.map(function (c) { return (c.campaign_id || '') + (c.campaign_name ? ' ' + c.campaign_name : ''); }).join('、')) : null,
      (ins.history && ins.history.length) ? h('div', { class: 'history-grid', style: { marginTop: '6px' } }, ins.history.map(function (item) {
        return h('div', { class: 'history-item' }, h('div', { class: 'h-day' }, item.day), inserviceEl(item));
      })) : null,
      h('div', { class: 'sub', style: { marginTop: '4px' } }, '只按当天单日广告报表关键词行判定；多日窗口不参与单日推断；人工重点词标签不覆盖自动状态。当天无广告报表与词未出现显示为不同原因。'));

    const trackedInfo = h('div', { class: 'subpanel' },
      h('h4', null, '重点词与备注'),
      tracked.is_tracked ? h('div', { class: 'kv-grid' },
        kv('是否重点词', tracked.enabled ? '是（已启用）' : '是（已停用）'),
        kv('标签', (tracked.tags || []).join('、') || '—'),
        kv('备注', tracked.note || '—'),
        kv('生效期', (tracked.since_day || '不限') + ' ~ ' + (tracked.until_day || '不限')))
        : h('div', { class: 'sub' }, '该关键词尚未标记为重点词。'),
      h('div', { class: 'inline-actions' },
        h('button', { type: 'button', class: 'btn btn-sm', onclick: function () {
          const entry = app.trackedItems.find(function (it) { return it.term === detail.term; }) || { term: detail.term, label: detail.label, enabled: tracked.enabled !== false, note: tracked.note || '', since_day: tracked.since_day, until_day: tracked.until_day };
          openTrackedEditModal({ term: detail.term, label: detail.label, entry: entry, isNew: !tracked.is_tracked });
        } }, tracked.is_tracked ? '编辑重点词' : '加入重点词'),
        tracked.is_tracked ? h('button', { type: 'button', class: 'btn btn-sm', onclick: function () { toggleTrackedQuick(detail.term, detail.label, tracked, !tracked.enabled).catch(function () {}); } }, tracked.enabled ? '停用重点词' : '启用重点词') : null),
      h('div', { class: 'sub', style: { marginTop: '4px' } }, '重点词维护与自然位追踪页共用同一张表；操作后立即刷新并保持两边同步。'));

    const sevenInfo = h('div', { class: 'subpanel' },
      h('h4', null, '7 天统计（自然位）'),
      seven ? h('div', { class: 'kv-grid' },
        kv('最优名次', seven.best === null || seven.best === undefined ? '—' : '第 ' + seven.best + ' 名'),
        kv('最差名次', seven.worst === null || seven.worst === undefined ? '—' : '第 ' + seven.worst + ' 名'),
        kv('首尾变化', seven.change === null || seven.change === undefined ? '—' : ((seven.change > 0 ? '+' : '') + seven.change)),
        kv('平均名次', seven.avg === null || seven.avg === undefined ? '—' : Number(seven.avg).toFixed(1)),
        kv('有位天数 / 采集天数 / 缺失天数', seven.ranked_days + ' / ' + seven.collected_days + ' / ' + seven.missing_days + ' 天'),
        kv('窗口', (seven.start_day || '—') + ' ~ ' + (seven.end_day || '—') + '（' + (seven.window_days || 7) + ' 天）'),
        seven.na_reason ? kv('说明', naReasonText(seven.na_reason)) : null) : h('div', { class: 'sub' }, '无 7 天统计'),
      h('div', { class: 'sub', style: { marginTop: '4px' } }, '缺数据不补零，平均只算有效名次；窗口无采集或全无名次显示「—」与原因，不伪造变化。'));

    const variantsPanel = h('div', { class: 'subpanel' },
      h('h4', null, '子体名次（当前日 / 可切换口径）'),
      variants.length ? h('table', { class: 'mini-table' },
        h('thead', null, h('tr', null, h('th', null, '子体/ASIN'), h('th', null, '展示标签'), h('th', null, '名次/状态'))),
        h('tbody', null, variants.map(function (v) {
          return h('tr', null,
            h('td', { class: 'mono' }, v.variant || '(产品级行)'),
            h('td', null, v.label || '—'),
            h('td', null, rankPositionEl(v.position, v.status, null)));
        }))) : h('div', { class: 'sub' }, '当前日无子体行。'),
      h('div', { class: 'sub', style: { marginTop: '4px' } }, '切换子体后，走势图与 7 天统计按所选子体口径重新查询；产品级不是父体排名。'));

    // 广告明细表
    const breakdown = ads.breakdown || [];
    const breakdownTable = h('div', { class: 'subpanel' },
      h('h4', null, '广告明细（窗口 ' + ((ads.window && ads.window.label) || '—') + '：' + ((ads.window && ads.window.start_day) || '—') + ' ~ ' + ((ads.window && ads.window.end_day) || '—') + '，' + ((ads.window && ads.window.days) || '—') + ' 天）'),
      breakdown.length ? h('div', { class: 'table-wrap', style: { maxHeight: '42vh' } },
        h('table', { class: 'data' },
          h('thead', null, h('tr', null,
            h('th', null, '广告活动'), h('th', null, '广告组'), h('th', null, '关键词/目标'), h('th', null, '匹配方式'), h('th', null, '状态'), h('th', { class: 'num' }, '竞价'),
            METRIC_SPECS.map(function (spec) { return h('th', { class: 'num' }, spec.label); }))),
          h('tbody', null, breakdown.map(function (row) {
            return h('tr', null,
              h('td', null, h('div', null, row.campaign_name || '—'), h('div', { class: 'term-key' }, row.campaign_id || '—')),
              h('td', null, h('div', null, row.group_name || '—'), h('div', { class: 'term-key' }, row.group_id || '—')),
              h('td', null, h('div', null, row.target_name || row.raw_term || '—'), h('div', { class: 'term-key' }, row.target_id || '—')),
              h('td', null, row.match_type || '—'),
              h('td', null, row.state || '—'),
              h('td', { class: 'num' }, fmtMoneyMicro(row.bid_u)),
              METRIC_SPECS.map(function (spec) { return h('td', { class: 'num' }, metricEl(row.metrics ? row.metrics[spec.key] : null, spec.kind)); }));
          })))) : h('div', { class: 'sub' }, '该窗口暂无该词的广告明细（无广告快照或该词没有广告行）。'),
      (detail.warnings && detail.warnings.length) ? h('div', { style: { marginTop: '8px' } }, detail.warnings.map(function (w) { return alertEl('warn', w.message || '提示', [w.code || '', w.hint || ''].filter(Boolean).join(' · ')); })) : null);

    // 每日状态表
    const adsDays = ads.by_day || [];
    const rankDays = rank.by_day || [];
    const dayRows = adsDays.map(function (ad, i) {
      const rk = rankDays[i] || {};
      const adMetric = ad.has_snapshot === false
        ? h('span', { class: 'na tip', title: '当天无单日广告快照（缺数据）', 'data-tip': '当天无单日广告快照', tabindex: '0' }, '— 无快照')
        : h('span', null, '点击 ' + metricEl(ad.metrics && ad.metrics.clicks, 'int') + ' · 花费 ' + metricEl(ad.metrics && ad.metrics.spend_u, 'money'));
      const rkExplain = {
        ranked: '有有效名次',
        not_indexed: '来源明示未收录（本期无有效名次，不等同于掉榜）',
        no_daily_sif: '当天无 SIF 采集（缺数据，断点不连线；不等于未收录）',
        no_data: '当天 SIF 无该词',
        blank: '空白（无有效名次）', dash: '短横线（无有效名次）', zero: '0（无有效名次）', invalid: '无法解析（无有效名次）',
      }[rk.status] || rk.status || '—';
      return h('tr', null,
        h('td', { class: 'mono nowrap' }, ad.day || rk.day || '—'),
        h('td', null, ad.has_snapshot === false ? '无' : '有', ad.is_single_day === false ? '（非单日）' : '（单日）'),
        h('td', null, adMetric),
        h('td', null, rankPositionEl(rk.position, rk.status, null), rk.detail ? h('div', { class: 'term-key' }, rk.detail) : null),
        h('td', { class: 'wrap' }, rkExplain));
    });
    const dayStatusTable = h('div', { class: 'subpanel' },
      h('h4', null, '近 7 自然日逐日状态（单日快照口径）'),
      h('div', { class: 'table-wrap', style: { maxHeight: '36vh' } },
        h('table', { class: 'data' },
          h('thead', null, h('tr', null, h('th', null, '日期'), h('th', null, '广告快照'), h('th', null, '单日广告指标'), h('th', null, '自然位名次/状态'), h('th', null, '说明'))),
          h('tbody', null, dayRows))),
      h('div', { class: 'sub', style: { marginTop: '4px' } }, 'no_daily_sif（当天无采集）与 not_indexed（来源明示未收录）显示不同文案与原因；缺数据点断开不连线。'));

    const ruleEnabled = !!detail.rules_enabled;
    const ruleHits = detail.rule_hits || [];
    const rulesetMeta = detail.ruleset || null;
    const ruleHitsPanel = ruleHitsBlock(ruleHits, ruleEnabled, rulesetMeta, '该关键词在当前启用规则集下未命中规则。');
    const chartBlock = h('div', { class: 'subpanel detail-block' },
      h('div', { class: 'panel-title-row' },
        h('div', null, h('h4', { style: { margin: 0 } }, '广告指标与自然位名次走势'),
          h('div', { class: 'panel-sub' }, '排名轴反向：自然位名次越好越靠上；缺数据点留空不连线。趋势为近 7 自然日单日快照；上方明细/指标卡为当前筛选窗口（' + ((ads.window && ads.window.label) || '—') + '），不把多日窗口画成单日。')),
        h('div', { class: 'chart-toolbar' }, h('label', { class: 'field-inline' }, '广告趋势指标', metricSelect), (ads.window && Number(ads.window.days) > 1 ? h('span', { class: 'badge badge-warn' }, '窗口：' + ads.window.days + ' 日') : h('span', { class: 'badge badge-accent' }, '窗口：单日')))),
      h('div', { class: 'chart-box' }, h('canvas', { id: 'kwDetailChart', role: 'img', 'aria-label': '广告指标与自然位名次走势图：排名轴反向，缺数据断点不连线' })),
      h('div', { class: 'chart-caption' }, '左轴：所选广告指标（单日快照，缺广告快照留空）；右轴：自然位名次（反向，1 名在顶部；当天无 SIF 采集/未收录/无该词留空断开）。'));

    return h('div', { class: 'detail-panel', id: 'kwDetail' },
      h('div', { class: 'detail-head' },
        h('div', null,
          h('div', { class: 'detail-title' }, (detail.label || detail.term), ' ', trackedLabelEl(tracked)),
          h('div', { class: 'term-key' }, '归一化关键词：' + detail.term)),
        h('div', { class: 'field-row' },
          h('button', { type: 'button', class: 'btn btn-sm', onclick: function () {
            const entry = app.trackedItems.find(function (it) { return it.term === detail.term; }) || { term: detail.term, label: detail.label, enabled: tracked.enabled !== false, note: tracked.note || '', since_day: tracked.since_day, until_day: tracked.until_day };
            openTrackedEditModal({ term: detail.term, label: detail.label, entry: entry, isNew: !tracked.is_tracked });
          } }, tracked.is_tracked ? '编辑重点词' : '加入重点词'),
          tracked.is_tracked ? h('button', { type: 'button', class: 'btn btn-sm', onclick: function () { toggleTrackedQuick(detail.term, detail.label, tracked, !tracked.enabled).catch(function () {}); } }, tracked.enabled ? '停用重点词' : '启用重点词') : null,
          h('button', { type: 'button', class: 'btn btn-sm', onclick: closeKeywordDetail }, '关闭详情'))),
      h('div', { class: 'detail-meta' },
        h('span', null, '本期日：' + (detail.day || '—')),
        h('span', null, '对比日：' + (detail.compare_day || '—')),
        h('span', null, '广告窗口：' + ((ads.window && ads.window.label) || '—') + '（' + ((ads.window && ads.window.start_day) || '—') + ' ~ ' + ((ads.window && ads.window.end_day) || '—') + '）'),
        h('span', null, '自然位口径：' + viewText),
        h('span', null, '7 天窗口：' + (seven ? ((seven.start_day || '—') + ' ~ ' + (seven.end_day || '—') + '（' + (seven.window_days || 7) + ' 天）') : '—')),
        h('span', null, '规则命中：' + ruleMetaSummary(ruleEnabled, rulesetMeta))),
      (ruleEnabled ? alertEl('info', '规则命中已启用：' + ruleMetaSummary(true, rulesetMeta) + '；自然位观察仅作提示，不进入广告上传表。', '', null) : null),
      h('div', { class: 'inline-actions', style: { marginBottom: '8px' } }, variantControl, h('span', { class: 'badge badge-accent' }, rank.view === 'variant' ? '当前口径：子体' : '当前口径：产品级')),
      chartBlock,
      h('div', { class: 'detail-cols', style: { marginTop: '12px' } },
        h('div', null, ruleHitsPanel, insPanel, sevenInfo, trackedInfo, variantsPanel),
        dayStatusTable),
      h('div', { class: 'detail-block' }, breakdownTable),
      h('div', { class: 'sub', style: { marginTop: '8px' } }, '首次仅作相关观察：广告与自然位联动不将排名变化确定性归因为某次广告操作；无启用规则集时不显示规则命中（不伪造）。'));
  }
  function initDetailChart(detail) {
    if (!detail) return;
    destroyCharts();
    const canvas = document.getElementById('kwDetailChart');
    if (!canvas) return;
    if (!window.Chart) {
      const box = canvas.parentElement;
      if (box) box.replaceChildren(alertEl('warn', '图表库未加载（应为本地 /static/chart.umd.min.js）；逐日状态表仍可用。'));
      return;
    }
    const adsDays = (detail.ads && detail.ads.by_day) || [];
    const rankDays = (detail.ranks && detail.ranks.by_day) || [];
    const labels = adsDays.length ? adsDays.map(function (d) { return d.day; }) : rankDays.map(function (d) { return d.day; });
    const spec = METRIC_SPEC_BY_KEY[app.detailChartMetric] || METRIC_SPEC_BY_KEY.clicks;
    const currency = (detail.ads && detail.ads.window && detail.ads.window.currency) || currentCurrency();
    const adsValues = adsDays.map(function (d) {
      if (d.has_snapshot === false) return null;
      const m = d.metrics && d.metrics[spec.key];
      return m ? convertMetricForChart(spec.kind, m.value) : null;
    });
    const rankValues = rankDays.map(function (d) {
      return (d.status === 'ranked' && d.position !== null && d.position !== undefined) ? d.position : null;
    });
    const rankStatus = rankDays.map(function (d) { return d.status; });
    const rankDetail = rankDays.map(function (d) { return d.detail || ''; });
    const nums = rankValues.filter(function (v) { return v !== null && v !== undefined; }).map(Number);
    const yRankMax = nums.length ? Math.max(10, Math.ceil(Math.max.apply(null, nums) * 1.15)) : 100;
    const datasets = [
      {
        label: '自然位名次（右轴反向，越上越好）', data: rankValues, yAxisID: 'yRank',
        borderColor: '#d97706', backgroundColor: 'rgba(217,119,6,.12)', pointBackgroundColor: '#d97706',
        spanGaps: false, tension: 0.1, pointRadius: 4, pointHoverRadius: 6, borderWidth: 2, fill: false, order: 1,
      },
      {
        label: spec.label + '（左轴，单日）' + (spec.kind === 'money' && currency ? '（' + currency + '）' : ''), data: adsValues, yAxisID: 'yAds',
        borderColor: '#2563eb', backgroundColor: 'rgba(37,99,235,.08)', pointBackgroundColor: '#2563eb',
        spanGaps: false, tension: 0.15, pointRadius: 3, pointHoverRadius: 6, borderWidth: 2, fill: false, order: 2,
      },
    ];
    const chart = new window.Chart(canvas.getContext('2d'), {
      type: 'line',
      data: { labels: labels, datasets: datasets },
      options: {
        responsive: true, maintainAspectRatio: false, interaction: { mode: 'index', intersect: false },
        plugins: {
          legend: { position: 'top', labels: { boxWidth: 12, usePointStyle: true, font: { size: 11 } } },
          tooltip: {
            callbacks: {
              title: function (items) { return items.length ? items[0].label : ''; },
              label: function (ctx) {
                if (ctx.dataset.yAxisID === 'yRank') {
                  const st = rankStatus[ctx.dataIndex] || '';
                  if (ctx.raw === null || ctx.raw === undefined) return '自然位：' + (RANK_STATUS_LABELS[st] || st || '无数据') + '（缺数据，不连线）';
                  return '自然位：第 ' + ctx.raw + ' 名' + (rankDetail[ctx.dataIndex] ? '（' + rankDetail[ctx.dataIndex] + '）' : '');
                }
                const dayRow = adsDays[ctx.dataIndex];
                if (ctx.raw === null || ctx.raw === undefined) {
                  return spec.label + '：' + (dayRow && dayRow.has_snapshot === false ? '当天无广告快照（缺数据，不连线）' : '无数据（缺数据，不连线）');
                }
                return spec.label + '：' + formatChartValue(spec.kind, ctx.raw, currency);
              },
            },
          },
        },
        scales: {
          x: { ticks: { maxRotation: 0, autoSkip: false, font: { size: 11 } }, grid: { color: '#eef2f7' } },
          yAds: {
            position: 'left', beginAtZero: true,
            ticks: { callback: function (v) { return formatAxis(spec.kind, v, currency); }, font: { size: 11 } },
            grid: { color: '#eef2f7' },
            title: { display: true, text: spec.label, font: { size: 11 } },
          },
          yRank: {
            position: 'right', reverse: true, min: 1, suggestedMax: yRankMax,
            ticks: { precision: 0, callback: function (v) { return '第' + v + '名'; }, font: { size: 11 } },
            grid: { drawOnChartArea: false },
            title: { display: true, text: '自然位名次（反向：越上越好）', font: { size: 11 } },
          },
        },
      },
    });
    app.charts.push(chart);
  }

  async function renderKeywords(view, seq) {
    const scope = app.scope;
    if (!scope) {
      mount(view, pageHead('关键词 360', '广告指标 + 自然位 + 7 天统计 + 重点/在投状态。'), emptyNoProduct());
      return;
    }
    const f = app.keywords;
    const entity = ['keyword', 'auto', 'targeting'].indexOf(f.entity) >= 0 ? f.entity : 'keyword';
    const isKeyword = entity === 'keyword';
    const filtersEl = buildKeywordFilters(scope, f, entity, isKeyword);
    const headActions = btnLink('导入 / 数据中心', '#/data');
    const dayParam = f.day || scope.latest_ad_day || scope.latest_sif_day || '';
    const params = {
      scope_id: scope.scope_id, entity: entity,
      window_days: f.window_days || '1',
      page: String(f.page || 1), page_size: String(f.page_size || 20),
    };
    if (dayParam) params.day = dayParam;
    if (isKeyword && f.compare_day) params.compare_day = f.compare_day;
    if (f.q) params.q = f.q;
    if (isKeyword && f.match_type) params.match_type = f.match_type;
    if (f.sort) params.sort = f.sort;
    if (f.order) params.order = f.order;
    if (isKeyword) {
      if (f.tracked) params.tracked = f.tracked;
      if (f.inservice) params.inservice = f.inservice;
      if (f.rank_change) params.rank_change = f.rank_change;
    }
    let data = null;
    let err = null;
    try { data = await api('/keywords', { query: params }); } catch (e) { err = e; }
    if (seq !== app.renderSeq) return;
    if (err) {
      mount(view, pageHead('关键词 360', '当前产品：' + (scope.product || '—'), headActions), filtersEl, errorBox(err, handleRoute));
      return;
    }
    // 分页越界纠正
    if ((!data.rows || !data.rows.length) && data.total > 0 && data.page > 1) {
      const last = Math.max(1, Math.ceil(data.total / (data.page_size || 20)));
      app.keywords.page = last;
      saveFilters('keywords');
      handleRoute();
      return;
    }
    const meta = data.meta || {};
    const w = meta.window || {};
    const context = contextLine([
      h('span', null, h('strong', null, '产品'), '：' + (scope.product || '—') + '（' + (scope.store || '—') + ' / ' + (scope.market || '—') + (scope.currency ? ' · ' + scope.currency : '') + '）'),
      h('span', null, h('strong', null, '本期日'), '：' + (meta.day || '—')),
      h('span', null, h('strong', null, '广告窗口'), '：' + (w.label || windowLabel(w.days)) + '（' + (w.start_day || '—') + ' ~ ' + (w.end_day || '—') + '，' + (w.days === null || w.days === undefined ? '—' : w.days) + ' 天）'),
      isKeyword ? h('span', null, h('strong', null, '对比日'), '：' + (meta.compare_day || '未选择/无上一采样日')) : null,
      h('span', null, h('strong', null, '实体视图'), '：' + ({ keyword: '手动关键词', auto: '自动广告', targeting: '商品定向' }[entity] || entity)),
      h('span', null, h('strong', null, '规则命中'), '：' + ruleMetaSummary(!!meta.rules_enabled, meta.ruleset)),
    ]);
    const warningNodes = (meta.warnings || []).map(function (x) { return alertEl('warn', x.message || '提示', [x.code || '', x.hint || ''].filter(Boolean).join(' · ')); });
    if (meta.rules_enabled) {
      warningNodes.push(alertEl('info', '规则命中已启用：' + ruleMetaSummary(true, meta.ruleset) + '；观察类规则仅作提示（仅观察，不进入广告上传表）。', '无启用规则集时不显示命中（不会显示假命中）。'));
    }
    if (!isKeyword) {
      warningNodes.push(alertEl('info', '自动广告 / 商品定向为独立汇总视图：不与同名词手动关键词合并归因，不展示自然位、重点词与在投状态列。'));
    }

    let detail = null;
    let detailErr = null;
    if (isKeyword && f.term) {
      const dParams = { scope_id: scope.scope_id, term: f.term, day: meta.day || dayParam, window_days: f.window_days || '1' };
      if (f.compare_day) dParams.compare_day = f.compare_day;
      const viewMode = f.view === 'variant' ? 'variant' : 'product';
      dParams.view = viewMode;
      if (viewMode === 'variant') {
        if (!f.variant) detailErr = makeUiError('VARIANT_REQUIRED', '按子体查看需要先选择子体/ASIN。', '请在下方口径下拉中选择具体子体后再查看走势。');
        else dParams.variant = f.variant;
      }
      if (!detailErr && seq === app.renderSeq) {
        try { detail = await api('/keywords/detail', { query: dParams }); } catch (e) { detailErr = e; }
        if (seq !== app.renderSeq) return;
      }
    }
    app.lastDetailData = detail;

    let detailNode = null;
    if (f.term) {
      if (detail) detailNode = buildKeywordDetailPanel(detail, f);
      else {
        detailNode = h('div', { class: 'detail-panel', id: 'kwDetail' },
          h('div', { class: 'detail-head' },
            h('div', { class: 'detail-title' }, '关键词详情：' + f.term),
            h('div', { class: 'field-row' }, h('button', { type: 'button', class: 'btn btn-sm', onclick: closeKeywordDetail }, '关闭详情'))),
          errorBox(detailErr, function () { handleRoute(); }));
      }
    }

    // 表格
    const rows = data.rows || [];
    const sort = data.sort || f.sort || '';
    const order = data.order || f.order || '';
    const theadCells = [];
    if (isKeyword) {
      theadCells.push(thSort('关键词', 'term', sort, order, kwSortBy, false));
      theadCells.push(h('th', { scope: 'col' }, '匹配类型'));
      theadCells.push(h('th', { scope: 'col' }, '规则命中'));
    } else {
      theadCells.push(thSort('定向/表达式', 'term', sort, order, kwSortBy, false));
      theadCells.push(h('th', { scope: 'col' }, '定向类型'));
      theadCells.push(h('th', { scope: 'col' }, '匹配类型'));
      theadCells.push(h('th', { scope: 'col' }, '规则命中'));
    }
    for (const spec of METRIC_SPECS) theadCells.push(thSort(spec.label, spec.key, sort, order, kwSortBy, true));
    if (isKeyword) {
      theadCells.push(thSort('自然位·本期', 'position', sort, order, kwSortBy, false));
      theadCells.push(h('th', { scope: 'col' }, '自然位·对比'));
      theadCells.push(thSort('变化值', 'change', sort, order, kwSortBy, true));
      theadCells.push(h('th', { scope: 'col' }, '变化状态'));
      theadCells.push(thSort('7 天统计', 'seven_day_avg', sort, order, kwSortBy, false));
      theadCells.push(thSort('重点', 'tracked', sort, order, kwSortBy, false));
      theadCells.push(thSort('每日在投', 'inservice', sort, order, kwSortBy, false));
      theadCells.push(h('th', { scope: 'col' }, '价值层级'));
      theadCells.push(h('th', { scope: 'col' }, '操作'));
    } else {
      theadCells.push(h('th', { scope: 'col' }, '说明'));
    }
    const tbodyRows = rows.map(function (r) {
      const tr = h('tr', {
        class: (isKeyword ? 'clickable' : '') + (isKeyword && f.term === r.term ? ' selected' : ''),
        tabindex: isKeyword ? '0' : null,
        onclick: function (e) {
          if (!isKeyword) return;
          if (e.target && e.target.closest && e.target.closest('a,button,input,select,textarea')) return;
          openKeywordDetail(r.term);
        },
        onkeydown: function (e) {
          if (!isKeyword) return;
          if (e.key === 'Enter' && e.target === tr) openKeywordDetail(r.term);
        },
      });
      if (isKeyword) {
        tr.appendChild(h('td', { class: 'wrap' },
          h('button', { type: 'button', class: 'term-link', onclick: function (e) { e.stopPropagation(); openKeywordDetail(r.term); }, 'aria-label': '查看关键词 ' + (r.label || r.term) + ' 详情' }, r.label || r.term),
          (r.label && r.label !== r.term) ? h('div', { class: 'term-key' }, r.term) : null));
        tr.appendChild(h('td', null, badgesForMatchTypes(r.match_types)));
        tr.appendChild(h('td', { class: 'wrap' }, ruleHitsCell(r.rule_hits, !!meta.rules_enabled)));
      } else {
        tr.appendChild(h('td', { class: 'wrap' },
          h('div', { class: 'term-label' }, r.label || r.term),
          (r.label && r.label !== r.term) ? h('div', { class: 'term-key' }, r.term) : null));
        tr.appendChild(h('td', null, (r.target_kinds && r.target_kinds.length) ? h('span', { class: 'chips' }, r.target_kinds.map(function (k) { return h('span', { class: 'match-chip' }, k); })) : (r.target_kind || '—')));
        tr.appendChild(h('td', null, badgesForMatchTypes(r.match_types)));
        tr.appendChild(h('td', { class: 'wrap' }, ruleHitsCell(r.rule_hits, !!meta.rules_enabled)));
      }
      for (const spec of METRIC_SPECS) {
        tr.appendChild(h('td', { class: 'num' }, metricEl(r.ads ? r.ads[spec.key] : null, spec.kind)));
      }
      if (isKeyword) {
        const rank = r.rank || null;
        tr.appendChild(h('td', { class: 'nowrap' }, rank ? rankPositionEl(rank.position, rank.status, rank.no_data_reason, '产品级：子体最优汇总' + (rank.variant_count ? '（共 ' + rank.variant_count + ' 个子体）' : '') + '，非父体排名') : h('span', { class: 'na' }, '—')));
        let compareCell;
        if (!rank) compareCell = h('span', { class: 'na' }, '—');
        else if (rank.compare_position !== null && rank.compare_position !== undefined) compareCell = h('span', { class: 'rank-pos' }, '第 ' + rank.compare_position + ' 名');
        else {
          const derive = { missing_prev: '上期缺采集', new_indexed: '上期无有效名次', both_none: '两期均无有效名次', missing_cur: '本期缺采集' }[rank.change_status] || '上期无有效名次';
          compareCell = h('span', { class: 'rank-status st-' + (rank.change_status === 'missing_prev' ? 'missing' : 'none'), title: RANK_CHANGE_TITLES[rank.change_status] || '' }, derive);
        }
        tr.appendChild(h('td', { class: 'nowrap' }, compareCell));
        tr.appendChild(h('td', { class: 'num' }, rank ? changeValueEl(rank.change, rank.change_status) : '—'));
        tr.appendChild(h('td', null, rank ? changeStatusEl(rank.change_status) : h('span', { class: 'na' }, '—')));
        tr.appendChild(h('td', null, rank ? sevenDayEl(rank.seven_day) : h('span', { class: 'na' }, '—')));
        tr.appendChild(h('td', null, trackedLabelEl(r.tracked)));
        tr.appendChild(h('td', null, inserviceEl(r.inservice)));
        tr.appendChild(h('td', null, valueTierEl(r.value || (r.value_tier ? { tier: r.value_tier } : null))));
        tr.appendChild(h('td', null, h('button', { type: 'button', class: 'btn btn-sm', onclick: function (e) { e.stopPropagation(); openKeywordDetail(r.term); } }, '详情')));
      } else {
        tr.appendChild(h('td', { class: 'wrap sub' }, '自动/商品定向独立汇总，不联动自然位'));
      }
      return tr;
    });

    const colCount = theadCells.length;
    let emptyRow = null;
    if (!rows.length) {
      let emptyNode;
      if (keywordHasFilters(f, isKeyword)) {
        emptyNode = h('div', null, h('div', null, '没有符合当前筛选条件的关键词。'),
          h('div', { class: 'alert-actions' }, h('button', { type: 'button', class: 'btn btn-sm btn-primary', onclick: resetKeywordFilters }, '清空筛选条件')));
      } else if (!isKeyword) {
        emptyNode = h('div', null, '当前日期/窗口下没有自动广告或商品定向数据。');
      } else {
        emptyNode = h('div', null, '当前范围/日期下没有关键词数据。', h('div', { class: 'alert-actions' }, btnLink('导入广告报表 / SIF', '#/data')));
      }
      emptyRow = h('tr', null, h('td', { colspan: String(colCount), style: { padding: '18px', textAlign: 'center' } }, emptyNode));
    }

    const total = data.total || 0;
    const pageSize = data.page_size || f.page_size || 20;
    const totalPages = Math.max(1, Math.ceil(total / pageSize));
    const page = data.page || f.page || 1;
    const pager = h('div', { class: 'table-footer' },
      h('div', null, '共 ' + total + ' 条 · 第 ' + page + ' / ' + totalPages + ' 页 · 每页 ' + pageSize + ' 条 · 排序：' + ({ '': '默认（花费降序）', term: '关键词', position: '本期自然位', change: '排名变化', seven_day_avg: '7 天均值', tracked: '重点词', inservice: '在投状态' }[sort] || (METRIC_SPEC_BY_KEY[sort] ? METRIC_SPEC_BY_KEY[sort].label : sort)) + ' ' + (order === 'asc' ? '升序' : order === 'desc' ? '降序' : '默认')),
      h('div', { class: 'pager' },
        h('button', { type: 'button', class: 'btn btn-sm', disabled: page <= 1, onclick: function () { app.keywords.page = page - 1; saveFilters('keywords'); handleRoute(); } }, '上一页'),
        h('span', null, page + ' / ' + totalPages),
        h('button', { type: 'button', class: 'btn btn-sm', disabled: page >= totalPages, onclick: function () { app.keywords.page = page + 1; saveFilters('keywords'); handleRoute(); } }, '下一页')));

    const tablePanel = h('div', { class: 'panel' },
      h('div', { class: 'panel-title-row' },
        h('div', null, h('div', { class: 'panel-title' }, isKeyword ? '关键词列表' : (entity === 'auto' ? '自动广告列表' : '商品定向列表')),
          h('div', { class: 'panel-sub' }, '点击行或「详情」展开广告明细与广告/自然位同步走势（排名轴反向、缺数据断点不连线）。')),
        f.term ? h('span', { class: 'badge badge-accent' }, '已展开详情：' + f.term) : null),
      h('div', { class: 'table-wrap' },
        h('table', { class: 'data' },
          h('thead', null, h('tr', null, theadCells)),
          h('tbody', null, emptyRow || tbodyRows))),
      pager);

    mount(view, pageHead('关键词 360', '广告指标与自然位、7 天统计、重点标记、每日在投状态并列展示；同一关键词在多个广告活动时悬停提示「在多个广告活动中」。', headActions),
      filtersEl, context, warningNodes.length ? h('div', null, warningNodes) : null, detailNode, tablePanel);
    if (detail) initDetailChart(detail);
  }

  // -------------------------------------------------------------------------
  // 自然位追踪
  // -------------------------------------------------------------------------
  function setRankFilter(key, value) {
    app.ranks[key] = value;
    app.ranks.page = 1;
    saveFilters('ranks');
    handleRoute();
  }
  function resetRankFilters() {
    const f = app.ranks;
    f.q = ''; f.tracked = ''; f.inservice = ''; f.rank_change = ''; f.value_tier = '';
    f.sort = ''; f.order = ''; f.page = 1; f.compare_day = ''; f.view = 'product'; f.variant = '';
    f.aba_enabled = true; f.aba_max = '1000000';
    saveFilters('ranks');
    handleRoute();
  }
  function rankHasFilters(f) {
    return !!(f.q || f.tracked || f.inservice || f.rank_change || f.value_tier || (f.aba_enabled && f.aba_max !== '1000000'));
  }
  function rankQuickPrevCompare() {
    const f = app.ranks;
    const scope = app.scope;
    if (!scope) return;
    const daysAsc = sifDaysAsc(scope);
    const cur = app.ranksLastDay || f.day || scope.latest_sif_day || '';
    const idx = daysAsc.indexOf(cur);
    if (idx <= 0) { toast('没有更早的 SIF 采样日可选。', 'warn'); return; }
    f.compare_day = daysAsc[idx - 1];
    f.page = 1;
    saveFilters('ranks');
    handleRoute();
  }
  function rankSortBy(key) {
    const f = app.ranks;
    if (f.sort === key) f.order = f.order === 'asc' ? 'desc' : 'asc';
    else {
      f.sort = key;
      f.order = ['term', 'position', 'compare_position', 'change_status', 'aba_rank', 'sp_rank', 'value_tier'].indexOf(key) >= 0 ? 'asc' : 'desc';
    }
    f.page = 1;
    saveFilters('ranks');
    handleRoute();
  }
  function collectRankVariants(data, f) {
    const set = new Set();
    for (const row of (data && data.rows) || []) {
      for (const v of row.variants || []) { if (v && v.variant) set.add(v.variant); }
    }
    if (f && f.variant) set.add(f.variant);
    return Array.from(set).sort();
  }
  function buildRankFilters(scope, f, variantList) {
    const daysDesc = sifDaysAsc(scope).slice().reverse();
    const dayOpts = [{ value: '', label: '最近采样日（' + (scope.latest_sif_day || '—') + '）' }].concat(daysDesc.map(function (d) { return { value: d, label: d }; }));
    const compareOpts = [{ value: '', label: '自动（上一采样日）' }].concat(daysDesc.map(function (d) { return { value: d, label: d }; }));
    const viewSelect = selectEl({ id: 'rankView', 'aria-label': '自然位口径' },
      [{ value: 'product', label: '产品级（默认）' }, { value: 'variant', label: '子体' }], f.view === 'variant' ? 'variant' : 'product',
      function (v) { setRankFilter('view', v); });
    const variantInput = h('input', {
      type: 'text', id: 'rankVariant', list: 'rankVariantList', value: f.variant || '',
      placeholder: '子体/ASIN，如 B0VAR00001', 'aria-label': '子体/ASIN', disabled: f.view !== 'variant',
      title: f.view === 'variant' ? '输入或选择具体子体/ASIN；切换为子体口径后必填' : '仅在「子体」口径下可填',
    });
    variantInput.addEventListener('change', function (e) {
      f.variant = e.target.value.trim();
      f.page = 1;
      saveFilters('ranks');
      handleRoute();
    });
    const datalist = h('datalist', { id: 'rankVariantList' }, (variantList || []).map(function (v) { return h('option', { value: v }); }));
    const variantField = field('子体/ASIN（子体口径必填）', h('div', { class: 'field-row' }, variantInput, datalist));

    const searchForm = h('form', { class: 'field grow', onsubmit: function (e) {
      e.preventDefault();
      const input = document.getElementById('rankSearch');
      app.ranks.q = input ? input.value.trim() : '';
      app.ranks.page = 1;
      saveFilters('ranks');
      handleRoute();
    } },
      h('label', { for: 'rankSearch' }, '搜索（关键词 / 展示标签）'),
      h('div', { class: 'field-row' },
        h('input', { type: 'search', id: 'rankSearch', value: f.q, placeholder: '输入关键词或展示标签，回车搜索', 'aria-label': '搜索关键词或展示标签', style: { minWidth: '200px' } }),
        h('button', { type: 'submit', class: 'btn btn-primary' }, '搜索'),
        h('button', { type: 'button', class: 'btn', onclick: resetRankFilters }, '重置筛选')));

    const sortOpts = [
      { value: '', label: '默认（名次升序）' }, { value: 'term', label: '关键词' }, { value: 'position', label: '本期名次' },
      { value: 'compare_position', label: '上期名次' }, { value: 'change', label: '变化值' }, { value: 'change_status', label: '变化状态' },
      { value: 'aba_rank', label: '周 ABA 排名' }, { value: 'weekly_volume', label: '周搜索量' }, { value: 'organic_share', label: '自然流量占比' },
      { value: 'total_share', label: '总流量占比' }, { value: 'sp_rank', label: 'SP 排名' }, { value: 'suggested_bid_u', label: '建议竞价' },
      { value: 'click_cvr', label: '点击转化率' }, { value: 'value_score', label: '价值系数' }, { value: 'value_tier', label: '价值层级' },
    ];
    if (f.sort && sortOpts.every(function (o) { return o.value !== f.sort; })) sortOpts.push({ value: f.sort, label: f.sort });

    const filters = [
      field('本期采样日（day）', selectEl({ id: 'rankDay', 'aria-label': '本期采样日' }, dayOpts, f.day, function (v) { setRankFilter('day', v); })),
      field('对比采样日（compare_day）', h('div', { class: 'field-row' },
        selectEl({ id: 'rankCompareDay', 'aria-label': '对比采样日' }, compareOpts, f.compare_day, function (v) { setRankFilter('compare_day', v); }),
        h('button', { type: 'button', class: 'btn btn-sm', title: '快捷选择本期日前最近的采样日', onclick: rankQuickPrevCompare }, '上一采样日'))),
      field('自然位口径', viewSelect),
      variantField,
      searchForm,
      field('重点词', selectEl({ 'aria-label': '重点词筛选' }, [{ value: '', label: '全部' }, { value: 'true', label: '仅重点词' }, { value: 'false', label: '非重点词' }], f.tracked, function (v) { setRankFilter('tracked', v); })),
      field('在投状态', selectEl({ 'aria-label': '在投状态筛选' }, [{ value: '', label: '全部' }, { value: 'active', label: '在投' }, { value: 'inactive', label: '不在投' }], f.inservice, function (v) { setRankFilter('inservice', v); })),
      field('排名变化', selectEl({ 'aria-label': '排名变化筛选' }, [{ value: '', label: '全部' }].concat(CHANGE_STATUSES.map(function (c) { return { value: c, label: RANK_CHANGE_LABELS[c] }; })), f.rank_change, function (v) { setRankFilter('rank_change', v); })),
      field('价值层级', selectEl({ 'aria-label': '价值层级筛选' }, [{ value: '', label: '全部' }, { value: '高', label: '高价值' }, { value: '中', label: '中价值' }, { value: '低', label: '低价值' }], f.value_tier, function (v) { setRankFilter('value_tier', v); })),
      field('ABA 排名过滤', h('div', { class: 'field-row' },
        h('label', { class: 'field-inline', title: '主表默认按配置阈值 ≤ 1,000,000 过滤；取消勾选并传空表示关闭' },
          h('input', { type: 'checkbox', id: 'rankAbaEnabled', checked: !!f.aba_enabled, 'aria-label': '启用 ABA 排名上限过滤' }),
          '启用上限'),
        h('input', { type: 'number', id: 'rankAbaMax', min: '0', step: '1', value: f.aba_max || '', disabled: !f.aba_enabled, placeholder: '1000000', style: { width: '120px' }, 'aria-label': '周 ABA 排名上限' }))),
      field('排序', selectEl({ 'aria-label': '排序字段' }, sortOpts, f.sort, function (v) { setRankFilter('sort', v); })),
      field('次序', selectEl({ 'aria-label': '排序方向' }, [{ value: '', label: '默认' }, { value: 'asc', label: '升序' }, { value: 'desc', label: '降序' }], f.order, function (v) { setRankFilter('order', v); })),
      field('每页', selectEl({ 'aria-label': '每页条数' }, [20, 50, 100, 200].map(function (n) { return { value: String(n), label: n + ' 条' }; }), String(f.page_size || 20), function (v) { app.ranks.page_size = parseInt(v, 10) || 20; saveFilters('ranks'); handleRoute(); })),
    ];
    const panel = h('div', { class: 'panel' }, h('div', { class: 'filters' }, filters),
      h('div', { class: 'panel-sub', style: { marginTop: '8px' } }, '本期/对比可任选两个有效采样日；7 天统计固定为以本期日为终点的 [D-6, D] 共 7 个自然日。ABA 排名上限默认取配置（契约 06：≤1,000,000，可关闭）；阈值过滤不改变原始数据。'));
    const abaEnable = panel.querySelector('#rankAbaEnabled');
    if (abaEnable) abaEnable.addEventListener('change', function (e) { setRankFilter('aba_enabled', !!e.target.checked); });
    const abaMax = panel.querySelector('#rankAbaMax');
    if (abaMax) abaMax.addEventListener('change', function (e) { f.aba_max = e.target.value.trim(); f.page = 1; saveFilters('ranks'); handleRoute(); });
    return panel;
  }

  function buildTrackedPanel(scope) {
    const items = app.trackedItems || [];
    const addError = app.trackedFormError;
    app.trackedFormError = null;
    const importResult = app.trackedImportResult;
    const importError = app.trackedImportError;

    const addForm = h('div', { class: 'subpanel' },
      h('h4', null, '添加 / 编辑重点词'),
      h('div', { class: 'form-grid' },
        field('关键词（必填）', h('input', { type: 'text', id: 'trkAddTerm', placeholder: '输入关键词', 'aria-label': '新增重点词关键词' })),
        field('展示标签（可选）', h('input', { type: 'text', id: 'trkAddLabel', placeholder: '原词展示标签', 'aria-label': '新增重点词展示标签' })),
        field('生效开始（可选）', h('input', { type: 'date', id: 'trkAddSince', 'aria-label': '新增重点词生效开始' })),
        field('生效结束（可选）', h('input', { type: 'date', id: 'trkAddUntil', 'aria-label': '新增重点词生效结束' })),
        field('备注（可选）', h('input', { type: 'text', id: 'trkAddNote', placeholder: '备注', 'aria-label': '新增重点词备注' })),
        h('div', { class: 'field' }, h('label', null, '\u00a0'), h('label', { class: 'field-inline' }, h('input', { type: 'checkbox', id: 'trkAddEnabled', checked: true }), '启用')),
        h('div', { class: 'field' }, h('label', null, '\u00a0'), h('button', { type: 'button', class: 'btn btn-primary', onclick: addTrackedFromPanel }, '保存重点词'))),
      addError ? alertEl('error', '保存失败：' + addError.message, [addError.code || '', addError.hint || ''].filter(Boolean).join(' · ')) : null,
      h('div', { class: 'sub', style: { marginTop: '6px' } }, '按 (产品范围, 归一化关键词, 标签「重点」) upsert；停用仅置 enabled=false 保留历史；人工标签不覆盖自动在投状态。'));

    const listPanel = h('div', { class: 'subpanel' },
      h('div', { class: 'panel-title-row' },
        h('h4', { style: { margin: 0 } }, '当前重点词清单（' + items.length + '）'),
        h('div', { class: 'field-row' },
          h('button', { type: 'button', class: 'btn btn-sm', onclick: function () { reloadTrackedItems().then(function () { handleRoute(); }); } }, '刷新清单'),
          h('button', { type: 'button', class: 'btn btn-sm', onclick: function () { downloadTracked('csv'); } }, '导出 CSV'),
          h('button', { type: 'button', class: 'btn btn-sm', onclick: function () { downloadTracked('xlsx'); } }, '导出 XLSX'))),
      items.length ? h('div', { class: 'table-wrap', style: { maxHeight: '32vh' } },
        h('table', { class: 'data' },
          h('thead', null, h('tr', null, h('th', null, '关键词 / 标签'), h('th', null, '启停'), h('th', null, '备注'), h('th', null, '生效期'), h('th', null, '操作'))),
          h('tbody', null, items.map(function (it) {
            return h('tr', null,
              h('td', null, h('div', { class: 'term-label' }, it.label || it.term), (it.label && it.label !== it.term) ? h('div', { class: 'term-key' }, it.term) : null),
              h('td', null, it.enabled ? h('span', { class: 'badge badge-on' }, '启用') : h('span', { class: 'badge badge-off' }, '停用')),
              h('td', { class: 'wrap' }, it.note || '—'),
              h('td', { class: 'nowrap' }, (it.since_day || '不限') + ' ~ ' + (it.until_day || '不限')),
              h('td', null, h('div', { class: 'field-row' },
                h('button', { type: 'button', class: 'btn btn-sm', onclick: function () { openTrackedEditModal({ term: it.term, label: it.label, entry: it }); } }, '编辑备注/生效期'),
                h('button', { type: 'button', class: 'btn btn-sm', onclick: function () { toggleTrackedEntry(it); } }, it.enabled ? '停用' : '启用'))));
          })))) : h('div', { class: 'sub' }, '暂无重点词。可在上方添加，或导入名单文件。'));

    const importPanel = h('div', { class: 'subpanel', style: { marginTop: '10px' } },
      h('div', { class: 'file-section-title' }, '导入名单文件（.xlsx / .csv / .txt）'),
      h('div', { class: 'field-row' },
        h('input', { type: 'file', id: 'trackedImportFile', accept: '.xlsx,.xlsm,.csv,.txt', 'aria-label': '选择重点词名单文件' }),
        h('button', { type: 'button', class: 'btn btn-primary', id: 'trackedImportBtn', onclick: importTrackedFile }, '导入名单')),
      h('div', { class: 'sub', style: { marginTop: '4px' } }, '首列或表头为「关键词」的列；可选列：备注、启停、生效开始、生效结束。同名关键词合并更新不重复建行；错误会显示行号中文原因，合法行仍入库。'),
      importError ? alertEl('error', '名单导入失败：' + importError.message, [importError.code || '', importError.hint || ''].filter(Boolean).join(' · ')) : null,
      importResult ? h('div', { style: { marginTop: '6px' } },
        alertEl((importResult.errors && importResult.errors.length) ? 'warn' : 'success',
          '名单导入结果：新增 ' + importResult.added + '，更新 ' + importResult.updated + '，未变 ' + importResult.unchanged + '，跳过 ' + importResult.skipped + '，合计 ' + importResult.total,
          (importResult.errors && importResult.errors.length) ? '有 ' + importResult.errors.length + ' 行错误，请按下表修正后重新导入。' : '无错误行。'),
        (importResult.errors && importResult.errors.length) ? h('table', { class: 'mini-table', style: { marginTop: '6px' } },
          h('thead', null, h('tr', null, h('th', null, '行号'), h('th', null, '字段'), h('th', null, '中文原因'), h('th', null, '建议'))),
          h('tbody', null, importResult.errors.map(function (err) {
            return h('tr', null, h('td', null, err.row || '—'), h('td', null, err.field || '—'), h('td', null, err.message || '—'), h('td', null, err.hint || '—'));
          }))) : null) : null);

    return h('div', { class: 'tracked-panel', id: 'trackedPanel', 'aria-label': '重点词维护' },
      h('div', { class: 'panel-title-row' },
        h('div', null, h('h3', { style: { margin: 0 } }, '重点词维护'),
          h('div', { class: 'panel-sub' }, '与关键词 360 共用同一重点词表；新增、停用/启用、备注、生效期与名单导入后立即刷新本页列表并保持两边同步。')),
        h('span', { class: 'badge badge-accent' }, '当前产品：' + (scope.product || '—'))),
      app.trackedError ? alertEl('error', '读取重点词清单失败：' + app.trackedError.message, app.trackedError.hint || '') : null,
      h('div', { class: 'tracked-grid' }, addForm, listPanel),
      importPanel);
  }
  async function addTrackedFromPanel() {
    const termInput = document.getElementById('trkAddTerm');
    const term = termInput ? termInput.value.trim() : '';
    if (!term) { app.trackedFormError = makeUiError('TERM_REQUIRED', '关键词不能为空。', '请填写关键词后再保存。'); handleRoute(); return; }
    const labelInput = document.getElementById('trkAddLabel');
    const noteInput = document.getElementById('trkAddNote');
    const sinceInput = document.getElementById('trkAddSince');
    const untilInput = document.getElementById('trkAddUntil');
    const enabledInput = document.getElementById('trkAddEnabled');
    const payload = {
      scope_id: app.scopeId, term: term, label: (labelInput && labelInput.value.trim()) || term, tag: '重点',
      enabled: enabledInput ? !!enabledInput.checked : true,
      note: noteInput ? noteInput.value : '',
      since_day: (sinceInput && sinceInput.value) || null,
      until_day: (untilInput && untilInput.value) || null,
    };
    try {
      await api('/tracked', { method: 'PUT', json: payload });
      app.trackedFormError = null;
      toast('已保存重点词：' + term, 'success');
      await reloadTrackedItems();
      handleRoute();
    } catch (err) {
      app.trackedFormError = err;
      handleRoute();
    }
  }
  async function toggleTrackedEntry(it) {
    const payload = {
      scope_id: app.scopeId, term: it.term, label: it.label || it.term, tag: it.tag || '重点', enabled: !it.enabled,
      note: it.note || '', since_day: it.since_day || null, until_day: it.until_day || null,
    };
    try {
      await api('/tracked', { method: 'PUT', json: payload });
      toast((it.enabled ? '已停用' : '已启用') + '重点词：' + it.term, 'success');
      await reloadTrackedItems();
      handleRoute();
    } catch (err) {
      app.trackedFormError = err;
      handleRoute();
    }
  }
  async function importTrackedFile() {
    const input = document.getElementById('trackedImportFile');
    const file = input && input.files && input.files[0];
    if (!file) {
      app.trackedImportError = makeUiError('FILE_REQUIRED', '请先选择重点词名单文件（.xlsx / .csv / .txt）。', '选择文件后再点击「导入名单」。');
      app.trackedImportResult = null;
      handleRoute();
      return;
    }
    const btn = document.getElementById('trackedImportBtn');
    if (btn) { btn.disabled = true; btn.textContent = '导入中…'; }
    const fd = new FormData();
    fd.append('file', file, file.name);
    fd.append('scope_id', app.scopeId);
    try {
      const res = await api('/tracked/import', { method: 'POST', form: fd });
      app.trackedImportResult = res;
      app.trackedImportError = null;
      toast('名单导入完成：新增 ' + res.added + '，更新 ' + res.updated + '，未变 ' + res.unchanged + '，跳过 ' + res.skipped, (res.errors && res.errors.length) ? 'warn' : 'success');
      await reloadTrackedItems();
      handleRoute();
    } catch (err) {
      app.trackedImportError = err;
      app.trackedImportResult = null;
      handleRoute();
      toast('名单导入失败：' + errorText(err), 'error');
    }
  }
  async function downloadTracked(format) {
    try {
      const resp = await api('/tracked/export', { query: { scope_id: app.scopeId, format: format }, raw: true });
      const blob = await resp.blob();
      const cd = resp.headers.get('Content-Disposition') || '';
      let filename = 'tracked_' + ((app.scope && app.scope.product) || 'export') + '.' + format;
      const match = /filename\*=UTF-8''([^;]+)/i.exec(cd);
      if (match) { try { filename = decodeURIComponent(match[1]); } catch (e) { /* 忽略 */ } }
      const url = URL.createObjectURL(blob);
      const a = h('a', { href: url, download: filename });
      document.body.appendChild(a);
      a.click();
      a.remove();
      setTimeout(function () { URL.revokeObjectURL(url); }, 2500);
      toast('已导出重点词清单：' + filename, 'success');
    } catch (err) {
      toast('导出失败：' + errorText(err), 'error');
    }
  }

  async function renderRanks(view, seq) {
    const scope = app.scope;
    if (!scope) {
      mount(view, pageHead('自然位追踪', '任意两期对比、7 天统计、价值分层、产品级/子体切换、重点词维护、每日在投状态。'), emptyNoProduct());
      return;
    }
    const f = app.ranks;
    const variantList = collectRankVariants(app.ranksLastDataForOptions, f);
    const filtersEl = buildRankFilters(scope, f, rankVariantCandidates(scope, variantList));
    const toggleBtn = h('button', {
      type: 'button', class: 'btn ' + (app.trackedOpen ? 'btn-primary' : 'btn-default'),
      'aria-expanded': app.trackedOpen ? 'true' : 'false',
      onclick: function () { app.trackedOpen = !app.trackedOpen; handleRoute(); },
    }, app.trackedOpen ? '收起重点词维护' : '重点词维护');
    const headActions = [toggleBtn, btnLink('导入 / 数据中心', '#/data')];
    const head = pageHead('自然位追踪', '本期/上期任意两期对比、7 天统计、价值分层、产品级（默认）与子体切换、重点词维护与每日在投状态。', headActions);

    const viewMode = f.view === 'variant' ? 'variant' : 'product';
    if (viewMode === 'variant' && !(f.variant || '').trim()) {
      mount(view, head, filtersEl, alertEl('info', '按子体查看时需先选择具体子体 / ASIN。请在筛选栏「子体/ASIN」输入或选择后按回车；或切换回「产品级（默认）」查看子体最优汇总。'));
      return;
    }
    const dayParam = f.day || scope.latest_sif_day || '';
    const params = {
      scope_id: scope.scope_id, view: viewMode,
      page: String(f.page || 1), page_size: String(f.page_size || 20),
    };
    if (dayParam) params.day = dayParam;
    if (f.compare_day) params.compare_day = f.compare_day;
    if (viewMode === 'variant') params.variant = f.variant.trim();
    if (f.q) params.q = f.q;
    if (f.tracked) params.tracked = f.tracked;
    if (f.inservice) params.inservice = f.inservice;
    if (f.rank_change) params.rank_change = f.rank_change;
    if (f.value_tier) params.value_tier = f.value_tier;
    if (f.aba_enabled) params.aba_max = String(f.aba_max === '' || f.aba_max === null || f.aba_max === undefined ? '1000000' : f.aba_max);
    else params.aba_max = '';
    if (f.sort) params.sort = f.sort;
    if (f.order) params.order = f.order;

    let data = null;
    let err = null;
    try {
      const results = await Promise.all([
        api('/ranks', { query: params }),
        reloadTrackedItems(),
      ]);
      data = results[0];
    } catch (e) { err = e; }
    if (seq !== app.renderSeq) return;
    if (err) {
      mount(view, head, filtersEl, errorBox(err, handleRoute));
      return;
    }
    // 分页越界纠正
    if ((!data.rows || !data.rows.length) && data.total > 0 && data.page > 1) {
      const last = Math.max(1, Math.ceil(data.total / (data.page_size || 20)));
      app.ranks.page = last;
      saveFilters('ranks');
      handleRoute();
      return;
    }
    app.ranksLastDay = data.day || dayParam;
    app.ranksLastDataForOptions = data;
    // 把返回行里的子体补进 datalist（无需整页重绘即可选择）
    const dl = document.getElementById('rankVariantList');
    if (dl) {
      const existing = new Set(Array.from(dl.querySelectorAll('option')).map(function (o) { return o.value; }));
      for (const row of (data.rows || [])) {
        for (const v of row.variants || []) {
          if (v && v.variant && !existing.has(v.variant)) {
            existing.add(v.variant);
            dl.appendChild(h('option', { value: v.variant }));
          }
        }
      }
    }

    const cov = data.coverage || {};
    const window7 = cov.seven_day_window || null;
    const context = contextLine([
      h('span', null, h('strong', null, '产品'), '：' + ((data.scope && data.scope.product) || scope.product || '—') + '（' + (scope.store || '—') + ' / ' + (scope.market || '—') + '）'),
      h('span', null, h('strong', null, '本期采样日'), '：' + (data.day || '未选择/无数据') + '（SIF ' + (cov.sif_day_available ? '有' : '无') + '）'),
      h('span', null, h('strong', null, '对比采样日'), '：' + (data.compare_day || '无') + '（SIF ' + (cov.compare_day_available ? '有' : '无') + '）'),
      h('span', null, h('strong', null, '7 天统计窗口'), '：' + (window7 ? (window7.start_day + ' ~ ' + window7.end_day + '（' + window7.days + ' 天）') : '—')),
      h('span', null, h('strong', null, '当前口径'), '：' + (data.view === 'variant' ? ('子体：' + (data.variant || f.variant)) : '产品级（默认）')),
      h('span', null, h('strong', null, '规则命中'), '：' + ruleMetaSummary(!!data.rules_enabled, data.ruleset)),
    ]);

    const alerts = [];
    alerts.push(alertEl('info', '当前口径：' + (data.view === 'variant' ? ('子体 ' + (data.variant || f.variant)) : '产品级（默认）') + ' — ' + (data.view_note || ''),
      data.view === 'product' ? '产品级口径不是父体排名：按子体最优（最小正整数）名次汇总，或使用来源明确的产品级行。' : '切换子体时显示所选子体单独名次；产品级与子体口径不混用。'));
    alerts.push(alertEl('info', '口径提醒：自然位单日波动大，结合多日趋势观察；广告与自然位联动仅作相关观察，不将排名变化确定性归因为某次广告操作。'));
    if (data.rules_enabled) {
      alerts.push(alertEl('info', '规则命中已启用：' + ruleMetaSummary(true, data.ruleset) + '；广告动作规则显示规则名称/动作/原因；自然位观察规则仅作观察提示，不进入广告上传表。'));
    }
    if (!cov.sif_day_available) {
      alerts.push(alertEl('warn', '本期采样日没有 SIF 快照：所有关键词当天状态为 no_daily_sif（当天无采集），不等于未收录/掉榜。',
        '可前往数据中心导入对应日期的 SIF 文件，或切换其它采样日。', h('div', { class: 'alert-actions' }, btnLink('导入 SIF', '#/data'))));
    }
    if (!cov.compare_day_available) {
      alerts.push(alertEl('warn', '对比采样日没有 SIF 快照（或未选择）：无法比较升降，变化状态为「上期缺采集」（missing_prev）。',
        '请选择有采集的对比采样日或留意「对比采样日」自动选项。'));
    }
    if ((cov.missing_days || []).length) {
      alerts.push(alertEl('warn', '7 天统计窗口内缺少 SIF 快照的日期：' + cov.missing_days.join('、'), '缺数据不补零，平均只算有效名次；缺失天数计入 7 天统计。'));
    }
    if (!hasAdsData(scope)) {
      alerts.push(alertEl('info', '当前产品无广告报表数据：每日在投显示「不在投（当天无广告报表）」，不影响自然位追踪。',
        '', h('div', { class: 'alert-actions' }, btnLink('导入广告报表', '#/data'))));
    }
    if (!hasSifData(scope)) {
      alerts.push(alertEl('warn', '当前产品暂无 SIF 自然位数据：请先到数据中心导入 SIF 文件。',
        '', h('div', { class: 'alert-actions' }, btnLink('导入 SIF 自然位', '#/data'))));
    }

    const counts = data.counts || {};
    const countChips = CHANGE_STATUSES.map(function (code) {
      const active = f.rank_change === code;
      const count = counts[code] === null || counts[code] === undefined ? 0 : counts[code];
      return h('button', {
        type: 'button', class: 'btn btn-sm ' + (active ? 'btn-primary' : 'btn-default'),
        'aria-pressed': active ? 'true' : 'false',
        title: '按变化状态筛选：' + RANK_CHANGE_LABELS[code] + '（再次点击取消）',
        onclick: function () { setRankFilter('rank_change', active ? '' : code); },
      }, RANK_CHANGE_LABELS[code] + ' ', h('strong', null, String(count)));
    });
    const legend = h('div', { class: 'panel' },
      h('div', { class: 'panel-title-row' },
        h('div', null, h('div', { class: 'panel-title' }, '变化状态计数与说明'),
          h('div', { class: 'panel-sub' }, '计数基于当前关键词/重点词/在投/ABA/价值层级筛选后的行集（rank_change 筛选前）；点击状态可快速筛选。')),
        activeCountHint()),
      h('div', { class: 'chips', role: 'group', 'aria-label': '按变化状态筛选' }, countChips),
      h('div', { class: 'legend-box', style: { marginTop: '8px' } },
        h('span', { class: 'lg' }, changeStatusEl('up'), '本期名次优于上期'),
        h('span', { class: 'lg' }, changeStatusEl('down'), '本期名次差于上期'),
        h('span', { class: 'lg' }, changeStatusEl('flat'), '两期名次相同'),
        h('span', { class: 'lg' }, changeStatusEl('new_indexed'), '上期无有效名次、本期有名次'),
        h('span', { class: 'lg' }, changeStatusEl('not_indexed'), '上期有名次，本期来源记录无有效名次（未收录/空白/0/非法），不等同于当天无采集'),
        h('span', { class: 'lg' }, changeStatusEl('missing_prev'), '上期无 SIF 快照/无该词'),
        h('span', { class: 'lg' }, changeStatusEl('missing_cur'), '本期无 SIF 快照/无该词'),
        h('span', { class: 'lg' }, changeStatusEl('both_none'), '两期均无有效名次')),
      h('div', { class: 'sub', style: { marginTop: '6px' } }, '变化值 = 上期名次 - 本期名次（正数=上升）。当天无采集（no_daily_sif）与来源明示未收录（not_indexed）在表格中显示不同文案与原因。'));

    function activeCountHint() {
      if (!f.rank_change) return null;
      return h('span', { class: 'badge badge-accent' }, '当前变化状态筛选：' + RANK_CHANGE_LABELS[f.rank_change]) ;
    }

    // 表格
    const rows = data.rows || [];
    const sort = data.sort || f.sort || '';
    const order = data.order || f.order || '';
    const sortKeys = ['term', 'position', 'compare_position', 'change', 'change_status', 'aba_rank', 'weekly_volume', 'organic_share', 'total_share', 'sp_rank', 'suggested_bid_u', 'click_cvr', 'value_tier'];
    const headerCells = [
      thSort('关键词 / 展示标签', 'term', sort, order, rankSortBy, false),
      h('th', { scope: 'col' }, '子体口径'),
      thSort('本期名次', 'position', sort, order, rankSortBy, true),
      thSort('上期名次', 'compare_position', sort, order, rankSortBy, true),
      thSort('变化值', 'change', sort, order, rankSortBy, true),
      thSort('变化状态', 'change_status', sort, order, rankSortBy, false),
      h('th', { scope: 'col' }, '规则命中'),
      h('th', { scope: 'col' }, '排名详情'),
      h('th', { scope: 'col' }, '流量占比（自然 / 总）'),
      thSort('周搜索量', 'weekly_volume', sort, order, rankSortBy, true),
      thSort('周 ABA 排名', 'aba_rank', sort, order, rankSortBy, true),
      thSort('SP 排名 / 活动', 'sp_rank', sort, order, rankSortBy, true),
      thSort('建议竞价', 'suggested_bid_u', sort, order, rankSortBy, true),
      thSort('点击转化率', 'click_cvr', sort, order, rankSortBy, true),
      h('th', { scope: 'col' }, '竞争集中度'),
      h('th', { scope: 'col' }, '7 天统计'),
      thSort('价值系数/层级', 'value_tier', sort, order, rankSortBy, false),
      h('th', { scope: 'col' }, '重点'),
      h('th', { scope: 'col' }, '每日在投'),
      h('th', { scope: 'col' }, '操作'),
    ];
    const tbodyRows = rows.map(function (r) {
      const viewNote = data.view === 'variant' ? ('子体口径：' + (data.variant || f.variant)) : ('产品级：子体最优汇总（共 ' + (r.variant_count || 0) + ' 个子体），不是父体排名');
      return h('tr', null,
        h('td', { class: 'wrap' },
          h('div', { class: 'term-label' }, r.label || r.term),
          (r.label && r.label !== r.term) ? h('div', { class: 'term-key' }, r.term) : null,
          (r.no_data_reason && r.no_data_reason !== 'not_in_sif') ? h('div', { class: 'sub' }, '说明：' + (r.no_data_reason === 'no_daily_sif' ? '当天无 SIF 采集' : naReasonText(r.no_data_reason))) : null),
        h('td', { class: 'nowrap', title: viewNote }, data.view === 'variant' ? ('子体 ' + (data.variant || f.variant)) : ('产品级（' + (r.variant_count || 0) + ' 子体）')),
        h('td', { class: 'nowrap' }, rankPositionEl(r.position, r.position_status, r.no_data_reason, viewNote),
          (data.view === 'product' && (r.variant_count || 0) > 1 && r.position_status === 'ranked') ? h('div', { class: 'sub' }, '子体最优') : null),
        h('td', { class: 'nowrap' }, comparePositionEl(r.compare_position, r.compare_status)),
        h('td', { class: 'num' }, changeValueEl(r.change, r.change_status)),
        h('td', null, changeStatusEl(r.change_status, r.change_label)),
        h('td', { class: 'wrap' }, ruleHitsCell(r.rule_hits, !!data.rules_enabled)),
        h('td', { class: 'wrap sub', title: r.detail || '' }, r.detail || '—'),
        h('td', { class: 'nowrap' }, '自然 ' + fmtPct(r.organic_share) + ' / 总 ' + fmtPct(r.total_share)),
        h('td', { class: 'num' }, fmtNumber(r.weekly_volume)),
        h('td', { class: 'num' }, fmtNumber(r.aba_rank)),
        h('td', { class: 'num' }, (r.sp_rank === null || r.sp_rank === undefined ? '—' : fmtNumber(r.sp_rank)) + ' / ' + (r.sp_campaign || '—')),
        h('td', { class: 'num nowrap' }, fmtMoneyMicro(r.suggested_bid_u)),
        h('td', { class: 'num' }, fmtPct(r.click_cvr)),
        h('td', { class: 'wrap' }, r.competition || '—'),
        h('td', null, sevenDayEl(r.seven_day)),
        h('td', null, valueTierEl(r.value)),
        h('td', null, trackedLabelEl(r.tracked)),
        h('td', null, inserviceEl(r.inservice)),
        h('td', null, h('div', { class: 'field-row' },
          h('button', { type: 'button', class: 'btn btn-sm', title: '打开该词关键词详情与广告/自然位走势', onclick: function () { openTermTrend(r.term, data, f); } }, '走势'),
          h('button', { type: 'button', class: 'btn btn-sm', title: '编辑/加入重点词', onclick: function () {
            const entry = (app.trackedItems || []).find(function (it) { return it.term === r.term; });
            const fallback = { term: r.term, label: r.label || r.term, enabled: r.tracked && r.tracked.is_tracked ? !!r.tracked.enabled : true, note: (r.tracked && r.tracked.note) || '', since_day: (r.tracked && r.tracked.since_day) || null, until_day: (r.tracked && r.tracked.until_day) || null };
            openTrackedEditModal({ term: r.term, label: r.label || r.term, entry: entry || fallback, isNew: !(r.tracked && r.tracked.is_tracked) });
          } }, (r.tracked && r.tracked.is_tracked) ? '重点词' : '加入重点'))));
    });

    const colCount = headerCells.length;
    let emptyRow = null;
    if (!rows.length) {
      let node;
      if (rankHasFilters(f) || f.rank_change) {
        node = h('div', null, h('div', null, '没有符合当前筛选条件的自然位记录。'),
          h('div', { class: 'alert-actions' }, h('button', { type: 'button', class: 'btn btn-sm btn-primary', onclick: resetRankFilters }, '清空筛选条件')));
      } else if (!hasSifData(scope)) {
        node = h('div', null, '当前产品暂无 SIF 自然位数据。', h('div', { class: 'alert-actions' }, btnLink('导入 SIF 自然位', '#/data')));
      } else {
        node = h('div', null, '当前采样日没有自然位记录（也可能没有已启用重点词）。', h('div', { class: 'alert-actions' }, btnLink('导入 SIF 自然位', '#/data')));
      }
      emptyRow = h('tr', null, h('td', { colspan: String(colCount), style: { padding: '18px', textAlign: 'center' } }, node));
    }

    const total = data.total || 0;
    const pageSize = data.page_size || f.page_size || 20;
    const totalPages = Math.max(1, Math.ceil(total / pageSize));
    const page = data.page || f.page || 1;
    const pager = h('div', { class: 'table-footer' },
      h('div', null, '共 ' + total + ' 条 · 第 ' + page + ' / ' + totalPages + ' 页 · 每页 ' + pageSize + ' 条 · 排序：' + (f.sort || data.sort || '默认（名次升序）') + ' ' + (f.order === 'asc' ? '升序' : f.order === 'desc' ? '降序' : '默认') + ' · ABA 上限：' + (f.aba_enabled ? ('≤ ' + fmtNumber(parseInt(f.aba_max || '1000000', 10)) + (String(f.aba_max) === '1000000' || !f.aba_max ? '（默认）' : '')) : '已关闭（不过滤）')),
      h('div', { class: 'pager' },
        h('button', { type: 'button', class: 'btn btn-sm', disabled: page <= 1, onclick: function () { app.ranks.page = page - 1; saveFilters('ranks'); handleRoute(); } }, '上一页'),
        h('span', null, page + ' / ' + totalPages),
        h('button', { type: 'button', class: 'btn btn-sm', disabled: page >= totalPages, onclick: function () { app.ranks.page = page + 1; saveFilters('ranks'); handleRoute(); } }, '下一页')));

    const tablePanel = h('div', { class: 'panel' },
      h('div', { class: 'panel-title-row' },
        h('div', null, h('div', { class: 'panel-title' }, '自然位记录'),
          h('div', { class: 'panel-sub' }, '表头固定；表格可横向滚动。行操作可打开关键词详情走势（排名轴反向、缺数据断点不连线）或直接维护重点词。')),
        (data.view === 'variant' ? h('span', { class: 'badge badge-accent' }, '子体口径：' + (data.variant || f.variant)) : h('span', { class: 'badge badge-accent' }, '产品级口径（子体最优汇总）'))),
      h('div', { class: 'table-wrap' },
        h('table', { class: 'data' },
          h('thead', null, h('tr', null, headerCells)),
          h('tbody', null, emptyRow || tbodyRows))),
      pager);

    mount(view, head, filtersEl, context,
      alerts.length ? h('div', null, alerts) : null,
      app.trackedOpen ? buildTrackedPanel(scope) : null,
      legend,
      tablePanel);
  }
  function rankVariantCandidates(scope, list) {
    // 已有列表 + 上次返回的子体集合；首屏为空时仍允许手输 ASIN
    const set = new Set(list || []);
    const prev = app.ranksLastDataForOptions;
    if (prev && prev.rows) {
      for (const row of prev.rows) {
        for (const v of row.variants || []) { if (v && v.variant) set.add(v.variant); }
      }
    }
    return Array.from(set).sort();
  }
  function openTermTrend(term, data, f) {
    navigate('keywords', {
      term: term, day: data.day || '', compare_day: data.compare_day || '',
      window_days: '1', entity: 'keyword',
    });
  }

  // -------------------------------------------------------------------------
  // 数据中心：上传队列、预览确认、批次与撤销、手动备份
  // -------------------------------------------------------------------------
  let queueSeq = 0;
  let dataRenderTimer = null;
  function queuePhaseLabel(rec) {
    return {
      uploading: '上传中', job: '解析预览中', preview: '待确认预览', confirming: '确认导入中',
      done: '已导入', failed: '失败', cancelled: '已取消',
    }[rec.phase] || rec.phase;
  }
  function errorMeta(err) {
    if (!err) return '';
    const d = err.details || {};
    const parts = [];
    if (err.code) parts.push('错误码：' + err.code);
    if (d.sheet) parts.push('工作表 ' + d.sheet);
    if (d.row !== undefined && d.row !== null && d.row !== '') parts.push('第 ' + d.row + ' 行');
    if (d.field) parts.push('字段 ' + d.field);
    if (d.value !== undefined && d.value !== null && String(d.value) !== '') parts.push('值 ' + d.value);
    if (d.trace_id) parts.push('追踪号：' + d.trace_id);
    if (err.hint) parts.push(err.hint);
    return parts.join(' · ');
  }
  function normalizeJobError(err) {
    if (!err) return makeUiError('JOB_FAILED', '导入任务失败。', '请查看任务提示后重试。');
    return makeUiError(err.code || 'JOB_FAILED', err.message || '导入任务失败。', err.hint || '', 0, err);
  }
  function objectSummary(obj) {
    if (obj === null || obj === undefined) return '—';
    if (typeof obj !== 'object') return String(obj);
    return Object.keys(obj).map(function (k) {
      const v = obj[k];
      return k + '=' + (v !== null && typeof v === 'object' ? JSON.stringify(v) : String(v));
    }).join('；');
  }
  function createQueueRecord(file) {
    queueSeq += 1;
    return {
      id: 'Q' + Date.now().toString(36) + queueSeq + Math.random().toString(36).slice(2, 5),
      fileName: file.name, fileSize: file.size, phase: 'uploading',
      previewId: null, jobId: null, preview: null, job: null,
      confirmJobId: null, confirmJob: null, resultBatchId: null,
      error: null, confirmError: null, patchError: null,
      conflictChoice: null, idempotencyKey: null, patchBusy: false,
      createdAt: new Date().toISOString(),
    };
  }
  function persistQueue() {
    const items = [];
    for (const rec of app.queue) {
      const active = ['uploading', 'job', 'preview', 'confirming'].indexOf(rec.phase) >= 0;
      if (!active) continue;
      items.push({
        id: rec.id, fileName: rec.fileName, fileSize: rec.fileSize, phase: rec.phase,
        previewId: rec.previewId, jobId: rec.jobId, confirmJobId: rec.confirmJobId,
        resultBatchId: rec.resultBatchId, conflictChoice: rec.conflictChoice, idempotencyKey: rec.idempotencyKey,
        error: rec.error ? { code: rec.error.code, message: rec.error.message, hint: rec.error.hint } : null,
      });
    }
    lsSet('queue', items);
  }
  function resumeQueue() {
    const saved = lsGet('queue', []);
    if (!Array.isArray(saved) || !saved.length) return;
    const resumed = [];
    for (const s of saved) {
      if (!s || !s.id) continue;
      const rec = {
        id: s.id, fileName: s.fileName || '（未知文件）', fileSize: s.fileSize || 0, phase: s.phase || 'failed',
        previewId: s.previewId || null, jobId: s.jobId || null, preview: null, job: null,
        confirmJobId: s.confirmJobId || null, confirmJob: null, resultBatchId: s.resultBatchId || null,
        error: s.error || null, confirmError: null, patchError: null,
        conflictChoice: s.conflictChoice || null, idempotencyKey: s.idempotencyKey || null,
        patchBusy: false, createdAt: s.createdAt || null,
      };
      if (rec.phase === 'uploading') {
        rec.phase = 'failed';
        rec.error = makeUiError('UPLOAD_INTERRUPTED', '页面刷新导致上传中断。', '请重新选择该文件上传。');
      }
      resumed.push(rec);
    }
    app.queue = resumed;
    persistQueue();
    for (const rec of resumed) {
      if (rec.phase === 'job' && rec.jobId && rec.previewId) pollPreviewJob(rec);
      else if (rec.phase === 'preview' && rec.previewId) loadPreviewRecord(rec);
      else if (rec.phase === 'confirming' && rec.confirmJobId) pollConfirmJob(rec, rec.confirmJobId);
    }
    scheduleDataRender();
  }
  function scheduleDataRender() {
    if (dataRenderTimer) return;
    dataRenderTimer = setTimeout(function () { dataRenderTimer = null; refreshDataView(false); }, 160);
  }
  function refreshDataView(force) {
    if (app.route !== 'data' || !app.activeView || !app.activeView.isConnected) return;
    const ae = document.activeElement;
    if (!force && ae && ae.closest && ae.closest('#view') && /^(INPUT|TEXTAREA|SELECT)$/.test(ae.tagName)) {
      app.dataDirty = true;
      return;
    }
    app.dataDirty = false;
    const nodes = buildDataContent().filter(Boolean);
    app.activeView.replaceChildren.apply(app.activeView, nodes);
  }
  async function pollJob(jobId, handlers) {
    while (true) {
      if (handlers.shouldStop && handlers.shouldStop()) return null;
      const job = await api('/jobs/' + encodeURIComponent(jobId));
      handlers.onTick(job);
      if (['ready', 'failed', 'cancelled'].indexOf(job.state) >= 0) return job;
      await delay(500);
    }
  }
  function failRecord(rec, err) {
    if (app.queue.indexOf(rec) < 0) return;
    rec.phase = 'failed';
    rec.error = err;
    rec.job = null;
    rec.confirmJob = null;
    persistQueue();
    scheduleDataRender();
  }
  async function startPreviewUpload(rec) {
    const file = app.queueFiles.get(rec.id);
    if (!file) {
      failRecord(rec, makeUiError('FILE_LOST', '原文件已不在内存中（可能因页面刷新）。', '请重新选择该文件上传。'));
      return;
    }
    rec.phase = 'uploading'; rec.error = null; rec.patchError = null; rec.confirmError = null;
    rec.preview = null; rec.previewId = null; rec.jobId = null; rec.job = null;
    rec.confirmJobId = null; rec.confirmJob = null; rec.resultBatchId = null;
    rec.conflictChoice = null; rec.idempotencyKey = null;
    persistQueue();
    scheduleDataRender();
    const fd = new FormData();
    fd.append('file', file, file.name);
    fd.append('kind', 'auto');
    try {
      const res = await api('/imports/preview', { method: 'POST', form: fd });
      if (app.queue.indexOf(rec) < 0) return;
      rec.previewId = res.preview_id;
      rec.jobId = res.job_id;
      rec.phase = 'job';
      rec.job = null;
      persistQueue();
      scheduleDataRender();
      pollPreviewJob(rec);
    } catch (err) {
      failRecord(rec, err);
    }
  }
  async function pollPreviewJob(rec) {
    const jobId = rec.jobId;
    try {
      const job = await pollJob(jobId, {
        shouldStop: function () { return app.queue.indexOf(rec) < 0 || rec.phase !== 'job' || rec.jobId !== jobId; },
        onTick: function (j) {
          if (app.queue.indexOf(rec) < 0 || rec.phase !== 'job' || rec.jobId !== jobId) return;
          const changed = !rec.job || rec.job.state !== j.state || rec.job.stage !== j.stage || rec.job.processed !== j.processed || rec.job.cancellable !== j.cancellable;
          rec.job = j;
          if (changed) { persistQueue(); scheduleDataRender(); }
        },
      });
      if (!job || app.queue.indexOf(rec) < 0 || rec.phase !== 'job' || rec.jobId !== jobId) return;
      if (job.state === 'ready') {
        rec.job = job;
        await loadPreviewRecord(rec);
      } else if (job.state === 'failed') {
        failRecord(rec, normalizeJobError(job.error));
      } else if (job.state === 'cancelled') {
        rec.phase = 'cancelled'; rec.job = job; rec.previewId = null; rec.preview = null;
        persistQueue(); scheduleDataRender();
      }
    } catch (err) {
      if (app.queue.indexOf(rec) >= 0 && rec.phase === 'job' && rec.jobId === jobId) failRecord(rec, err);
    }
  }
  async function loadPreviewRecord(rec) {
    if (!rec.previewId) return;
    try {
      const preview = await api('/previews/' + encodeURIComponent(rec.previewId));
      if (app.queue.indexOf(rec) < 0) return;
      rec.preview = preview;
      rec.phase = 'preview';
      rec.job = null; rec.error = null; rec.confirmError = null; rec.patchError = null; rec.patchBusy = false;
      const options = (preview.duplicate && preview.duplicate.options) || [];
      if (!rec.conflictChoice || options.indexOf(rec.conflictChoice) < 0) {
        rec.conflictChoice = (preview.duplicate && preview.duplicate.default_action) || 'skip';
      }
      persistQueue();
      scheduleDataRender();
    } catch (err) {
      failRecord(rec, err);
    }
  }
  async function cancelPreviewRecord(rec) {
    if (!rec.previewId) return;
    try {
      await api('/previews/' + encodeURIComponent(rec.previewId) + '/cancel', { method: 'POST', json: {} });
    } catch (err) {
      if (err.code !== 'PREVIEW_NOT_FOUND') {
        rec.patchError = err;
        scheduleDataRender();
        toast('取消预览失败：' + errorText(err), 'error');
        return;
      }
    }
    if (app.queue.indexOf(rec) < 0) return;
    rec.phase = 'cancelled';
    rec.preview = null; rec.job = null; rec.confirmJob = null;
    rec.previewId = null; rec.jobId = null; rec.confirmJobId = null;
    rec.error = null; rec.patchError = null; rec.patchBusy = false;
    persistQueue();
    scheduleDataRender();
    toast('已取消预览：临时文件与缓存已清理，正式数据未改变。', 'success');
  }
  async function patchPreviewRecord(rec, patch, successMessage) {
    if (!rec.preview || rec.patchBusy) return;
    rec.patchBusy = true;
    rec.patchError = null;
    scheduleDataRender();
    try {
      const body = Object.assign({ revision: rec.preview.revision }, patch);
      const updated = await api('/previews/' + encodeURIComponent(rec.previewId), { method: 'PATCH', json: body });
      rec.patchBusy = false;
      if (app.queue.indexOf(rec) >= 0) {
        rec.preview = updated;
        const options = (updated.duplicate && updated.duplicate.options) || [];
        if (!rec.conflictChoice || options.indexOf(rec.conflictChoice) < 0) {
          rec.conflictChoice = (updated.duplicate && updated.duplicate.default_action) || 'skip';
        }
        persistQueue();
      }
      refreshDataView(true);
      if (successMessage) toast(successMessage + '（revision ' + updated.revision + '）', 'success');
    } catch (err) {
      rec.patchBusy = false;
      rec.patchError = err;
      if (err.code === 'PREVIEW_REVISION_MISMATCH' && rec.previewId) {
        try { rec.preview = await api('/previews/' + encodeURIComponent(rec.previewId)); } catch (e2) { /* 保留错误 */ }
      }
      refreshDataView(true);
      toast('预览修正失败：' + errorText(err), 'error');
    }
  }
  function removeQueueRecord(rec) {
    const idx = app.queue.indexOf(rec);
    if (idx >= 0) app.queue.splice(idx, 1);
    app.queueFiles.delete(rec.id);
    persistQueue();
    refreshDataView(true);
  }
  function openConfirmModal(rec) {
    const p = rec.preview;
    if (!p) return;
    const choice = rec.conflictChoice || (p.duplicate && p.duplicate.default_action) || 'skip';
    const productCodes = (p.products || []).map(function (x) { return x.product_code; }).filter(Boolean);
    const dr = p.day_range || {};
    const dup = p.duplicate || {};
    const delta = (p.conflict && p.conflict.delta) || {};
    const content = h('div', null,
      h('div', { class: 'kv-grid' },
        kv('识别类型', (KIND_LABELS[p.kind] || p.kind)),
        kv('产品', productCodes.join('、') || '未识别'),
        kv('日期窗口', (dr.start_day || '—') + ' ~ ' + (dr.end_day || '—') + '（' + (dr.days === null || dr.days === undefined ? '—' : dr.days) + ' 天）'),
        kv('数据行数', p.data_rows === null || p.data_rows === undefined ? '—' : fmtNumber(p.data_rows)),
        kv('覆盖范围', p.coverage || '—'),
        kv('预览版本', 'revision ' + p.revision)),
      h('div', { class: 'file-section' },
        h('div', { class: 'file-section-title' }, '将产生的批次与重复/冲突影响'),
        h('div', null, '冲突处理：' + (CONFLICT_CHOICE_LABELS[choice] || choice)),
        (dup.is_duplicate_file || dup.same_window_exists || (p.conflict && p.conflict.exists))
          ? h('div', { class: 'sub', style: { marginTop: '4px' } }, '重复/同窗口：' + (dup.is_duplicate_file ? '重复文件' : '') + (dup.same_window_exists ? (dup.is_duplicate_file ? '；' : '') + '同窗口已有版本' : '') +
            '；差异：新增 ' + (delta.added || 0) + ' / 变化 ' + (delta.changed || 0) + ' / 消失 ' + (delta.removed || 0) + ' / 不变 ' + (delta.unchanged || 0) + (delta.retained !== undefined ? ' / 保留未覆盖 ' + delta.retained : ''))
          : h('div', { class: 'sub', style: { marginTop: '4px' } }, '未检测到重复文件或同窗口冲突。')),
      alertEl('info', '确认后将异步写入正式数据并生成批次；同一幂等键重复点击不会产生第二个批次。提交事务阶段不可中断，请等候完成。'));
    openModal({
      title: '确认导入：' + ((p.file && p.file.name) || rec.fileName),
      content: content,
      actions: [
        { label: '取消', onClick: function (ctx) { ctx.close(); } },
        { label: '确认导入', primary: true, onClick: async function (ctx) { ctx.close(); await doConfirm(rec, choice); } },
      ],
    });
  }
  async function doConfirm(rec, choice) {
    const p = rec.preview;
    if (!p || !p.can_confirm) { toast('预览当前不满足确认条件，请先修正错误/待确认项。', 'warn'); return; }
    if (!rec.idempotencyKey) rec.idempotencyKey = genKey();
    const previewId = rec.previewId;
    const revision = p.revision;
    rec.phase = 'confirming';
    rec.confirmError = null; rec.confirmJob = null; rec.confirmJobId = null;
    persistQueue();
    refreshDataView(true);
    try {
      const res = await api('/previews/' + encodeURIComponent(previewId) + '/confirm', {
        method: 'POST',
        json: { revision: revision, idempotency_key: rec.idempotencyKey, conflict_choice: choice },
      });
      rec.confirmJobId = res.job_id;
      persistQueue();
      refreshDataView(true);
      await pollConfirmJob(rec, res.job_id);
    } catch (err) {
      if (app.queue.indexOf(rec) >= 0) {
        rec.phase = 'preview'; rec.confirmError = err; rec.confirmJobId = null; rec.idempotencyKey = null;
        persistQueue(); refreshDataView(true);
      }
      toast('确认导入失败：' + errorText(err), 'error');
    }
  }
  async function pollConfirmJob(rec, jobId) {
    try {
      const job = await pollJob(jobId, {
        shouldStop: function () { return app.queue.indexOf(rec) < 0 || rec.phase !== 'confirming' || rec.confirmJobId !== jobId; },
        onTick: function (j) {
          if (app.queue.indexOf(rec) < 0 || rec.phase !== 'confirming' || rec.confirmJobId !== jobId) return;
          const changed = !rec.confirmJob || rec.confirmJob.state !== j.state || rec.confirmJob.stage !== j.stage || rec.confirmJob.processed !== j.processed || rec.confirmJob.cancellable !== j.cancellable;
          rec.confirmJob = j;
          if (changed) { persistQueue(); scheduleDataRender(); }
        },
      });
      if (!job || app.queue.indexOf(rec) < 0 || rec.phase !== 'confirming' || rec.confirmJobId !== jobId) return;
      if (job.state === 'ready') {
        rec.phase = 'done';
        rec.resultBatchId = job.result_id;
        rec.confirmJob = job;
        rec.confirmError = null;
        rec.preview = null; rec.previewId = null; rec.idempotencyKey = null;
        persistQueue();
        toast('导入完成：结果批次 ' + (job.result_id || '—'), 'success');
        await reloadBatches();
        await refreshScopes({ silent: true });
        refreshDataView(true);
      } else if (job.state === 'failed') {
        rec.phase = 'preview';
        rec.confirmError = normalizeJobError(job.error);
        rec.confirmJob = job; rec.confirmJobId = null; rec.idempotencyKey = null;
        persistQueue(); refreshDataView(true);
        toast('确认导入失败：' + errorText(rec.confirmError), 'error');
      } else if (job.state === 'cancelled') {
        rec.phase = 'preview';
        rec.confirmError = makeUiError('JOB_CANCELLED', '确认任务已取消。', '请重新确认导入或取消预览。');
        rec.confirmJob = job; rec.confirmJobId = null; rec.idempotencyKey = null;
        persistQueue(); refreshDataView(true);
      }
    } catch (err) {
      if (app.queue.indexOf(rec) >= 0 && rec.phase === 'confirming') {
        rec.phase = 'preview'; rec.confirmError = err; rec.confirmJobId = null; rec.idempotencyKey = null;
        persistQueue(); refreshDataView(true);
        toast('确认任务状态获取失败：' + errorText(err), 'error');
      }
    }
  }

  function buildJobProgress(job, prefix) {
    const state = job && job.state;
    const stage = job && job.stage;
    const line = h('div', { class: 'pb-line' },
      h('span', { class: 'spinner', 'aria-hidden': 'true' }),
      h('span', null, (prefix ? prefix + '：' : '') + (JOB_STATE_LABELS[state] || state || '等待中')),
      h('span', null, '阶段：' + (STAGE_LABELS[stage] || stage || '—')),
      h('span', null, '已处理：' + (job && job.processed !== null && job.processed !== undefined ? fmtNumber(job.processed) : '—') + (job && job.total !== null && job.total !== undefined ? ' / ' + fmtNumber(job.total) : '（总数未知）')),
      (job && job.cancellable === false) ? h('span', { class: 'badge badge-warn' }, '提交阶段不可中断') : null);
    const bar = (job && job.total !== null && job.total !== undefined && job.total > 0 && job.processed !== null && job.processed !== undefined)
      ? h('div', { class: 'progress-bar' }, h('span', { style: { width: Math.min(100, Math.round((job.processed / job.total) * 100)) + '%' } }))
      : null;
    return h('div', { class: 'progress-box' }, line, bar);
  }

  function saveTarget(rec) {
    const rid = rec.id;
    const get = function (suffix) { const el = document.getElementById(rid + '_' + suffix); return el ? el.value.trim() : ''; };
    patchPreviewRecord(rec, {
      target: {
        store: get('store'), market: get('market'), currency: get('currency'),
        tz: get('tz'), attribution: get('attribution'), product: get('product'),
      },
    }, '已保存范围修正');
  }
  function saveDayRange(rec) {
    const rid = rec.id;
    const startEl = document.getElementById(rid + '_start');
    const endEl = document.getElementById(rid + '_end');
    const start = startEl ? startEl.value : '';
    const end = (endEl && endEl.value) || start;
    if (!start) { toast('请填写开始日期（YYYY-MM-DD）。', 'warn'); return; }
    if (rec.preview && rec.preview.kind === 'sif' && start !== end) {
      toast('SIF 数据为单日快照，补日期只能指定单日（起止日期需相同）。', 'warn');
      return;
    }
    patchPreviewRecord(rec, { day_range: { start_day: start, end_day: end } }, '已保存日期修正');
  }
  function applySheet(rec) {
    const el = document.getElementById(rec.id + '_sheet');
    patchPreviewRecord(rec, { sheet: el ? el.value : '' }, '已应用工作表');
  }
  function saveCoverage(rec) {
    const el = document.getElementById(rec.id + '_coverage');
    const value = el ? el.value.trim() : '';
    if (!value) { toast('覆盖范围标识不能为空（如 full）。', 'warn'); return; }
    patchPreviewRecord(rec, { coverage: value }, '已保存覆盖范围');
  }
  function saveFieldMap(rec) {
    const el = document.getElementById(rec.id + '_fieldmap');
    const text = el ? el.value : '';
    const map = {};
    for (const line of text.split(/\r?\n/)) {
      const trimmed = line.trim();
      if (!trimmed) continue;
      const idx = trimmed.indexOf('=');
      if (idx <= 0) continue;
      map[trimmed.slice(0, idx).trim()] = trimmed.slice(idx + 1).trim();
    }
    if (!Object.keys(map).length) { toast('请按「字段=表头」每行一个填写表头映射。', 'warn'); return; }
    patchPreviewRecord(rec, { mapping: { field_map: map } }, '已保存表头映射');
  }
  function saveProductMapping(rec) {
    const el = document.getElementById(rec.id + '_prodmapping');
    const text = el ? el.value : '';
    const map = {};
    for (const line of text.split(/\r?\n/)) {
      const trimmed = line.trim();
      if (!trimmed) continue;
      const idx = trimmed.indexOf('=');
      if (idx <= 0) continue;
      map[trimmed.slice(0, idx).trim()] = trimmed.slice(idx + 1).trim();
    }
    if (!Object.keys(map).length) { toast('请按「原值=修正值」每行一个填写产品映射。', 'warn'); return; }
    patchPreviewRecord(rec, { product_mapping: map }, '已保存产品映射');
  }

  function buildPreviewSections(rec) {
    const p = rec.preview;
    const rid = rec.id;
    const out = [];
    const file = p.file || {};
    const target = p.target || {};
    const dr = p.day_range || {};
    const dup = p.duplicate || {};
    const conflict = p.conflict || {};
    const delta = conflict.delta || {};
    const mapping = p.mapping || {};
    const mappedFields = mapping.mapped_fields || {};
    const unmapped = mapping.unmapped_headers || [];

    if (rec.patchBusy) out.push(h('div', { class: 'panel-sub' }, h('span', { class: 'spinner', 'aria-hidden': 'true' }), ' 正在保存预览修正…'));
    if (rec.patchError) out.push(alertEl('error', '预览修正失败：' + rec.patchError.message, errorMeta(rec.patchError)));
    if (rec.confirmError) {
      out.push(alertEl('error', '确认导入失败：' + rec.confirmError.message, errorMeta(rec.confirmError),
        h('div', { class: 'alert-actions' }, h('button', { type: 'button', class: 'btn btn-sm', onclick: function () { loadPreviewRecord(rec); } }, '刷新预览后重试'))));
    }
    for (const e of (p.errors || [])) out.push(issueAlert(e, 'error'));
    for (const w of (p.warnings || [])) out.push(issueAlert(w, 'warn'));

    // 摘要
    out.push(h('div', { class: 'file-section' },
      h('div', { class: 'file-section-title' }, '文件识别与摘要'),
      h('div', { class: 'kv-grid' },
        kv('识别类型', (KIND_LABELS[p.kind] || p.kind) + ' · ' + (file.detected_template || '—')),
        kv('文件名', file.name || rec.fileName),
        kv('大小', fmtNumber(file.size || rec.fileSize) + ' 字节'),
        kv('SHA256', h('span', { class: 'mono', title: file.hash || '' }, shortHash(file.hash))),
        kv('工作表', file.sheet_name || '—'),
        kv('修订版本 revision', 'r' + p.revision),
        kv('数据行数', p.data_rows === null || p.data_rows === undefined ? '—' : fmtNumber(p.data_rows)),
        (p.source_row_count !== undefined ? kv('源行数', fmtNumber(p.source_row_count)) : null),
        kv('未识别产品行数', fmtNumber(p.unknown_product_rows || 0)),
        kv('覆盖范围 coverage', p.coverage || '—'),
        kv('解析器版本', p.parser_ver || '—'),
        kv('映射版本', p.mapping_version || '—'))));

    // 目标范围
    out.push(h('div', { class: 'file-section' },
      h('div', { class: 'file-section-title' }, '目标范围修正（店铺 / 站点 / 币种 / 时区 / 归因 / 产品归属）'),
      h('div', { class: 'form-grid' },
        field('店铺', h('input', { type: 'text', id: rid + '_store', value: target.store || '', placeholder: '如 DEMO', 'aria-label': '店铺' })),
        field('站点', h('input', { type: 'text', id: rid + '_market', value: target.market || '', placeholder: '如 US', 'aria-label': '站点' })),
        field('币种', h('input', { type: 'text', id: rid + '_currency', value: target.currency || '', placeholder: '如 USD', 'aria-label': '币种' })),
        field('时区', h('input', { type: 'text', id: rid + '_tz', value: target.tz || '', placeholder: '如 Asia/Shanghai', 'aria-label': '时区' })),
        field('归因', h('input', { type: 'text', id: rid + '_attribution', value: target.attribution || '', placeholder: '如 7d', 'aria-label': '归因' })),
        field('产品归属（SIF 必填）', h('input', { type: 'text', id: rid + '_product', value: target.product || '', placeholder: '如 DEMO01', 'aria-label': '产品归属' })),
        h('div', { class: 'field' }, h('label', null, '\u00a0'), h('button', { type: 'button', class: 'btn', disabled: rec.patchBusy, onclick: function () { saveTarget(rec); } }, '保存范围修正'))),
      h('div', { class: 'sub' }, '修改后由后端重新校验并返回新 revision；确认必须使用最新 revision。')));

    // 日期
    const cands = dr.candidates || [];
    const dayNodes = [
      h('div', { class: 'kv-grid' },
        kv('识别日期', (dr.start_day || '—') + ' ~ ' + (dr.end_day || '—') + '（' + (dr.days === null || dr.days === undefined ? '—' : dr.days) + ' 天）'),
        kv('日期来源', DATE_SOURCE_LABELS[dr.date_source] || dr.date_source || '—'),
        kv('确认状态', dr.confidence === 'confirmed' ? '已确认' : '待确认（needs_confirm）')),
    ];
    if (dr.needs_confirm) {
      dayNodes.push(alertEl('warn', '日期/窗口尚未确认，暂不能确认导入。请选择候选日期，或人工填写起止日期后保存。', cands.join(' 或 ') || ''));
    }
    if (cands.length) {
      dayNodes.push(h('div', { class: 'candidate-btns', style: { marginTop: '6px' } },
        h('span', { class: 'sub' }, '候选日期：'),
        cands.map(function (c) {
          const parts = String(c).split('~');
          return h('button', { type: 'button', class: 'btn btn-sm', disabled: rec.patchBusy, onclick: function () {
            patchPreviewRecord(rec, { day_range: { start_day: parts[0], end_day: parts[1] || parts[0] } }, '已确认候选日期');
          } }, c);
        })));
    }
    dayNodes.push(h('div', { class: 'form-grid', style: { marginTop: '6px' } },
      field('开始日期（YYYY-MM-DD）', h('input', { type: 'date', id: rid + '_start', value: dr.start_day || '', 'aria-label': '开始日期' })),
      field('截止日期（YYYY-MM-DD）', h('input', { type: 'date', id: rid + '_end', value: dr.end_day || dr.start_day || '', 'aria-label': '截止日期' })),
      h('div', { class: 'field' }, h('label', null, '\u00a0'), h('button', { type: 'button', class: 'btn', disabled: rec.patchBusy, onclick: function () { saveDayRange(rec); } }, '保存日期修正'))));
    dayNodes.push(h('div', { class: 'sub' }, '广告报表可填起止日期（多日窗口需人工确认年份）；SIF 补日期只能指定单日。表内元数据优先，其次文件名，最后人工填写；不得用广告活动开始日期或导入日期替代报告日期。'));
    out.push(h('div', { class: 'file-section' }, h('div', { class: 'file-section-title' }, '日期 / 窗口修正'), dayNodes));

    // 产品与修正统计
    const products = p.products || [];
    const prodTable = products.length
      ? h('table', { class: 'mini-table' },
        h('thead', null, h('tr', null, h('th', null, '产品代码'), h('th', null, '行数'), h('th', null, '修正行数'), h('th', null, '修正明细（原值 → 修正值，依据，影响行数）'))),
        h('tbody', null, products.map(function (prod) {
          const corr = (prod.corrections || []).map(function (c) {
            return h('div', null, (c.from === null || c.from === undefined || c.from === '' ? '(空)' : c.from) + ' → ' + (c.to === null || c.to === undefined || c.to === '' ? '(空)' : c.to) + '（' + (c.basis || '—') + '，' + (c.rows || 0) + ' 行）');
          });
          return h('tr', null,
            h('td', { class: 'mono' }, prod.product_code || '—'),
            h('td', null, fmtNumber(prod.rows)),
            h('td', null, fmtNumber(prod.corrected_rows)),
            h('td', null, corr.length ? corr : '—'));
        })))
      : h('div', { class: 'sub' }, '无产品统计。');
    const entityCounts = p.entity_counts || null;
    const entityNodes = entityCounts ? h('div', { class: 'kv-grid', style: { marginTop: '6px' } },
      Object.keys(entityCounts).map(function (k) { return kv('实体：' + k, fmtNumber(entityCounts[k])); })) : null;
    const sifSummary = p.sif_summary || null;
    const sifNodes = sifSummary ? h('div', { class: 'kv-grid', style: { marginTop: '6px' } },
      kv('SIF 日期', (sifSummary.dates || []).join('、') || '—'),
      kv('关键词数', fmtNumber(sifSummary.keywords)),
      kv('子体数', fmtNumber(sifSummary.variants)),
      kv('未映射表头', (sifSummary.unmapped_headers || []).join('、') || '无')) : null;
    out.push(h('div', { class: 'file-section' },
      h('div', { class: 'file-section-title' }, '产品归属与修正统计（产品 ' + (products.map(function (x) { return x.product_code; }).filter(Boolean).join('、') || '—') + '）'),
      prodTable,
      (p.product_conflicts && p.product_conflicts.length) ? alertEl('warn', '产品归属冲突（同一活动内解析与兜底指向不同产品）：' + p.product_conflicts.map(objectSummary).join('；'), '请在下方产品映射或目标范围中修正后重新校验。') : null,
      (p.unknown_product_rows ? alertEl('warn', '有 ' + p.unknown_product_rows + ' 行产品未识别，将进入隔离范围「未识别」，不并入其他产品。', '可通过产品映射修正原值→产品代码。') : null),
      entityNodes, sifNodes));

    // 工作表 / 映射 / 覆盖范围
    const sheetOptions = p.sheet_options || [];
    const sheetNodes = [];
    if (sheetOptions.length) {
      const opts = sheetOptions.map(function (s) { return { value: s, label: s }; });
      sheetNodes.push(h('div', { class: 'form-grid' },
        field('工作表', selectEl({ id: rid + '_sheet', 'aria-label': '选择工作表' }, opts, file.sheet_name || sheetOptions[0], null)),
        h('div', { class: 'field' }, h('label', null, '\u00a0'), h('button', { type: 'button', class: 'btn', disabled: rec.patchBusy, onclick: function () { applySheet(rec); } }, '应用工作表'))));
    } else {
      sheetNodes.push(h('div', { class: 'sub' }, '工作表：' + (file.sheet_name || '—')));
    }
    sheetNodes.push(h('div', { class: 'form-grid', style: { marginTop: '6px' } },
      field('覆盖范围（coverage）', h('input', { type: 'text', id: rid + '_coverage', value: p.coverage || 'full', 'aria-label': '覆盖范围', style: { width: '140px' } })),
      h('div', { class: 'field' }, h('label', null, '\u00a0'), h('button', { type: 'button', class: 'btn', disabled: rec.patchBusy, onclick: function () { saveCoverage(rec); } }, '保存覆盖范围'))));
    const mappedList = Object.keys(mappedFields).length
      ? h('div', { class: 'kv-grid', style: { marginTop: '6px' } }, Object.keys(mappedFields).map(function (k) { return kv(k + ' ← 表头', mappedFields[k]); }))
      : h('div', { class: 'sub' }, '未提供字段映射明细。');
    sheetNodes.push(h('div', { class: 'kv-grid', style: { marginTop: '6px' } },
      kv('映射配置 ID', (mapping.profile_id || '—')),
      kv('映射来源', mapping.source || '—'),
      kv('表头指纹', h('span', { class: 'mono' }, shortHash(mapping.header_fingerprint))),
      kv('映射工作表', mapping.sheet || file.sheet_name || '—')));
    sheetNodes.push(mappedList);
    if (unmapped.length) sheetNodes.push(alertEl('warn', '未识别的表头（不参与汇总，保留原文）：' + unmapped.join('、'), '如为必需字段，请在下方表头映射中人工指定「字段=表头」。'));
    sheetNodes.push(h('div', { class: 'form-grid', style: { marginTop: '6px' } },
      h('div', { class: 'field', style: { flex: '1 1 100%' } },
        h('label', null, '表头映射（每行「字段=表头」）'),
        h('textarea', { id: rid + '_fieldmap', rows: '3', 'aria-label': '表头映射', placeholder: '例如：keyword_text=关键词文本' }, Object.keys(mappedFields).map(function (k) { return k + '=' + mappedFields[k]; }).join('\n')))));
    sheetNodes.push(h('div', { class: 'inline-actions' },
      h('button', { type: 'button', class: 'btn btn-sm', disabled: rec.patchBusy, onclick: function () { saveFieldMap(rec); } }, '保存表头映射')));
    sheetNodes.push(h('div', { class: 'form-grid', style: { marginTop: '6px' } },
      h('div', { class: 'field', style: { flex: '1 1 100%' } },
        h('label', null, '产品代码映射（每行「原值=修正值」，空修正值表示未识别）'),
        h('textarea', { id: rid + '_prodmapping', rows: '2', 'aria-label': '产品代码映射', placeholder: '例如：X=DEMO01' }, ''))));
    sheetNodes.push(h('div', { class: 'inline-actions' },
      h('button', { type: 'button', class: 'btn btn-sm', disabled: rec.patchBusy, onclick: function () { saveProductMapping(rec); } }, '保存产品映射'),
      h('span', { class: 'sub' }, '映射按行解析，留空的字段不发送。')));
    out.push(h('div', { class: 'file-section' }, h('div', { class: 'file-section-title' }, '工作表 / 字段与表头映射 / 覆盖范围'), sheetNodes));

    // 冲突
    const conflicts = p.conflicts || [];
    if (conflicts.length) {
      const nodes = conflicts.map(function (c) {
        const cid = c.id;
        const key = c.key || {};
        const rowsTable = h('table', { class: 'mini-table' },
          h('thead', null, h('tr', null, h('th', null, '源行号'), h('th', null, '标签'), h('th', null, '名次'), h('th', null, '状态'), h('th', null, '详情'), h('th', null, '选择'))),
          h('tbody', null, (c.rows || []).map(function (r) {
            const chosen = c.resolved_row === r.src_row;
            return h('tr', null,
              h('td', null, r.src_row),
              h('td', null, r.label || '—'),
              h('td', null, (r.position === null || r.position === undefined) ? '—' : r.position),
              h('td', null, RANK_STATUS_LABELS[r.status] || r.status || '—'),
              h('td', null, r.detail || '—'),
              h('td', null, h('button', { type: 'button', class: 'btn btn-sm ' + (chosen ? 'btn-primary' : ''), disabled: rec.patchBusy, onclick: function () {
                const patch = {}; patch[cid] = r.src_row;
                patchPreviewRecord(rec, { conflict_resolutions: patch }, '已确认冲突保留行');
              } }, chosen ? '已保留' : ('保留第 ' + r.src_row + ' 行'))));
          })));
        const patchDrop = {}; patchDrop[cid] = 'drop';
        return h('div', { class: 'conflict-card' + (c.resolved ? ' resolved' : '') },
          h('div', { class: 'field-row', style: { justifyContent: 'space-between' } },
            h('strong', null, '冲突 ' + cid + '：' + (key.term || '—') + '（子体 ' + (key.variant || '(空)') + ' · 日期 ' + (key.day || '—') + ' · 产品 ' + (key.product || '—') + '）'),
            h('span', { class: 'badge ' + (c.resolved ? 'badge-on' : 'badge-warn') }, c.resolved ? ('已解决：' + (c.resolved_row === 'drop' ? '全部丢弃' : '保留第 ' + c.resolved_row + ' 行')) : '待确认')),
          rowsTable,
          h('div', { class: 'inline-actions' },
            h('button', { type: 'button', class: 'btn btn-sm ' + (c.resolved_row === 'drop' ? 'btn-primary' : ''), disabled: rec.patchBusy, onclick: function () { patchPreviewRecord(rec, { conflict_resolutions: patchDrop }, '已确认丢弃该冲突'); } }, c.resolved_row === 'drop' ? '已丢弃' : '全部丢弃（drop）'),
            h('span', { class: 'sub' }, '同键（产品+日期+归一化词+子体）内容不同的重复行需人工确认保留哪一行或全部丢弃；不得自动挑最好名次。')));
      });
      out.push(h('div', { class: 'file-section' }, h('div', { class: 'file-section-title' }, '同键冲突处理（' + conflicts.length + '）'), nodes));
    }

    // 重复 / 同窗口
    const isDup = !!(dup.is_duplicate_file || dup.same_window_exists || conflict.exists);
    const dupNodes = [];
    if (isDup) {
      const msgParts = [];
      if (dup.is_duplicate_file) msgParts.push('该文件与已有批次内容相同（重复文件' + (dup.same_file_batch_id ? '：' + dup.same_file_batch_id : '') + '）。');
      if (dup.same_window_exists) msgParts.push('同窗口已存在版本，请选择处理方式；不会静默覆盖或重复写入。');
      dupNodes.push(alertEl('warn', msgParts.join(' '), '默认动作：' + (CONFLICT_CHOICE_LABELS[dup.default_action] || dup.default_action || 'skip')));
      dupNodes.push(h('div', { class: 'stat-line', style: { marginTop: '4px' } },
        h('span', { class: 'badge badge-accent' }, '新增 ' + (delta.added || 0)),
        h('span', { class: 'badge badge-accent' }, '变化 ' + (delta.changed || 0)),
        h('span', { class: 'badge badge-accent' }, '消失 ' + (delta.removed || 0)),
        h('span', { class: 'badge' }, '不变 ' + (delta.unchanged || 0)),
        (delta.retained !== undefined ? h('span', { class: 'badge' }, '保留未覆盖 ' + delta.retained) : null)));
      const versions = dup.same_window_versions || [];
      if (versions.length) {
        dupNodes.push(h('div', { class: 'table-wrap', style: { maxHeight: '24vh', marginTop: '6px' } },
          h('table', { class: 'mini-table' },
            h('thead', null, h('tr', null, h('th', null, '批次'), h('th', null, '产品'), h('th', null, '范围'), h('th', null, '版本'), h('th', null, '是否生效'), h('th', null, '批次状态'), h('th', null, '导入时间'))),
            h('tbody', null, versions.map(function (v) {
              return h('tr', null,
                h('td', { class: 'mono' }, v.batch_id || '—'),
                h('td', null, v.product || '—'),
                h('td', null, (v.start_day || '—') + ' ~ ' + (v.end_day || '—') + (v.days > 1 ? '（' + v.days + ' 天）' : '')),
                h('td', null, 'r' + (v.revision === null || v.revision === undefined ? '—' : v.revision)),
                h('td', null, v.active ? '生效' : '非生效'),
                h('td', null, BATCH_STATE_LABELS[v.batch_state] || v.batch_state || '—'),
                h('td', null, fmtDateTime(v.imported_at)));
            })))));
      }
      const choiceOpts = (dup.options || ['skip', 'override', 'save_inactive']).map(function (v) { return { value: v, label: CONFLICT_CHOICE_LABELS[v] || v }; });
      const choiceSelect = selectEl({ id: rid + '_conflictChoice', 'aria-label': '重复/冲突处理方式' }, choiceOpts, rec.conflictChoice || dup.default_action || 'skip', function (val) {
        rec.conflictChoice = val;
        persistQueue();
      });
      dupNodes.push(h('div', { class: 'form-grid', style: { marginTop: '6px' } },
        field('重复/同窗口处理方式（确认时提交）', choiceSelect),
        h('div', { class: 'field' }, h('label', null, '说明'), h('span', { class: 'sub' }, 'skip=跳过不新增生效版本；override=生成新版本并切换生效（旧版本保留）；save_inactive=另存为非生效批次，不改变当前生效版本。'))));
      if (p.kind === 'sif') dupNodes.push(h('div', { class: 'sub', style: { marginTop: '4px' } }, 'SIF 同日增量按合并处理：按所选方式落库，原有未被覆盖的关键词/子体保留。'));
    } else {
      dupNodes.push(alertEl('info', '未检测到重复文件或同窗口冲突。'));
    }
    out.push(h('div', { class: 'file-section' }, h('div', { class: 'file-section-title' }, '重复文件 / 同窗口冲突'), dupNodes));

    // 确认栏
    const can = !!p.can_confirm;
    const choice = rec.conflictChoice || dup.default_action || 'skip';
    const productCodes = (p.products || []).map(function (x) { return x.product_code; }).filter(Boolean);
    const summaryLine = '确认后将产生：' + (KIND_LABELS[p.kind] || p.kind) + '批次；产品 ' + (productCodes.join('、') || '未识别') +
      '；日期 ' + (dr.start_day || '—') + ' ~ ' + (dr.end_day || '—') + '（' + (dr.days === null || dr.days === undefined ? '—' : dr.days) + ' 天）' +
      '；行数 ' + (p.data_rows === null || p.data_rows === undefined ? '—' : p.data_rows) +
      '；重复/冲突处理：' + (CONFLICT_CHOICE_SHORT[choice] || choice) + '。';
    const confirmNodes = [h('div', { class: 'sub', style: { marginBottom: '6px' } }, summaryLine)];
    if (p.blocking_reasons && p.blocking_reasons.length && !can) {
      confirmNodes.push(alertEl('warn', '暂不能确认导入：' + p.blocking_reasons.map(function (b) { return b.message || ''; }).filter(Boolean).join('；'), '请先解决上方的错误/待确认项（日期、冲突、缺失表头等），修正后 revision 会更新。'));
    } else if (!can) {
      confirmNodes.push(alertEl('warn', '暂不能确认导入：预览尚未满足确认条件（存在错误或待确认项）。', '请先解决上方的错误/待确认项后重试。'));
    }
    confirmNodes.push(h('div', { class: 'inline-actions' },
      h('button', { type: 'button', class: 'btn btn-primary', disabled: rec.patchBusy || !can, title: can ? '查看确认摘要并导入' : '预览存在未解决的错误或待确认项，暂不能确认', onclick: function () { openConfirmModal(rec); } }, '确认导入'),
      h('button', { type: 'button', class: 'btn btn-outline-danger', disabled: rec.patchBusy, onclick: function () { cancelPreviewRecord(rec); } }, '取消预览（丢弃）'),
      h('button', { type: 'button', class: 'btn', disabled: rec.patchBusy, onclick: function () { loadPreviewRecord(rec); } }, '刷新预览')));
    out.push(h('div', { class: 'file-section' }, h('div', { class: 'file-section-title' }, '确认导入'), confirmNodes));
    return out;
  }

  function buildQueueCard(rec) {
    const kind = rec.preview ? rec.preview.kind : null;
    const phaseBadgeClass = { uploading: 'badge-accent', job: 'badge-accent', preview: 'badge-warn', confirming: 'badge-accent', done: 'badge-active', failed: 'badge-revoked', cancelled: 'badge-inactive' }[rec.phase] || '';
    const actions = [];
    if (rec.phase === 'job' && rec.job && rec.job.cancellable && rec.previewId) {
      actions.push(h('button', { type: 'button', class: 'btn btn-sm btn-outline-danger', onclick: function () { cancelPreviewRecord(rec); } }, '取消解析'));
    }
    if (rec.phase === 'preview') {
      actions.push(h('button', { type: 'button', class: 'btn btn-sm', disabled: rec.patchBusy, onclick: function () { loadPreviewRecord(rec); } }, '刷新预览'));
      actions.push(h('button', { type: 'button', class: 'btn btn-sm btn-outline-danger', disabled: rec.patchBusy, onclick: function () { cancelPreviewRecord(rec); } }, '取消预览'));
    }
    if (rec.phase === 'failed') {
      const hasFile = app.queueFiles.has(rec.id);
      actions.push(h('button', { type: 'button', class: 'btn btn-sm btn-primary', disabled: !hasFile, title: hasFile ? '重新上传并解析该文件' : '页面刷新后原文件已不在内存中，请重新选择该文件上传', onclick: function () { startPreviewUpload(rec); } }, '重试'));
      actions.push(h('button', { type: 'button', class: 'btn btn-sm', onclick: function () { removeQueueRecord(rec); } }, '移除'));
    }
    if (rec.phase === 'done' || rec.phase === 'cancelled') {
      actions.push(h('button', { type: 'button', class: 'btn btn-sm', onclick: function () { removeQueueRecord(rec); } }, '移除'));
    }
    if (rec.phase === 'confirming') {
      actions.push(h('span', { class: 'badge badge-warn' }, '写入中，不可中断'));
    }
    const children = [
      h('div', { class: 'file-card-head' },
        h('div', { class: 'file-card-title' },
          h('span', { style: { wordBreak: 'break-all' } }, rec.fileName),
          h('span', { class: 'badge badge-' + (kind === 'sif' ? 'sif' : 'ads') }, KIND_LABELS[kind] || (kind || '文件')),
          h('span', { class: 'badge ' + phaseBadgeClass }, queuePhaseLabel(rec)),
          rec.fileSize ? h('span', { class: 'sub' }, fmtNumber(rec.fileSize) + ' 字节') : null,
          rec.createdAt ? h('span', { class: 'sub' }, '加入时间 ' + fmtDateTime(rec.createdAt)) : null),
        h('div', { class: 'file-card-actions' }, actions)),
    ];
    if (rec.phase === 'uploading') {
      children.push(h('div', { class: 'progress-box' }, h('div', { class: 'pb-line' }, h('span', { class: 'spinner', 'aria-hidden': 'true' }), h('span', null, '正在上传文件并创建预览任务…'))));
    } else if (rec.phase === 'job') {
      children.push(rec.job ? buildJobProgress(rec.job, '预览解析') : h('div', { class: 'progress-box' }, h('div', { class: 'pb-line' }, h('span', { class: 'spinner', 'aria-hidden': 'true' }), h('span', null, '已提交预览任务，等待开始…')), h('div', { class: 'sub' }, '可切换页面；任务进度由后端 job 保持，不会丢失。')));
    } else if (rec.phase === 'confirming') {
      children.push(rec.confirmJob ? buildJobProgress(rec.confirmJob, '确认导入') : h('div', { class: 'progress-box' }, h('div', { class: 'pb-line' }, h('span', { class: 'spinner', 'aria-hidden': 'true' }), h('span', null, '已提交确认任务，等待开始…'))));
      if (rec.confirmJob && (rec.confirmJob.cancellable === false || rec.confirmJob.stage === 'writing' || rec.confirmJob.stage === 'indexing')) {
        children.push(alertEl('warn', '正在写入正式数据，提交阶段不可中断，请稍候…'));
      }
    } else if (rec.phase === 'failed') {
      children.push(alertEl('error', '处理失败：' + (rec.error ? rec.error.message : '未知错误'), errorMeta(rec.error),
        app.queueFiles.has(rec.id) ? null : h('div', { class: 'alert-actions' }, h('span', { class: 'sub' }, '页面刷新后原文件已不在内存中；请重新选择该文件上传。'))));
    } else if (rec.phase === 'cancelled') {
      children.push(alertEl('info', '已取消预览/解析：临时文件与缓存已清理，正式数据未改变。'));
    } else if (rec.phase === 'done') {
      children.push(alertEl('success', '确认导入完成：结果批次 ' + (rec.resultBatchId || '—') + '。', '请到下方批次列表查看生效/非生效状态；如需回退可在批次列表中撤销。',
        h('div', { class: 'alert-actions' }, h('button', { type: 'button', class: 'btn btn-sm', onclick: function () { refreshDataView(true); } }, '查看批次列表（下方）'))));
    } else if (rec.phase === 'preview' && rec.preview) {
      children.push.apply(children, buildPreviewSections(rec));
    }
    return h('div', { class: 'file-card', id: 'qcard-' + rec.id, 'data-phase': rec.phase }, children);
  }

  function buildDropZone() {
    const input = h('input', { type: 'file', id: 'fileInput', multiple: true, accept: '.xlsx' });
    input.addEventListener('change', function (e) {
      handleFiles(e.target.files);
      e.target.value = '';
    });
    const dz = h('div', { class: 'dropzone', id: 'dropZone', 'aria-label': '上传广告报表或 SIF 文件' },
      h('div', { class: 'dz-title' }, '拖拽 .xlsx 文件到此处，或点击选择文件（支持多选）'),
      h('div', { class: 'dz-hint' }, '广告报表与 SIF 自然位文件均可；任意目录直接拖入，不要求复制到 input/。每个文件独立识别、独立预览、独立失败重试；切换页面不丢任务进度（后端 job 保持）。'),
      h('div', { class: 'dz-actions' },
        h('button', { type: 'button', class: 'btn btn-primary', onclick: function () { input.click(); } }, '选择文件（支持多选 .xlsx）'),
        input));
    dz.addEventListener('dragenter', function (e) { e.preventDefault(); dz.classList.add('drag'); });
    dz.addEventListener('dragover', function (e) { e.preventDefault(); dz.classList.add('drag'); });
    dz.addEventListener('dragleave', function (e) { if (e.target === dz || !dz.contains(e.relatedTarget)) dz.classList.remove('drag'); });
    dz.addEventListener('drop', function (e) {
      e.preventDefault();
      dz.classList.remove('drag');
      handleFiles(e.dataTransfer && e.dataTransfer.files);
    });
    return dz;
  }
  async function handleFiles(fileList) {
    const files = Array.prototype.slice.call(fileList || []);
    if (!files.length) return;
    for (const file of files) {
      const rec = createQueueRecord(file);
      app.queue.unshift(rec);
      app.queueFiles.set(rec.id, file);
      if (!/\.xlsx$/i.test(file.name || '')) {
        failRecord(rec, makeUiError('UNSUPPORTED_FILE_TYPE', '仅支持 .xlsx 格式的报表文件。', '请在 Excel/WPS 中将文件另存为 .xlsx 后重新上传。'));
        continue;
      }
      if (!file.size) {
        failRecord(rec, makeUiError('EMPTY_FILE', '上传的文件内容为空。', '请选择有效的 .xlsx 报表文件后重试。'));
        continue;
      }
      persistQueue();
      refreshDataView(true);
      startPreviewUpload(rec);
    }
  }

  async function reloadBatches() {
    const f = app.data || defaultsData();
    const query = {};
    if (f.batch_kind) query.kind = f.batch_kind;
    if (f.batch_state) query.state = f.batch_state;
    if (f.batch_product) query.product = f.batch_product;
    try {
      const data = await api('/batches', { query: query });
      app.batches = data.items || [];
      app.batchesError = null;
    } catch (err) {
      app.batchesError = err;
    }
    app.batchesLoaded = true;
  }
  async function reloadBackups() {
    try {
      const data = await api('/backups');
      app.backups = data.items || [];
      app.backupsDir = data.backups_dir || '';
      app.backupsMeta = {
        full_backup_supported: data.full_backup_supported === true,
        restore_supported: data.restore_supported === true,
      };
      app.backupsError = null;
    } catch (err) {
      app.backupsError = err;
    }
  }
  function setDataBatchFilter(key, value) {
    app.data[key] = value;
    saveDataFilters();
    reloadBatches().then(function () { refreshDataView(true); });
  }
  async function openRevokeModal(batch) {
    let impact = null;
    try {
      impact = await api('/batches/' + encodeURIComponent(batch.id) + '/impact');
    } catch (err) {
      toast('获取撤销影响失败：' + errorText(err), 'error');
      return;
    }
    const willRevoke = impact.will_revoke || [];
    const restores = impact.restores || [];
    const warnings = impact.warnings || [];
    const affected = impact.affected || {};
    const content = h('div', null,
      h('div', { class: 'kv-grid' },
        kv('批次', batch.id), kv('文件', batch.file_name), kv('类型', KIND_LABELS[batch.kind] || batch.kind), kv('当前状态', BATCH_STATE_LABELS[batch.state] || batch.state)),
      h('div', { class: 'file-section' },
        h('div', { class: 'file-section-title' }, '将失活的当前生效快照（' + willRevoke.length + '）'),
        willRevoke.length
          ? h('ul', { class: 'revoke-list' }, willRevoke.map(function (s) {
            return h('li', null, (s.product || '—') + ' · ' + (s.series === 'sif' ? 'SIF' : '广告') + ' · ' + (s.start_day || '—') + ' ~ ' + (s.end_day || '—') + (s.days > 1 ? '（' + s.days + ' 天）' : '') + ' · revision ' + (s.revision === null || s.revision === undefined ? '—' : s.revision) + ' · 覆盖 ' + (s.coverage || '—'));
          }))
          : h('div', { class: 'sub' }, '无当前生效快照（非生效批次撤销不会影响当前生效数据）。')),
      h('div', { class: 'file-section' },
        h('div', { class: 'file-section-title' }, '将恢复为生效的旧版本（' + restores.length + '）'),
        restores.length
          ? h('ul', { class: 'revoke-list' }, restores.map(function (r) {
            return h('li', null, (r.product || '—') + ' · ' + (r.series === 'sif' ? 'SIF' : '广告') + ' · ' + (r.start_day || '—') + ' ~ ' + (r.end_day || '—') + ' · revision ' + (r.revision === null || r.revision === undefined ? '—' : r.revision) + ' · 来源批次 ' + (r.batch_id || '—'));
          }))
          : h('div', { class: 'sub' }, '无可用旧版本：撤销后该窗口暂无生效数据。')),
      h('div', { class: 'file-section' },
        h('div', { class: 'file-section-title' }, '受影响范围'),
        h('div', { class: 'kv-grid' },
          kv('受影响产品', (affected.products || []).join('、') || '无'),
          kv('受影响日期', (affected.days || []).join('、') || '无'),
          kv('关联导出数量', (affected.exports || []).length))),
      warnings.length ? h('div', { class: 'file-section' }, warnings.map(function (w) { return issueAlert(w, 'warn'); })) : null,
      alertEl('warn', '撤销前请确认上述影响。撤销后批次状态变为「已撤销」；重复撤销会返回冲突且不会再次回退数据。'));
    openModal({
      title: '撤销前影响预览：' + batch.id,
      wide: true,
      content: content,
      actions: [
        { label: '取消', onClick: function (ctx) { ctx.close(); } },
        {
          label: '确认撤销', danger: true,
          onClick: async function (ctx) {
            try {
              await api('/batches/' + encodeURIComponent(batch.id) + '/revoke', { method: 'POST', json: { idempotency_key: genKey(), confirm: true } });
              ctx.close();
              toast('已撤销批次：' + batch.id, 'success');
              await reloadBatches();
              await refreshScopes({ silent: true });
              refreshDataView(true);
            } catch (err) {
              ctx.showError(err);
              if (err.code === 'batch_already_revoked' || err.status === 409) {
                await reloadBatches();
                refreshDataView(true);
              }
              return false;
            }
          },
        },
      ],
    });
  }
  function buildBatchesPanel() {
    const f = app.data || defaultsData();
    const products = new Set();
    for (const s of app.scopes || []) if (s.product) products.add(s.product);
    for (const b of app.batches || []) for (const sc of b.affected_scopes || []) if (sc.product) products.add(sc.product);
    const productOpts = [{ value: '', label: '全部产品' }].concat(Array.from(products).sort().map(function (p) { return { value: p, label: p }; }));
    const filtersRow = h('div', { class: 'filters' },
      field('批次类型', selectEl({ 'aria-label': '批次类型筛选' }, [{ value: '', label: '全部' }, { value: 'ads', label: '广告报表' }, { value: 'sif', label: 'SIF 自然位' }], f.batch_kind || '', function (v) { setDataBatchFilter('batch_kind', v); })),
      field('批次状态', selectEl({ 'aria-label': '批次状态筛选' }, [{ value: '', label: '全部' }, { value: 'active', label: '生效' }, { value: 'inactive', label: '非生效' }, { value: 'revoked', label: '已撤销' }], f.batch_state || '', function (v) { setDataBatchFilter('batch_state', v); })),
      field('产品', selectEl({ 'aria-label': '批次产品筛选' }, productOpts, f.batch_product || '', function (v) { setDataBatchFilter('batch_product', v); })),
      h('div', { class: 'field' }, h('label', null, '\u00a0'), h('button', { type: 'button', class: 'btn', onclick: function () { handleRoute(); } }, '刷新批次')));

    const nodes = [filtersRow];
    if (app.batchesError) {
      nodes.push(errorBox(app.batchesError, function () { handleRoute(); }));
    }
    const items = app.batches || [];
    if (!items.length) {
      nodes.push(h('div', { class: 'empty-state', style: { padding: '18px' } },
        h('h3', null, '暂无导入批次'),
        h('p', null, '拖入或选择 .xlsx 文件，预览并确认导入后，这里会显示批次、影响范围与快照版本；支持撤销前影响预览。')));
    } else {
      const rows = items.map(function (b) {
        const stateCls = BATCH_STATE_CLASS[b.state] || 'badge-inactive';
        const snaps = (b.snapshots || []).map(function (s) {
          return h('div', null, (s.start_day || '—') + ' ~ ' + (s.end_day || '—') + (s.days > 1 ? '（' + s.days + ' 天）' : '') + ' · r' + (s.revision === null || s.revision === undefined ? '—' : s.revision) + ' · ' + (s.active ? '生效' : '非生效') + ' · ' + (s.coverage || '—'));
        });
        const ops = b.state === 'revoked'
          ? h('span', { class: 'sub' }, '已撤销于 ' + fmtDateTime(b.revoked_at) + '（不可重复撤销）')
          : h('button', { type: 'button', class: 'btn btn-sm btn-outline-danger', onclick: function () { openRevokeModal(b); } }, '撤销…');
        return h('tr', null,
          h('td', { class: 'wrap' },
            h('div', { class: 'term-label' }, b.file_name || '—'),
            h('div', { class: 'term-key' }, b.id + ' · ' + shortHash(b.file_hash))),
          h('td', null, h('span', { class: 'badge badge-' + (b.kind === 'sif' ? 'sif' : 'ads') }, KIND_LABELS[b.kind] || b.kind)),
          h('td', { class: 'nowrap' }, fmtDateTime(b.imported_at)),
          h('td', { class: 'num' }, fmtNumber(b.row_count)),
          h('td', null, h('span', { class: 'badge ' + stateCls }, BATCH_STATE_LABELS[b.state] || b.state)),
          h('td', null, (b.affected_scopes || []).map(function (sc) { return h('div', null, (sc.product || '未识别') + '（' + (sc.store || '—') + '/' + (sc.market || '—') + '）'); })),
          h('td', null, h('div', { class: 'snapshot-list' }, snaps.length ? snaps : '—')),
          h('td', { class: 'wrap sub' },
            b.duplicate_of ? h('div', null, '重复于批次 ' + b.duplicate_of) : null,
            b.state === 'revoked' ? h('div', null, '撤销时间：' + fmtDateTime(b.revoked_at)) : null,
            (!b.duplicate_of && b.state !== 'revoked') ? '—' : null),
          h('td', null, ops));
      });
      nodes.push(h('div', { class: 'table-wrap', style: { maxHeight: '50vh' } },
        h('table', { class: 'data' },
          h('thead', null, h('tr', null,
            h('th', null, '文件 / 批次'), h('th', null, '类型'), h('th', null, '导入时间'), h('th', { class: 'num' }, '行数'),
            h('th', null, '状态'), h('th', null, '影响范围'), h('th', null, '快照版本'), h('th', null, '重复/撤销信息'), h('th', null, '操作'))),
          h('tbody', null, rows))));
    }
    return h('div', { class: 'panel' },
      h('div', { class: 'panel-title-row' },
        h('div', null, h('div', { class: 'panel-title' }, '导入批次'),
          h('div', { class: 'panel-sub' }, '批次状态：生效 / 非生效 / 已撤销；撤销前先查看影响预览（将失活快照、将恢复的旧版本或「撤销后无数据」、受影响产品/日期）。')),
        h('span', { class: 'badge badge-accent' }, '共 ' + items.length + ' 个批次')),
      nodes);
  }
  function restoreTargetsText(targets) {
    const map = { db: '数据库（db）', sources: '受管原件（sources/）', exports: '导出文件（exports/）' };
    return (targets || []).map(function (x) { return map[x] || x; }).join('、') || '—';
  }
  function restoreChecksText(checks) {
    const c = checks || {};
    const label = { manifest_ok: '清单', files_ok: '文件摘要', integrity_ok: '数据库完整性', foreign_keys_ok: '外键', settings_ok: '设置一致性', version_ok: '版本兼容' };
    const parts = [];
    for (const k of Object.keys(label)) {
      if (c[k] === undefined) continue;
      parts.push((c[k] ? '✓ ' : '✗ ') + label[k]);
    }
    if (c.settings_count !== undefined) parts.push('设置 ' + c.settings_count + ' 项');
    return parts.join(' · ') || '—';
  }
  function restoreCountsTable(counts) {
    const map = { scope: '产品范围', batch: '导入批次', snapshot: '快照', ad_row: '广告行', rank_day: '自然位日行', tracked: '重点词', rule_set: '规则集', review: '复核草稿', export_run: '导出记录', action: '动作' };
    const entries = Object.keys(map).filter(function (k) { return counts && counts[k] !== undefined; });
    if (!entries.length) return h('div', { class: 'sub' }, '无计数信息。');
    return h('table', { class: 'mini-table restore-counts-table' },
      h('thead', null, h('tr', null, h('th', null, '数据表'), h('th', { class: 'num' }, '恢复后行数'))),
      h('tbody', null, entries.map(function (k) { return h('tr', null, h('td', null, map[k] + '（' + k + '）'), h('td', { class: 'num' }, String(counts[k]))); })));
  }
  function restoreConflictsTable(conflicts) {
    const map = { scope: '产品范围', batch: '导入批次', snapshot: '快照', ad_row: '广告行', rank_day: '自然位日行', tracked: '重点词', rule_set: '规则集', review: '复核草稿', export_run: '导出记录', action: '动作' };
    const items = conflicts || [];
    if (!items.length) return h('div', { class: 'sub' }, '当前库与备份均无业务数据计数差异。');
    return h('table', { class: 'mini-table restore-conflicts-table' },
      h('thead', null, h('tr', null, h('th', null, '数据表'), h('th', { class: 'num' }, '当前库'), h('th', { class: 'num' }, '恢复备份'), h('th', { class: 'num' }, '变化'))),
      h('tbody', null, items.map(function (c) {
        const delta = Number(c.delta || 0);
        const deltaText = (delta > 0 ? '+' : '') + String(delta);
        return h('tr', null, h('td', null, (map[c.table] || c.table) + '（' + c.table + '）'), h('td', { class: 'num' }, String(c.current === undefined ? '—' : c.current)), h('td', { class: 'num' }, String(c.backup === undefined ? '—' : c.backup)), h('td', { class: 'num' }, delta === 0 ? '0' : deltaText));
      })));
  }
  function restoreStatus(message, kind, detail) {
    return alertEl(kind || 'info', message, detail || '');
  }
  function buildRestorePreviewContent(backup, preview, statusBox) {
    const p = preview || {};
    const nodes = [];
    nodes.push(alertEl('warn', '恢复是危险操作：确认后将按恢复范围替换当前受管数据目录，且不可撤销（恢复前若有数据会自动生成完整备份，可在备份列表再次恢复以回滚）。', '请先核对下方备份信息、恢复范围、版本、冲突与警告，再点击「确认恢复（替换当前数据）」。'));
    nodes.push(h('div', { class: 'kv-grid', id: 'restorePreviewInfo' },
      kv('备份编号', p.backup_id || backup.backup_id || '—'),
      kv('文件名', p.file_name || backup.file_name || '—'),
      kv('备份类型', backupTypeInfo(backup).label),
      kv('格式版本', 'v' + (p.format_version === undefined ? (backup.format_version === undefined ? '—' : backup.format_version) : p.format_version)),
      kv('备份创建时间', fmtDateTime(p.created_at || backup.created_at)),
      kv('备份大小', fmtNumber(p.backup_size_bytes || backup.size_bytes) + ' 字节'),
      kv('备份程序版本 / DB 版本', (p.backup_app_version || backup.app_version || '—') + ' / schema v' + (p.backup_schema_version === undefined ? '—' : p.backup_schema_version)),
      kv('当前 DB 版本（预览）', 'schema v' + (p.current && p.current.schema_version !== undefined && p.current.schema_version !== null ? p.current.schema_version : '—') + ((p.upgrade_required) ? '（恢复时会升级备份数据库）' : '')),
      kv('包含内容', backupIncludesText(p.includes || backup.includes)),
      kv('恢复范围（将替换）', restoreTargetsText(p.restore_targets || [])),
      kv('原件 / 导出文件数量', '原件 ' + (p.sources_in_backup === undefined ? '—' : p.sources_in_backup) + ' 个 · 导出 ' + (p.exports_in_backup === undefined ? '—' : p.exports_in_backup) + ' 个 · 原件清单 ' + (p.sources_inventory_count === undefined ? '—' : p.sources_inventory_count) + ' 条'),
      kv('备份 SHA256', p.backup_sha256 || backup.sha256 || '—'),
      kv('预览编号', p.preview_id || '—'),
      kv('预览时间', fmtDateTime(p.previewed_at))));
    nodes.push(alertEl('info', '恢复前试恢复校验：' + restoreChecksText(p.checks), '校验在临时目录完成，预览阶段不会修改当前数据；确认时会再次校验备份摘要、版本与任务忙状态。'));
    if (p.upgrade_required) nodes.push(alertEl('warn', '备份数据库版本低于当前程序：恢复时会先在临时目录升级备份数据库并复检完整性/外键/设置，再切换当前数据。'));
    if (Array.isArray(p.missing_originals) && p.missing_originals.length) {
      nodes.push(alertEl('warn', '备份清单中有 ' + p.missing_originals.length + ' 个原件未在备份文件中找到（可能原件原本缺失）：', p.missing_originals.slice(0, 10).join('、')));
    }
    nodes.push(h('div', { class: 'file-section' }, h('div', { class: 'file-section-title' }, '数据范围与冲突（当前库 vs 备份）'),
      restoreConflictsTable(p.conflicts),
      h('div', { class: 'sub', style: { marginTop: '4px' } }, '恢复后行数预览：'),
      restoreCountsTable(p.to_restore && p.to_restore.counts)));
    nodes.push(h('div', { class: 'file-section' }, h('div', { class: 'file-section-title' }, '当前库保护'),
      alertEl((p.current_protection && p.current_protection.auto_backup) ? 'info' : 'warn',
        (p.current_protection && p.current_protection.auto_backup) ? '当前库有数据：确认恢复前会自动完整备份当前数据到受管 backups/。' : '当前库无业务数据：不会生成恢复前自动备份。',
        (p.current_protection && p.current_protection.message) || '当前数据目录在恢复失败时保留/回退。')));
    const warnings = p.warnings || [];
    if (warnings.length) {
      nodes.push(h('div', { class: 'file-section', id: 'restorePreviewWarnings' }, h('div', { class: 'file-section-title' }, '警告与提示（' + warnings.length + '）'),
        h('ul', { class: 'issue-list' }, warnings.map(function (w) { return h('li', null, w); }))));
    }
    if (statusBox) nodes.push(statusBox);
    return h('div', { class: 'restore-preview' }, nodes);
  }
  function openRestorePreviewModal(backup, preview) {
    const statusBox = h('div', { id: 'restoreStatus', class: 'restore-status', hidden: true });
    const content = buildRestorePreviewContent(backup, preview, statusBox);
    function setStatus(kind, message, detail) {
      statusBox.hidden = false;
      statusBox.replaceChildren(restoreStatus(message, kind, detail));
    }
    const actions = [
      { label: '取消（不恢复）', onClick: function (ctx) { ctx.close(); app.restore.preview = null; } },
    ];
    if (preview.can_confirm !== false) {
      actions.push({
        label: '确认恢复（替换当前数据）', danger: true, primary: true, onClick: async function (ctx) {
          setStatus('info', '恢复处理中…请勿关闭页面或刷新；正在再次校验备份、自动备份当前数据并切换受管数据目录。', '调用 POST /api/v1/restore/confirm；不会访问外部网络。');
          const payload = {
            backup_id: preview.backup_id || backup.backup_id,
            preview_id: preview.preview_id,
            confirm: true,
            file_name: preview.file_name || backup.file_name,
          };
          try {
            const res = await api('/restore/confirm', { method: 'POST', json: payload });
            ctx.close();
            app.restore.preview = null;
            app.restore.previewBusy = null;
            app.restore.previewError = null;
            app.restore.confirmError = null;
            app.restore.result = res;
            toast('恢复完成：' + (res.backup_id || '') + '（schema v' + (res.schema_version === null || res.schema_version === undefined ? '—' : res.schema_version) + '）', 'success');
            await refreshAfterRestore();
            openRestoreResultModal(res);
          } catch (err) {
            app.restore.confirmError = err;
            setStatus('error', '恢复失败：' + (err.message || errorText(err)),
              ['错误码：' + (err.code || '—'), err.hint || '', '当前数据目录未被替换；如切换阶段失败已回退并保留原数据目录，恢复前自动备份（如有）仍在 backups/ 中。'].filter(Boolean).join(' · '));
            ctx.showError(err);
            toast('恢复失败：' + errorText(err), 'error');
            return false;
          }
        },
      });
    }
    openModal({
      title: '恢复预览：' + (preview.backup_id || backup.backup_id || ''),
      wide: true,
      content: content,
      actions: actions,
    });
  }
  function openRestoreResultModal(res) {
    const r = res || {};
    const pre = r.pre_restore_backup || null;
    const nodes = [
      alertEl('success', '恢复完成：当前数据已切换为备份内容。' + (pre ? '恢复前已自动完整备份当前数据（' + pre.backup_id + '），如发现异常可在备份列表再次恢复该备份回滚。' : ''), r.message || ''),
      h('div', { class: 'kv-grid', id: 'restoreResultInfo' },
        kv('状态', r.status === 'restored' ? '恢复成功（restored）' : (r.status || '—')),
        kv('恢复时间', fmtDateTime(r.restored_at)),
        kv('来源备份编号', r.backup_id || '—'),
        kv('恢复范围', restoreTargetsText(r.restore_targets)),
        kv('格式版本', r.format_version === undefined ? '—' : 'v' + r.format_version),
        kv('恢复后 schema 版本', r.schema_version === null || r.schema_version === undefined ? '—' : 'v' + r.schema_version),
        kv('原件 / 导出', (r.sources_kept_current ? '保留当前原件/导出（最小备份仅恢复数据库）' : ('原件恢复 ' + (r.sources_restored || 0) + ' 个 · 导出恢复 ' + (r.exports_restored || 0) + ' 个'))),
        kv('恢复后校验', restoreChecksText(r.checks)),
        pre ? kv('恢复前自动完整备份', (pre.backup_id || '—') + '（' + fmtDateTime(pre.created_at) + '，' + fmtNumber(pre.size_bytes) + ' 字节）') : null),
      h('div', { class: 'file-section' }, h('div', { class: 'file-section-title' }, '恢复后数据计数'), restoreCountsTable(r.counts)),
      (r.warnings && r.warnings.length) ? h('div', { class: 'file-section' }, h('div', { class: 'file-section-title' }, '警告与提示'), h('ul', { class: 'issue-list' }, r.warnings.map(function (w) { return h('li', null, w); }))) : null,
    ];
    openModal({ title: '恢复成功', wide: true, content: h('div', null, nodes), actions: [{ label: '关闭', autoClose: true, onClick: function () { return true; } }] });
  }
  async function refreshAfterRestore() {
    app.batchesLoaded = false;
    app.batches = []; app.batchesError = null;
    app.rulesPage.selectedId = null; app.rulesPage.selected = null; app.rulesPage.effective = null;
    app.rulesPage.allItems = []; app.rulesPage.items = []; app.rulesPage.error = null; app.rulesPage.globalSwitchError = null; app.rulesPage.simulateResult = null; app.rulesPage.simulateError = null;
    app.exportsPage.reviewId = ''; app.exportsPage.review = null; app.exportsPage.reviewError = null; app.exportsPage.preview = null; app.exportsPage.previewStale = false;
    app.exportsPage.exportJob = null; app.exportsPage.exportJobId = null; app.exportsPage.detailExportId = ''; app.exportsPage.detail = null; app.exportsPage.checks = null;
    app.exportsPage.publishedRulesets = []; app.exportsPage.snapshots = []; app.exportsPage.effective = null;
    app.settingsPage.data = null; app.settingsPage.error = null; app.settingsPage.saveError = null; app.settingsPage.saveResult = null; app.settingsPage.fieldErrors = {};
    initFilters();
    app.restore.previewBusy = null; app.restore.previewError = null;
    try { lsSet('exports.review_id.' + scopeKey(), ''); } catch (e) { /* 忽略 */ }
    await loadHealth();
    await refreshScopes();
    await reloadBackups();
    await handleRoute();
  }
  async function startRestorePreview(backup) {
    const rs = app.restore;
    if (!backup || backup.valid === false || rs.previewBusy) return;
    rs.previewBusy = backup.backup_id;
    rs.previewError = null;
    refreshDataView(true);
    try {
      const res = await api('/restore/preview', { method: 'POST', json: { backup_id: backup.backup_id, file_name: backup.file_name } });
      rs.previewBusy = null;
      rs.preview = res;
      refreshDataView(true);
      openRestorePreviewModal(backup, res);
    } catch (err) {
      rs.previewBusy = null;
      rs.previewError = err;
      refreshDataView(true);
      toast('恢复预览失败：' + errorText(err), 'error');
    }
  }
  function buildRestoreResultSummary(res) {
    if (!res) return null;
    return h('div', { class: 'file-section', id: 'restoreResultPanel' },
      alertEl('success', '最近一次恢复成功：' + (res.backup_id || '—') + '（' + fmtDateTime(res.restored_at) + '，schema v' + (res.schema_version === null || res.schema_version === undefined ? '—' : res.schema_version) + '）',
        '恢复范围：' + restoreTargetsText(res.restore_targets) + (res.pre_restore_backup ? ' · 恢复前自动备份：' + (res.pre_restore_backup.backup_id || '—') : '')),
      h('div', { class: 'sub' }, '恢复后校验：' + restoreChecksText(res.checks) + '；页面数据与健康状态已刷新。'));
  }
  function buildBackupPanel() {
    const items = app.backups || [];
    const meta = app.backupsMeta || {};
    const rs = app.restore || {};
    const nodes = [];
    if (app.backupsError) nodes.push(errorBox(app.backupsError, function () { handleRoute(); }));
    if (rs.previewError) nodes.push(h('div', { id: 'restorePreviewError', class: 'file-section' }, errorBox(rs.previewError, null)));
    const resultSummary = buildRestoreResultSummary(rs.result);
    if (resultSummary) nodes.push(resultSummary);
    const typeCounts = { full: 0, minimal: 0 };
    for (const b of items) typeCounts[backupTypeInfo(b).key] += 1;
    if (!items.length && !app.backupsError) {
      nodes.push(alertEl('info', '暂无备份记录。可点击「普通备份（最小）」或「完整备份（含原件/导出）」生成首份备份；备份仅保存在本地受管 backups/ 目录，不提供任意路径上传/下载，也不上传外部网络。'));
    } else if (items.length) {
      nodes.push(h('div', { class: 'sub', style: { marginBottom: '4px' } }, '共 ' + items.length + ' 个受管备份（完整 ' + typeCounts.full + ' · 普通 ' + typeCounts.minimal + '）；有效备份可点击「恢复…」查看预览，恢复前需明确确认。'));
      nodes.push(h('div', { class: 'backup-list table-wrap', style: { maxHeight: '38vh' }, id: 'backupListTable' },
        h('table', { class: 'data' },
          h('thead', null, h('tr', null,
            h('th', null, '备份编号'), h('th', null, '类型'), h('th', null, '创建时间'), h('th', { class: 'num' }, '大小'), h('th', null, '包含内容'), h('th', null, '警告 / 说明'), h('th', null, '有效性'), h('th', null, '操作'))),
          h('tbody', null, items.map(function (b) {
            const typeInfo = backupTypeInfo(b);
            const valid = b.valid !== false;
            const busy = rs.previewBusy === b.backup_id;
            const canRestore = valid && meta.restore_supported !== false;
            const restoreBtn = canRestore
              ? h('button', { type: 'button', class: 'btn btn-sm btn-outline-danger restore-btn', 'data-backup-id': b.backup_id, disabled: !!rs.previewBusy, title: '先调用恢复预览，再明确确认后才会恢复；不会修改当前数据', onclick: function () { startRestorePreview(b); } }, busy ? '预览中…' : '恢复…')
              : h('span', { class: 'sub' }, valid ? '当前服务未启用恢复' : '备份无效，无法恢复');
            return h('tr', { 'data-backup-id': b.backup_id, 'data-backup-type': typeInfo.key, 'data-backup-valid': valid ? 'true' : 'false' },
              h('td', { class: 'mono' }, b.backup_id || '—'),
              h('td', null, h('span', { class: 'badge ' + typeInfo.badge, title: typeInfo.hint }, typeInfo.label)),
              h('td', { class: 'nowrap' }, fmtDateTime(b.created_at)),
              h('td', { class: 'num' }, fmtNumber(b.size_bytes) + ' 字节'),
              h('td', { class: 'wrap' }, backupIncludesText(b.includes), b.sources_included ? h('div', { class: 'sub' }, '原件 ' + (b.source_count || 0) + ' 条清单 · 含原件') : null),
              h('td', { class: 'wrap sub', title: b.warning || b.error || '' }, b.warning || '—', b.note ? h('div', null, '备注：' + b.note) : null),
              h('td', null, valid
                ? h('span', { class: 'badge badge-active' }, '有效')
                : h('span', { class: 'badge badge-revoked', title: b.error || '' }, '无效（损坏）'), valid ? null : h('div', { class: 'sub' }, b.error || '备份清单无法读取')),
              h('td', null, restoreBtn));
          })))));
    }
    return h('div', { class: 'panel', id: 'backupPanel' },
      h('div', { class: 'panel-title-row' },
        h('div', null,
          h('div', { class: 'panel-title' }, '备份与恢复'),
          h('div', { class: 'panel-sub' }, '普通（最小）备份含 db + config/设置；完整备份额外含受管原件 sources/ 与导出文件 exports/（含本地业务数据）。恢复流程：恢复预览 → 核对范围/版本/冲突/警告 → 明确确认 → 恢复处理 → 成功/失败提示并刷新；当前库有数据时自动完整备份保护，失败回退保留原数据。')),
        h('div', { class: 'field-row' },
          h('button', { type: 'button', id: 'backupNormalBtn', class: 'btn', title: 'POST /api/v1/backups {full:false}：仅数据库+配置/设置', onclick: function (e) { doBackup(e.currentTarget, false); } }, '普通备份（最小）'),
          h('button', { type: 'button', id: 'backupFullBtn', class: 'btn btn-primary', title: 'POST /api/v1/backups {full:true}：含 db/config/sources/exports', onclick: confirmFullBackup }, '完整备份（含原件/导出）'),
          h('button', { type: 'button', id: 'backupRefreshBtn', class: 'btn', onclick: function () { handleRoute(); } }, '刷新备份列表'))),
      nodes,
      h('div', { class: 'sub', style: { marginTop: '4px' } }, '仅展示受管 backups/ 中列出的备份编号与文件名，不提供任意路径上传/下载；恢复请求只传受管 backup_id / preview_id / file_name（由列表与预览返回），不访问外部网络。'));
  }
  function buildDataContent() {
    const nodes = [];
    nodes.push(pageHead('数据中心',
      '拖拽/选择广告报表与 SIF 自然位文件（.xlsx，任意目录）；逐个预览摘要、日期/映射/产品修正、重复冲突处理，确认导入后写入正式数据。所有修改都会更新预览 revision，确认始终使用最新 revision。',
      [h('button', { type: 'button', class: 'btn', onclick: function () { handleRoute(); } }, '刷新页面数据')]));
    nodes.push(buildDropZone());
    nodes.push(h('div', { class: 'panel-title-row' },
      h('div', null, h('div', { class: 'panel-title' }, '导入队列（' + app.queue.length + '）'),
        h('div', { class: 'panel-sub' }, '每个文件独立卡片：解析进度（阶段、已处理/总数）、预览摘要、修正项、重复/冲突处理与确认导入。切换页面不丢任务进度；页面刷新后会按后端 job 恢复进行中的任务（原文件需重新选择才可重试）。')),
      app.queue.length ? h('button', { type: 'button', class: 'btn btn-sm', onclick: function () { app.queue = app.queue.filter(function (r) { return ['uploading', 'job', 'preview', 'confirming'].indexOf(r.phase) >= 0; }); persistQueue(); refreshDataView(true); } }, '移除已完成/失败卡片') : null));
    if (app.queue.length) {
      for (const rec of app.queue) nodes.push(buildQueueCard(rec));
    } else {
      nodes.push(h('div', { class: 'panel-sub', style: { marginBottom: '12px' } }, '队列为空：请拖入或选择 .xlsx 文件开始预览。尚未写入任何正式数据。'));
    }
    const batchesPanel = buildBatchesPanel();
    const backupPanel = buildBackupPanel();
    nodes.push(batchesPanel);
    nodes.push(backupPanel);
    return nodes;
  }
  async function renderData(view, seq) {
    mount(view, h('div', { class: 'loading' }, '加载数据批次与备份信息…'));
    try {
      await Promise.all([reloadBatches(), reloadBackups()]);
    } catch (err) { /* 各错误已分别记录 */ }
    if (seq !== app.renderSeq) return;
    const nodes = buildDataContent().filter(Boolean);
    view.replaceChildren.apply(view, nodes);
  }

  // -------------------------------------------------------------------------
  // 第二阶段：规则与设置
  // -------------------------------------------------------------------------
  const RULE_FIELDS = [
    { value: 'cvr', label: '转化率（CVR）', kind: 'pct' },
    { value: 'acos', label: 'ACOS', kind: 'pct' },
    { value: 'cpc', label: 'CPC', kind: 'money' },
    { value: 'clicks', label: '点击量', kind: 'int' },
    { value: 'orders', label: '订单数', kind: 'int' },
    { value: 'spend', label: '花费', kind: 'money' },
    { value: 'impressions', label: '展示量', kind: 'int' },
    { value: 'ctr', label: '点击率', kind: 'pct' },
  ];
  const RULE_FIELD_BY_KEY = {};
  for (const f of RULE_FIELDS) RULE_FIELD_BY_KEY[f.value] = f;
  const RULE_OPS = ['>', '>=', '<', '<=', '=', '!='];
  const RULE_ACTION_LABELS = { pause: '暂停', lower_bid: '降低竞价', raise_bid: '提高竞价', observe: '观察' };
  const RULE_STATE_LABELS = { draft: '草稿', published: '当前发布', archived: '已归档' };
  const RULE_ENTITY_OPTIONS = ['关键词', '商品定向', '广告活动', '广告组'];
  const RULE_UPLOAD_ACTIONS = ['pause', 'lower_bid', 'raise_bid'];
  const RULE_BID_ACTIONS = ['lower_bid', 'raise_bid'];
  const RULE_SKIP_REASONS = { already_paused: '已暂停保护', missing_bid: '原竞价缺失', invalid_bid: '竞价不合法', no_change: '取整后无变化', observe: '仅观察', protected: '已暂停保护' };

  function ruleOwnerOptions() {
    const opts = [{ value: 'common', label: '通用（common）' }];
    if (app.scope && app.scope.product) opts.push({ value: app.scope.product, label: '产品专属（' + app.scope.product + '）' });
    return opts;
  }
  function rulesCurrentProduct() { return (app.scope && app.scope.product) || ''; }
  function ruleConditionText(cond) {
    const spec = RULE_FIELD_BY_KEY[cond.field] || { label: cond.label || cond.field, kind: 'int' };
    const n = Number(cond.value);
    let val;
    if (spec.kind === 'pct') val = (n * 100).toLocaleString('zh-CN', { maximumFractionDigits: 4 }) + '%';
    else if (spec.kind === 'money') val = (currentCurrency() ? currentCurrency() + ' ' : '') + n.toLocaleString('zh-CN', { maximumFractionDigits: 4 });
    else val = n.toLocaleString('zh-CN', { maximumFractionDigits: 4 });
    return (cond.label || spec.label || cond.field) + ' ' + (cond.op || '') + ' ' + val;
  }
  function ruleConditionActualText(detail) {
    const spec = RULE_FIELD_BY_KEY[detail.field] || { label: detail.label || detail.field, kind: 'int' };
    const thr = Number(detail.threshold);
    const act = detail.actual;
    let thrText;
    let actText;
    if (spec.kind === 'pct') {
      thrText = (thr * 100).toLocaleString('zh-CN', { maximumFractionDigits: 4 }) + '%';
      actText = act === null || act === undefined ? '未知' : (Number(act) * 100).toLocaleString('zh-CN', { maximumFractionDigits: 2 }) + '%';
    } else if (spec.kind === 'money') {
      thrText = (currentCurrency() ? currentCurrency() + ' ' : '') + thr.toLocaleString('zh-CN', { maximumFractionDigits: 4 });
      actText = act === null || act === undefined ? '未知' : (currentCurrency() ? currentCurrency() + ' ' : '') + Number(act).toLocaleString('zh-CN', { maximumFractionDigits: 4 });
    } else {
      thrText = thr.toLocaleString('zh-CN', { maximumFractionDigits: 4 });
      actText = act === null || act === undefined ? '未知' : Number(act).toLocaleString('zh-CN', { maximumFractionDigits: 2 });
    }
    const resultMap = { true: '命中', false: '未命中', unknown: '未知' };
    return (detail.label || spec.label || detail.field) + ' ' + (detail.op || '') + ' ' + thrText + '（实测 ' + actText + '，' + (resultMap[detail.result] || detail.result || '—') + '）';
  }
  function ruleBidDeltaText(rule) {
    const bd = rule.bid_delta;
    if (!bd) return '';
    if (bd.type === 'percent') return '调价幅度：' + (Number(bd.value) * 100).toLocaleString('zh-CN', { maximumFractionDigits: 2 }) + '%';
    return '调价幅度：' + (currentCurrency() ? currentCurrency() + ' ' : '') + Number(bd.value).toLocaleString('zh-CN', { maximumFractionDigits: 4 });
  }
  function ruleProposalText(proposed) {
    if (!proposed) return '—';
    const action = proposed.action;
    const label = RULE_ACTION_LABELS[action] || proposed.action_label || action || '—';
    if (action === 'pause') return label + '（状态 → ' + (proposed.value || '已暂停') + '）';
    if (action === 'lower_bid' || action === 'raise_bid' || proposed.field === 'bid_u') {
      return label + '（最终竞价 ' + (proposed.value === null || proposed.value === undefined ? '—' : fmtMoneyMicro(proposed.value)) + '）';
    }
    return label + (proposed.display ? '（' + proposed.display + '）' : '');
  }
  function ruleHitItem(hit, compact) {
    const obs = !!hit.observation_only || hit.action === 'observe';
    const actionLabel = hit.action_label || RULE_ACTION_LABELS[hit.action] || hit.action || '—';
    const ruleName = hit.rule_name || hit.rule_id || hit.rule_key || '规则';
    const why = hit.why || '';
    const bits = [];
    bits.push(h('span', { class: 'hit-rule' }, '规则：' + ruleName));
    bits.push(h('span', { class: 'hit-badge ' + (obs ? 'obs' : 'act-' + (hit.action || 'unknown')) }, obs ? '仅观察 · ' + actionLabel : actionLabel));
    if (hit.entity) {
      bits.push(h('span', { class: 'sub' }, hit.entity + (hit.campaign_id ? ' · ' + hit.campaign_id : '') + (hit.group_id ? ' / ' + hit.group_id : '') + (hit.target_id ? ' · ' + hit.target_id : '')));
    }
    if (obs) {
      const pos = hit.position !== null && hit.position !== undefined ? ('第 ' + hit.position + ' 名') : '';
      const rc = hit.rank_condition ? ('自然排名 ' + (hit.rank_condition.op || '') + ' ' + (hit.rank_condition.position || '')) : '';
      bits.push(h('span', { class: 'sub hit-note' }, '仅观察，不进入广告上传表' + (pos ? ' · ' + pos : '') + (rc ? ' · ' + rc : '')));
    }
    if (why) bits.push(h('span', { class: 'hit-why', title: why }, why));
    return h('div', { class: 'rule-hit ' + (obs ? 'obs' : 'act-' + (hit.action || 'unknown')), title: ruleName + '：' + why + (obs ? '（仅观察，不进入上传表）' : '') }, bits);
  }
  function ruleHitsCell(hits, enabled) {
    if (!enabled) {
      return h('span', { class: 'na tip', title: '规则未启用（无启用规则集），不显示命中', 'data-tip': '规则未启用', tabindex: '0' }, '—', h('small', { class: 'sub' }, '规则未启用'));
    }
    const list = Array.isArray(hits) ? hits : [];
    if (!list.length) return h('span', { class: 'na', title: '当前快照/日期下未命中启用规则' }, '—');
    return h('div', { class: 'rule-hit-list' }, list.map(function (hit) { return ruleHitItem(hit, true); }));
  }
  function ruleMetaSummary(enabled, ruleset) {
    if (!enabled) return '未启用（无启用规则集，不显示命中）';
    const rs = ruleset || {};
    const parts = [];
    if (rs.name) parts.push(rs.name);
    if (rs.owner) parts.push(rs.owner);
    if (rs.ver !== undefined && rs.ver !== null) parts.push('v' + rs.ver);
    if (rs.state) parts.push(RULE_STATE_LABELS[rs.state] || rs.state);
    if (rs.source) parts.push(rs.source === 'product' ? '产品专属' : rs.source === 'common' ? '通用' : String(rs.source));
    return '已启用' + (parts.length ? '：' + parts.join(' · ') : '');
  }
  function ruleHitsBlock(hits, enabled, ruleset, emptyText) {
    if (!enabled) {
      return h('div', { class: 'subpanel' }, h('h4', null, '规则命中'),
        h('div', { class: 'sub' }, '规则未启用（无启用规则集），不显示规则命中。可在「规则与设置」启用并发布规则集后查看。'));
    }
    const list = Array.isArray(hits) ? hits : [];
    const rs = ruleset || {};
    return h('div', { class: 'subpanel' }, h('h4', null, '规则命中'),
      h('div', { class: 'sub', style: { marginBottom: '4px' } }, '规则集：' + (rs.name || '—') + (rs.owner || rs.ver !== undefined ? '（' + (rs.owner || '') + ' v' + (rs.ver === undefined ? '—' : rs.ver) + ' · ' + (rs.source === 'product' ? '产品专属' : rs.source === 'common' ? '通用' : (rs.source || '')) + '）' : '')),
      list.length ? h('div', { class: 'rule-hit-list' }, list.map(function (hit) { return ruleHitItem(hit, false); })) : h('div', { class: 'sub' }, emptyText || '未命中启用规则。'));
  }
  function rulesetSourceText(src) {
    if (!src || !Object.keys(src).length) return '—';
    if (src.file_name) return '导入 ' + src.file_name + (src.template ? '（' + src.template + '）' : '');
    if (src.copy_from) return '复制自 ' + src.copy_from + (src.copy_from_ver ? ' v' + src.copy_from_ver : '');
    if (src.template === 'default') return '默认模板';
    return Object.keys(src).map(function (k) { return k + '=' + src[k]; }).join('；').slice(0, 100);
  }
  async function loadAdsSnapshotsForScope() {
    if (!app.scope || !app.scope.product) return { items: [], error: null };
    try {
      const data = await api('/batches', { query: { kind: 'ads', product: app.scope.product } });
      const items = [];
      const seen = new Set();
      for (const b of data.items || []) {
        for (const s of b.snapshots || []) {
          if (!s || !s.id || seen.has(s.id)) continue;
          if (!s.active) continue;
          if (s.series && s.series !== 'ads') continue;
          seen.add(s.id);
          items.push({ id: s.id, start_day: s.start_day, end_day: s.end_day, days: s.days, revision: s.revision, coverage: s.coverage, active: s.active, batch_id: b.id });
        }
      }
      items.sort(function (a, b) { return String(b.end_day).localeCompare(String(a.end_day)) || String(b.start_day).localeCompare(String(a.start_day)); });
      return { items: items, error: null };
    } catch (err) {
      return { items: [], error: err };
    }
  }
  function adsSnapshotLabel(s) {
    return (s.start_day || '—') + ' ~ ' + (s.end_day || '—') + (s.days > 1 ? '（' + s.days + ' 天窗口）' : '（单日）') + ' · rev ' + (s.revision === undefined ? '—' : s.revision) + ' · ' + s.id;
  }

  async function loadRulesPageData() {
    const rp = app.rulesPage;
    try {
      const allRes = await api('/rulesets');
      const prod = rulesCurrentProduct();
      let prodRes = null;
      if (prod) prodRes = await api('/rulesets', { query: { owner: prod } });
      rp.allItems = allRes.items || [];
      rp.globalRulesEnabled = allRes.global_rules_enabled === true;
      rp.effective = (prodRes && prodRes.effective) || allRes.effective || null;
      rp.error = null;
    } catch (err) {
      rp.error = err;
      rp.allItems = rp.allItems || [];
    }
    const prod = rulesCurrentProduct();
    let items = rp.allItems || [];
    if (rp.ownerFilter === '__product__') items = items.filter(function (x) { return x.owner === prod; });
    else if (rp.ownerFilter) items = items.filter(function (x) { return x.owner === rp.ownerFilter; });
    if (rp.stateFilter) items = items.filter(function (x) { return x.state === rp.stateFilter; });
    rp.items = items;
    if (rp.selectedId && !rp.allItems.some(function (x) { return x.id === rp.selectedId; })) rp.selectedId = null;
    if (!rp.selectedId) {
      const effRs = rp.effective && rp.effective.ruleset;
      if (effRs && effRs.id && rp.allItems.some(function (x) { return x.id === effRs.id; })) rp.selectedId = effRs.id;
      else if (rp.allItems.length) rp.selectedId = rp.allItems[0].id;
    }
    if (rp.selectedId) {
      try { rp.selected = await api('/rulesets/' + encodeURIComponent(rp.selectedId)); }
      catch (err) { rp.selected = null; rp.selectedId = null; rp.error = err; }
    } else {
      rp.selected = null;
    }
    const snaps = await loadAdsSnapshotsForScope();
    rp.snapshots = snaps.items;
    rp.snapshotsError = snaps.error;
    if (!rp.simulateSnapshotId || !rp.snapshots.some(function (s) { return s.id === rp.simulateSnapshotId; })) {
      rp.simulateSnapshotId = rp.snapshots.length ? rp.snapshots[0].id : '';
    }
  }
  function latestPublishedByOwner(owner, items) {
    const list = (items || []).filter(function (x) { return x && x.owner === owner && x.state === 'published'; });
    list.sort(function (a, b) { return Number(b.ver || 0) - Number(a.ver || 0); });
    return list[0] || null;
  }
  function ruleSourceLabel(source, prod) {
    switch (source) {
      case 'product': return '产品专属规则（' + ((prod || '') || '—') + '）';
      case 'common': return '通用规则（common，回退）';
      case 'product_disabled': return '当前产品专属规则已禁用（不回退通用）';
      case 'common_disabled': return '通用规则未启用';
      case 'master_disabled': return '全局主开关已关闭';
      case 'none': return '尚无已发布规则集';
      default: return source ? String(source) : '—';
    }
  }
  function effectiveRulesActive(effective, globalRulesEnabled) {
    const eff = effective || {};
    const rs = eff.ruleset || null;
    if (globalRulesEnabled === false) return false;
    if (!rs) return false;
    if (rs.enabled === false) return false;
    return eff.source === 'product' || eff.source === 'common';
  }
  async function setGlobalRulesSwitch(enabled) {
    const rp = app.rulesPage;
    rp.globalSwitchBusy = true; rp.globalSwitchError = null;
    return api('/rulesets/global-switch', { method: 'POST', json: { enabled: !!enabled } });
  }
  function openGlobalSwitchConfirmModal() {
    const rp = app.rulesPage;
    const current = rp.globalRulesEnabled === true;
    const next = !current;
    const content = h('div', null,
      h('div', { class: 'kv-grid' },
        kv('当前全局主开关（rules.enabled）', current ? '开启' : '关闭'),
        kv('操作后', next ? '开启（true）' : '关闭（false）')),
      alertEl(next ? 'warn' : 'info',
        next ? '开启全局主开关后：各产品按「产品专属已发布版本优先，缺失时回退通用 common」且该发布版本 enabled=true 才参与命中/复核/导出；已禁用的专属版本仍不回退通用（product_disabled）。'
          : '关闭全局主开关后：所有产品与通用规则均不启用（master_disabled），关键词/自然位不显示命中，创建复核/导出会被阻止（RULES_GLOBALLY_DISABLED）；不会删除或修改各 owner 已发布版本，也不会改变各版本自身 enabled 状态。',
        '发布禁用版本只禁用该 owner 规则，不会关闭/拉低全局主开关；发布启用版本会打开主开关。'));
    openModal({
      title: next ? '开启全局规则主开关' : '关闭全局规则主开关',
      content: content,
      actions: [
        { label: '取消', onClick: function (ctx) { ctx.close(); } },
        { label: next ? '确认开启' : '确认关闭', primary: true, onClick: async function (ctx) {
          try {
            const res = await setGlobalRulesSwitch(next);
            ctx.close();
            rp.globalRulesEnabled = res.rules_enabled === true;
            toast('已' + (res.rules_enabled ? '开启' : '关闭') + '全局规则主开关（rules.enabled=' + String(res.rules_enabled) + '）', res.rules_enabled ? 'success' : 'warn');
            await loadRulesPageData();
            handleRoute();
          } catch (err) {
            rp.globalSwitchError = err;
            rp.globalSwitchBusy = false;
            ctx.showError(err);
            toast('切换全局规则主开关失败：' + errorText(err), 'error');
            return false;
          } finally {
            rp.globalSwitchBusy = false;
          }
        } },
      ],
    });
  }
  async function importDefaultRulesTemplate() {
    const rp = app.rulesPage;
    rp.importError = null; rp.importResult = null;
    try {
      const res = await api('/config/import', { method: 'POST', json: { template: 'default', owner: rp.importOwner || 'common' } });
      rp.importResult = res; rp.selectedId = res.id; rp.simulateResult = null; rp.simulateError = null;
      toast('已导入默认模板为草稿（未启用）：' + res.id, 'success');
      handleRoute();
    } catch (err) {
      rp.importError = err;
      handleRoute();
      toast('导入默认模板失败：' + errorText(err), 'error');
    }
  }
  async function importRulesConfigFile() {
    const rp = app.rulesPage;
    const input = document.getElementById('rulesConfigFile');
    const file = input && input.files && input.files[0];
    if (!file) {
      rp.importError = makeUiError('FILE_REQUIRED', '请先选择要导入的 config.xlsx 文件。', '选择文件后再点击「导入 config.xlsx」。');
      rp.importResult = null;
      handleRoute();
      return;
    }
    rp.importError = null; rp.importResult = null;
    const fd = new FormData();
    fd.append('file', file, file.name);
    fd.append('owner', rp.importOwner || 'common');
    fd.append('enabled', 'false');
    try {
      const res = await api('/config/import', { method: 'POST', form: fd });
      rp.importResult = res; rp.selectedId = res.id; rp.simulateResult = null; rp.simulateError = null;
      const sum = res.import_summary || {};
      toast('已导入 config.xlsx：支持规则 ' + (sum.supported_rules !== undefined ? sum.supported_rules : (res.rules || []).length) + ' 条，不支持 ' + ((sum.unsupported || []).length) + ' 项（草稿未启用）', 'success');
      handleRoute();
    } catch (err) {
      rp.importError = err;
      rp.importResult = null;
      handleRoute();
      toast('导入 config.xlsx 失败：' + errorText(err), 'error');
    }
  }
  function openPublishRulesetModal(rs) {
    const content = h('div', null,
      h('div', { class: 'kv-grid' },
        kv('规则集', (rs.name || '') + '（' + rs.id + '）'), kv('版本', rs.owner + ' v' + rs.ver),
        kv('规则数', (rs.rule_count !== undefined ? rs.rule_count : (rs.rules || []).length) + ' 条'),
        kv('启用状态', rs.enabled ? '启用（发布启用版本会打开全局主开关 rules.enabled）' : '未启用（仅禁用该 owner（' + rs.owner + '）的发布版本：不参与命中/导出、不回退 common；不关闭全局主开关，不影响其他产品/common）')),
      alertEl('warn', '发布前请确认：发布后该草稿成为当前发布版本（同 owner 旧发布自动归档），且发布后不可直接编辑，如需修改请复制为新草稿；启用状态只作用于本 owner 的发布版本——发布启用版本会打开全局主开关 rules.enabled，发布禁用版本只禁用该 owner 规则、不回退 common，不关闭全局主开关且不影响其他产品/common。',
        '草稿试算不会修改已发布版本；复核草稿如已绑定旧规则版本会保持冻结并提示规则有新版本。'),
      alertEl('info', '发布只切换本 owner 规则版本（启用版本打开全局主开关，禁用版本不会关闭主开关）；不会自动生成复核/导出，也不会自动修改广告后台。'));
    openModal({
      title: '发布规则集：' + rs.id,
      content: content,
      actions: [
        { label: '取消', onClick: function (ctx) { ctx.close(); } },
        { label: '确认发布', primary: true, onClick: async function (ctx) {
          try {
            const res = await api('/rulesets/' + encodeURIComponent(rs.id) + '/publish', { method: 'POST', json: {} });
            ctx.close();
            app.rulesPage.selectedId = res.id;
            app.rulesPage.simulateResult = null; app.rulesPage.simulateError = null;
            toast('已发布规则集：' + res.owner + ' v' + res.ver + (res.enabled ? '（已启用）' : '（未启用）'), res.enabled ? 'success' : 'warn');
            handleRoute();
          } catch (err) { ctx.showError(err); return false; }
        } },
      ],
    });
  }
  async function saveRulesetMeta(rsId, body, okMsg) {
    const rp = app.rulesPage;
    try {
      const res = await api('/rulesets/' + encodeURIComponent(rsId), { method: 'PATCH', json: body });
      rp.selected = res; rp.selectedId = res.id; rp.error = null;
      toast(okMsg || '已保存规则集基本信息', 'success');
      handleRoute();
      return res;
    } catch (err) {
      rp.error = err;
      handleRoute();
      toast('保存失败：' + errorText(err), 'error');
      throw err;
    }
  }
  async function rulesPatchAndReload(rsId, body, okMsg) {
    const rp = app.rulesPage;
    rp.busy = true; rp.error = null;
    try {
      await api('/rulesets/' + encodeURIComponent(rsId), { method: 'PATCH', json: body });
      rp.busy = false;
      toast(okMsg || '已保存规则', 'success');
      handleRoute();
    } catch (err) {
      rp.busy = false;
      rp.error = err;
      handleRoute();
      toast('保存失败：' + errorText(err), 'error');
    }
  }
  function rulesOrderWithPriorities(list) {
    return list.map(function (rule, idx) { return Object.assign({}, rule, { priority: idx + 1 }); });
  }
  function suggestRuleId(rules) {
    const ids = new Set((rules || []).map(function (r) { return r.id; }));
    let max = 0;
    for (const id of ids) {
      const m = /^R(\d+)$/.exec(String(id || ''));
      if (m) max = Math.max(max, parseInt(m[1], 10));
    }
    let n = max + 1;
    let candidate = 'R' + String(n).padStart(3, '0');
    while (ids.has(candidate)) { n += 1; candidate = 'R' + String(n).padStart(3, '0'); }
    return candidate;
  }
  function moveRuleBy(rs, orderedRules, idx, delta) {
    const target = idx + delta;
    if (target < 0 || target >= orderedRules.length || !rs || rs.state !== 'draft' || app.rulesPage.busy) return;
    const list = orderedRules.slice();
    const tmp = list[idx]; list[idx] = list[target]; list[target] = tmp;
    rulesPatchAndReload(rs.id, { rules: rulesOrderWithPriorities(list) }, '已调整规则顺序（重新排序优先级）');
  }
  function toggleRuleEnabled(rs, orderedRules, idx) {
    if (!rs || rs.state !== 'draft' || app.rulesPage.busy) return;
    const list = orderedRules.slice();
    const current = list[idx].enabled !== false;
    list[idx] = Object.assign({}, list[idx], { enabled: !current });
    rulesPatchAndReload(rs.id, { rules: list }, !current ? '已启用规则「' + (list[idx].name || list[idx].id) + '」' : '已停用规则「' + (list[idx].name || list[idx].id) + '」');
  }
  function copyRuleAt(rs, orderedRules, idx) {
    if (!rs || rs.state !== 'draft' || app.rulesPage.busy) return;
    const source = orderedRules[idx];
    const ids = new Set(orderedRules.map(function (r) { return r.id; }));
    let baseId = String(source.id || 'R') + '-copy';
    let newId = baseId; let n = 2;
    while (ids.has(newId)) { newId = baseId + '-' + n; n += 1; }
    const copy = Object.assign({}, source, { id: newId, name: (source.name || source.id) + '（副本）', enabled: source.enabled !== false, source_index: undefined });
    const list = orderedRules.slice();
    list.splice(idx + 1, 0, copy);
    rulesPatchAndReload(rs.id, { rules: rulesOrderWithPriorities(list) }, '已复制规则为草稿：' + newId);
  }
  function deleteRuleAt(rs, orderedRules, idx) {
    if (!rs || rs.state !== 'draft' || app.rulesPage.busy) return;
    const rule = orderedRules[idx];
    openModal({
      title: '删除草稿规则',
      content: h('div', null,
        alertEl('warn', '将从当前草稿规则集中删除规则「' + (rule.name || rule.id) + '」（' + rule.id + '）。此操作只影响草稿，不会影响已发布版本；保存后草稿规则列表更新。'),
        h('div', { class: 'sub' }, '如已发布版本也需删除，请复制已发布版本为新草稿后修改并重新发布。')),
      actions: [
        { label: '取消', onClick: function (ctx) { ctx.close(); } },
        { label: '确认删除', danger: true, onClick: async function (ctx) {
          const list = orderedRules.filter(function (_r, i) { return i !== idx; });
          try {
            await api('/rulesets/' + encodeURIComponent(rs.id), { method: 'PATCH', json: { rules: rulesOrderWithPriorities(list) } });
            ctx.close();
            toast('已删除草稿规则：' + rule.id, 'success');
            app.rulesPage.selectedId = rs.id;
            handleRoute();
          } catch (err) { ctx.showError(err); return false; }
        } },
      ],
    });
  }
  function openNewRulesetModal() {
    const rp = app.rulesPage;
    const ownerOpts = ruleOwnerOptions();
    const selectedRuleId = rp.selected ? rp.selected.id : '';
    const content = h('div', null,
      h('div', { class: 'form-grid' },
        field('owner', selectEl({ id: 'newRsOwner', 'aria-label': '规则集 owner' }, ownerOpts, rp.importOwner || 'common', null)),
        field('名称', h('input', { type: 'text', id: 'newRsName', placeholder: '如：我的规则草稿', 'aria-label': '规则集名称' })),
        field('初始规则', selectEl({ id: 'newRsMode', 'aria-label': '初始规则方式' }, [{ value: '', label: '空白（0 条规则）' }].concat(selectedRuleId ? [{ value: selectedRuleId, label: '复制当前查看的规则集 ' + selectedRuleId }] : []), '', null)),
        field('启用', h('label', { class: 'field-inline' }, h('input', { type: 'checkbox', id: 'newRsEnabled' }), '创建时启用（默认关闭）'))),
      alertEl('info', '新建规则集默认状态为草稿（draft），不会生效；仅有草稿可编辑/试算，需显式启用并发布后才参与查询命中/复核/导出。'),
      rp.importOwner ? h('div', { class: 'sub' }, '默认 owner：' + rp.importOwner) : null);
    openModal({
      title: '新建规则集草稿',
      content: content,
      actions: [
        { label: '取消', onClick: function (ctx) { ctx.close(); } },
        { label: '创建草稿', primary: true, onClick: async function (ctx) {
          const owner = document.getElementById('newRsOwner').value || 'common';
          const name = (document.getElementById('newRsName').value || '').trim();
          const mode = document.getElementById('newRsMode').value || '';
          const enabled = !!document.getElementById('newRsEnabled').checked;
          const body = { owner: owner, enabled: enabled };
          if (name) body.name = name;
          if (mode) body.copy_from = mode;
          else body.rules = [];
          try {
            const res = await api('/rulesets', { method: 'POST', json: body });
            ctx.close();
            app.rulesPage.selectedId = res.id;
            app.rulesPage.importOwner = res.owner;
            app.rulesPage.simulateResult = null; app.rulesPage.simulateError = null;
            toast('已创建草稿规则集：' + res.owner + ' v' + res.ver + '（' + res.id + '）', 'success');
            handleRoute();
          } catch (err) { ctx.showError(err); return false; }
        } },
      ],
    });
  }
  function openCopyRulesetModal(rs) {
    const ownerOpts = ruleOwnerOptions();
    const defaultOwner = rs.owner === 'common' ? 'common' : (app.scope && app.scope.product ? app.scope.product : rs.owner);
    if (ownerOpts.every(function (o) { return o.value !== defaultOwner; })) ownerOpts.push({ value: defaultOwner, label: defaultOwner });
    const content = h('div', null,
      h('div', { class: 'form-grid' },
        field('新 owner', selectEl({ id: 'copyRsOwner', 'aria-label': '新规则集 owner' }, ownerOpts, defaultOwner, null)),
        field('新名称', h('input', { type: 'text', id: 'copyRsName', value: (rs.name || rs.id) + '（副本）', 'aria-label': '新规则集名称' })),
        field('启用', h('label', { class: 'field-inline' }, h('input', { type: 'checkbox', id: 'copyRsEnabled' }), '新草稿启用（默认关闭）'))),
      alertEl('info', '复制已发布/归档/草稿规则为新的草稿版本；可复制通用规则为当前产品专属规则（产品专属优先于通用）。新草稿需启用并发布后才生效。'),
      h('div', { class: 'kv-grid' }, kv('来源规则集', (rs.name || '') + '（' + rs.owner + ' v' + rs.ver + '）'), kv('来源状态', RULE_STATE_LABELS[rs.state] || rs.state), kv('规则数', (rs.rule_count !== undefined ? rs.rule_count : (rs.rules || []).length))));
    openModal({
      title: '复制规则集为草稿：' + rs.id,
      content: content,
      actions: [
        { label: '取消', onClick: function (ctx) { ctx.close(); } },
        { label: '创建副本草稿', primary: true, onClick: async function (ctx) {
          const owner = document.getElementById('copyRsOwner').value || defaultOwner;
          const name = (document.getElementById('copyRsName').value || '').trim();
          const enabled = !!document.getElementById('copyRsEnabled').checked;
          try {
            const res = await api('/rulesets', { method: 'POST', json: { copy_from: rs.id, owner: owner, name: name, enabled: enabled } });
            ctx.close();
            app.rulesPage.selectedId = res.id;
            app.rulesPage.importOwner = res.owner;
            app.rulesPage.simulateResult = null; app.rulesPage.simulateError = null;
            toast('已复制为草稿：' + res.owner + ' v' + res.ver + '（' + res.id + '）', 'success');
            handleRoute();
          } catch (err) { ctx.showError(err); return false; }
        } },
      ],
    });
  }

  function ruleToEditorDraft(rule, fallback) {
    const fb = fallback || {};
    if (!rule) {
      return {
        id: fb.id || 'R001', name: '', enabled: true, priority: fb.priority || 1, scope: 'ads',
        entities: ['关键词', '商品定向'], action: 'pause', logic: 'and',
        conditions: [{ field: 'clicks', op: '>', value: 10 }],
        rank_condition: { op: '<=', position: 20 }, bid_delta: { type: 'percent', value: 10 }, color: '', note: '',
      };
    }
    return {
      id: rule.id || fb.id || 'R001',
      name: rule.name || rule.id || '',
      enabled: rule.enabled !== false,
      priority: rule.priority !== undefined && rule.priority !== null ? rule.priority : (fb.priority || 1),
      scope: rule.scope === 'natural' ? 'natural' : 'ads',
      entities: Array.isArray(rule.entities) ? rule.entities.slice() : ['关键词', '商品定向'],
      action: rule.action || 'pause',
      logic: rule.logic === 'or' ? 'or' : 'and',
      conditions: (rule.conditions || []).map(function (c) {
        const spec = RULE_FIELD_BY_KEY[c.field] || { kind: 'int' };
        const raw = Number(c.value);
        return { field: c.field, op: c.op || '>', value: spec.kind === 'pct' ? Math.round(raw * 100 * 10000) / 10000 : raw };
      }),
      rank_condition: rule.rank_condition ? { op: rule.rank_condition.op || '<=', position: rule.rank_condition.position || 20 } : { op: '<=', position: 20 },
      bid_delta: rule.bid_delta ? { type: rule.bid_delta.type === 'amount' ? 'amount' : 'percent', value: rule.bid_delta.type === 'percent' ? Math.round(Number(rule.bid_delta.value) * 100 * 10000) / 10000 : Number(rule.bid_delta.value) } : { type: 'percent', value: 10 },
      color: rule.color || '',
      note: rule.note || '',
    };
  }
  function ruleFieldUnit(field) {
    const spec = RULE_FIELD_BY_KEY[field];
    if (!spec) return '';
    if (spec.kind === 'pct') return '%（百分数，如 30 表示 30%）';
    if (spec.kind === 'money') return (currentCurrency() || '金额') + '（主币种单位）';
    return '数量';
  }
  function ruleEditorConditionRow(cond) {
    const fieldSel = h('select', { class: 're-cond-field', 'aria-label': '条件字段' }, RULE_FIELDS.map(function (f) { return h('option', { value: f.value, selected: f.value === cond.field }, f.label); }));
    const opSel = h('select', { class: 're-cond-op', 'aria-label': '比较符' }, RULE_OPS.map(function (op) { return h('option', { value: op, selected: op === cond.op }, op); }));
    const valInput = h('input', { type: 'number', step: 'any', class: 're-cond-value', value: String(cond.value === undefined || cond.value === null ? '' : cond.value), 'aria-label': '阈值', style: { width: '110px' } });
    const unit = h('span', { class: 'sub re-cond-unit' }, ruleFieldUnit(fieldSel.value));
    fieldSel.addEventListener('change', function () { unit.textContent = ruleFieldUnit(fieldSel.value); });
    const row = h('div', { class: 'rule-cond-row' }, fieldSel, opSel, valInput, unit,
      h('button', { type: 'button', class: 'icon-btn', title: '删除条件', 'aria-label': '删除条件', onclick: function () { row.remove(); } }, '×'));
    return row;
  }
  function openRuleEditorModal(opts) {
    const o = opts || {};
    const draft = ruleToEditorDraft(o.rule || null, { id: o.suggestId, priority: o.priority });
    const actionSel = h('select', { id: 'reAction', 'aria-label': '动作' },
      RULE_UPLOAD_ACTIONS.map(function (a) { return h('option', { value: a, selected: draft.action === a }, RULE_ACTION_LABELS[a] + '（上传动作）'); }),
      [h('option', { value: 'observe', selected: draft.action === 'observe' }, '观察（仅观察，不进入上传表）')]);
    const scopeSel = h('select', { id: 'reScope', 'aria-label': '观察范围' },
      h('option', { value: 'ads', selected: draft.scope !== 'natural' }, '广告行观察（仅提示）'),
      h('option', { value: 'natural', selected: draft.scope === 'natural' }, '自然位观察（自然排名条件）'));
    const entityChecks = RULE_ENTITY_OPTIONS.map(function (ent) {
      return h('label', { class: 'field-inline re-entity-label', 'data-entity': ent },
        h('input', { type: 'checkbox', class: 're-entity', value: ent, checked: draft.entities.indexOf(ent) >= 0 }), ent);
    });
    const entityBlock = h('div', { class: 'field', style: { flexBasis: '100%' } },
      h('label', null, '适用实体（动作矩阵：暂停=关键词/商品定向/广告活动/广告组；调价仅关键词/商品定向；不支持商品广告/广告组默认竞价）'),
      h('div', { class: 'field-row' }, entityChecks));
    const bidTypeSel = h('select', { id: 'reBidType', 'aria-label': '调价幅度类型' },
      h('option', { value: 'percent', selected: draft.bid_delta.type === 'percent' }, '百分比（输入 10 表示 10%）'),
      h('option', { value: 'amount', selected: draft.bid_delta.type === 'amount' }, '固定金额（主币种单位）'));
    const bidValueInput = h('input', { type: 'number', step: 'any', id: 'reBidValue', value: String(draft.bid_delta.value), 'aria-label': '调价幅度数值', style: { width: '120px' } });
    const bidBlock = h('div', { class: 'field', style: { flexBasis: '100%' } }, h('label', null, '调价幅度（仅降低/提高竞价）'), h('div', { class: 'field-row' }, bidTypeSel, bidValueInput, h('span', { class: 'sub' }, '后端以小数/主币种金额保存；留空将无法保存。')));
    const condContainer = h('div', { id: 'reConditions', class: 'rule-cond-list' }, draft.conditions.map(ruleEditorConditionRow));
    const condBlock = h('div', { class: 'field', style: { flexBasis: '100%' } },
      h('label', null, '条件（指标白名单：CVR、ACOS、CPC、点击量、订单数、花费、展示量、点击率；分母为 0/字段缺失按未知不命中）'),
      condContainer,
      h('div', { class: 'field-row' },
        h('button', { type: 'button', class: 'btn btn-sm', onclick: function () { condContainer.appendChild(ruleEditorConditionRow({ field: 'clicks', op: '>', value: '' })); } }, '+ 添加条件'),
        h('label', { class: 'field-inline' }, '逻辑',
          h('select', { id: 'reLogic', 'aria-label': '条件逻辑' },
            h('option', { value: 'and', selected: draft.logic !== 'or' }, '且（全部满足）'),
            h('option', { value: 'or', selected: draft.logic === 'or' }, '或（任一满足）')))),
      h('div', { class: 'sub' }, '首期规则不支持派生字段、销售额/ROAS 等非白名单指标；无法识别的条件在导入/保存时显示中文 unsupported 原因。'));
    const rankBlock = h('div', { class: 'field', style: { flexBasis: '100%' } },
      h('label', null, '自然位观察条件（rank_condition，仅观察）'),
      h('div', { class: 'field-row' },
        h('select', { id: 'reRankOp', 'aria-label': '自然排名比较符' }, RULE_OPS.map(function (op) { return h('option', { value: op, selected: op === draft.rank_condition.op }, op); })),
        h('input', { type: 'number', min: '1', step: '1', id: 'reRankPos', value: String(draft.rank_condition.position), 'aria-label': '自然排名阈值', style: { width: '100px' } }),
        h('span', { class: 'sub' }, '名次（正整数）')),
      h('div', { class: 'sub' }, '自然位观察规则只产生观察提示，不生成候选/上传动作，不进入导出文件。'));
    const content = h('div', { class: 'rule-editor' },
      h('div', { class: 'form-grid' },
        field('规则 ID（唯一）', h('input', { type: 'text', id: 'reId', value: draft.id, disabled: o.mode === 'edit', placeholder: '如 R001', 'aria-label': '规则 ID' })),
        field('规则名称', h('input', { type: 'text', id: 'reName', value: draft.name, placeholder: '如 点击量>15 且 订单=0 → 暂停', 'aria-label': '规则名称', style: { minWidth: '260px' } })),
        field('优先级（小者优先）', h('input', { type: 'number', min: '1', step: '1', id: 'rePriority', value: String(draft.priority), 'aria-label': '优先级', style: { width: '110px' } })),
        field('启停', h('label', { class: 'field-inline' }, h('input', { type: 'checkbox', id: 'reEnabled', checked: !!draft.enabled }), '启用该规则'))),
      h('div', { class: 'form-grid' },
        field('动作', actionSel),
        h('div', { class: 'field re-scope-field' }, h('label', null, '观察范围（仅观察动作）'), scopeSel)),
      entityBlock, bidBlock, condBlock, rankBlock,
      h('div', { class: 'form-grid' },
        field('标记颜色（HEX，可选）', h('input', { type: 'text', id: 'reColor', value: draft.color, placeholder: '如 FFC7CE', 'aria-label': '标记颜色' })),
        field('备注（可选）', h('input', { type: 'text', id: 'reNote', value: draft.note, 'aria-label': '规则备注', style: { minWidth: '220px' } }))),
      alertEl('info', '仅支持动作：暂停、降低竞价、提高竞价（观察规则仅作自然位/广告行提示，不进入上传表）；不支持优化Listing、检查详情页、商品广告层级、广告组默认竞价与派生字段/销售额/ROAS 参与条件，后端将返回中文 unsupported 原因。'));
    const scopeFieldWrap = content.querySelector('.re-scope-field');
    function updateDynamic() {
      const action = actionSel.value;
      const scope = scopeSel.value;
      const isObserve = action === 'observe';
      const isBid = action === 'lower_bid' || action === 'raise_bid';
      const naturalObserve = isObserve && scope === 'natural';
      scopeFieldWrap.style.display = isObserve ? '' : 'none';
      entityBlock.style.display = isObserve ? 'none' : '';
      bidBlock.style.display = isBid ? '' : 'none';
      condBlock.style.display = naturalObserve ? 'none' : '';
      rankBlock.style.display = naturalObserve ? '' : 'none';
      for (const label of entityBlock.querySelectorAll('.re-entity-label')) {
        const cb = label.querySelector('input');
        const ent = label.getAttribute('data-entity');
        const allowed = !isBid || ent === '关键词' || ent === '商品定向';
        cb.disabled = !allowed;
        label.style.opacity = allowed ? '' : '0.45';
        if (!allowed) cb.checked = false;
      }
    }
    actionSel.addEventListener('change', updateDynamic);
    scopeSel.addEventListener('change', updateDynamic);
    updateDynamic();
    function collectRule() {
      const id = (document.getElementById('reId').value || '').trim();
      if (!id) throw makeUiError('RULE_ID_REQUIRED', '规则 ID 不能为空。', '请填写唯一规则 ID（如 R001）。');
      const name = (document.getElementById('reName').value || '').trim() || id;
      const enabled = !!document.getElementById('reEnabled').checked;
      const priorityRaw = parseInt(document.getElementById('rePriority').value, 10);
      if (!isFinite(priorityRaw) || priorityRaw <= 0) throw makeUiError('INVALID_PRIORITY', '优先级必须是正整数。', '数字越小越优先。');
      const action = actionSel.value;
      const scope = action === 'observe' ? scopeSel.value : 'ads';
      const logic = (document.getElementById('reLogic') && document.getElementById('reLogic').value === 'or') ? 'or' : 'and';
      let entities = [];
      if (action !== 'observe') {
        entities = Array.from(document.querySelectorAll('.re-entity:checked')).map(function (cb) { return cb.value; });
        if (!entities.length) throw makeUiError('ENTITIES_REQUIRED', '规则适用实体不能为空。', '请至少选择一个适用实体。');
      } else {
        entities = RULE_ENTITY_OPTIONS.slice();
      }
      const naturalObserve = action === 'observe' && scope === 'natural';
      let conditions = [];
      if (!naturalObserve) {
        const rows = Array.from(document.querySelectorAll('#reConditions .rule-cond-row'));
        for (const row of rows) {
          const field = row.querySelector('.re-cond-field').value;
          const op = row.querySelector('.re-cond-op').value;
          const rawText = String(row.querySelector('.re-cond-value').value || '').trim();
          if (rawText === '') throw makeUiError('INVALID_NUMBER', '条件阈值不能为空。', '请填写数字阈值。');
          const num = Number(rawText);
          if (!isFinite(num)) throw makeUiError('INVALID_NUMBER', '条件阈值必须是数字。', '请填写数字阈值。');
          const spec = RULE_FIELD_BY_KEY[field] || { kind: 'int' };
          conditions.push({ field: field, op: op, value: spec.kind === 'pct' ? num / 100 : num });
        }
        if (!conditions.length) throw makeUiError('CONDITIONS_REQUIRED', '规则至少需要一个条件。', '请添加条件后保存。');
      }
      const rule = { id: id, name: name, enabled: enabled, priority: priorityRaw, action: action, scope: scope, logic: logic, conditions: conditions, entities: entities, note: (document.getElementById('reNote').value || '').trim() };
      const color = (document.getElementById('reColor').value || '').trim();
      if (color) rule.color = color;
      if (naturalObserve) {
        const op = document.getElementById('reRankOp').value;
        const pos = parseInt(document.getElementById('reRankPos').value, 10);
        if (!isFinite(pos) || pos <= 0) throw makeUiError('INVALID_RANK_CONDITION', '自然排名阈值必须为正整数。', '请填写正整数名次。');
        rule.rank_condition = { op: op, position: pos };
        rule.conditions = [];
      }
      if (action === 'lower_bid' || action === 'raise_bid') {
        const type = bidTypeSel.value;
        const raw = Number(bidValueInput.value);
        if (!isFinite(raw) || raw <= 0) throw makeUiError('DELTA_REQUIRED', '降低/提高竞价规则必须填写正的调价幅度。', '请填写大于 0 的幅度。');
        rule.bid_delta = { type: type, value: type === 'percent' ? raw / 100 : raw };
      }
      return rule;
    }
    openModal({
      title: (o.mode === 'edit' ? '编辑草稿规则：' : '新增草稿规则') + (o.rule ? (o.rule.id || '') : ''),
      content: content,
      wide: true,
      actions: [
        { label: '取消', onClick: function (ctx) { ctx.close(); } },
        { label: '保存规则', primary: true, onClick: async function (ctx) {
          const raw = collectRule();
          await o.onSave(raw);
          ctx.close();
        } },
      ],
    });
  }

  async function runRulesSimulate() {
    const rp = app.rulesPage;
    if (!rp.selectedId || !rp.simulateSnapshotId) return;
    rp.simulateBusy = true; rp.simulateError = null;
    try {
      const res = await api('/rulesets/' + encodeURIComponent(rp.selectedId) + '/simulate', { method: 'POST', json: { snapshot_id: rp.simulateSnapshotId } });
      rp.simulateResult = res;
    } catch (err) {
      rp.simulateError = err;
      rp.simulateResult = null;
    } finally {
      rp.simulateBusy = false;
    }
    handleRoute();
  }
  function buildSimHitRows(hits, mode) {
    const list = hits || [];
    if (!list.length) return h('div', { class: 'sub' }, '无');
    return h('div', { class: 'table-wrap', style: { maxHeight: '38vh' } },
      h('table', { class: 'data' },
        h('thead', null, h('tr', null,
          h('th', null, '行/实体'), h('th', null, '活动/组/目标'), h('th', null, '关键词 / 匹配'), h('th', null, '规则'),
          h('th', null, '动作'), h('th', null, '建议动作/竞价'), h('th', null, '逐条件实测值'))),
        h('tbody', null, list.map(function (hit) {
          const before = mode === 'action_changed_before' && hit.before ? hit.before : (mode === 'action_changed_after' ? hit.after : hit);
          const hRow = before || hit;
          const conds = (hRow.conditions || []).map(function (d) { return ruleConditionActualText(d); });
          return h('tr', null,
            h('td', { class: 'nowrap' }, '行 ' + (hRow.src_row !== undefined && hRow.src_row !== null ? hRow.src_row : '—') + ' · ' + (hRow.entity || '—')),
            h('td', { class: 'nowrap' }, (hRow.campaign_id || '—') + (hRow.group_id ? ' / ' + hRow.group_id : '') + (hRow.target_id ? ' / ' + hRow.target_id : '')),
            h('td', { class: 'wrap' }, (hRow.term || '—') + (hRow.match_type ? '（' + hRow.match_type + '）' : '')),
            h('td', { class: 'wrap' }, (hRow.rule_name || hRow.rule_id || '—')),
            h('td', { class: 'nowrap' }, RULE_ACTION_LABELS[hRow.action] || hRow.action_label || hRow.action || '—'),
            h('td', { class: 'nowrap' }, ruleProposalText(hRow.proposed)),
            h('td', { class: 'wrap' }, conds.length ? conds.map(function (t) { return h('div', { class: 'cond-actual' }, t); }) : (hRow.why || '—')));
        }))));
  }
  function buildRulesSimulateResult(result) {
    const nodes = [];
    const sum = result.summary || {};
    const rs = result.ruleset || {};
    const base = result.base_ruleset;
    nodes.push(h('div', { class: 'alert alert-info' },
      h('span', { class: 'alert-icon', 'aria-hidden': 'true' }, 'i'),
      h('div', { class: 'alert-body' },
        h('div', { class: 'alert-msg' }, '试算结果（只读）：' + (result.note || '试算不改已发布版本、不覆盖草稿、不写导出记录。')),
        h('div', { class: 'alert-meta' }, '草案：' + (rs.name || rs.id) + '（' + (rs.owner || '') + ' v' + (rs.ver === undefined ? '—' : rs.ver) + ' · ' + (RULE_STATE_LABELS[rs.state] || rs.state) + ' · ' + (rs.enabled ? '启用' : '未启用') + '） · 原版对比：' + (base ? ((base.name || base.id) + '（' + base.owner + ' v' + base.ver + '）') : '无原版（首次发布前无对比基线）')))));
    nodes.push(h('div', { class: 'kv-grid' },
      kv('快照', result.snapshot ? (result.snapshot.start_day + ' ~ ' + result.snapshot.end_day + '（' + result.snapshot.days + ' 天） · ' + (result.snapshot.snapshot_id || '')) : '—'),
      kv('原版命中', sum.base_hits !== undefined ? sum.base_hits : 0),
      kv('草案命中', sum.draft_hits !== undefined ? sum.draft_hits : 0),
      kv('新增', sum.added !== undefined ? sum.added : 0),
      kv('消失', sum.removed !== undefined ? sum.removed : 0),
      kv('动作/竞价变化', sum.action_changed !== undefined ? sum.action_changed : 0),
      kv('保护行（已暂停）', sum.protected_rows !== undefined ? sum.protected_rows : 0),
      kv('跳过行', sum.skipped_rows !== undefined ? sum.skipped_rows : 0),
      kv('观察数（草案/原版）', (sum.observation_count !== undefined ? sum.observation_count : 0) + ' / ' + (sum.base_observation_count !== undefined ? sum.base_observation_count : 0)),
      kv('规则启用状态（草案）', result.rules_enabled ? '启用（enabled=true）' : '未启用（enabled=false：发布后不参与命中/导出）'),
      kv('草案是否已发布', result.published ? '是（已发布版本试算）' : '否（草稿）')));
    nodes.push(h('div', { class: 'detail-block' }, h('h4', null, '新增命中行（' + ((result.added || []).length) + '）'), buildSimHitRows(result.added, 'brief')));
    nodes.push(h('div', { class: 'detail-block' }, h('h4', null, '消失命中行（' + ((result.removed || []).length) + '）'), buildSimHitRows(result.removed, 'brief')));
    const changed = result.action_changed || [];
    nodes.push(h('div', { class: 'detail-block' }, h('h4', null, '动作/竞价变化（' + changed.length + '）'),
      changed.length ? h('div', { class: 'table-wrap', style: { maxHeight: '38vh' } },
        h('table', { class: 'data' },
          h('thead', null, h('tr', null, h('th', null, '行/实体'), h('th', null, '活动/组/目标'), h('th', null, '关键词/匹配'), h('th', null, '原版动作/竞价'), h('th', null, '草案动作/竞价'), h('th', null, '说明'))),
          h('tbody', null, changed.map(function (item) {
            const b = item.before || {}; const a = item.after || {};
            return h('tr', null,
              h('td', { class: 'nowrap' }, '行 ' + (a.src_row !== undefined ? a.src_row : '—') + ' · ' + (a.entity || '—')),
              h('td', { class: 'nowrap' }, (a.campaign_id || '—') + (a.group_id ? ' / ' + a.group_id : '') + (a.target_id ? ' / ' + a.target_id : '')),
              h('td', { class: 'wrap' }, (a.term || '—') + (a.match_type ? '（' + a.match_type + '）' : '')),
              h('td', null, ruleProposalText(b.proposed)),
              h('td', null, ruleProposalText(a.proposed)),
              h('td', { class: 'wrap sub' }, (a.why || '')));
          })))) : h('div', { class: 'sub' }, '无')));
    nodes.push(h('div', { class: 'detail-block' }, h('h4', null, '草案命中受影响行（' + ((result.draft && result.draft.hits) || []).length + '）'),
      buildSimHitRows((result.draft && result.draft.hits) || [], 'brief')));
    if ((result.protected || []).length) {
      nodes.push(h('div', { class: 'detail-block' },
        h('h4', null, '已暂停保护行（' + result.protected.length + '）'),
        h('ul', { class: 'issue-list' }, result.protected.map(function (p) {
          const txt = '行 ' + (p.src_row !== undefined && p.src_row !== null ? p.src_row : '—') + ' · ' + (p.entity || '') + ' · 规则 ' + (p.rule_id || '') + ' · ' + (RULE_SKIP_REASONS[p.reason] || p.reason || '');
          return h('li', null, txt);
        }))));
    }
    if ((result.skipped || []).length) {
      nodes.push(h('div', { class: 'detail-block' },
        h('h4', null, '跳过/不命中原因（' + result.skipped.length + '）'),
        h('ul', { class: 'issue-list' }, result.skipped.map(function (p) {
          const txt = '行 ' + (p.src_row !== undefined && p.src_row !== null ? p.src_row : '—') + ' · ' + (p.entity || '') + ' · 规则 ' + (p.rule_name || p.rule_id || '') + ' · ' + (RULE_SKIP_REASONS[p.reason] || p.reason || '') + (p.why ? ' · ' + p.why : '');
          return h('li', null, txt);
        }))));
    }
    const obs = result.observations || [];
    nodes.push(h('div', { class: 'detail-block' }, h('h4', null, '观察告警（' + obs.length + '）— 仅观察，不进入上传表'),
      obs.length ? h('div', { class: 'rule-hit-list' }, obs.map(function (o) {
        return h('div', { class: 'rule-hit obs' },
          h('span', { class: 'hit-rule' }, '规则：' + (o.rule_name || o.rule_id || '')),
          h('span', { class: 'hit-badge obs' }, '仅观察 · 观察'),
          o.term ? h('span', { class: 'sub' }, '词：' + o.term + (o.position !== undefined && o.position !== null ? ' · 第 ' + o.position + ' 名' : '')) : null,
          o.why ? h('span', { class: 'hit-why' }, o.why) : null,
          h('span', { class: 'sub hit-note' }, o.note || '仅观察，不进入广告上传表'));
      })) : h('div', { class: 'sub' }, '无观察告警（自然位观察规则需发布启用且当日有 SIF 快照）。')));
    return h('div', { id: 'rulesSimulateResult' }, nodes);
  }

  function buildRulesGlobalSwitchPanel() {
    const rp = app.rulesPage;
    const on = rp.globalRulesEnabled === true;
    const nodes = [];
    if (rp.globalSwitchError) nodes.push(errorBox(rp.globalSwitchError, function () { rp.globalSwitchError = null; handleRoute(); }));
    nodes.push(h('div', { class: 'inline-actions' },
      h('button', { type: 'button', id: 'globalSwitchBtn', class: 'btn ' + (on ? 'btn-danger' : 'btn-primary'), disabled: rp.globalSwitchBusy, title: on ? '关闭全局主开关 rules.enabled' : '开启全局主开关 rules.enabled', onclick: openGlobalSwitchConfirmModal }, rp.globalSwitchBusy ? '处理中…' : (on ? '关闭全局规则主开关' : '开启全局规则主开关')),
      h('button', { type: 'button', id: 'globalSwitchRefresh', class: 'btn', onclick: function () { rp.globalSwitchError = null; handleRoute(); } }, '刷新'),
      h('span', { class: 'sub' }, '切换前会二次确认；状态来自 GET /rulesets 的 global_rules_enabled。')));
    return h('div', { class: 'panel', id: 'rulesGlobalSwitch' },
      h('div', { class: 'panel-title-row' },
        h('div', null,
          h('div', { class: 'panel-title' }, '全局规则主开关'),
          h('div', { class: 'panel-sub' }, '全局总闸（settings["rules.enabled"]）：关闭后所有产品与通用规则均不启用（master_disabled）；开启后仍需各 owner 已发布版本自身 enabled=true 才生效。发布禁用版本只禁用该 owner 规则、不回退 common，不会关闭或拉低全局主开关，也不影响其他产品/common。')),
        h('div', { class: 'field-row' },
          h('span', { id: 'globalSwitchBadge', class: 'badge ' + (on ? 'badge-active' : 'badge-warn') }, on ? '全局主开关：已开启' : '全局主开关：已关闭'),
          h('span', { class: 'sub' }, 'global_rules_enabled=' + (rp.globalRulesEnabled === null || rp.globalRulesEnabled === undefined ? '—' : String(on))))),
      !on ? alertEl('warn', '全局规则主开关已关闭（rules.enabled=false）：所有产品/通用规则均不启用，关键词/自然位不显示命中，创建复核/导出会被阻止（RULES_GLOBALLY_DISABLED）。', '开启全局主开关后，仍按「产品专属已发布版本优先、缺失时回退 common」且该版本 enabled=true 才生效。') : alertEl('info', '全局规则主开关已开启（rules.enabled=true）：生效仍取决于各 owner 已发布版本：产品专属已发布版本优先（缺失时回退 common），该版本自身 enabled=true 才参与命中/复核/导出；禁用的专属版本不回退通用。'),
      nodes);
  }

  function buildRulesEffectivePanel() {
    const rp = app.rulesPage;
    const eff = rp.effective || {};
    const prod = rulesCurrentProduct();
    const source = eff.source || 'none';
    const active = effectiveRulesActive(eff, rp.globalRulesEnabled);
    let rs = eff.ruleset || null;
    let displayRs = rs;
    if (source === 'product_disabled') displayRs = latestPublishedByOwner(prod, rp.allItems);
    else if (source === 'common_disabled') displayRs = latestPublishedByOwner('common', rp.allItems);
    const enabled = active;
    const sourceText = ruleSourceLabel(source, prod);
    const badgeText = active ? '已发布 · 已启用'
      : source === 'product_disabled' ? '当前产品专属规则已禁用（不回退通用）'
        : source === 'common_disabled' ? '通用规则未启用'
          : source === 'master_disabled' ? '全局主开关已关闭'
            : source === 'none' ? '尚无已发布规则集'
              : (displayRs ? '已发布 · 未启用' : '尚无已发布规则集');
    const badgeClass = active ? 'badge-active' : (source === 'none' ? 'badge-inactive' : 'badge-warn');
    const kvNodes = [];
    kvNodes.push(kv('全局主开关 rules.enabled', rp.globalRulesEnabled === true ? '开启（rules.enabled=true）' : '关闭（rules.enabled=false）'));
    kvNodes.push(kv('生效来源 source', sourceText + '（source=' + source + '）'));
    if (displayRs) {
      const rsEnabled = !!displayRs.enabled;
      const enabledText = active ? '是（规则集 enabled=true 且全局主开关开启）'
        : source === 'master_disabled' ? (rsEnabled ? '发布版本已启用，但全局主开关关闭，不生效' : '发布版本未启用，且全局主开关关闭')
          : source === 'product_disabled' ? '否（该产品专属发布版本已禁用；不回退 common）'
            : source === 'common_disabled' ? '否（通用发布版本已禁用）'
              : (rsEnabled ? '是（但当前生效来源非该规则集）' : '否（未启用）');
      kvNodes.push(kv('规则集', displayRs.name || displayRs.id));
      kvNodes.push(kv('编号 / 版本', displayRs.id + ' · v' + displayRs.ver));
      kvNodes.push(kv('owner', displayRs.owner));
      kvNodes.push(kv('状态', (RULE_STATE_LABELS[displayRs.state] || displayRs.state) + (source === 'master_disabled' ? '（全局主开关关闭时所有版本均不生效）' : '')));
      kvNodes.push(kv('启用', enabledText));
      kvNodes.push(kv('规则数', (displayRs.enabled_rule_count !== undefined ? displayRs.enabled_rule_count : (displayRs.rules || []).filter(function (r) { return r.enabled !== false; }).length) + ' / ' + (displayRs.rule_count !== undefined ? displayRs.rule_count : (displayRs.rules || []).length) + ' 条启用'));
      kvNodes.push(kv('发布时间', fmtDateTime(displayRs.published_at)));
    } else if (source === 'master_disabled') {
      const published = (rp.allItems || []).filter(function (x) { return x.state === 'published' && (x.owner === 'common' || (prod && x.owner === prod)); });
      kvNodes.push(kv('已发布版本（当前均不生效）', published.length ? published.map(function (x) { return x.owner + ' v' + x.ver + (x.enabled ? '（启用）' : '（未启用）'); }).join('、') : '尚无已发布规则集'));
    }
    const alerts = [];
    if (source === 'product' || source === 'common') {
      if (active && rs) alerts.push(alertEl('info', '规则命中已启用：关键词 360 / 自然位追踪将显示命中规则名称、动作与原因；自然位观察规则仅作观察提示，不进入广告上传表。', '当前使用：' + (rs.name || '') + '（' + (rs.owner || '') + ' v' + (rs.ver || '') + ' · ' + sourceText + '）'));
      else alerts.push(alertEl('warn', '当前生效规则集未启用（enabled=false）：不参与查询命中，复核/导出会被规则未启用阻止。', '请在规则与设置启用并发布该版本。'));
    } else if (source === 'product_disabled') {
      alerts.push(alertEl('warn', '当前产品专属规则已禁用（不回退通用）：当前产品' + (prod || '') + '的专属已发布版本被禁用，不会回退使用通用 common 规则，查询不显示命中，且不能创建复核/导出（RULESET_DISABLED）。', '请启用该产品专属规则版本并重新发布后再使用。'));
    } else if (source === 'common_disabled') {
      alerts.push(alertEl('warn', '通用规则未启用：通用（common）已发布版本处于禁用状态（enabled=false），当前产品无专属生效版本，不能回退到其他规则，查询不显示命中且不能创建复核/导出（RULESET_DISABLED）。', '请启用 common 规则版本并重新发布，或为当前产品启用专属规则版本。'));
    } else if (source === 'master_disabled') {
      alerts.push(alertEl('warn', '全局主开关已关闭（rules.enabled=false）：所有产品/通用规则均不启用，查询不显示命中，且不能创建复核/导出（RULES_GLOBALLY_DISABLED）。', '请先在上方开启全局规则主开关；开启后仍需各 owner 已发布版本 enabled=true 才生效，禁用的专属版本不回退通用。'));
    } else if (source === 'none') {
      alerts.push(alertEl('warn', '尚无已发布规则集：查询命中不会显示，也无法创建复核/导出。请导入默认模板或 config.xlsx 新建规则集，启用后发布。', '草稿可编辑/试算，但只有已发布且启用的规则集参与命中与导出。'));
    } else {
      alerts.push(alertEl('warn', '当前无生效规则集（source=' + source + '）：查询不显示命中，且不能创建复核/导出。', '请检查全局主开关与各 owner 已发布版本启用状态。'));
    }
    return h('div', { class: 'panel', id: 'rulesEffectivePanel' },
      h('div', { class: 'panel-title-row' },
        h('div', null,
          h('div', { class: 'panel-title' }, '当前生效规则集（查询命中 / 复核 / 导出使用）'),
          h('div', { class: 'panel-sub' }, '产品专属已发布版本优先（当前产品：' + (prod || '未选择产品') + '）；缺失时回退通用（common）。全局主开关 rules.enabled 关闭时均不生效（master_disabled）；专属发布版本禁用时不回退通用（product_disabled）；草稿不生效。')),
        h('span', { id: 'effectiveBadge', class: 'badge ' + badgeClass }, badgeText)),
      h('div', { class: 'kv-grid' }, kvNodes),
      alerts);
  }

  function buildRulesImportPanel() {
    const rp = app.rulesPage;
    const ownerOpts = ruleOwnerOptions();
    const ownerSel = selectEl({ id: 'rulesImportOwner', 'aria-label': '导入/新建 owner' }, ownerOpts, rp.importOwner || 'common', function (v) { rp.importOwner = v; });
    const fileInput = h('input', { type: 'file', id: 'rulesConfigFile', accept: '.xlsx', 'aria-label': '选择 config.xlsx 文件' });
    const nodes = [
      h('div', { class: 'form-grid' },
        field('目标 owner（导入 / 新建）', ownerSel),
        field('config.xlsx 文件（旧配置）', fileInput),
        h('div', { class: 'field' }, h('label', null, '\u00a0'), h('div', { class: 'field-row' },
          h('button', { type: 'button', class: 'btn btn-primary', onclick: importRulesConfigFile }, '导入 config.xlsx'),
          h('button', { type: 'button', class: 'btn', onclick: importDefaultRulesTemplate }, '导入默认模板'),
          h('button', { type: 'button', class: 'btn', onclick: openNewRulesetModal }, '新建空白草稿'),
          h('button', { type: 'button', class: 'btn', onclick: function () { rp.importResult = null; rp.importError = null; rp.simulateResult = null; rp.simulateError = null; handleRoute(); } }, '刷新')))),
      h('div', { class: 'sub', style: { marginTop: '6px' } }, '导入规则集默认未启用（enabled=false），需显式启用并发布后才用于查询命中/复核/导出；旧 config.xlsx 的「设置」表仅回传展示，不覆盖新默认（产品代码段位仍为 4）。不支持动作/层级/字段逐项列为 unsupported 中文原因，不自动启用。'),
    ];
    if (rp.importError) nodes.push(errorBox(rp.importError, null));
    if (rp.importResult) {
      const res = rp.importResult; const sum = res.import_summary || {};
      const unsupported = sum.unsupported || [];
      const issues = sum.issues || [];
      const warnings = sum.warnings || [];
      const legacy = sum.legacy_settings || {};
      const removed = sum.removed_rules || [];
      nodes.push(h('div', { class: 'file-section' },
        h('div', { class: 'file-section-title' }, '导入结果：' + (res.name || res.id) + ' · ' + (res.owner || '') + ' v' + (res.ver || '') + ' · ' + (RULE_STATE_LABELS[res.state] || res.state) + ' · ' + (res.enabled ? '启用' : '未启用')),
        h('div', { class: 'kv-grid' },
          kv('支持规则', (sum.supported_rules !== undefined ? sum.supported_rules : (res.rules || []).length) + ' 条'),
          kv('不支持项', unsupported.length + ' 项'),
          kv('问题 / 警告', issues.length + ' / ' + warnings.length + ' 条'),
          kv('来源文件', (sum.source && sum.source.file_name) || '—'),
          kv('工作表', (sum.source && sum.source.sheet_name) || '—')),
        removed.length ? h('div', { class: 'file-section' }, h('div', { class: 'file-section-title' }, '默认模板移除的旧规则（首期不支持，不自动启用）'),
          h('ul', { class: 'issue-list' }, removed.map(function (x) { return h('li', null, '[' + (x.rule_id || '') + '] ' + (x.reason || '')); }))) : null,
        unsupported.length ? h('div', { class: 'file-section' }, h('div', { class: 'file-section-title' }, '不支持项（unsupported，中文原因；未进入草稿规则）'),
          h('table', { class: 'mini-table' },
            h('thead', null, h('tr', null, h('th', null, '规则ID'), h('th', null, '名称'), h('th', null, '中文原因'))),
            h('tbody', null, unsupported.map(function (u) { return h('tr', null, h('td', { class: 'mono' }, u.rule_id || '—'), h('td', null, u.name || '—'), h('td', null, u.reason || '—')); })))) : null,
        issues.length ? h('div', { class: 'file-section' }, h('div', { class: 'file-section-title' }, '问题（issues）'),
          h('ul', { class: 'issue-list' }, issues.map(function (x) { return h('li', null, (x.message || '') + (x.hint ? '（' + x.hint + '）' : '')); }))) : null,
        warnings.length ? h('div', { class: 'file-section' }, h('div', { class: 'file-section-title' }, '警告（warnings）'),
          h('ul', { class: 'issue-list' }, warnings.map(function (x) { return h('li', null, (x.message || '') + (x.hint ? '（' + x.hint + '）' : '')); }))) : null,
        Object.keys(legacy).length ? h('div', { class: 'file-section' }, h('div', { class: 'file-section-title' }, '旧设置（legacy_settings，仅回传不覆盖新默认）'),
          h('table', { class: 'mini-table' },
            h('thead', null, h('tr', null, h('th', null, '旧设置项'), h('th', null, '值'))),
            h('tbody', null, Object.keys(legacy).map(function (k) { return h('tr', null, h('td', null, k), h('td', null, JSON.stringify(legacy[k]))); })))) : null));
    }
    return h('div', { class: 'panel', id: 'rulesImportPanel' },
      h('div', { class: 'panel-title-row' },
        h('div', null, h('div', { class: 'panel-title' }, '导入 / 新建规则集'),
          h('div', { class: 'panel-sub' }, '支持旧 config.xlsx（按「规则」表）或默认模板（保留旧 1a/1b/2/3/7 共 5 条，移除规则4/5/6；默认未启用）。')),
        h('span', { class: 'badge badge-accent' }, '当前产品：' + (rulesCurrentProduct() || '未选择'))),
      nodes);
  }

  function buildRulesetListPanel() {
    const rp = app.rulesPage;
    const prod = rulesCurrentProduct();
    const ownerOpts = [{ value: '', label: '全部 owner' }, { value: 'common', label: '通用（common）' }];
    if (prod) ownerOpts.push({ value: prod, label: '产品专属（' + prod + '）' });
    const filters = h('div', { class: 'filters' },
      field('owner 筛选', selectEl({ 'aria-label': 'owner 筛选' }, ownerOpts, rp.ownerFilter, function (v) { rp.ownerFilter = v; handleRoute(); })),
      field('状态筛选', selectEl({ 'aria-label': '规则集状态筛选' }, [{ value: '', label: '全部状态' }, { value: 'draft', label: '草稿' }, { value: 'published', label: '当前发布' }, { value: 'archived', label: '已归档' }], rp.stateFilter, function (v) { rp.stateFilter = v; handleRoute(); })),
      h('div', { class: 'field' }, h('label', null, '\u00a0'), h('button', { type: 'button', class: 'btn', onclick: function () { handleRoute(); } }, '刷新规则集')));
    const rows = (rp.items || []).map(function (rs) {
      const stateCls = rs.state === 'published' ? 'badge-active' : rs.state === 'draft' ? 'badge-accent' : 'badge-inactive';
      const actions = [
        h('button', { type: 'button', class: 'btn btn-sm ' + (rs.id === rp.selectedId ? 'btn-primary' : ''), onclick: function () { rp.selectedId = rs.id; rp.simulateResult = null; rp.simulateError = null; handleRoute(); } }, rs.id === rp.selectedId ? '当前查看' : '查看/编辑'),
        h('button', { type: 'button', class: 'btn btn-sm', onclick: function () { openCopyRulesetModal(rs); } }, '复制为草稿'),
      ];
      if (rs.state === 'draft') actions.push(h('button', { type: 'button', class: 'btn btn-sm btn-primary', onclick: function () { openPublishRulesetModal(rs); } }, '发布…'));
      return h('tr', { class: rs.id === rp.selectedId ? 'selected' : '' },
        h('td', { class: 'wrap' }, h('div', { class: 'term-label' }, rs.name || '（未命名）'), h('div', { class: 'term-key' }, rs.id + ' · v' + rs.ver)),
        h('td', { class: 'nowrap' }, h('span', { class: 'badge ' + (rs.owner === 'common' ? 'badge-inactive' : 'badge-accent') }, rs.owner === 'common' ? '通用' : '产品专属'), ' ', rs.owner),
        h('td', null, h('span', { class: 'badge ' + stateCls }, RULE_STATE_LABELS[rs.state] || rs.state)),
        h('td', null, rs.enabled ? h('span', { class: 'badge badge-active' }, '启用') : h('span', { class: 'badge badge-warn' }, '未启用')),
        h('td', { class: 'num' }, (rs.enabled_rule_count !== undefined ? rs.enabled_rule_count : (rs.rules || []).filter(function (r) { return r.enabled !== false; }).length) + ' / ' + (rs.rule_count !== undefined ? rs.rule_count : (rs.rules || []).length)),
        h('td', { class: 'wrap sub' }, rulesetSourceText(rs.source), (rs.unsupported && rs.unsupported.length) ? h('div', null, '不支持项 ' + rs.unsupported.length + ' 项') : null),
        h('td', { class: 'nowrap sub' }, '创建 ' + fmtDateTime(rs.created_at), rs.published_at ? h('div', null, '发布 ' + fmtDateTime(rs.published_at)) : null),
        h('td', null, h('div', { class: 'field-row' }, actions)));
    });
    const headerRow = h('div', { class: 'panel-title-row' },
      h('div', null,
        h('div', { class: 'panel-title' }, '规则集列表（' + (rp.items || []).length + '）'),
        h('div', { class: 'panel-sub' }, '状态：草稿 draft（可编辑/试算/发布）/ 当前发布 published（同 owner 唯一，旧发布归档）/ 已归档 archived（只读，可复制为新草稿）。')),
      h('span', { class: 'badge badge-accent' }, '通用 common' + (prod ? ' + 产品专属 ' + prod : '')));
    let listBody;
    if ((rp.items || []).length) {
      listBody = h('div', { class: 'table-wrap', style: { maxHeight: '42vh' } },
        h('table', { class: 'data' },
          h('thead', null, h('tr', null, h('th', null, '规则集 / 编号'), h('th', null, 'owner'), h('th', null, '状态'), h('th', null, '启用'), h('th', { class: 'num' }, '启用/总规则'), h('th', null, '来源/不支持项'), h('th', null, '时间'), h('th', null, '操作'))),
          h('tbody', null, rows)));
    } else {
      listBody = h('div', { class: 'empty-state', style: { padding: '16px' } },
        h('h3', null, '暂无规则集'),
        h('p', null, '可导入默认模板 / config.xlsx 或新建空白草稿；导入后默认未启用，需显式启用并发布。'));
    }
    return h('div', { class: 'panel', id: 'rulesetListPanel' }, headerRow, filters, listBody);
  }

  function buildRuleCard(rs, orderedRules, rule, idx, arr) {
    const draft = rs.state === 'draft';
    const enabled = rule.enabled !== false;
    const isObserve = rule.action === 'observe';
    const conds = (rule.conditions || []).map(function (c) { return h('span', { class: 'rule-cond-chip', title: '字段=' + c.field + '；op=' + c.op + '；阈值=' + c.value }, ruleConditionText(c)); });
    const buttons = [];
    if (draft) {
      buttons.push(
        h('button', { type: 'button', class: 'btn btn-sm', disabled: idx === 0 || app.rulesPage.busy, title: '提高优先级（上移）', onclick: function () { moveRuleBy(rs, orderedRules, idx, -1); } }, '上移'),
        h('button', { type: 'button', class: 'btn btn-sm', disabled: idx === arr.length - 1 || app.rulesPage.busy, title: '降低优先级（下移）', onclick: function () { moveRuleBy(rs, orderedRules, idx, 1); } }, '下移'),
        h('button', { type: 'button', class: 'btn btn-sm', disabled: app.rulesPage.busy, onclick: function () {
          openRuleEditorModal({
            rule: rule, mode: 'edit',
            onSave: async function (raw) {
              const list = orderedRules.slice();
              list[idx] = raw;
              await api('/rulesets/' + encodeURIComponent(rs.id), { method: 'PATCH', json: { rules: list } });
              app.rulesPage.selectedId = rs.id;
              app.rulesPage.simulateResult = null;
              toast('已保存规则：' + raw.id, 'success');
              handleRoute();
            },
          });
        } }, '编辑'),
        h('button', { type: 'button', class: 'btn btn-sm', disabled: app.rulesPage.busy, onclick: function () { copyRuleAt(rs, orderedRules, idx); } }, '复制'),
        h('button', { type: 'button', class: 'btn btn-sm', disabled: app.rulesPage.busy, onclick: function () { toggleRuleEnabled(rs, orderedRules, idx); } }, enabled ? '停用' : '启用'),
        h('button', { type: 'button', class: 'btn btn-sm btn-outline-danger', disabled: app.rulesPage.busy, onclick: function () { deleteRuleAt(rs, orderedRules, idx); } }, '删除'));
    }
    return h('div', { class: 'rule-card', 'data-rule-id': rule.id || '' },
      h('div', { class: 'rule-card-head' },
        h('div', { class: 'field-row' },
          h('strong', null, '#' + (rule.priority !== undefined ? rule.priority : idx + 1) + ' ' + (rule.name || rule.id)),
          h('span', { class: 'mono sub' }, rule.id || ''),
          h('span', { class: 'badge ' + (enabled ? 'badge-active' : 'badge-inactive') }, enabled ? '规则启用' : '规则停用'),
          h('span', { class: 'hit-badge ' + (isObserve ? 'obs' : 'act-' + (rule.action || 'unknown')) }, isObserve ? '仅观察（不进入上传表）' : (RULE_ACTION_LABELS[rule.action] || rule.action || '—')),
          h('span', { class: 'badge badge-accent' }, '实体：' + ((rule.entities || []).join('、') || '—')),
          rule.color ? h('span', { class: 'rule-color', title: '标记颜色 #' + rule.color, style: { background: '#' + rule.color } }, ' ') : null),
        draft ? h('div', { class: 'field-row' }, buttons) : h('span', { class: 'sub' }, '只读（已发布/归档版本）')),
      h('div', { class: 'rule-card-body' },
        h('div', { class: 'chips' }, conds.length ? conds : h('span', { class: 'sub' }, '无条件（仅自然位观察条件）')),
        rule.rank_condition ? h('span', { class: 'rule-cond-chip' }, '自然排名 ' + (rule.rank_condition.op || '') + ' ' + (rule.rank_condition.position || '')) : null,
        rule.bid_delta ? h('span', { class: 'badge badge-accent' }, ruleBidDeltaText(rule)) : null,
        h('span', { class: 'sub' }, '条件逻辑：' + (rule.logic === 'or' ? '或（任一满足）' : '且（全部满足）')),
        h('span', { class: 'sub' }, '范围：' + (rule.scope === 'natural' ? '自然位观察' : '广告行')),
        rule.note ? h('div', { class: 'sub' }, '备注：' + rule.note) : null,
        isObserve ? h('div', { class: 'sub' }, '观察规则仅作提示，不生成上传动作/候选，不进入导出文件。') : null));
  }

  function buildRulesetDetailPanel(rs) {
    const rp = app.rulesPage;
    const draft = rs.state === 'draft';
    const ordered = (rs.rules || []).slice().sort(function (a, b) {
      return (Number(a.priority || 0) - Number(b.priority || 0)) || (Number(a.source_index || 0) - Number(b.source_index || 0));
    });
    const metaNodes = draft ? [
      h('div', { class: 'form-grid' },
        field('规则集名称', h('input', { type: 'text', id: 'rsName', value: rs.name || '', 'aria-label': '规则集名称', style: { minWidth: '220px' } })),
        field('启用（enabled）', h('label', { class: 'field-inline' }, h('input', { type: 'checkbox', id: 'rsEnabled', checked: !!rs.enabled }), '启用该规则版本（发布后同步 rules.enabled）')),
        field('备注（note）', h('input', { type: 'text', id: 'rsNote', value: rs.note || '', 'aria-label': '规则集备注', style: { minWidth: '220px' } })),
        h('div', { class: 'field' }, h('label', null, '\u00a0'), h('button', { type: 'button', class: 'btn btn-primary', disabled: rp.busy, onclick: function () {
          const name = (document.getElementById('rsName').value || '').trim();
          const enabled = !!document.getElementById('rsEnabled').checked;
          const note = document.getElementById('rsNote').value || '';
          saveRulesetMeta(rs.id, { name: name, enabled: enabled, note: note }, '已保存规则集基本信息').catch(function () {});
        } }, '保存基本信息'))),
    ] : [
      h('div', { class: 'kv-grid' }, kv('启用', rs.enabled ? '是' : '否（未启用）'), kv('备注', rs.note || '—'), kv('发布时间', fmtDateTime(rs.published_at)), kv('归档时间', fmtDateTime(rs.archived_at))),
    ];
    const unsupported = rs.unsupported || [];
    const issues = rs.issues || [];
    const warnings = rs.warnings || [];
    const legacy = rs.legacy_settings || {};
    const nodes = [];
    nodes.push(h('div', { class: 'file-section' }, h('div', { class: 'file-section-title' }, '基本信息 / 启停 / 备注'), metaNodes));
    if (unsupported.length || issues.length || warnings.length) {
      nodes.push(h('div', { class: 'file-section' }, h('div', { class: 'file-section-title' }, '不支持项 / 问题 / 警告'),
        unsupported.length ? h('table', { class: 'mini-table' }, h('thead', null, h('tr', null, h('th', null, '不支持规则ID'), h('th', null, '名称'), h('th', null, '中文原因（unsupported）'))), h('tbody', null, unsupported.map(function (u) { return h('tr', null, h('td', { class: 'mono' }, u.rule_id || '—'), h('td', null, u.name || '—'), h('td', null, u.reason || '—')); }))) : null,
        issues.length ? h('ul', { class: 'issue-list' }, issues.map(function (x) { return h('li', null, (x.message || '') + (x.hint ? '（' + x.hint + '）' : '')); })) : null,
        warnings.length ? h('ul', { class: 'issue-list' }, warnings.map(function (x) { return h('li', null, (x.message || '') + (x.hint ? '（' + x.hint + '）' : '')); })) : null));
    }
    if (Object.keys(legacy).length) {
      nodes.push(h('div', { class: 'file-section' }, h('div', { class: 'file-section-title' }, '旧设置（legacy_settings，仅回传展示，不覆盖新默认）'),
        h('table', { class: 'mini-table' }, h('thead', null, h('tr', null, h('th', null, '旧设置项'), h('th', null, '值'))), h('tbody', null, Object.keys(legacy).map(function (k) { return h('tr', null, h('td', null, k), h('td', null, JSON.stringify(legacy[k]))); })))));
    }
    nodes.push(h('div', { class: 'file-section' },
      h('div', { class: 'panel-title-row' },
        h('div', { class: 'panel-title' }, '规则列表（' + ordered.length + ' 条；按优先级排序，数字越小越优先）'),
        draft ? h('button', { type: 'button', class: 'btn btn-primary', disabled: rp.busy, onclick: function () {
          openRuleEditorModal({
            rule: null, mode: 'new', suggestId: suggestRuleId(ordered), priority: (ordered.reduce(function (m, r) { return Math.max(m, Number(r.priority || 0)); }, 0) || 0) + 1,
            onSave: async function (raw) {
              const list = ordered.concat([raw]);
              const sorted = rulesOrderWithPriorities(list.slice().sort(function (a, b) { return (Number(a.priority || 0) - Number(b.priority || 0)) || ((Number(a.source_index || 0) - Number(b.source_index || 0))); }));
              await api('/rulesets/' + encodeURIComponent(rs.id), { method: 'PATCH', json: { rules: sorted } });
              app.rulesPage.selectedId = rs.id; app.rulesPage.simulateResult = null;
              toast('已新增草稿规则：' + raw.id, 'success');
              handleRoute();
            },
          });
        } }, '+ 新增规则') : h('span', { class: 'sub' }, '非草稿版本只读；请复制为新草稿后编辑')),
      ordered.length ? h('div', { class: 'rule-card-list' }, ordered.map(function (rule, idx, arr) { return buildRuleCard(rs, ordered, rule, idx, arr); }))
        : h('div', { class: 'empty-state', style: { padding: '16px' } }, h('h3', null, '草稿中暂无规则'), h('p', null, '点击「+ 新增规则」添加，或复制/导入含规则的规则集。'))));
    const actions = [btnLink('前往试算（本页下方）', '#/rules'), h('button', { type: 'button', class: 'btn', onclick: function () { openCopyRulesetModal(rs); } }, '复制为草稿')];
    if (draft) actions.push(h('button', { type: 'button', class: 'btn btn-primary', onclick: function () { openPublishRulesetModal(rs); } }, '发布…'));
    actions.unshift(h('button', { type: 'button', class: 'btn', onclick: function () { app.rulesPage.simulateResult = null; app.rulesPage.simulateError = null; app.rulesPage.selected = null; app.rulesPage.selectedId = null; handleRoute(); } }, '取消选中'));
    return h('div', { class: 'panel', id: 'rulesetDetailPanel' },
      h('div', { class: 'panel-title-row' },
        h('div', null,
          h('div', { class: 'panel-title' }, '规则集详情：' + (rs.name || '（未命名）')),
          h('div', { class: 'panel-sub' }, rs.id + ' · ' + rs.owner + ' v' + rs.ver + ' · ' + (RULE_STATE_LABELS[rs.state] || rs.state) + ' · 来源：' + rulesetSourceText(rs.source))),
        h('div', { class: 'field-row' },
          h('span', { class: 'badge ' + (rs.state === 'published' ? 'badge-active' : rs.state === 'draft' ? 'badge-accent' : 'badge-inactive') }, RULE_STATE_LABELS[rs.state] || rs.state),
          h('span', { class: 'badge ' + (rs.enabled ? 'badge-active' : 'badge-warn') }, rs.enabled ? '已启用' : '未启用'),
          actions)),
      draft ? alertEl('info', '草稿可编辑：新增/编辑/复制/启停/排序/删除规则；排序通过调整优先级实现（数字越小越先评估）。保存草稿不会影响已发布版本。')
        : alertEl('warn', '该规则集已' + (rs.state === 'published' ? '发布' : '归档') + '，不可直接编辑；请「复制为草稿」修改并重新发布。已发布版本若被复核草稿冻结绑定，后续新发布不会自动切换到旧复核草稿。'),
      nodes);
  }

  function buildRulesSimulatePanel() {
    const rp = app.rulesPage;
    const snaps = rp.snapshots || [];
    const snapOpts = snaps.map(function (s) { return { value: s.id, label: adsSnapshotLabel(s) }; });
    if (!snapOpts.length) snapOpts.push({ value: '', label: '当前产品没有生效广告快照' });
    const snapshotSel = selectEl({ id: 'ruleSimSnapshot', 'aria-label': '试算快照' }, snapOpts, rp.simulateSnapshotId || '', function (v) { rp.simulateSnapshotId = v; rp.simulateResult = null; rp.simulateError = null; handleRoute(); });
    const nodes = [
      h('div', { class: 'form-grid' },
        field('试算对象规则集', h('div', { class: 'field-inline' }, h('strong', null, rp.selected ? ((rp.selected.name || rp.selected.id) + '（' + rp.selected.owner + ' v' + rp.selected.ver + ' · ' + (RULE_STATE_LABELS[rp.selected.state] || rp.selected.state) + '）') : '尚未选择规则集'))),
        field('选择生效广告快照（日期/窗口）', snapshotSel),
        h('div', { class: 'field' }, h('label', null, '\u00a0'), h('button', { type: 'button', class: 'btn btn-primary', disabled: !rp.selectedId || !rp.simulateSnapshotId || rp.simulateBusy, onclick: runRulesSimulate }, rp.simulateBusy ? '试算中…' : '试算（只读）'))),
      h('div', { class: 'sub', style: { marginTop: '6px' } }, '试算只读：不发布规则版本、不覆盖草稿、不改已发布版本、不写复核/导出记录。展示原版与草案命中数、新增/消失/动作竞价变化、受影响行与逐条件实测值；已暂停行受保护不命中；自然位观察只作观察告警。'),
    ];
    if (rp.snapshotsError) nodes.push(errorBox(rp.snapshotsError, function () { handleRoute(); }));
    if (!snaps.length) nodes.push(alertEl('warn', '当前产品没有生效广告快照，无法试算：请先到数据中心导入广告报表。', '', h('div', { class: 'alert-actions' }, btnLink('前往数据中心', '#/data'))));
    if (rp.simulateError) nodes.push(errorBox(rp.simulateError, runRulesSimulate));
    if (rp.simulateResult) nodes.push(buildRulesSimulateResult(rp.simulateResult));
    return h('div', { class: 'panel', id: 'rulesSimulatePanel' },
      h('div', { class: 'panel-title-row' },
        h('div', null, h('div', { class: 'panel-title' }, '规则试算（原版 vs 草案）'),
          h('div', { class: 'panel-sub' }, '选择生效广告快照（日期/窗口）后试算；发布会前可用试算核对差异，试算不改已发布版本。')),
        h('span', { class: 'badge badge-accent' }, '只读试算')),
      nodes);
  }

  async function renderRules(view, seq) {
    const rp = app.rulesPage;
    await loadRulesPageData();
    if (seq !== app.renderSeq) return;
    const head = pageHead('规则与设置',
      '规则集（通用 / 产品专属）导入、界面编辑、启停、排序、试算与发布；仅支持暂停/降低竞价/提高竞价（观察仅作自然位/广告行提示，不进入上传表）与已确认的实体/指标白名单。',
      [btnLink('前往复盘与导出', '#/exports'), btnLink('导入 / 数据中心', '#/data')]);
    const nodes = [];
    if (rp.error) nodes.push(errorBox(rp.error, handleRoute));
    nodes.push(buildRulesGlobalSwitchPanel());
    nodes.push(buildRulesEffectivePanel());
    nodes.push(buildRulesImportPanel());
    nodes.push(buildRulesetListPanel());
    if (rp.selected) nodes.push(buildRulesetDetailPanel(rp.selected));
    nodes.push(buildRulesSimulatePanel());
    mount(view, head, nodes);
  }

  // -------------------------------------------------------------------------
  // 第二阶段：复盘与导出（复核草稿 / 预览 / 标准上传表 / 导出历史 / 回检）
  // -------------------------------------------------------------------------
  const REVIEW_STATUS_LABELS = { pending: '待处理', change: '最终改动', excluded: '被剔除', blocked: '被阻止' };
  const REVIEW_EXCLUDE_LABELS = { unselected: '未勾选', observe_only: '仅观察（不进入上传表）', no_change: '原值已等于目标值', protected_paused: '已暂停保护' };
  const CHECK_STATUS_LABELS = { matched: '已匹配', unchanged: '仍为原值', inconsistent: '不一致', unverified: '待核验' };
  const CHECK_EVIDENCE_REASON_LABELS = {
    evidence_revoked: '证据已撤销', snapshot_missing: '快照不存在', snapshot_batch_revoked: '所属批次已撤销',
    missing_collection_time: '缺失采集时点', before_reference_time: '早于参考时点', missing_target: '缺少目标行',
    ambiguous_target: '匹配到多行（ID 不唯一）', missing_field: '字段缺失', no_later_reliable_evidence: '无晚于参考时点的可靠证据',
    conflicting_latest_evidence: '同一时点存在冲突证据',
  };
  const EXPORT_STAGE_LABELS = { '': '等待中', queued: '排队中', validating: '校验预览与源文件', building: '生成标准上传表', readback: '读回校验标准结构', writing: '原子落盘并写入记录', indexing: '建立索引', done: '完成' };

  function filenameFromDisposition(cd, fallback) {
    let filename = fallback || 'download.xlsx';
    if (!cd) return filename;
    const star = /filename\*=UTF-8''([^;]+)/i.exec(cd);
    if (star) { try { return decodeURIComponent(star[1].trim().replace(/^"|"$/g, '')); } catch (e) { /* 忽略 */ } }
    const plain = /filename="?([^";]+)"?/i.exec(cd);
    if (plain) return plain[1];
    return filename;
  }
  function triggerBlobDownload(blob, filename) {
    const url = URL.createObjectURL(blob);
    const a = h('a', { href: url, download: filename });
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(function () { URL.revokeObjectURL(url); }, 2000);
  }
  async function downloadExportFile(exportId, opts) {
    const o = opts || {};
    try {
      const resp = await api('/exports/' + encodeURIComponent(exportId) + '/download', { raw: true });
      const blob = await resp.blob();
      const filename = filenameFromDisposition(resp.headers.get('Content-Disposition') || '', exportId + '.xlsx');
      triggerBlobDownload(blob, o.saveAs ? ('另存_' + filename) : filename);
      toast((o.saveAs ? '已另存导出文件：' : '已下载导出文件：') + filename + '（重新下载不产生重复动作；程序不自动上传后台，请人工打开确认）', 'success');
    } catch (err) {
      toast('下载失败：' + errorText(err), 'error');
      app.exportsPage.detailError = err;
      refreshExportsView();
    }
  }
  async function saveExportAsFile(exportId) {
    try {
      const resp = await api('/exports/' + encodeURIComponent(exportId) + '/download', { raw: true });
      const blob = await resp.blob();
      const filename = filenameFromDisposition(resp.headers.get('Content-Disposition') || '', exportId + '.xlsx');
      if (window.showSaveFilePicker) {
        try {
          const handle = await window.showSaveFilePicker({ suggestedName: filename, types: [{ description: 'Excel 工作簿', accept: { 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet': ['.xlsx'] } }] });
          const writable = await handle.createWritable();
          await writable.write(blob);
          await writable.close();
          toast('已另存导出文件：' + filename, 'success');
          return;
        } catch (e) { if (e && e.name === 'AbortError') return; /* 回退下载 */ }
      }
      triggerBlobDownload(blob, '另存_' + filename);
      toast('已另存导出文件：另存_' + filename + '（浏览器下载）', 'success');
    } catch (err) {
      toast('另存失败：' + errorText(err), 'error');
    }
  }
  function reviewFiltersQuery(ep, includePage) {
    const f = ep.reviewFilters;
    const q = {};
    if (f.rule) q.rule = f.rule;
    if (f.action) q.action = f.action;
    if (f.entity) q.entity = f.entity;
    if (f.campaign_id) q.campaign_id = f.campaign_id;
    if (f.match_type) q.match_type = f.match_type;
    if (f.selected) q.selected = f.selected;
    if (f.status) q.status = f.status;
    if (f.q) q.q = f.q;
    if (f.sort) q.sort = f.sort;
    if (f.order) q.order = f.order;
    if (includePage !== false) { q.page = String(f.page || 1); q.page_size = String(f.page_size || 20); }
    return q;
  }
  function selectFilterForApi() {
    const f = app.exportsPage.reviewFilters;
    const out = {};
    if (f.rule) out.rule = f.rule;
    if (f.action) out.action = f.action;
    if (f.entity) out.entity = f.entity;
    if (f.campaign_id) out.campaign_id = f.campaign_id;
    if (f.match_type) out.match_type = f.match_type;
    if (f.selected) out.selected = f.selected;
    if (f.status) out.status = f.status;
    if (f.q) out.q = f.q;
    return out;
  }
  function reviewHasFilters(ep) {
    const f = ep.reviewFilters;
    return !!(f.rule || f.action || f.entity || f.campaign_id || f.match_type || f.selected || f.status || f.q);
  }
  function bidMoneyText(bidU) { return bidU === null || bidU === undefined ? '—' : fmtMoneyMicro(bidU); }
  function effectiveActionLabel(row) { return (RULE_ACTION_LABELS[row.effective_action] || RULE_ACTION_LABELS[row.action] || row.action_label || row.proposed_action_label || row.action || '—'); }
  function rowBidInputValue(row) {
    let micro = null;
    if (row.final_override && row.final_override.bid_u !== null && row.final_override.bid_u !== undefined) micro = Number(row.final_override.bid_u);
    else if (row.proposed_bid_u !== null && row.proposed_bid_u !== undefined) micro = Number(row.proposed_bid_u);
    else if (row.effective_bid_u !== null && row.effective_bid_u !== undefined) micro = Number(row.effective_bid_u);
    if (micro === null || !isFinite(micro)) return '';
    return String(Number((micro / 1e6).toFixed(4)));
  }
  function allowedActionsForEntity(entity) {
    if (entity === '关键词' || entity === '商品定向') return ['pause', 'lower_bid', 'raise_bid'];
    return ['pause'];
  }
  function exportStatusLabel(status) {
    return { generated: '已生成', failed: '失败', pending: '生成中' }[status] || status || '—';
  }
  function checkStatusBadge(status) {
    const cls = status === 'matched' ? 'badge-active' : status === 'unchanged' ? 'badge-accent' : status === 'inconsistent' ? 'badge-revoked' : 'badge-inactive';
    return h('span', { class: 'badge ' + cls }, CHECK_STATUS_LABELS[status] || status || '—');
  }
  function reviewRowStatusBadge(status) {
    const cls = status === 'change' ? 'badge-active' : status === 'blocked' ? 'badge-revoked' : status === 'excluded' ? 'badge-inactive' : 'badge-warn';
    return h('span', { class: 'badge ' + cls }, REVIEW_STATUS_LABELS[status] || status || '—');
  }

  async function loadExportsList() {
    const ep = app.exportsPage;
    try {
      const data = await api('/exports');
      ep.exports = data.items || [];
      ep.exportsError = null;
    } catch (err) {
      ep.exportsError = err;
    }
  }
  async function loadReviewData() {
    const ep = app.exportsPage;
    if (!ep.reviewId) { ep.review = null; return; }
    try {
      const data = await api('/reviews/' + encodeURIComponent(ep.reviewId), { query: reviewFiltersQuery(ep, true) });
      ep.review = data;
      ep.reviewError = null;
      if ((!data.rows || !data.rows.length) && data.total > 0 && ep.reviewFilters.page > 1) {
        ep.reviewFilters.page = Math.max(1, Math.ceil(data.total / (data.page_size || 20)));
        return await loadReviewData();
      }
    } catch (err) {
      if (err.status === 404) {
        ep.review = null; ep.reviewId = ''; ep.reviewError = null;
        lsSet('exports.review_id.' + scopeKey(), '');
      } else {
        ep.reviewError = err;
      }
    }
  }
  async function loadExportsPageData() {
    const ep = app.exportsPage;
    const prod = rulesCurrentProduct();
    const tasks = [];
    let allRulesetsData = null;
    ep.snapshotsError = null; ep.rulesetsError = null; ep.exportsError = null; ep.effectiveError = null;
    ep.effective = ep.effective || null;
    tasks.push(api('/batches', { query: { kind: 'ads', product: prod || undefined } }).then(function (data) {
      const items = []; const seen = new Set();
      for (const b of data.items || []) {
        for (const s of b.snapshots || []) {
          if (!s || !s.id || !s.active || seen.has(s.id)) continue;
          if (s.series && s.series !== 'ads') continue;
          seen.add(s.id);
          items.push(s);
        }
      }
      items.sort(function (a, b) { return String(b.end_day).localeCompare(String(a.end_day)) || String(b.start_day).localeCompare(String(a.start_day)); });
      ep.snapshots = items;
    }).catch(function (err) { ep.snapshotsError = err; ep.snapshots = []; }));
    tasks.push(api('/rulesets', { query: { state: 'published' } }).then(function (data) {
      allRulesetsData = data;
      ep.globalRulesEnabled = data.global_rules_enabled === true;
      if (!prod) ep.effective = data.effective || null;
      let items = (data.items || []).filter(function (rs) { return rs.owner === 'common' || (prod && rs.owner === prod); });
      items.sort(function (a, b) {
        const pa = (prod && a.owner === prod) ? 0 : 1;
        const pb = (prod && b.owner === prod) ? 0 : 1;
        if (pa !== pb) return pa - pb;
        return (Number(b.ver || 0) - Number(a.ver || 0));
      });
      ep.publishedRulesets = items;
    }).catch(function (err) { ep.rulesetsError = err; ep.publishedRulesets = []; }));
    if (prod) {
      tasks.push(api('/rulesets', { query: { owner: prod } }).then(function (data) {
        ep.globalRulesEnabled = data.global_rules_enabled === true;
        ep.effective = data.effective || null;
      }).catch(function (err) { ep.effectiveError = err; }));
    }
    tasks.push(loadExportsList());
    await Promise.all(tasks);
    if (prod && !ep.effective && allRulesetsData) ep.effective = allRulesetsData.effective || null;
    if (prod && !ep.effective && !ep.effectiveError) ep.effectiveError = ep.rulesetsError || null;
    if (!ep.selectedSnapshotId || !ep.snapshots.some(function (s) { return s.id === ep.selectedSnapshotId; })) {
      ep.selectedSnapshotId = ep.snapshots.length ? ep.snapshots[0].id : '';
    }
    if (!ep.selectedRulesetId || !ep.publishedRulesets.some(function (r) { return r.id === ep.selectedRulesetId; })) {
      ep.selectedRulesetId = ep.publishedRulesets.length ? ep.publishedRulesets[0].id : '';
    }
    if (!ep.reviewId) ep.reviewId = lsGet('exports.review_id.' + scopeKey(), '') || '';
    if (ep.reviewId) await loadReviewData(); else ep.review = null;
  }
  function exportsEffectiveGate(ep) {
    const eff = ep.effective || {};
    const source = eff.source || 'none';
    if (effectiveRulesActive(eff, ep.globalRulesEnabled)) return { active: true, source: source, code: null, message: '', hint: '' };
    if (ep.globalRulesEnabled === false || source === 'master_disabled') {
      return {
        active: false, source: 'master_disabled', code: 'RULES_GLOBALLY_DISABLED',
        message: '全局规则主开关已关闭（rules.enabled=false）：所有规则均不启用，不能创建复核草稿。',
        hint: '请先到规则与设置开启全局规则主开关后再创建复核/导出。',
      };
    }
    if (source === 'product_disabled') {
      return {
        active: false, source: source, code: 'RULESET_DISABLED',
        message: '当前产品专属规则已禁用（不回退通用）：当前产品无生效规则，不能创建复核草稿。',
        hint: '请到规则与设置启用当前产品专属规则版本并重新发布（不会自动回退 common）。',
      };
    }
    if (source === 'common_disabled') {
      return {
        active: false, source: source, code: 'RULESET_DISABLED',
        message: '通用规则未启用（common 已发布版本 enabled=false）：当前无生效规则，不能创建复核草稿。',
        hint: '请到规则与设置启用并重新发布 common 规则版本，或为当前产品启用专属规则版本。',
      };
    }
    if (source === 'none' || !(ep.publishedRulesets || []).length) {
      return {
        active: false, source: source || 'none', code: 'RULESET_REQUIRED',
        message: '尚无已发布规则集：不能创建复核草稿。',
        hint: '请先到规则与设置导入/创建规则集，启用并发布后再创建复核。',
      };
    }
    return {
      active: false, source: source, code: 'RULESET_DISABLED',
      message: '当前生效规则集未启用（enabled=false）：不能创建复核草稿。',
      hint: '请在规则与设置启用并发布规则集后重试。',
    };
  }
  function refreshExportsView() {
    if (app.route !== 'exports' || !app.activeView || !app.activeView.isConnected) return;
    mount(app.activeView, buildExportsContent());
  }
  async function createReviewFromUi() {
    const ep = app.exportsPage;
    ep.createError = null; ep.preview = null; ep.previewStale = false; ep.previewError = null; ep.exportError = null; ep.exportJob = null; ep.exportJobId = null; ep.patchError = null; ep.conflictError = null;
    if (!ep.selectedSnapshotId || !ep.selectedRulesetId) {
      ep.createError = makeUiError('SELECT_REQUIRED', '请选择生效广告快照与已发布规则集。', '没有可用快照时请先导入广告报表；没有已发布规则时请在规则与设置导入/创建并发布。');
      refreshExportsView();
      return;
    }
    const selectedRs = (ep.publishedRulesets || []).find(function (rs) { return rs.id === ep.selectedRulesetId; }) || null;
    if (selectedRs && !selectedRs.enabled) {
      ep.createError = makeUiError('RULESET_DISABLED', '所选已发布规则集未启用（enabled=false）：不能创建复核草稿。', '请选择已启用规则集，或到规则与设置启用并重新发布该版本。', 422);
      refreshExportsView();
      return;
    }
    const gate = exportsEffectiveGate(ep);
    if (!gate.active) {
      ep.createError = makeUiError(gate.code || 'RULESET_DISABLED', gate.message, gate.hint, 422);
      refreshExportsView();
      return;
    }
    const payload = { snapshot_id: ep.selectedSnapshotId, ruleset_id: ep.selectedRulesetId };
    try {
      const res = await api('/reviews', { method: 'POST', json: payload });
      ep.reviewId = res.review_id;
      lsSet('exports.review_id.' + scopeKey(), res.review_id);
      ep.reviewFilters = { rule: '', action: '', entity: '', campaign_id: '', match_type: '', selected: '', status: '', q: '', sort: 'src_row', order: 'asc', page: 1, page_size: ep.reviewFilters.page_size || 20 };
      await loadReviewData();
      toast('已创建复核草稿：' + res.review_id + '（revision ' + res.revision + '，默认全不选）', 'success');
      refreshExportsView();
    } catch (err) {
      ep.createError = err;
      refreshExportsView();
      toast('创建复核草稿失败：' + errorText(err), 'error');
    }
  }
  async function patchReviewRows(body, opts) {
    const ep = app.exportsPage;
    const o = opts || {};
    if (!ep.review || ep.patchBusy) return null;
    const rev = ep.review.revision;
    const payload = Object.assign({ revision: rev }, body);
    ep.patchBusy = true; ep.patchError = null; ep.conflictError = null;
    try {
      const res = await api('/reviews/' + encodeURIComponent(ep.reviewId) + '/rows', { method: 'PATCH', json: payload });
      ep.patchBusy = false;
      await loadReviewData();
      if (ep.preview) ep.previewStale = true;
      if (o.okMsg) toast(o.okMsg, 'success');
      refreshExportsView();
      return res;
    } catch (err) {
      ep.patchBusy = false;
      if (err.code === 'REVISION_CONFLICT') ep.conflictError = err;
      else ep.patchError = err;
      refreshExportsView();
      toast('保存复核草稿失败：' + errorText(err), 'error');
      return null;
    }
  }
  async function reloadReviewFromServer() {
    const ep = app.exportsPage;
    ep.conflictError = null; ep.patchError = null;
    await loadReviewData();
    if (ep.preview) ep.previewStale = true;
    refreshExportsView();
    toast('已重新加载复核草稿' + (ep.review ? '（revision ' + ep.review.revision + '）' : ''), 'info');
  }
  async function applyReviewFilters() {
    await loadReviewData();
    refreshExportsView();
  }
  function resetReviewFilters() {
    const ep = app.exportsPage;
    ep.reviewFilters = { rule: '', action: '', entity: '', campaign_id: '', match_type: '', selected: '', status: '', q: '', sort: 'src_row', order: 'asc', page: 1, page_size: ep.reviewFilters.page_size || 20 };
    applyReviewFilters();
  }
  function toggleRowSelected(row, checked) {
    return patchReviewRows({ rows: [{ row_id: row.row_id, selected: !!checked }] }, {});
  }
  function changeRowAction(row, value) {
    const body = { rows: [{ row_id: row.row_id, action: value ? value : null }] };
    return patchReviewRows(body, { okMsg: value ? '已修改最终动作为「' + (RULE_ACTION_LABELS[value] || value) + '」' : '已恢复规则建议动作' });
  }
  function changeRowBid(row, rawText) {
    const ep = app.exportsPage;
    const text = String(rawText || '').trim();
    let bidU = null;
    if (text !== '') {
      const num = Number(text);
      if (!isFinite(num) || num <= 0) {
        ep.patchError = makeUiError('INVALID_BID', '最终竞价必须是大于 0 的数字（主币种单位，如 0.90）。', '请填写正的最终竞价。');
        refreshExportsView();
        return Promise.resolve(null);
      }
      bidU = Math.round(num * 1e6);
      if (bidU > 100 * 1e6) {
        ep.patchError = makeUiError('INVALID_BID', '最终竞价超出合理范围（>100 主币种单位）。', '请核对竞价金额。');
        refreshExportsView();
        return Promise.resolve(null);
      }
    }
    return patchReviewRows({ rows: [{ row_id: row.row_id, bid_u: bidU }] }, { okMsg: bidU === null ? '已清除最终竞价覆盖（恢复规则建议）' : '已保存最终竞价：' + fmtMoneyMicro(bidU) });
  }
  function changeRowNote(row, value) {
    return patchReviewRows({ rows: [{ row_id: row.row_id, note: String(value === null || value === undefined ? '' : value) }] }, {});
  }
  function selectAllFiltered(selected) {
    const ep = app.exportsPage;
    if (!ep.review) return;
    return patchReviewRows({ select_filter: selectFilterForApi(), select_filter_selected: !!selected }, { okMsg: selected ? '已全选当前筛选结果' : '已取消当前筛选结果选中' });
  }
  async function runReviewPreview() {
    const ep = app.exportsPage;
    if (!ep.reviewId) return;
    ep.previewBusy = true; ep.previewError = null; ep.exportError = null; ep.exportJob = null; ep.exportJobId = null;
    try {
      const res = await api('/reviews/' + encodeURIComponent(ep.reviewId) + '/preview', { method: 'POST', json: {} });
      ep.preview = res;
      ep.previewStale = false;
      ep.exportDigest = res.digest;
      ep.exportKey = genKey();
      const reasons = (res.blocking_reasons || []).map(function (x) { return x.message || x.code || ''; }).filter(Boolean);
      toast(res.can_export ? ('预览完成：' + res.total_changes + ' 条最终改动，可确认导出') : ('预览完成：当前不可导出' + (reasons.length ? '（' + reasons.join('；') + '）' : '')), res.can_export ? 'success' : 'warn');
    } catch (err) {
      ep.previewError = err;
      ep.preview = null;
      ep.previewStale = false;
      toast('预览失败：' + errorText(err), 'error');
    } finally {
      ep.previewBusy = false;
    }
    refreshExportsView();
  }
  function openExportConfirmModal() {
    const ep = app.exportsPage;
    const p = ep.preview;
    if (!p || !p.can_export || ep.previewStale || ep.exportBusy) return;
    const content = h('div', null,
      h('div', { class: 'kv-grid' },
        kv('复核草稿', p.review_id + ' · revision ' + p.revision),
        kv('快照', (p.snapshot ? (p.snapshot.start_day + ' ~ ' + p.snapshot.end_day + '（' + p.snapshot.days + ' 天）') : '—')),
        kv('规则集', (p.rules_name || '—') + '（' + (p.rules_owner || '') + ' v' + (p.rules_ver === null || p.rules_ver === undefined ? '—' : p.rules_ver) + '）'),
        kv('最终改动行数', p.total_changes), kv('被阻止行', p.blocked || 0), kv('预览摘要 digest', h('span', { class: 'mono', style: { wordBreak: 'break-all' } }, p.digest || '—')),
        kv('源文件', (p.source && p.source.file_name) || '—')),
      alertEl('info', '确认导出将生成标准 Amazon SP 上传表：主表「商品推广活动」59 列 A–BG + 3 张隐藏表（SP_COLUMN_IDS / Config / Sheet5）；只写确认修改行，C=更新、暂停写 R=已暂停、调价写 AB=最终竞价数值、展示指标列 AW:BG 留空；不会新增/修改列与隐藏表。',
        '同一幂等键重复点击返回同一任务/导出，不重复生成文件或动作。导出后请人工打开确认，再由您本人手工上传后台；程序不会自动上传或改价。'));
    openModal({
      title: '确认导出标准上传表',
      wide: true,
      content: content,
      actions: [
        { label: '取消', onClick: function (ctx) { ctx.close(); } },
        { label: '确认导出', primary: true, onClick: async function (ctx) { ctx.close(); await doCreateExport(); } },
      ],
    });
  }
  async function doCreateExport() {
    const ep = app.exportsPage;
    const p = ep.preview;
    if (!p || !p.can_export || ep.previewStale || ep.exportBusy) return;
    if (!ep.exportKey || ep.exportDigest !== p.digest) { ep.exportKey = genKey(); ep.exportDigest = p.digest; }
    ep.exportBusy = true; ep.exportError = null; ep.exportJob = null; ep.exportJobId = null;
    refreshExportsView();
    let jobId = null;
    try {
      const res = await api('/exports', { method: 'POST', json: { review_id: ep.reviewId, digest: p.digest, idempotency_key: ep.exportKey } });
      jobId = res.job_id;
      ep.exportJobId = jobId;
      ep.exportJob = { state: 'queued', stage: '', processed: null, total: null, cancellable: false };
      if (res.idempotent) toast('相同幂等键：复用已有导出任务 ' + jobId, 'info');
      refreshExportsView();
    } catch (err) {
      ep.exportBusy = false; ep.exportError = err; ep.exportJobId = null;
      if (err.code === 'PREVIEW_STALE') ep.previewStale = true;
      refreshExportsView();
      toast('导出失败：' + errorText(err), 'error');
      return;
    }
    try {
      const job = await pollJob(jobId, {
        shouldStop: function () { return app.exportsPage.exportJobId !== jobId; },
        onTick: function (j) {
          if (app.exportsPage.exportJobId !== jobId) return;
          const changed = !ep.exportJob || ep.exportJob.state !== j.state || ep.exportJob.stage !== j.stage || ep.exportJob.processed !== j.processed;
          ep.exportJob = j;
          if (changed) refreshExportsView();
        },
      });
      if (!job || app.exportsPage.exportJobId !== jobId) return;
      ep.exportJob = job;
      if (job.state === 'ready') {
        ep.exportBusy = false;
        ep.lastExportId = job.result_id;
        ep.exportError = null;
        toast('导出完成：' + (job.result_id || '—') + '（已写入导出历史与动作记录）', 'success');
        await loadExportsList();
        refreshExportsView();
      } else if (job.state === 'failed') {
        ep.exportBusy = false;
        ep.exportError = normalizeJobError(job.error);
        ep.exportJobId = null;
        refreshExportsView();
        toast('导出任务失败：' + errorText(ep.exportError), 'error');
      } else {
        ep.exportBusy = false;
        ep.exportError = makeUiError('EXPORT_CANCELLED', '导出任务已取消或中断。', '请重新预览并确认导出。');
        ep.exportJobId = null;
        refreshExportsView();
      }
    } catch (err) {
      ep.exportBusy = false; ep.exportError = err; ep.exportJobId = null;
      refreshExportsView();
      toast('导出任务状态获取失败：' + errorText(err), 'error');
    }
  }
  function openSubmitModal(item) {
    const content = h('div', null,
      h('div', { class: 'kv-grid' },
        kv('导出编号', item.export_id || item.id), kv('文件', item.file_name || '—'),
        kv('行数', item.row_count !== undefined ? item.row_count : '—'),
        kv('当前提交状态', item.submitted ? ('已标记已提交 ' + fmtDateTime(item.submitted_at)) : '未标记已提交')),
      h('div', { class: 'form-grid', style: { marginTop: '8px' } },
        field('提交备注（可选）', h('input', { type: 'text', id: 'submitNote', value: item.submitted_note || '', placeholder: '如：已人工打开确认并上传', 'aria-label': '提交备注', style: { minWidth: '260px' } })),
        field('提交时间（回检参考时点，可选）', h('input', { type: 'datetime-local', id: 'submitAt', 'aria-label': '提交时间' }))),
      alertEl('info', '标记已提交=确认您本人已在 Amazon 后台手工上传该文件；不改变导出状态/文件。提交时间作为执行回检的参考时点（留空用当前时间）；重复标记幂等。'),
      alertEl('warn', '程序不会自动上传或改价；导出状态（generated）、用户提交标记与回检观察结果三者相互独立。'));
    openModal({
      title: '标记已提交：' + (item.export_id || item.id),
      content: content,
      actions: [
        { label: '取消', onClick: function (ctx) { ctx.close(); } },
        { label: '确认标记已提交', primary: true, onClick: async function (ctx) {
          const note = document.getElementById('submitNote').value || '';
          const rawAt = document.getElementById('submitAt').value || '';
          const body = {};
          if (note) body.note = note;
          if (rawAt) {
            const d = new Date(rawAt);
            if (isNaN(d.getTime())) { ctx.showError(makeUiError('INVALID_SUBMITTED_AT', '提交时间格式不正确。', '请重新选择提交时间或留空。')); return false; }
            body.submitted_at = d.toISOString();
          }
          try {
            const res = await api('/exports/' + encodeURIComponent(item.export_id || item.id) + '/submit', { method: 'POST', json: body });
            ctx.close();
            app.exportsPage.submittedBusy = false;
            toast('已标记已提交：' + (res.submit && res.submit.submitted_at ? fmtDateTime(res.submit.submitted_at) : fmtDateTime(new Date().toISOString())), 'success');
            await loadExportsList();
            if (app.exportsPage.detailExportId === (item.export_id || item.id)) await loadExportDetail(item.export_id || item.id, true);
            refreshExportsView();
          } catch (err) { ctx.showError(err); return false; }
        } },
      ],
    });
  }
  async function loadExportDetail(exportId, silent) {
    const ep = app.exportsPage;
    ep.detailExportId = exportId;
    ep.detailError = null; ep.checksError = null; ep.detailBusy = true;
    try {
      const detail = await api('/exports/' + encodeURIComponent(exportId));
      ep.detail = detail;
    } catch (err) {
      ep.detail = null; ep.detailError = err;
    }
    try {
      const checks = await api('/exports/' + encodeURIComponent(exportId) + '/checks');
      ep.checks = checks;
    } catch (err) {
      ep.checks = null; ep.checksError = err;
    }
    ep.detailBusy = false;
    if (!silent) toast('已加载导出详情与回检：' + exportId, 'info');
    refreshExportsView();
  }
  async function revokeEvidence(exportId, evidenceId) {
    const ep = app.exportsPage;
    try {
      const res = await api('/exports/' + encodeURIComponent(exportId) + '/checks/evidence/' + encodeURIComponent(evidenceId) + '/revoke', { method: 'POST', json: {} });
      if (res && res.export_checks) ep.checks = res.export_checks;
      else await loadExportDetail(exportId, true);
      toast(res && res.already_revoked ? '该证据已撤销（幂等），回检状态已重算' : '已撤销证据并重算回检', 'success');
      refreshExportsView();
    } catch (err) {
      toast('撤销证据失败：' + errorText(err), 'error');
      ep.checksError = err;
      refreshExportsView();
    }
  }
  function openRevokeEvidenceModal(exportId, evidenceId) {
    openModal({
      title: '撤销回检证据',
      content: h('div', null,
        alertEl('warn', '将撤销证据「' + evidenceId + '」并立即重算该导出的执行回检；不会改变导出文件、动作记录或提交标记。重复撤销幂等。'),
        h('div', { class: 'sub' }, '低质量/已撤销证据不会覆盖最新可靠观察；证据全部撤销后回检回到「待核验」，不判未执行。')),
      actions: [
        { label: '取消', onClick: function (ctx) { ctx.close(); } },
        { label: '确认撤销证据', danger: true, onClick: async function (ctx) {
          ctx.close();
          await revokeEvidence(exportId, evidenceId);
        } },
      ],
    });
  }

  function buildExportsCreatePanel() {
    const ep = app.exportsPage;
    const prod = rulesCurrentProduct();
    const snapOpts = ep.snapshots.length ? ep.snapshots.map(function (s) { return { value: s.id, label: adsSnapshotLabel(s) }; }) : [{ value: '', label: '当前产品没有生效广告快照' }];
    const ruleOpts = ep.publishedRulesets.length ? ep.publishedRulesets.map(function (rs) {
      return { value: rs.id, label: (rs.owner === 'common' ? '通用' : '产品专属') + ' · ' + (rs.name || rs.id) + ' · ' + rs.owner + ' v' + rs.ver + ' · ' + (rs.enabled ? '已启用' : '未启用') };
    }) : [{ value: '', label: '尚无已发布规则集' }];
    const selectedRs = ep.publishedRulesets.find(function (rs) { return rs.id === ep.selectedRulesetId; }) || null;
    const gate = exportsEffectiveGate(ep);
    const source = (ep.effective && ep.effective.source) || gate.source || 'none';
    const effActive = gate.active;
    const selectedRulesetDisabled = !!(selectedRs && !selectedRs.enabled);
    const missingSelection = !ep.selectedSnapshotId || !ep.selectedRulesetId;
    const createDisabled = !!(missingSelection || ep.patchBusy || !effActive || selectedRulesetDisabled);
    let createTitle;
    if (!effActive) createTitle = gate.message || '规则未启用，不能创建复核草稿';
    else if (missingSelection) createTitle = '需要生效广告快照与已发布规则集';
    else if (selectedRulesetDisabled) createTitle = '所选规则集未启用，不能创建复核草稿';
    else createTitle = '创建复核草稿';
    const rulesLink = h('div', { class: 'alert-actions' }, btnLink('前往规则与设置', '#/rules'));
    const nodes = [];
    if (ep.snapshotsError) nodes.push(errorBox(ep.snapshotsError, function () { loadExportsPageData().then(refreshExportsView); }));
    if (ep.rulesetsError) nodes.push(errorBox(ep.rulesetsError, function () { loadExportsPageData().then(refreshExportsView); }));
    if (ep.effectiveError) nodes.push(errorBox(ep.effectiveError, function () { loadExportsPageData().then(refreshExportsView); }));
    if (ep.createError) nodes.push(errorBox(ep.createError, null));
    if (!ep.snapshots.length) nodes.push(alertEl('warn', '当前产品没有生效广告快照：无法创建复核草稿。请先在数据中心导入广告报表并确认生效。', '', h('div', { class: 'alert-actions' }, btnLink('前往数据中心', '#/data'))));
    if (!effActive) {
      if (ep.globalRulesEnabled === false || source === 'master_disabled') {
        nodes.push(alertEl('warn', '全局规则主开关已关闭（rules.enabled=false）：所有产品/通用规则均不启用，不能创建复核草稿（创建会被 422 RULES_GLOBALLY_DISABLED 阻止）。请先到规则与设置开启全局规则主开关。', '开启后仍需各 owner 已发布版本 enabled=true 才生效；禁用的专属版本不回退通用。', rulesLink));
      } else if (source === 'product_disabled') {
        nodes.push(alertEl('warn', '当前产品专属规则已禁用（不回退通用）：当前产品无生效规则，不能创建复核草稿（创建会被 422 RULESET_DISABLED 阻止）。请启用当前产品专属规则版本并重新发布。', '专属发布版本禁用时不会回退使用 common 规则。', rulesLink));
      } else if (source === 'common_disabled') {
        nodes.push(alertEl('warn', '通用规则未启用（common 已发布版本 enabled=false）：当前无生效规则，不能创建复核草稿（创建会被 422 RULESET_DISABLED 阻止）。请启用并重新发布 common 规则版本，或为当前产品启用专属规则版本。', '', rulesLink));
      } else if (!ep.publishedRulesets.length || source === 'none') {
        nodes.push(alertEl('warn', '尚无已发布规则集：无法创建复核草稿。请先到规则与设置导入/创建规则集，启用并发布（未启用规则也不会被用于创建复核或导出）。', '', rulesLink));
      } else {
        nodes.push(alertEl('warn', '当前生效规则集未启用（enabled=false）：不能创建复核草稿。', gate.hint, rulesLink));
      }
    } else if (selectedRulesetDisabled) {
      nodes.push(alertEl('warn', '所选已发布规则集未启用（enabled=false）：创建复核草稿会被 422 RULESET_DISABLED 阻止，已禁用创建按钮；请选择已启用规则集，或到规则与设置启用并重新发布所选版本。', '', rulesLink));
    }
    nodes.push(h('div', { class: 'context-line', id: 'exportsEffectiveLine' },
      h('span', null, h('strong', null, '全局主开关'), '：' + (ep.globalRulesEnabled === true ? '开启' : '关闭') + '（global_rules_enabled=' + (ep.globalRulesEnabled === null || ep.globalRulesEnabled === undefined ? '—' : String(ep.globalRulesEnabled === true)) + '）'),
      h('span', null, h('strong', null, '当前生效来源'), '：' + ruleSourceLabel(source, prod) + '（source=' + source + '）'),
      h('span', null, h('strong', null, '规则启用'), '：' + (effActive ? '是' : '否（不能创建复核草稿）') + (selectedRulesetDisabled ? ' · 所选规则集未启用' : '')),
      h('span', null, h('strong', null, '创建按钮'), '：' + (createDisabled ? '禁用（' + createTitle + '）' : '可用'))));
    nodes.push(h('div', { class: 'form-grid' },
      field('生效广告快照（产品/日期窗口）', selectEl({ id: 'expSnapshot', 'aria-label': '选择生效广告快照' }, snapOpts, ep.selectedSnapshotId || '', function (v) { app.exportsPage.selectedSnapshotId = v; app.exportsPage.createError = null; refreshExportsView(); })),
      field('已发布规则集', selectEl({ id: 'expRuleset', 'aria-label': '选择已发布规则集' }, ruleOpts, ep.selectedRulesetId || '', function (v) { app.exportsPage.selectedRulesetId = v; app.exportsPage.createError = null; refreshExportsView(); })),
      h('div', { class: 'field' }, h('label', null, '\u00a0'), h('div', { class: 'field-row' },
        h('button', { type: 'button', id: 'createReviewBtn', class: 'btn btn-primary', disabled: createDisabled, title: createTitle, 'data-effective-active': effActive ? 'true' : 'false', onclick: createReviewFromUi }, ep.reviewId ? '新建复核草稿（替换当前）' : '创建复核草稿'),
        h('button', { type: 'button', class: 'btn', onclick: function () { loadExportsPageData().then(refreshExportsView); } }, '刷新')))));
    return h('div', { class: 'panel', id: 'exportsCreatePanel' },
      h('div', { class: 'panel-title-row' },
        h('div', null, h('div', { class: 'panel-title' }, '创建复核草稿'),
          h('div', { class: 'panel-sub' }, '绑定当前生效广告快照 + 已发布规则集；草稿冻结规则版本与快照，默认全不选；需人工逐行勾选/改动作/最终竞价后才能导出。')),
        h('span', { class: 'badge badge-accent' }, '当前产品：' + (prod || '未选择'))),
      nodes,
      h('div', { class: 'sub', style: { marginTop: '6px' } }, '快照列表仅显示当前产品生效广告快照（snapshot.active）；规则集仅显示已发布 published（产品专属或通用）。草稿规则不可用于复核/导出；按当前产品 effective 规则启用状态判断：全局主开关关闭、产品专属规则禁用（不回退通用）、通用规则未启用或所选规则集未启用时，前端直接禁用创建按钮并说明原因（后端同样返回 422 中文错误）。'));
  }

  function buildReviewRow(row, ep) {
    const entity = row.entity || '';
    const editable = !ep.patchBusy;
    const actionSelect = h('select', { class: 'rev-action-select', 'aria-label': '最终动作（行 ' + row.src_row + '）', disabled: !editable, title: '可改最终动作（按实体允许范围）；留空表示按规则建议' });
    actionSelect.appendChild(h('option', { value: '', selected: !(row.final_override && row.final_override.action) }, '按规则建议（' + (row.proposed_action_label || RULE_ACTION_LABELS[row.proposed_action] || '—') + '）'));
    for (const act of allowedActionsForEntity(entity)) {
      actionSelect.appendChild(h('option', { value: act, selected: !!(row.final_override && row.final_override.action === act) }, RULE_ACTION_LABELS[act] || act));
    }
    actionSelect.value = (row.final_override && row.final_override.action && allowedActionsForEntity(entity).indexOf(row.final_override.action) >= 0) ? row.final_override.action : '';
    actionSelect.addEventListener('change', function (e) { changeRowAction(row, e.target.value); });
    const effAction = row.effective_action || row.action || row.proposed_action;
    const isBid = effAction === 'lower_bid' || effAction === 'raise_bid';
    const bidInput = h('input', { type: 'number', step: '0.01', min: '0', class: 'rev-bid-input', value: isBid ? rowBidInputValue(row) : '', disabled: !editable || !isBid, placeholder: isBid ? '最终竞价' : '—', 'aria-label': '最终竞价（行 ' + row.src_row + '）', style: { width: '104px' }, title: isBid ? '最终竞价（主币种单位；留空恢复规则建议；修改后写入微单位 bid_u）' : '仅降低/提高竞价动作可填写最终竞价' });
    bidInput.addEventListener('change', function (e) { changeRowBid(row, e.target.value); });
    const noteInput = h('input', { type: 'text', class: 'rev-note-input', value: row.note || '', disabled: !editable, placeholder: '备注（可选）', 'aria-label': '备注（行 ' + row.src_row + '）', style: { width: '150px' } });
    noteInput.addEventListener('change', function (e) { changeRowNote(row, e.target.value); });
    const checkbox = h('input', { type: 'checkbox', class: 'rev-select-checkbox', checked: !!row.selected, disabled: !editable, 'aria-label': '勾选行 ' + row.src_row + ' ' + (row.term || row.target_id || ''), title: '勾选/取消该候选行；未勾选行不会进入导出' });
    checkbox.addEventListener('change', function (e) { toggleRowSelected(row, e.target.checked); });
    const statusCellBits = [reviewRowStatusBadge(row.status)];
    if (row.status === 'blocked') {
      statusCellBits.push(h('div', { class: 'alert alert-error', style: { marginTop: '4px', padding: '4px 6px' } }, (row.blocked_message || row.blocked_code || '被阻止') + (row.blocked_code ? '（' + row.blocked_code + '）' : '')));
    } else if (row.status === 'excluded') {
      statusCellBits.push(h('div', { class: 'sub' }, REVIEW_EXCLUDE_LABELS[row.excluded_reason] || row.excluded_reason || ''));
    } else if (row.status === 'change') {
      if (row.field === 'state') statusCellBits.push(h('div', { class: 'sub' }, '状态：' + (row.before || '—') + ' → ' + (row.after || '—')));
      else if (row.field === 'bid_u') statusCellBits.push(h('div', { class: 'sub' }, '竞价：' + bidMoneyText(row.before_u) + ' → ' + bidMoneyText(row.after_u)));
    } else {
      statusCellBits.push(h('div', { class: 'sub' }, '勾选并确认动作后形成改动'));
    }
    const targetText = row.entity === '关键词' || row.entity === '商品定向'
      ? (row.term || row.raw_term || row.target_name || '—')
      : (row.campaign_name || row.group_name || row.target_id || '—');
    const targetSub = [row.target_id ? 'ID ' + row.target_id : '', row.target_name && row.target_name !== targetText ? row.target_name : '', row.target_kind ? '类型 ' + row.target_kind : ''].filter(Boolean).join(' · ');
    const ruleWhy = row.why || '';
    const proposedText = row.proposed_bid_u !== null && row.proposed_bid_u !== undefined ? (ruleProposalText({ action: row.proposed_action, value: row.proposed_bid_u, field: 'bid_u' })) : (row.proposed_action === 'pause' ? '暂停（状态 → 已暂停）' : (row.proposed_action_label || '—'));
    return h('tr', { class: row.status === 'blocked' ? 'review-row-blocked' : (row.status === 'excluded' ? 'review-row-excluded' : ''), 'data-row-id': row.row_id },
      h('td', { style: { verticalAlign: 'top' } }, checkbox),
      h('td', { class: 'nowrap' }, '行 ' + (row.src_row !== undefined ? row.src_row : '—'), h('div', { class: 'sub' }, entity || '—')),
      h('td', { class: 'wrap' }, h('div', null, row.campaign_name || '—'), h('div', { class: 'term-key' }, row.campaign_id || '—')),
      h('td', { class: 'wrap' }, h('div', null, row.group_name || '—'), h('div', { class: 'term-key' }, row.group_id || '—')),
      h('td', { class: 'wrap' }, h('div', { class: 'term-label' }, targetText), h('div', { class: 'term-key' }, targetSub || '—'), row.match_type ? h('span', { class: 'match-chip' }, row.match_type) : null, row.state_before ? h('div', { class: 'sub' }, '状态：' + row.state_before) : null),
      h('td', { class: 'wrap' }, h('div', { class: 'term-label' }, row.rule_name || row.rule_id || '—'), h('div', { class: 'term-key' }, row.rule_id || ''), h('div', { class: 'sub hit-why', title: ruleWhy }, ruleWhy || '')),
      h('td', { class: 'nowrap' }, (row.proposed_action_label || RULE_ACTION_LABELS[row.proposed_action] || '—'), h('div', { class: 'sub' }, proposedText), h('div', { class: 'sub' }, '原竞价 ' + bidMoneyText(row.bid_before_u))),
      h('td', { class: 'nowrap' }, actionSelect, h('div', { class: 'sub', style: { marginTop: '2px' } }, '当前生效：' + effectiveActionLabel(row), (row.final_override && row.final_override.action) ? '（人工覆盖）' : '（规则建议）')),
      h('td', { class: 'nowrap' }, bidInput, h('div', { class: 'sub' }, row.final_override && row.final_override.bid_u !== null && row.final_override.bid_u !== undefined ? '人工最终竞价' : (isBid ? '按规则建议' : '不适用（暂停）'))),
      h('td', null, noteInput),
      h('td', { class: 'wrap' }, h('div', { class: 'field-row' }, statusCellBits)));
  }

  function buildReviewPanel() {
    const ep = app.exportsPage;
    const r = ep.review;
    const f = ep.reviewFilters;
    if (!r) return null;
    const sum = r.summary || {};
    const rows = r.rows || [];
    const snap = r.snapshot || {};
    const rs = r.ruleset || {};
    const nodes = [];
    if (r.conflicts && r.conflicts.length) {
      for (const c of r.conflicts) {
        nodes.push(alertEl(c.severity === 'blocking' ? 'error' : 'warn', c.message || c.code || '复核冲突提示', [c.code || '', c.hint || ''].filter(Boolean).join(' · ')));
      }
    }
    if (!r.rules_enabled) {
      const gate = r.rules_gate_reason || {};
      nodes.push(alertEl('warn', '规则未启用：' + (gate.message || '当前绑定的规则集未启用或 rules.enabled=false。') + ' 预览与导出会被阻止。', gate.hint || '请在规则与设置启用并发布规则集后重新创建复核。', h('div', { class: 'alert-actions' }, btnLink('前往规则与设置', '#/rules'))));
    }
    const filterRuleOpts = [{ value: '', label: '全部规则' }];
    const ruleIds = Object.keys((r.counts && r.counts.by_rule) || {});
    for (const rid of ruleIds) filterRuleOpts.push({ value: rid, label: rid });
    if (f.rule && filterRuleOpts.every(function (o) { return o.value !== f.rule; })) filterRuleOpts.push({ value: f.rule, label: f.rule });
    const actionOpts = [{ value: '', label: '全部动作' }, { value: 'pause', label: '暂停' }, { value: 'lower_bid', label: '降低竞价' }, { value: 'raise_bid', label: '提高竞价' }];
    const entityOpts = [{ value: '', label: '全部实体' }].concat(RULE_ENTITY_OPTIONS.map(function (e) { return { value: e, label: e }; }));
    const matchOpts = [{ value: '', label: '全部匹配' }, { value: '精准', label: '精准' }, { value: '词组', label: '词组' }, { value: '广泛', label: '广泛' }];
    const statusOpts = [{ value: '', label: '全部状态' }, { value: 'pending', label: '待处理' }, { value: 'change', label: '最终改动' }, { value: 'excluded', label: '被剔除' }, { value: 'blocked', label: '被阻止' }];
    const sortOpts = [{ value: 'src_row', label: '源行号' }, { value: 'term', label: '关键词' }, { value: 'entity', label: '实体' }, { value: 'campaign_id', label: '广告活动' }, { value: 'action', label: '动作' }, { value: 'selected', label: '选中状态' }, { value: 'bid_u', label: '原竞价' }, { value: 'status', label: '状态' }];
    function filterChange(key, value) {
      ep.reviewFilters[key] = value;
      if (key !== 'page' && key !== 'page_size') ep.reviewFilters.page = 1;
      applyReviewFilters();
    }
    const searchForm = h('form', { class: 'field grow', onsubmit: function (e) { e.preventDefault(); const input = document.getElementById('revSearch'); ep.reviewFilters.q = input ? input.value.trim() : ''; ep.reviewFilters.page = 1; applyReviewFilters(); } },
      h('label', { for: 'revSearch' }, '搜索（关键词/ID/活动/组/名称）'),
      h('div', { class: 'field-row' },
        h('input', { type: 'search', id: 'revSearch', value: f.q, placeholder: '输入关键词或 ID，回车搜索', 'aria-label': '搜索复核行', style: { minWidth: '180px' } }),
        h('button', { type: 'submit', class: 'btn btn-primary' }, '搜索'),
        h('button', { type: 'button', class: 'btn', onclick: resetReviewFilters }, '重置筛选')));
    const filterNodes = [
      h('div', { class: 'filters' },
        searchForm,
        field('规则', selectEl({ 'aria-label': '按规则筛选' }, filterRuleOpts, f.rule, function (v) { filterChange('rule', v); })),
        field('动作', selectEl({ 'aria-label': '按动作筛选' }, actionOpts, f.action, function (v) { filterChange('action', v); })),
        field('实体', selectEl({ 'aria-label': '按实体筛选' }, entityOpts, f.entity, function (v) { filterChange('entity', v); })),
        field('广告活动编号', h('input', { type: 'text', value: f.campaign_id, placeholder: '如 C1', 'aria-label': '按广告活动编号筛选', style: { width: '110px' }, onchange: function (e) { filterChange('campaign_id', e.target.value.trim()); } })),
        field('匹配方式', selectEl({ 'aria-label': '按匹配方式筛选' }, matchOpts, f.match_type, function (v) { filterChange('match_type', v); })),
        field('选中状态', selectEl({ 'aria-label': '按选中状态筛选' }, [{ value: '', label: '全部' }, { value: 'true', label: '已选' }, { value: 'false', label: '未选' }], f.selected, function (v) { filterChange('selected', v); })),
        field('行状态', selectEl({ 'aria-label': '按行状态筛选' }, statusOpts, f.status, function (v) { filterChange('status', v); })),
        field('排序', selectEl({ 'aria-label': '排序字段' }, sortOpts, f.sort, function (v) { filterChange('sort', v); })),
        field('次序', selectEl({ 'aria-label': '排序方向' }, [{ value: 'asc', label: '升序' }, { value: 'desc', label: '降序' }], f.order, function (v) { filterChange('order', v); })),
        field('每页', selectEl({ 'aria-label': '每页条数' }, [20, 50, 100, 200].map(function (n) { return { value: String(n), label: n + ' 条' }; }), String(f.page_size || 20), function (v) { ep.reviewFilters.page_size = parseInt(v, 10) || 20; ep.reviewFilters.page = 1; applyReviewFilters(); }))
      )
    ];
    nodes.push(filterNodes);
    nodes.push(h('div', { class: 'context-line' },
      h('span', null, h('strong', null, '已选 / 候选'), '：' + (sum.selected || 0) + ' / ' + (sum.total_candidates || 0)),
      h('span', null, h('strong', null, '当前筛选结果'), '：' + (sum.filtered_total !== undefined ? sum.filtered_total : r.total || 0) + ' 行（已选 ' + (sum.filtered_selected || 0) + '）'),
      h('span', null, h('strong', null, '筛选隐藏的已选'), '：' + (sum.selected_hidden_by_filter || 0) + ' 行'),
      h('span', null, h('strong', null, '最终改动 / 被剔除 / 被阻止'), '：' + (sum.changes || 0) + ' / ' + (sum.excluded || 0) + ' / ' + (sum.blocked || 0)),
      h('span', null, h('strong', null, '规则集启用'), '：' + (r.rules_enabled ? '是' : '否（未启用）') + ' · 规则 ' + (rs.owner || '') + ' v' + (rs.ver === undefined ? '—' : rs.ver) + ' · ' + (rs.name || ''))));
    if ((sum.selected_hidden_by_filter || 0) > 0) {
      nodes.push(alertEl('info', '当前筛选隐藏了 ' + sum.selected_hidden_by_filter + ' 条已选行（筛选不丢选择，整体已选仍为 ' + (sum.selected || 0) + '）。清空筛选后可查看全部已选行。'));
    }
    nodes.push(h('div', { class: 'inline-actions' },
      h('button', { type: 'button', class: 'btn btn-sm', disabled: ep.patchBusy || !r, title: '对当前筛选结果全部勾选（不受分页影响）', onclick: function () { selectAllFiltered(true); } }, '全选当前筛选'),
      h('button', { type: 'button', class: 'btn btn-sm', disabled: ep.patchBusy || !r, title: '取消当前筛选结果的全部勾选', onclick: function () { selectAllFiltered(false); } }, '取消当前筛选选中'),
      h('span', { class: 'sub' }, '逐行勾选/取消会即时保存；未勾选行不会被导出；选择与最终竞价/备注持久化在草稿中。'),
      ep.patchBusy ? h('span', { class: 'spinner', 'aria-hidden': 'true' }) : null));
    if (ep.conflictError) {
      const details = ep.conflictError.details || {};
      nodes.push(alertEl('error', '保存冲突：' + (ep.conflictError.message || '复核草稿已变化，请重新加载。'),
        [ep.conflictError.code || '', ep.conflictError.hint || '', details.current_revision !== undefined ? '当前 revision=' + details.current_revision : '', details.requested_revision !== undefined ? '请求 revision=' + details.requested_revision : ''].filter(Boolean).join(' · '),
        h('div', { class: 'alert-actions' },
          h('button', { type: 'button', class: 'btn btn-sm btn-primary', onclick: reloadReviewFromServer }, '重新加载草稿'),
          h('button', { type: 'button', class: 'btn btn-sm', onclick: function () { app.exportsPage.conflictError = null; refreshExportsView(); } }, '关闭提示'))));
    }
    if (ep.patchError) {
      nodes.push(alertEl('error', '修改复核草稿失败：' + (ep.patchError.message || ''), [ep.patchError.code || '', ep.patchError.hint || ''].filter(Boolean).join(' · '),
        h('div', { class: 'alert-actions' },
          h('button', { type: 'button', class: 'btn btn-sm', onclick: function () { app.exportsPage.patchError = null; refreshExportsView(); } }, '关闭提示'),
          h('button', { type: 'button', class: 'btn btn-sm', onclick: reloadReviewFromServer }, '重新加载草稿'))));
    }
    const tbody = rows.length ? rows.map(function (row) { return buildReviewRow(row, ep); }) : [
      h('tr', null, h('td', { colspan: '11', style: { padding: '18px', textAlign: 'center' } },
        (reviewHasFilters(ep))
          ? h('div', null, h('span', null, '没有符合当前筛选条件的复核行。'), h('button', { type: 'button', class: 'btn btn-sm btn-primary', style: { marginLeft: '8px' }, onclick: resetReviewFilters }, '清空筛选条件'))
          : h('div', null, (sum.total_candidates || 0) === 0
            ? h('span', null, '该复核草稿没有候选行：规则未命中任何广告实体，或规则/快照未正确启用。可回到规则与设置试算或调整规则后重新创建复核。')
            : '暂无可显示的复核行。'))),
    ];
    const total = r.total || 0;
    const pageSize = r.page_size || f.page_size || 20;
    const totalPages = Math.max(1, Math.ceil(total / pageSize));
    const page = r.page || f.page || 1;
    const pager = h('div', { class: 'table-footer' },
      h('div', null, '筛选结果共 ' + total + ' 行 · 第 ' + page + ' / ' + totalPages + ' 页 · 每页 ' + pageSize + ' 条 · 整体已选 ' + (sum.selected || 0) + ' 行（筛选隐藏 ' + (sum.selected_hidden_by_filter || 0) + '）'),
      h('div', { class: 'pager' },
        h('button', { type: 'button', class: 'btn btn-sm', disabled: page <= 1, onclick: function () { ep.reviewFilters.page = page - 1; applyReviewFilters(); } }, '上一页'),
        h('span', null, page + ' / ' + totalPages),
        h('button', { type: 'button', class: 'btn btn-sm', disabled: page >= totalPages, onclick: function () { ep.reviewFilters.page = page + 1; applyReviewFilters(); } }, '下一页')));
    return h('div', { class: 'panel', id: 'exportsReviewPanel' },
      h('div', { class: 'panel-title-row' },
        h('div', null, h('div', { class: 'panel-title' }, '复核草稿：' + r.review_id),
          h('div', { class: 'panel-sub' }, 'revision ' + r.revision + ' · 状态 ' + (r.status || 'open') + ' · 快照 ' + (snap.product || '') + ' ' + (snap.start_day || '—') + '~' + (snap.end_day || '—') + '（' + (snap.days === undefined ? '—' : snap.days) + ' 天） · 规则集 ' + (rs.name || '—') + '（' + (rs.owner || '') + ' v' + (rs.ver === undefined ? '—' : rs.ver) + ' · ' + (rs.state || '') + '） · 源文件 ' + ((snap.source_file && snap.source_file.file_name) || '—'))),
        h('div', { class: 'field-row' },
          h('button', { type: 'button', class: 'btn btn-sm', disabled: ep.patchBusy, onclick: reloadReviewFromServer }, '重新加载草稿'),
          h('button', { type: 'button', class: 'btn btn-sm btn-primary', disabled: ep.previewBusy || !r, onclick: runReviewPreview }, ep.previewBusy ? '预览中…' : '预览最终改动清单'))),
      nodes,
      h('div', { class: 'table-wrap', style: { maxHeight: '58vh' } },
        h('table', { class: 'data review-table' },
          h('thead', null, h('tr', null,
            h('th', { scope: 'col', style: { width: '34px' } }, '选'),
            h('th', { scope: 'col' }, '源行/实体'), h('th', { scope: 'col' }, '广告活动'), h('th', { scope: 'col' }, '广告组'),
            h('th', { scope: 'col' }, '关键词/定向/匹配'), h('th', { scope: 'col' }, '规则/原因'), h('th', { scope: 'col' }, '规则建议'),
            h('th', { scope: 'col' }, '最终动作（可改）'), h('th', { scope: 'col' }, '最终竞价'), h('th', { scope: 'col' }, '备注'), h('th', { scope: 'col' }, '状态/原因'))),
          h('tbody', null, tbody))),
      pager);
  }

  function buildPreviewPanel() {
    const ep = app.exportsPage;
    const p = ep.preview;
    if (!p) {
      if (!ep.previewError) return null;
      const err = ep.previewError;
      const extraActions = [];
      if (err.code === 'RULESET_DISABLED' || err.code === 'RULESET_NOT_PUBLISHED' || err.code === 'RULESET_MISSING') extraActions.push(btnLink('前往规则与设置', '#/rules'));
      extraActions.push(h('button', { type: 'button', class: 'btn btn-sm', onclick: runReviewPreview }, '重新预览'));
      return h('div', { class: 'panel', id: 'exportsPreviewPanel' },
        h('div', { class: 'panel-title-row' }, h('div', { class: 'panel-title' }, '导出前预览'), h('span', { class: 'badge badge-revoked' }, '预览失败')),
        alertEl('error', '预览失败：' + (err.message || ''), [err.code || '', err.hint || ''].filter(Boolean).join(' · '), h('div', { class: 'alert-actions' }, extraActions)));
    }
    const nodes = [];
    const sumBits = [
      h('span', null, h('strong', null, '摘要 digest'), '：' + (p.digest || '—')),
      h('span', null, h('strong', null, 'revision'), '：' + p.revision),
      h('span', null, h('strong', null, '最终改动行'), '：' + (p.total_changes || 0)),
      h('span', null, h('strong', null, '被阻止'), '：' + (p.blocked || 0)),
      h('span', null, h('strong', null, '已选 / 候选'), '：' + (p.selected || 0) + ' / ' + (p.total_candidates || 0)),
      h('span', null, h('strong', null, '可导出'), '：' + (p.can_export ? '是' : '否')),
    ];
    nodes.push(h('div', { class: 'context-line' }, sumBits));
    nodes.push(h('div', { class: 'kv-grid' },
      kv('快照', p.snapshot ? ((p.snapshot.start_day || '—') + ' ~ ' + (p.snapshot.end_day || '—') + '（' + p.snapshot.days + ' 天） · rev ' + p.snapshot.revision) : '—'),
      kv('规则集', (p.rules_name || '—') + '（' + (p.rules_owner || '') + ' v' + (p.rules_ver === null || p.rules_ver === undefined ? '—' : p.rules_ver) + '）'),
      kv('源文件摘要', p.source ? ((p.source.file_name || '—') + ' · ' + shortHash(p.source.file_hash)) : '—'),
      kv('源批次', p.source ? (p.source.batch_id || '—') : '—')));
    for (const w of (p.warnings || [])) nodes.push(alertEl('warn', w.message || '预览警告', [w.code || '', w.hint || ''].filter(Boolean).join(' · ')));
    for (const b of (p.blocking_reasons || [])) nodes.push(alertEl('warn', '阻断：' + (b.message || b.code || '不可导出'), [b.code || '', b.hint || ''].filter(Boolean).join(' · ')));
    if (!p.can_export) nodes.push(alertEl('warn', '当前预览不可导出：' + ((p.blocking_reasons || []).map(function (x) { return x.message || x.code; }).join('；') || '存在阻挡项'), '请修正被阻止/未选行或先启用并发布规则后重新预览。'));
    if (ep.previewStale) {
      nodes.push(alertEl('warn', '草稿在预览后已修改或已发生变化：当前预览摘要（digest）已过期，需重新预览后再确认导出。', '', h('div', { class: 'alert-actions' }, h('button', { type: 'button', class: 'btn btn-sm btn-primary', onclick: runReviewPreview }, '重新预览'))));
    }
    if (ep.exportError) {
      const err = ep.exportError;
      nodes.push(alertEl('error', '导出失败：' + (err.message || ''), [err.code || '', err.hint || ''].filter(Boolean).join(' · '),
        h('div', { class: 'alert-actions' },
          h('button', { type: 'button', class: 'btn btn-sm btn-primary', onclick: runReviewPreview }, '重新预览'),
          (err.code === 'EXPORT_BLOCKED' || err.code === 'EXPORT_NO_ROWS' || err.code === 'PREVIEW_STALE') ? h('span', { class: 'sub' }, '请按提示修改复核草稿后重新预览。') : null)));
    }
    if (ep.exportBusy || (ep.exportJob && ['queued', 'running'].indexOf(ep.exportJob.state) >= 0)) {
      const j = ep.exportJob || {};
      nodes.push(h('div', { class: 'progress-box', id: 'exportProgressBox' },
        h('div', { class: 'pb-line' }, h('span', { class: 'spinner', 'aria-hidden': 'true' }),
          h('span', null, '导出任务：' + (JOB_STATE_LABELS[j.state] || j.state || '处理中')),
          h('span', null, '阶段：' + (EXPORT_STAGE_LABELS[j.stage] || j.stage || '—')),
          h('span', null, '已处理：' + (j.processed !== null && j.processed !== undefined ? fmtNumber(j.processed) : '—') + (j.total !== null && j.total !== undefined ? ' / ' + fmtNumber(j.total) : '')),
          h('span', { class: 'badge badge-warn' }, '提交中不可中断')),
        h('div', { class: 'sub' }, '幂等键已生成本次导出；双击确认不会产生第二份文件/动作。')));
    }
    if (ep.lastExportId && ep.exportJob && ep.exportJob.state === 'ready') {
      nodes.push(alertEl('success', '导出完成：导出编号 ' + ep.lastExportId + '（已写入导出历史与动作）。请到下方导出历史重新下载/标记已提交/查看回检。',
        '', h('div', { class: 'alert-actions' },
          h('button', { type: 'button', class: 'btn btn-sm btn-primary', onclick: function () { loadExportDetail(ep.lastExportId); } }, '查看回检'),
          h('button', { type: 'button', class: 'btn btn-sm', onclick: function () { downloadExportFile(ep.lastExportId); } }, '下载标准上传表'))));
    }
    const rows = p.rows || [];
    nodes.push(h('div', { class: 'file-section' },
      h('div', { class: 'file-section-title' }, '最终改动清单（' + rows.length + ' 行；按源行顺序）'),
      rows.length ? h('div', { class: 'table-wrap', style: { maxHeight: '34vh' } },
        h('table', { class: 'data' },
          h('thead', null, h('tr', null, h('th', null, '源行/实体'), h('th', null, '广告活动/组/目标'), h('th', null, '关键词/匹配'), h('th', null, '规则'), h('th', null, '动作'), h('th', null, '修改前'), h('th', null, '修改后'), h('th', null, '备注'))),
          h('tbody', null, rows.map(function (row) {
            return h('tr', null,
              h('td', { class: 'nowrap' }, '行 ' + (row.src_row !== undefined ? row.src_row : '—') + ' · ' + (row.entity || '—')),
              h('td', { class: 'nowrap' }, (row.campaign_id || '—') + (row.group_id ? ' / ' + row.group_id : '') + (row.target_id ? ' / ' + row.target_id : '')),
              h('td', { class: 'wrap' }, (row.term || row.target_name || '—') + (row.match_type ? '（' + row.match_type + '）' : '')),
              h('td', { class: 'wrap' }, row.rule_name || row.rule_id || '—'),
              h('td', { class: 'nowrap' }, row.action_label || RULE_ACTION_LABELS[row.action] || row.action || '—'),
              h('td', { class: 'nowrap' }, row.field === 'state' ? (row.before || '—') : (row.field === 'bid_u' ? bidMoneyText(row.before_u) : String(row.before === undefined ? '—' : row.before))),
              h('td', { class: 'nowrap' }, row.field === 'state' ? (row.after || '—') : (row.field === 'bid_u' ? bidMoneyText(row.after_u) : String(row.after === undefined ? '—' : row.after))),
              h('td', { class: 'wrap' }, row.note || '—'));
          })))) : h('div', { class: 'sub' }, '无最终改动行（0 行；需勾选至少一条确有变化的行并重新预览）。')));
    if ((p.blocked_rows || []).length) {
      nodes.push(h('div', { class: 'file-section' }, h('div', { class: 'file-section-title' }, '被阻止行（' + p.blocked_rows.length + '，整次导出被禁止）'),
        h('table', { class: 'mini-table' }, h('thead', null, h('tr', null, h('th', null, '行'), h('th', null, '实体'), h('th', null, '阻止码'), h('th', null, '中文原因'))),
          h('tbody', null, p.blocked_rows.map(function (b) { return h('tr', null, h('td', null, '行 ' + (b.src_row !== undefined ? b.src_row : '—')), h('td', null, b.entity || '—'), h('td', { class: 'mono' }, b.code || '—'), h('td', null, b.message || '—')); })))));
    }
    const excluded = p.excluded_rows || [];
    const exSummary = p.excluded_summary || {};
    nodes.push(h('div', { class: 'file-section' },
      h('div', { class: 'file-section-title' }, '被剔除行（' + excluded.length + '）'),
      h('div', { class: 'chips', style: { marginBottom: '6px' } }, Object.keys(exSummary).map(function (k) { return h('span', { class: 'badge' }, (REVIEW_EXCLUDE_LABELS[k] || k) + ' ' + exSummary[k]); })),
      excluded.length ? h('div', { class: 'table-wrap', style: { maxHeight: '22vh' } },
        h('table', { class: 'data' },
          h('thead', null, h('tr', null, h('th', null, '行'), h('th', null, '实体'), h('th', null, '剔除原因'))),
          h('tbody', null, excluded.map(function (e) { return h('tr', null, h('td', null, '行 ' + (e.src_row !== undefined ? e.src_row : '—')), h('td', null, e.entity || '—'), h('td', null, (e.label || REVIEW_EXCLUDE_LABELS[e.reason] || e.reason || '—'))); })))) : h('div', { class: 'sub' }, '无被剔除行。'),
      h('div', { class: 'sub', style: { marginTop: '4px' } }, '剔除原因：未勾选 / 仅观察（不进入上传表）/ 原值已等于目标值 / 已暂停保护；仅勾选确有变化的行可导出。')));
    if ((p.observations || []).length) {
      nodes.push(h('div', { class: 'file-section' }, h('div', { class: 'file-section-title' }, '自然位/观察告警（' + p.observations.length + '，仅观察不进入上传表）'),
        h('div', { class: 'rule-hit-list' }, p.observations.map(function (o) {
          return h('div', { class: 'rule-hit obs' }, h('span', { class: 'hit-rule' }, '规则：' + (o.rule_name || o.rule_id || '')), h('span', { class: 'hit-badge obs' }, '仅观察 · 观察'), o.term ? h('span', { class: 'sub' }, '词：' + o.term + (o.position !== undefined && o.position !== null ? ' · 第 ' + o.position + ' 名' : '')) : null, o.why ? h('span', { class: 'hit-why' }, o.why) : null);
        }))));
    }
    nodes.push(h('div', { class: 'file-section' },
      h('div', { class: 'file-section-title' }, '确认导出'),
      h('div', { class: 'sub', style: { marginBottom: '6px' } }, '标准上传表：主表「商品推广活动」59 列 A–BG + 隐藏表 SP_COLUMN_IDS / Config / Sheet5；只写确认修改行，C=更新、暂停通过 R=已暂停、调价写 AB=最终竞价数值、展示指标列 AW:BG 留空。确认导出需携带本预览 digest 与幂等键；生成后需人工打开确认并手工上传后台。'),
      h('div', { class: 'inline-actions' },
        h('button', { type: 'button', class: 'btn btn-primary', id: 'exportConfirmBtn', disabled: !p.can_export || ep.previewStale || ep.exportBusy || ep.patchBusy, title: !p.can_export ? '当前预览不可导出（存在阻断项或 0 行）' : (ep.previewStale ? '预览已过期，请重新预览' : '确认导出标准上传表'), onclick: openExportConfirmModal }, ep.exportBusy ? '导出中…' : '确认导出标准上传表'),
        h('button', { type: 'button', class: 'btn', disabled: ep.previewBusy || ep.patchBusy, onclick: runReviewPreview }, '重新预览'),
        !p.can_export ? h('span', { class: 'sub' }, '暂不能导出：' + (((p.blocking_reasons || []).map(function (x) { return x.message || x.code; }).join('；')) || '0 行或被阻止')) : null,
        ep.previewStale ? h('span', { class: 'sub' }, '预览已过期：请先重新预览') : null)));
    return h('div', { class: 'panel', id: 'exportsPreviewPanel' },
      h('div', { class: 'panel-title-row' },
        h('div', null, h('div', { class: 'panel-title' }, '导出前预览（最终改动清单 / 剔除原因 / 阻止项 / 源文件摘要 / digest）'),
          h('div', { class: 'panel-sub' }, '预览只读；确认导出必须使用本预览 digest；复核草稿或清单变化后 digest 失效，需要重新预览。')),
        h('span', { class: 'badge ' + (p.can_export && !ep.previewStale ? 'badge-active' : 'badge-warn') }, p.can_export ? (ep.previewStale ? '可导出（但已过期）' : '可导出') : '不可导出')),
      nodes);
  }

  function buildExportsHistoryPanel() {
    const ep = app.exportsPage;
    const items = ep.exports || [];
    const nodes = [];
    if (ep.exportsError) nodes.push(errorBox(ep.exportsError, function () { loadExportsList().then(refreshExportsView); }));
    const rows = items.map(function (it) {
      const id = it.export_id || it.id;
      return h('tr', { class: ep.detailExportId === id ? 'selected' : '', 'data-export-id': id },
        h('td', { class: 'wrap' }, h('div', { class: 'term-label' }, it.file_name || '—'), h('div', { class: 'term-key' }, id + ' · ' + shortHash(it.file_sha256))),
        h('td', { class: 'nowrap sub' }, fmtDateTime(it.created_at), h('div', null, '复核 ' + (it.review_id || '—'))),
        h('td', { class: 'wrap' }, (it.product || '—') + (it.store || it.market ? ' · ' + (it.store || '') + '/' + (it.market || '') : ''), h('div', { class: 'sub' }, (it.start_day || '—') + ' ~ ' + (it.end_day || '—') + (it.days > 1 ? '（' + it.days + ' 天）' : ''))),
        h('td', { class: 'num' }, it.row_count === undefined || it.row_count === null ? '—' : fmtNumber(it.row_count)),
        h('td', { class: 'nowrap sub' }, (it.rules && (it.rules.owner || '') + ' v' + (it.rules.ver === undefined ? '—' : it.rules.ver)) || '—', h('div', null, (it.rules && it.rules.name) || '')),
        h('td', { class: 'nowrap' }, h('span', { class: 'badge ' + (it.state === 'generated' ? 'badge-active' : 'badge-warn') }, exportStatusLabel(it.state)), h('div', { class: 'sub' }, '读回校验：' + (it.readback_ok ? '通过' : '未通过'))),
        h('td', { class: 'nowrap' }, it.submitted ? h('span', { class: 'badge badge-active', title: it.submitted_note || '' }, '已提交') : h('span', { class: 'badge badge-inactive' }, '未提交'), h('div', { class: 'sub' }, it.submitted ? fmtDateTime(it.submitted_at) : '—'), it.submitted_note ? h('div', { class: 'sub' }, it.submitted_note) : null),
        h('td', { class: 'nowrap sub' }, it.file_size !== undefined && it.file_size !== null ? fmtNumber(it.file_size) + ' 字节' : '—'),
        h('td', null, h('div', { class: 'field-row' },
          h('button', { type: 'button', class: 'btn btn-sm btn-primary', title: '重新下载（不产生重复动作）', onclick: function () { downloadExportFile(id); } }, '重新下载'),
          h('button', { type: 'button', class: 'btn btn-sm', title: '另存导出文件', onclick: function () { saveExportAsFile(id); } }, '另存'),
          h('button', { type: 'button', class: 'btn btn-sm', disabled: ep.submittedBusy, title: '标记本人已人工上传后台（不改文件/导出状态）', onclick: function () { openSubmitModal(it); } }, '标记已提交…'),
          h('button', { type: 'button', class: 'btn btn-sm', title: '查看导出详情、动作清单、回检状态与证据', onclick: function () { loadExportDetail(id); } }, '查看回检'))));
    });
    return h('div', { class: 'panel', id: 'exportsHistoryPanel' },
      h('div', { class: 'panel-title-row' },
        h('div', null, h('div', { class: 'panel-title' }, '导出历史（' + items.length + '）'),
          h('div', { class: 'panel-sub' }, '保留导出批次、状态、文件摘要；重新下载/另存不产生新动作；标记已提交不改变导出状态；回检状态与证据独立查看（导出状态 / 已提交 / 观察结果三者独立）。')),
        h('div', { class: 'field-row' },
          h('button', { type: 'button', class: 'btn btn-sm', onclick: function () { loadExportsList().then(refreshExportsView); } }, '刷新导出历史'),
          btnLink('前往数据中心', '#/data', 'btn-sm'))),
      nodes,
      items.length ? h('div', { class: 'table-wrap', style: { maxHeight: '42vh' } },
        h('table', { class: 'data' },
          h('thead', null, h('tr', null, h('th', null, '文件 / 导出编号'), h('th', null, '创建时间 / 复核'), h('th', null, '产品 / 快照'), h('th', { class: 'num' }, '行数'), h('th', null, '规则集'), h('th', null, '状态 / 读回'), h('th', null, '提交标记'), h('th', { class: 'num' }, '大小'), h('th', null, '操作'))),
          h('tbody', null, rows))) : h('div', { class: 'empty-state', style: { padding: '16px' } },
        h('h3', null, '暂无导出记录'), h('p', null, '完成复核预览并确认导出后，这里显示导出历史、标准上传表下载、提交标记与回检入口。')));
  }

  function buildExportDetailPanel() {
    const ep = app.exportsPage;
    if (!ep.detailExportId) return null;
    const id = ep.detailExportId;
    const d = ep.detail;
    const checks = ep.checks;
    const nodes = [];
    if (ep.detailBusy) nodes.push(h('div', { class: 'progress-box' }, h('div', { class: 'pb-line' }, h('span', { class: 'spinner', 'aria-hidden': 'true' }), h('span', null, '正在加载导出详情与回检…'))));
    if (ep.detailError) nodes.push(errorBox(ep.detailError, function () { loadExportDetail(id); }));
    if (d) {
      nodes.push(h('div', { class: 'file-section' },
        h('div', { class: 'file-section-title' }, '导出详情与文件摘要'),
        h('div', { class: 'kv-grid' },
          kv('导出编号', d.export_id), kv('导出状态', exportStatusLabel(d.export_status) + '（' + (d.export_status || '—') + '）'),
          kv('复核草稿', (d.review_id || '—') + (d.review ? ' · revision ' + d.review.revision : '')),
          kv('创建时间', fmtDateTime(d.created_at)),
          kv('产品 / 店铺 / 站点', (d.product || '—') + ' · ' + (d.store || '—') + ' / ' + (d.market || '—')),
          kv('快照范围', (d.start_day || '—') + ' ~ ' + (d.end_day || '—') + '（' + d.days + ' 天）'),
          kv('规则集', (d.rules && ((d.rules.name || '—') + '（' + (d.rules.owner || '') + ' v' + d.rules.ver + '）')) || '—'),
          kv('行数', d.row_count === undefined ? '—' : fmtNumber(d.row_count)),
          kv('文件', (d.file_name || '—') + ' · ' + (d.file_size ? fmtNumber(d.file_size) + ' 字节' : '—')),
          kv('SHA256', h('span', { class: 'mono', style: { wordBreak: 'break-all' } }, d.file_sha256 || '—')),
          kv('文件存在 / 摘要一致', d.file ? ((d.file.exists ? '存在' : '缺失') + ' / ' + (d.file.sha256_match ? '一致' : '不一致/无法校验')) : '—'),
          kv('读回校验', h('span', { class: 'badge ' + ((d.manifest && d.manifest.readback && d.manifest.readback.ok) ? 'badge-active' : 'badge-warn') }, (d.manifest && d.manifest.readback && d.manifest.readback.ok) ? '通过' : '未通过')),
          kv('模板来源', (d.manifest && d.manifest.template && d.manifest.template.source) || '内置合成结构模板（真实模板放入受管 templates/ 后自动沿用）'),
          kv('源文件', d.source ? ((d.source.file_name || '—') + ' · ' + shortHash(d.source.file_sha256 || d.source.file_hash || '')) : '—'),
          kv('提交标记', d.submit && d.submit.submitted ? ('已提交 · ' + fmtDateTime(d.submit.submitted_at) + (d.submit.note ? ' · ' + d.submit.note : '')) : '未提交'),
          kv('备注', d.note || '—')),
        h('div', { class: 'inline-actions' },
          h('button', { type: 'button', class: 'btn btn-sm btn-primary', onclick: function () { downloadExportFile(d.export_id); } }, '重新下载'),
          h('button', { type: 'button', class: 'btn btn-sm', onclick: function () { saveExportAsFile(d.export_id); } }, '另存'),
          h('button', { type: 'button', class: 'btn btn-sm', onclick: function () { openSubmitModal(d); } }, d.submit && d.submit.submitted ? '修改提交信息…' : '标记已提交…'))));
      const acts = d.actions || [];
      nodes.push(h('div', { class: 'file-section' },
        h('div', { class: 'file-section-title' }, '动作记录（' + acts.length + '）'),
        acts.length ? h('div', { class: 'table-wrap', style: { maxHeight: '26vh' } },
          h('table', { class: 'data' },
            h('thead', null, h('tr', null, h('th', null, '动作ID / 行'), h('th', null, '实体 / 活动 / 组 / 目标'), h('th', null, '词 / 匹配'), h('th', null, '原值'), h('th', null, '期望修改'))),
            h('tbody', null, acts.map(function (a) {
              const b = a.before || {}; const des = a.desired || {};
              const beforeText = des.field === 'state' ? (b.state || '—') : (b.bid_u !== null && b.bid_u !== undefined ? fmtMoneyMicro(b.bid_u) : '—');
              const afterText = des.field === 'state' ? (des.state || '—') : (des.bid_u !== null && des.bid_u !== undefined ? fmtMoneyMicro(des.bid_u) : '—');
              return h('tr', null,
                h('td', { class: 'nowrap mono' }, a.action_id || '—', h('div', { class: 'sub' }, 'row ' + (a.row_id || '—'))),
                h('td', { class: 'wrap' }, (b.entity || '—') + ' · ' + (b.campaign_id || '—') + (b.group_id ? ' / ' + b.group_id : '') + (b.target_id ? ' / ' + b.target_id : '')),
                h('td', { class: 'wrap' }, (b.raw_term || b.term || '—') + (b.match_type ? '（' + b.match_type + '）' : '')),
                h('td', { class: 'nowrap' }, beforeText),
                h('td', { class: 'nowrap' }, (des.action_label || RULE_ACTION_LABELS[des.action] || des.action || '—') + ' → ' + afterText));
            })))) : h('div', { class: 'sub' }, '无动作记录。')));
    }
    if (ep.checksError) nodes.push(errorBox(ep.checksError, function () { loadExportDetail(id); }));
    if (checks) {
      const sm = checks.summary || {};
      nodes.push(h('div', { class: 'file-section', id: 'exportChecksSection' },
        h('div', { class: 'panel-title-row' },
          h('div', null, h('div', { class: 'panel-title' }, '执行回检（导出状态 / 已提交 / 观察结果三者独立）'),
            h('div', { class: 'panel-sub' }, '参考时点：' + fmtDateTime(checks.reference_time) + '（' + (checks.reference_time_source === 'submitted_at' ? '用户提交时间' : '导出创建时间') + '）；只接受晚于参考时点、同范围、同实体键唯一匹配且未撤销的可靠证据；低质量/已撤销证据不覆盖最新可靠观察；不能以当前值证明多次历史动作。')),
          h('div', { class: 'chips' },
            h('span', { class: 'badge' }, '全部 ' + (sm.total || 0)),
            h('span', { class: 'badge badge-active' }, '已匹配 ' + (sm.matched || 0)),
            h('span', { class: 'badge badge-accent' }, '仍为原值 ' + (sm.unchanged || 0)),
            h('span', { class: 'badge badge-revoked' }, '不一致 ' + (sm.inconsistent || 0)),
            h('span', { class: 'badge badge-inactive' }, '待核验 ' + (sm.unverified || 0)),
            h('span', { class: 'badge ' + (checks.export_status === 'generated' ? 'badge-active' : 'badge-warn') }, '导出状态：' + exportStatusLabel(checks.export_status)),
            h('span', { class: 'badge ' + ((checks.submit && checks.submit.submitted) ? 'badge-active' : 'badge-inactive') }, '提交：' + ((checks.submit && checks.submit.submitted) ? ('已提交 ' + fmtDateTime(checks.submit.submitted_at)) : '未提交')))),
        h('div', { class: 'sub', style: { marginBottom: '6px' } }, checks.note || ''),
        (checks.items || []).length ? h('div', { class: 'table-wrap', style: { maxHeight: '42vh' } },
          h('table', { class: 'data' },
            h('thead', null, h('tr', null, h('th', null, '实体 / 活动 / 组 / 目标'), h('th', null, '词 / 匹配'), h('th', null, '动作 / 字段'), h('th', null, '原值'), h('th', null, '期望'), h('th', null, '观察值 / 观察时点'), h('th', null, '回检状态 / 原因'), h('th', null, '证据'), h('th', null, '后续导出'))),
            h('tbody', null, (checks.items || []).map(function (it) {
              const obs = it.observation || {};
              const fieldText = it.field === 'state' ? '状态' : (it.field === 'bid_u' ? '竞价' : (it.field || '—'));
              const beforeText = it.field === 'state' ? (it.before || '—') : (it.before !== null && it.before !== undefined ? bidMoneyText(it.before) : '—');
              const expText = it.field === 'state' ? (it.expected || '—') : (it.expected !== null && it.expected !== undefined ? bidMoneyText(it.expected) : '—');
              const obsText = obs.observed !== null && obs.observed !== undefined ? (it.field === 'state' ? obs.observed : bidMoneyText(obs.observed)) : '—';
              const evidence = it.evidence || [];
              return h('tr', null,
                h('td', { class: 'wrap' }, (it.entity || '—') + ' · ' + (it.campaign_id || '—') + (it.group_id ? ' / ' + it.group_id : '') + (it.target_id ? ' / ' + it.target_id : '')),
                h('td', { class: 'wrap' }, (it.term || '—') + (it.match_type ? '（' + it.match_type + '）' : '')),
                h('td', { class: 'nowrap' }, (it.action_label || RULE_ACTION_LABELS[it.action] || it.action || '—') + ' · ' + fieldText),
                h('td', { class: 'nowrap' }, beforeText),
                h('td', { class: 'nowrap' }, expText),
                h('td', { class: 'wrap' }, h('span', null, obsText), h('div', { class: 'sub' }, obs.observed_at ? fmtDateTime(obs.observed_at) : '无可靠观察时点')),
                h('td', { class: 'wrap' }, checkStatusBadge(obs.status), h('div', { class: 'sub' }, (obs.reasons || []).map(function (r) { return CHECK_EVIDENCE_REASON_LABELS[r] || r; }).join('、')), h('div', { class: 'sub' }, obs.note || '')),
                h('td', { class: 'wrap' }, evidence.length ? evidence.map(function (e) {
                  const revoked = !!e.revoked;
                  const valid = !!e.valid && !revoked;
                  const reason = e.reason ? (CHECK_EVIDENCE_REASON_LABELS[e.reason] || e.reason) : '';
                  return h('div', { class: 'evidence-item ' + (valid ? 'valid' : 'invalid') },
                    h('div', { class: 'field-row' },
                      h('span', { class: 'badge ' + (valid ? 'badge-active' : (revoked ? 'badge-inactive' : 'badge-warn')) }, revoked ? '已撤销' : (valid ? '有效' : '无效')),
                      h('span', { class: 'mono sub' }, e.evidence_id || '—'),
                      h('span', { class: 'sub' }, e.kind === 'explicit' ? '显式证据' : '快照证据')),
                    h('div', { class: 'sub' }, '观察时点 ' + (e.observed_at ? fmtDateTime(e.observed_at) : '—') + ' · 观察值 ' + (e.observed !== null && e.observed !== undefined ? (it.field === 'state' ? e.observed : bidMoneyText(e.observed)) : '—') + (reason ? ' · 原因：' + reason : '')),
                    e.note ? h('div', { class: 'sub' }, '备注：' + e.note) : null,
                    (!revoked && e.evidence_id) ? h('button', { type: 'button', class: 'btn btn-sm', onclick: function () { openRevokeEvidenceModal(id, e.evidence_id); } }, '撤销证据…') : null);
                }) : h('span', { class: 'sub' }, '无证据记录')),
                h('td', { class: 'wrap sub' }, (it.later_exports || []).length
                  ? h('div', null, '后续同对象/字段导出（仅展示，分开比较）：', h('ul', { class: 'issue-list' }, (it.later_exports || []).map(function (l) { return h('li', null, (l.export_id || '') + ' · ' + fmtDateTime(l.created_at) + ' · ' + (l.action || '') + ' · 期望 ' + (l.expected !== undefined ? l.expected : '—') + (l.submitted_at ? ' · 已提交 ' + fmtDateTime(l.submitted_at) : '')); })))
                  : '无后续导出'));
            })))) : h('div', { class: 'sub' }, '暂无动作可回检。')));
    }
    return h('div', { class: 'panel', id: 'exportDetailPanel' },
      h('div', { class: 'panel-title-row' },
        h('div', null, h('div', { class: 'panel-title' }, '导出详情与执行回检：' + id),
          h('div', { class: 'panel-sub' }, '查看文件摘要、动作清单、读回校验、提交信息与执行回检证据（已匹配/仍为原值/不一致/待核验；证据撤销即时重算）。')),
        h('div', { class: 'field-row' },
          h('button', { type: 'button', class: 'btn btn-sm', disabled: ep.detailBusy, onclick: function () { loadExportDetail(id); } }, '刷新详情/回检'),
          h('button', { type: 'button', class: 'btn btn-sm', onclick: function () { app.exportsPage.detailExportId = ''; app.exportsPage.detail = null; app.exportsPage.checks = null; app.exportsPage.detailError = null; app.exportsPage.checksError = null; refreshExportsView(); } }, '收起详情'))),
      nodes);
  }

  function buildExportsContent() {
    const ep = app.exportsPage;
    const head = pageHead('复盘与导出',
      '选择生效广告快照与已发布规则集创建复核草稿 → 人工逐行勾选/修改最终动作与竞价/备注 → 预览最终改动清单与 digest → 确认导出标准 SP 上传表 → 导出历史/重新下载/另存/标记已提交/执行回检。程序不自动上传或改价。',
      [btnLink('前往规则与设置', '#/rules'), btnLink('导入 / 数据中心', '#/data')]);
    const nodes = [];
    nodes.push(buildExportsCreatePanel());
    if (ep.reviewError) nodes.push(errorBox(ep.reviewError, function () { loadReviewData().then(refreshExportsView); }));
    if (ep.review) nodes.push(buildReviewPanel());
    else if (ep.reviewId) nodes.push(h('div', { class: 'panel' }, h('div', { class: 'loading' }, '正在加载复核草稿…')));
    const previewPanel = buildPreviewPanel();
    if (previewPanel) nodes.push(previewPanel);
    nodes.push(buildExportsHistoryPanel());
    const detailPanel = buildExportDetailPanel();
    if (detailPanel) nodes.push(detailPanel);
    return [head, nodes];
  }

  async function renderExports(view, seq) {
    mount(view, h('div', { class: 'loading' }, '加载复核、导出历史与回检…'));
    await loadExportsPageData();
    if (seq !== app.renderSeq) return;
    mount(view, buildExportsContent());
  }

  // -------------------------------------------------------------------------
  // 第三阶段：设置页（FR-47 · GET/PUT /api/v1/settings）
  // -------------------------------------------------------------------------
  const SETTING_TYPE_LABELS = { string: '文本', integer: '整数', boolean: '布尔', date: '日期', array: '分段数组' };
  const SETTING_BAND_META = {
    'value_tier.rank_bands': { limitField: 'max_position', limitLabel: '自然排名上限', coefLabel: '系数' },
    'value_tier.aba_bands': { limitField: 'max_rank', limitLabel: '周 ABA 排名上限', coefLabel: '系数' },
  };
  function settingClone(v) { return v === undefined ? undefined : JSON.parse(JSON.stringify(v)); }
  function settingKeyId(key) { return String(key || '').replace(/[^A-Za-z0-9_-]/g, '-'); }
  function settingDraftFromValues(data) {
    const out = {};
    for (const item of (data && data.items) || []) {
      const key = item.key;
      const v = (data.values && Object.prototype.hasOwnProperty.call(data.values, key)) ? data.values[key] : item.value;
      if (item.type === 'boolean') out[key] = !!v;
      else if (item.type === 'array') out[key] = settingClone(Array.isArray(v) ? v : []);
      else if (v === null || v === undefined) out[key] = '';
      else out[key] = String(v);
    }
    return out;
  }
  function settingValueText(item, value) {
    if (!item) return value === null || value === undefined ? '—' : String(value);
    if (item.type === 'boolean') return value ? '开启（true）' : '关闭（false）';
    if (value === null || value === undefined) return '空（未设置）';
    if (typeof value === 'string' && value === '') return '空（未指定）';
    if (item.type === 'array' && Array.isArray(value)) {
      const meta = SETTING_BAND_META[item.key];
      if (meta) {
        return value.map(function (b) {
          const limit = b ? b[meta.limitField] : null;
          const coef = b ? b.coef : '';
          if (limit === null || limit === undefined) return '其余 → ' + coef;
          return '≤' + fmtNumber(limit) + ' → ' + coef;
        }).join('；') || '（空数组）';
      }
      if (item.key === 'value_tier.total_bands') {
        return value.map(function (b) {
          if (!b) return '—';
          const min = b.min; const max = b.max; const label = b.label || '—';
          if (max === null || max === undefined) return '≥' + min + ' → ' + label;
          if (Number(min) === 0) return '≤' + max + ' → ' + label;
          return min + '–' + max + ' → ' + label;
        }).join('；') || '（空数组）';
      }
      return JSON.stringify(value);
    }
    return String(value);
  }
  function settingConstraintsText(item) {
    const c = (item && item.constraints) || {};
    const parts = [];
    if (c.note) parts.push(c.note);
    if (c.format) parts.push('格式：' + c.format);
    if (Array.isArray(c.examples) && c.examples.length) parts.push('示例：' + c.examples.join('、'));
    if (Array.isArray(c.recommended) && c.recommended.length) parts.push('常用：' + c.recommended.join(' / '));
    if (c.order) parts.push(c.order);
    if (c.allow_empty) parts.push('允许留空');
    if (c.nullable) parts.push('可留空（null）');
    return parts.join(' · ');
  }
  function normalizeSettingIntish(raw) {
    if (raw === null || raw === undefined) return null;
    const s = String(raw).trim();
    if (s === '') return null;
    if (/^-?\d+$/.test(s)) return Number(s);
    return s;
  }
  function normalizeSettingArray(key, raw) {
    const arr = Array.isArray(raw) ? raw : [];
    if (key === 'value_tier.total_bands') {
      return arr.map(function (row) {
        const r = row || {};
        return { min: normalizeSettingIntish(r.min), max: normalizeSettingIntish(r.max), label: r.label === null || r.label === undefined ? '' : String(r.label) };
      });
    }
    const meta = SETTING_BAND_META[key] || { limitField: key === 'value_tier.aba_bands' ? 'max_rank' : 'max_position' };
    return arr.map(function (row) {
      const r = row || {};
      const out = {};
      out[meta.limitField] = normalizeSettingIntish(r[meta.limitField]);
      out.coef = normalizeSettingIntish(r.coef);
      return out;
    });
  }
  function collectSettingValue(item) {
    const sp = app.settingsPage;
    const raw = sp.draft[item.key];
    if (item.type === 'boolean') return !!raw;
    if (item.type === 'array') return normalizeSettingArray(item.key, raw);
    if (item.type === 'integer') return normalizeSettingIntish(raw);
    if (item.type === 'date') {
      const s = raw === null || raw === undefined ? '' : String(raw).trim();
      return s === '' ? null : s;
    }
    return raw === null || raw === undefined ? '' : String(raw);
  }
  function settingsCollectPayload() {
    const sp = app.settingsPage;
    const data = sp.data;
    const payload = {}; const labels = {};
    if (!data || !Array.isArray(data.items)) return { payload: payload, count: 0, labels: labels };
    for (const item of data.items) {
      if (item.editable === false) continue;
      const value = collectSettingValue(item);
      const baseline = (data.values && Object.prototype.hasOwnProperty.call(data.values, item.key)) ? data.values[item.key] : item.value;
      if (JSON.stringify(value) !== JSON.stringify(baseline)) {
        payload[item.key] = value;
        labels[item.key] = item.label;
      }
    }
    return { payload: payload, count: Object.keys(payload).length, labels: labels };
  }
  function settingItemByKey(key) {
    const data = app.settingsPage.data;
    return ((data && data.items) || []).find(function (i) { return i.key === key; }) || null;
  }
  function updateSettingsDirtyIndicator() {
    const sp = app.settingsPage;
    let count = 0;
    try { count = settingsCollectPayload().count; } catch (e) { count = 0; }
    sp.dirty = count > 0;
    const badge = document.getElementById('settingsDirtyBadge');
    if (badge) {
      badge.className = 'badge ' + (sp.dirty ? 'badge-warn' : 'badge-inactive');
      badge.textContent = sp.dirty ? ('未保存修改 ' + count + ' 项') : '无未保存修改';
    }
    const saveBtn = document.getElementById('settingsSaveBtn');
    if (saveBtn) { saveBtn.disabled = !!sp.saving; saveBtn.textContent = sp.saving ? '保存中…' : '保存设置'; saveBtn.title = sp.dirty ? '保存已修改的设置项（PUT /api/v1/settings）' : '没有未保存的修改（仍可点击保存，后端为 no-op）'; }
    const resetBtn = document.getElementById('settingsResetBtn');
    if (resetBtn) resetBtn.disabled = !!sp.saving || !sp.dirty;
  }
  function settingRemoveFieldErrorDom(key) {
    const sp = app.settingsPage;
    if (sp.fieldErrors && sp.fieldErrors[key]) { delete sp.fieldErrors[key]; }
    const errorEl = document.getElementById('setting-error-' + settingKeyId(key));
    if (errorEl) errorEl.remove();
    const itemEl = document.getElementById('setting-item-' + settingKeyId(key));
    if (itemEl) itemEl.classList.remove('has-error');
  }
  function settingUpdateDraft(key, value) {
    const sp = app.settingsPage;
    sp.draft[key] = value;
    settingRemoveFieldErrorDom(key);
    if (sp.saveResult) {
      sp.saveResult = null;
      const old = document.getElementById('settingsSaveResult');
      if (old) old.remove();
    }
    updateSettingsDirtyIndicator();
  }
  function mapSettingFieldErrors(err, data) {
    const out = {};
    if (!err) return out;
    const details = err.details || {};
    const field = String(details.field || details.key || '').trim();
    const items = ((data && data.items) || []).filter(function (i) { return i.editable !== false; });
    const keys = items.map(function (i) { return i.key; });
    let key = '';
    if (keys.indexOf(field) >= 0) key = field;
    else {
      for (const k of keys) {
        if (field === k || field.indexOf(k + '[') === 0 || field.indexOf(k + '.') === 0) {
          if (k.length > key.length) key = k;
        }
      }
    }
    const detailsKey = details.key && keys.indexOf(details.key) >= 0 ? details.key : null;
    if (detailsKey && (!key || detailsKey.length > key.length)) key = detailsKey;
    const entry = {
      message: err.message || '设置校验失败。',
      hint: err.hint || '',
      code: err.code || '',
      field: field || key,
      value: Object.prototype.hasOwnProperty.call(details, 'value') ? details.value : undefined,
    };
    if (key) out[key] = entry;
    if (err.code === 'INVALID_SETTING_RELATION') {
      for (const k of ['product_phase.new_max_days', 'product_phase.growth_max_days']) {
        if (keys.indexOf(k) >= 0) out[k] = entry;
      }
    }
    return out;
  }
  function addSettingBand(key) {
    const sp = app.settingsPage;
    const meta = SETTING_BAND_META[key];
    if (!meta) return;
    const arr = settingClone(sp.draft[key] || []);
    if (arr.length >= 20) { toast('最多 20 段。', 'warn'); return; }
    const lastIndex = arr.length - 1;
    const last = arr[lastIndex] || {};
    let lastFinite = null;
    for (let i = arr.length - 1; i >= 0; i -= 1) {
      const v = normalizeSettingIntish(arr[i] && arr[i][meta.limitField]);
      if (typeof v === 'number') { lastFinite = v; break; }
    }
    const suggested = lastFinite === null ? 1 : Math.max(lastFinite + 1, lastFinite * 2);
    const coef = last.coef === null || last.coef === undefined || last.coef === '' ? '1' : last.coef;
    const newRow = {}; newRow[meta.limitField] = suggested; newRow.coef = coef;
    const newArr = [];
    for (const row of arr) newArr.push(settingClone(row));
    const lastLimitRaw = last[meta.limitField];
    if (lastLimitRaw === null || lastLimitRaw === undefined || String(lastLimitRaw).trim() === '') {
      newArr.splice(Math.max(0, lastIndex), 0, newRow);
    } else {
      const tail = {}; tail[meta.limitField] = null; tail.coef = coef;
      newArr.push(tail);
    }
    settingUpdateDraft(key, newArr);
    refreshSettingsView();
  }
  function removeSettingBand(key, idx) {
    const sp = app.settingsPage;
    const meta = SETTING_BAND_META[key];
    if (!meta) return;
    const arr = settingClone(sp.draft[key] || []);
    if (arr.length <= 1) { toast('至少保留 1 段。', 'warn'); return; }
    arr.splice(idx, 1);
    if (idx === arr.length && arr.length && (arr[arr.length - 1][meta.limitField] !== null && arr[arr.length - 1][meta.limitField] !== '' && arr[arr.length - 1][meta.limitField] !== undefined)) {
      arr[arr.length - 1][meta.limitField] = null;
    }
    settingUpdateDraft(key, arr);
    refreshSettingsView();
  }
  function addTotalBand(key) {
    const sp = app.settingsPage;
    const arr = settingClone(sp.draft[key] || []);
    if (arr.length >= 20) { toast('最多 20 段。', 'warn'); return; }
    const used = new Set(arr.map(function (b) { return String((b && b.label) || '').trim(); }));
    let n = arr.length + 1; let label = '新层级' + n;
    while (used.has(label)) { n += 1; label = '新层级' + n; }
    arr.push({ min: '', max: null, label: label });
    settingUpdateDraft(key, arr);
    refreshSettingsView();
  }
  function removeTotalBand(key, idx) {
    const sp = app.settingsPage;
    const arr = settingClone(sp.draft[key] || []);
    if (arr.length <= 1) { toast('至少保留 1 段。', 'warn'); return; }
    arr.splice(idx, 1);
    settingUpdateDraft(key, arr);
    refreshSettingsView();
  }
  function buildCumulativeBandsEditor(item) {
    const sp = app.settingsPage;
    const key = item.key;
    const keyId = settingKeyId(key);
    const meta = SETTING_BAND_META[key];
    const arr = Array.isArray(sp.draft[key]) ? sp.draft[key] : [];
    function rowInput(row, idx, field, placeholder) {
      const raw = row ? row[field] : '';
      const val = raw === null || raw === undefined ? '' : String(raw);
      const input = h('input', { type: 'number', step: '1', min: '1', class: 'setting-band-input', 'data-setting-key': key, 'data-band-index': String(idx), 'data-band-field': field, value: val, placeholder: placeholder, 'aria-label': item.label + ' 第 ' + (idx + 1) + ' 段 ' + field });
      const onEdit = function () {
        const cur = sp.draft[key];
        if (!Array.isArray(cur) || !cur[idx]) return;
        const v = input.value.trim();
        cur[idx][field] = v === '' ? null : v;
        settingUpdateDraft(key, cur);
      };
      input.addEventListener('input', onEdit);
      input.addEventListener('change', onEdit);
      return input;
    }
    const rows = arr.map(function (row, idx) {
      const isLast = idx === arr.length - 1;
      const limitRaw = row ? row[meta.limitField] : '';
      const coefRaw = row ? row.coef : '';
      const limitInput = rowInput(row, idx, meta.limitField, isLast ? '留空=不设上限（仅最后一段）' : '整数，例如 10');
      const coefInput = rowInput(row, idx, 'coef', '0–100 整数');
      const rm = h('button', { type: 'button', class: 'btn btn-sm', disabled: arr.length <= 1, title: '删除该分段', 'data-band-remove': key, 'data-band-index': String(idx), onclick: function () { removeSettingBand(key, idx); } }, '删除');
      return h('tr', { 'data-band-row': key, 'data-band-index': String(idx) },
        h('td', null, '第 ' + (idx + 1) + ' 段', isLast ? h('div', { class: 'sub' }, '最高段（其余不设上限）') : h('div', { class: 'sub' }, '≤ 上限')),
        h('td', null, limitInput),
        h('td', null, coefInput),
        h('td', null, rm));
    });
    return h('div', { class: 'setting-bands', id: 'setting-bands-' + keyId },
      h('table', { class: 'mini-table band-table' },
        h('thead', null, h('tr', null, h('th', null, '分段'), h('th', null, meta.limitLabel + '（' + meta.limitField + '）'), h('th', null, meta.coefLabel + '（coef）'), h('th', null, '操作'))),
        h('tbody', null, rows)),
      h('div', { class: 'inline-actions', style: { marginTop: '4px' } },
        h('button', { type: 'button', class: 'btn btn-sm', 'data-band-add': key, onclick: function () { addSettingBand(key); } }, '添加分段'),
        h('span', { class: 'sub' }, '按上限从小到大匹配；最后一段上限留空（null，表示其余全部）；系数 coef 为 0–100 整数；最多 20 段。')));
  }
  function buildTotalBandsEditor(item) {
    const sp = app.settingsPage;
    const key = item.key;
    const keyId = settingKeyId(key);
    const arr = Array.isArray(sp.draft[key]) ? sp.draft[key] : [];
    function editField(row, idx, field, input) {
      const cur = sp.draft[key];
      if (!Array.isArray(cur) || !cur[idx]) return;
      if (field === 'label') cur[idx][field] = input.value;
      else { const v = input.value.trim(); cur[idx][field] = v === '' ? null : v; }
      settingUpdateDraft(key, cur);
    }
    const rows = arr.map(function (row, idx) {
      const r = row || {};
      const minInput = h('input', { type: 'number', step: '1', min: '0', max: '1000000', class: 'setting-band-input', 'data-setting-key': key, 'data-band-index': String(idx), 'data-band-field': 'min', value: r.min === null || r.min === undefined ? '' : String(r.min), placeholder: '最低分，例如 0' });
      const maxInput = h('input', { type: 'number', step: '1', min: '0', max: '1000000', class: 'setting-band-input', 'data-setting-key': key, 'data-band-index': String(idx), 'data-band-field': 'max', value: r.max === null || r.max === undefined ? '' : String(r.max), placeholder: '留空=无上限（仅最高段）' });
      const labelInput = h('input', { type: 'text', class: 'setting-band-input', 'data-setting-key': key, 'data-band-index': String(idx), 'data-band-field': 'label', value: r.label === null || r.label === undefined ? '' : String(r.label), placeholder: '层级标签，如 高', maxlength: '20' });
      minInput.addEventListener('input', function () { editField(r, idx, 'min', minInput); });
      minInput.addEventListener('change', function () { editField(r, idx, 'min', minInput); });
      maxInput.addEventListener('input', function () { editField(r, idx, 'max', maxInput); });
      maxInput.addEventListener('change', function () { editField(r, idx, 'max', maxInput); });
      labelInput.addEventListener('input', function () { editField(r, idx, 'label', labelInput); });
      labelInput.addEventListener('change', function () { editField(r, idx, 'label', labelInput); });
      const rm = h('button', { type: 'button', class: 'btn btn-sm', disabled: arr.length <= 1, title: '删除该层级', 'data-band-remove': key, 'data-band-index': String(idx), onclick: function () { removeTotalBand(key, idx); } }, '删除');
      return h('tr', { 'data-band-row': key, 'data-band-index': String(idx) },
        h('td', null, labelInput),
        h('td', null, minInput),
        h('td', null, maxInput),
        h('td', null, rm));
    });
    return h('div', { class: 'setting-bands', id: 'setting-bands-' + keyId },
      h('table', { class: 'mini-table band-table' },
        h('thead', null, h('tr', null, h('th', null, '层级标签（label）'), h('th', null, '最低分（min）'), h('th', null, '最高分（max，留空=null 无上限）'), h('th', null, '操作'))),
        h('tbody', null, rows)),
      h('div', { class: 'inline-actions', style: { marginTop: '4px' } },
        h('button', { type: 'button', class: 'btn btn-sm', 'data-band-add': key, onclick: function () { addTotalBand(key); } }, '添加层级'),
        h('span', { class: 'sub' }, '分层区间需从 0 到无上限连续覆盖、互不重叠；最高分段 max 留空（null）；标签唯一且 1–20 字符；最多 20 段。')));
  }
  function buildSettingControl(item) {
    const key = item.key;
    const keyId = settingKeyId(key);
    const sp = app.settingsPage;
    const val = sp.draft[key];
    if (item.editable === false || key === 'rules.enabled') {
      return h('div', { class: 'setting-readonly', id: 'setting-readonly-' + keyId },
        h('span', { class: 'badge badge-inactive' }, '只读'),
        h('span', { class: 'mono setting-readonly-value' }, '当前：' + settingValueText(item, item.value)),
        (item.readonly_reason || item.constraints && item.constraints.note) ? h('div', { class: 'sub' }, item.readonly_reason || item.constraints.note) : null,
        key === 'rules.enabled' ? h('div', { class: 'alert-actions' }, btnLink('前往规则页全局主开关（POST /api/v1/rulesets/global-switch）', '#/rules', 'btn-sm')) : null);
    }
    if (item.type === 'boolean') {
      const cb = h('input', { type: 'checkbox', id: 'setting-input-' + keyId, 'data-setting-key': key, 'data-setting-type': 'boolean', checked: !!val });
      const labelText = h('span', { id: 'setting-input-' + keyId + '-label' }, val ? '开启（true）' : '关闭（false）');
      const onToggle = function () { labelText.textContent = cb.checked ? '开启（true）' : '关闭（false）'; settingUpdateDraft(key, !!cb.checked); };
      cb.addEventListener('change', onToggle);
      return h('label', { class: 'setting-check' }, cb, labelText);
    }
    if (item.type === 'date') {
      const input = h('input', { type: 'date', id: 'setting-input-' + keyId, class: 'setting-input', 'data-setting-key': key, 'data-setting-type': 'date', value: val === null || val === undefined ? '' : val, 'aria-label': item.label });
      const onEdit = function () { settingUpdateDraft(key, input.value); };
      input.addEventListener('input', onEdit);
      input.addEventListener('change', onEdit);
      return h('div', null, input, h('div', { class: 'sub' }, '日期格式 YYYY-MM-DD；留空表示未设置（null），不自动猜测参考日期。'));
    }
    if (item.type === 'integer') {
      const c = item.constraints || {};
      const input = h('input', {
        type: 'number', step: '1', id: 'setting-input-' + keyId, class: 'setting-input', 'data-setting-key': key, 'data-setting-type': 'integer',
        value: val === null || val === undefined ? '' : val,
        min: c.min !== undefined ? String(c.min) : null,
        max: c.max !== undefined ? String(c.max) : null,
        placeholder: c.nullable ? '留空表示 null（关闭）' : '整数',
        'aria-label': item.label,
      });
      const onEdit = function () { settingUpdateDraft(key, input.value); };
      input.addEventListener('input', onEdit);
      input.addEventListener('change', onEdit);
      return h('div', null, input, c.nullable ? h('div', { class: 'sub' }, '留空表示 null（关闭默认过滤）。') : null);
    }
    if (item.type === 'string') {
      const c = item.constraints || {};
      const placeholder = key === 'general.currency' ? '如 USD（留空表示未指定，不猜币种）'
        : key === 'general.timezone' ? '如 Asia/Shanghai（留空表示未指定，不猜时区）'
          : (c.examples && c.examples.length ? '例如 ' + c.examples.join('、') : '');
      const input = h('input', {
        type: 'text', id: 'setting-input-' + keyId, class: 'setting-input', 'data-setting-key': key, 'data-setting-type': 'string',
        value: val === null || val === undefined ? '' : val, placeholder: placeholder,
        maxlength: c.max_length ? String(c.max_length) : null,
        autocomplete: 'off', spellcheck: 'false', 'aria-label': item.label,
      });
      const onEdit = function () { settingUpdateDraft(key, input.value); };
      input.addEventListener('input', onEdit);
      input.addEventListener('change', onEdit);
      return h('div', null, input,
        key === 'product_code.separator' ? h('div', { class: 'sub' }, '用于之后导入/新预览拆分广告活动名称；不会改写已导入批次。')
          : key === 'general.currency' ? h('div', { class: 'sub' }, '仅保存默认币种代码；留空保持未指定，不自动猜测、不做汇率换算；影响之后导入解析/预览。')
            : key === 'general.timezone' ? h('div', { class: 'sub' }, '仅保存默认时区标识；留空保持未指定，不自动推断或补全；影响之后导入与时间显示。')
              : null);
    }
    if (item.type === 'array') {
      if (item.key === 'value_tier.total_bands') return buildTotalBandsEditor(item);
      if (SETTING_BAND_META[item.key]) return buildCumulativeBandsEditor(item);
      return h('div', { class: 'sub' }, '未识别的分段结构，暂不支持界面编辑：' + item.key);
    }
    return h('div', { class: 'sub' }, '未知控件类型：' + item.type);
  }
  function buildSettingItem(item) {
    const sp = app.settingsPage;
    const key = item.key;
    const keyId = settingKeyId(key);
    const fe = sp.fieldErrors[key];
    const readonly = item.editable === false || key === 'rules.enabled';
    const constraintText = settingConstraintsText(item);
    const errorNode = fe ? h('div', { class: 'setting-error', id: 'setting-error-' + keyId, role: 'alert' },
      h('div', { class: 'setting-error-title' }, '保存校验失败：' + (fe.message || '设置项无效。')),
      h('div', { class: 'sub' }, ['错误码：' + (fe.code || '—'), '字段：' + (fe.field || key)].join(' · ')),
      fe.hint ? h('div', { class: 'sub' }, '建议：' + fe.hint) : null) : null;
    return h('div', { class: 'setting-item' + (fe ? ' has-error' : '') + (readonly ? ' is-readonly' : ''), id: 'setting-item-' + keyId, 'data-setting-item': key, 'data-setting-type': item.type, 'data-setting-editable': readonly ? 'false' : 'true' },
      h('div', { class: 'setting-head' },
        h('div', { class: 'setting-title' },
          h('span', { class: 'setting-label' }, item.label || key),
          h('span', { class: 'badge ' + (readonly ? 'badge-inactive' : 'badge-accent') }, readonly ? '只读' : '可编辑'),
          h('span', { class: 'badge badge-inactive' }, SETTING_TYPE_LABELS[item.type] || item.type)),
        h('div', { class: 'setting-key mono' }, key)),
      h('div', { class: 'setting-desc' }, item.description || ''),
      h('div', { class: 'setting-meta' },
        h('span', { id: 'setting-default-' + keyId, class: 'setting-default' }, '默认值：' + settingValueText(item, item.default)),
        h('span', { id: 'setting-current-' + keyId, class: 'setting-current' }, '当前保存值：' + settingValueText(item, item.value)),
        item.updated_at ? h('span', { class: 'sub' }, '最近更新：' + fmtDateTime(item.updated_at)) : null),
      h('div', { class: 'setting-control-body' }, buildSettingControl(item)),
      constraintText ? h('div', { class: 'setting-constraint sub', id: 'setting-constraint-' + keyId }, '约束提示：' + constraintText) : null,
      errorNode);
  }
  function buildSettingsSaveResult() {
    const sp = app.settingsPage;
    const res = sp.saveResult;
    if (!res) return null;
    if (res.no_change) {
      return h('div', { id: 'settingsSaveResult', class: 'settings-save-result' }, alertEl('info', '没有需要保存的修改（与当前设置一致，后端为 no-op，未写入事件）。'));
    }
    const updated = res.updated || [];
    const rows = updated.map(function (u) {
      const item = settingItemByKey(u.key);
      const label = (res.labels && res.labels[u.key]) || (item && item.label) || u.key;
      return h('li', null, label + '（' + u.key + '）：' + settingValueText(item, u.from) + ' → ' + settingValueText(item, u.to));
    });
    return h('div', { id: 'settingsSaveResult', class: 'settings-save-result' },
      alertEl('success', '设置已保存：更新 ' + updated.length + ' 项' + (res.event_id ? '（事件 ' + res.event_id + '）' : ''),
        '保存时间：' + fmtDateTime(res.saved_at) + ' · 已重新从服务端读取并保留；仅影响之后导入/新预览，不会改写已导入数据/规则/批次/导出记录。',
        rows.length ? h('ul', { class: 'issue-list settings-updated-list' }, rows) : null));
  }
  function settingsDirtyBadge() {
    const sp = app.settingsPage;
    return h('span', { id: 'settingsDirtyBadge', class: 'badge ' + (sp.dirty ? 'badge-warn' : 'badge-inactive') }, sp.dirty ? '有未保存修改' : '无未保存修改');
  }
  async function loadSettingsPageData(force) {
    const sp = app.settingsPage;
    try {
      const data = await api('/settings');
      sp.data = data;
      sp.error = null;
      if (force || !sp.baseline || !Object.keys(sp.baseline).length) {
        sp.baseline = settingClone(data.values || {});
        sp.draft = settingDraftFromValues(data);
        sp.fieldErrors = {};
        sp.dirty = false;
      }
    } catch (err) {
      sp.error = err;
    }
  }
  async function saveSettings() {
    const sp = app.settingsPage;
    if (sp.saving || !sp.data) return;
    const collected = settingsCollectPayload();
    sp.saveError = null;
    sp.fieldErrors = {};
    if (!collected.count) {
      sp.saveResult = { no_change: true, updated: [], updated_keys: [], unchanged_keys: [], event_id: null, saved_at: null };
      sp.dirty = false;
      refreshSettingsView();
      toast('没有需要保存的修改（与当前设置一致）。', 'info');
      return;
    }
    sp.saving = true;
    refreshSettingsView();
    try {
      const res = await api('/settings', { method: 'PUT', json: { values: collected.payload } });
      sp.saveResult = {
        updated: res.updated || [], updated_keys: res.updated_keys || [], unchanged_keys: res.unchanged_keys || [],
        no_change: !!res.no_change, event_id: res.event_id || null, saved_at: res.saved_at || null, labels: collected.labels,
      };
      sp.fieldErrors = {}; sp.saveError = null; sp.saving = false; sp.dirty = false;
      await loadSettingsPageData(true);
      refreshSettingsView();
      toast('设置已保存：更新 ' + ((res.updated || []).length) + ' 项' + (res.event_id ? '（事件 ' + res.event_id + '）' : ''), res.no_change ? 'info' : 'success');
    } catch (err) {
      sp.saving = false;
      sp.saveError = err;
      sp.saveResult = null;
      sp.fieldErrors = mapSettingFieldErrors(err, sp.data);
      refreshSettingsView();
      toast('保存设置失败：' + errorText(err), 'error');
      const firstKey = Object.keys(sp.fieldErrors)[0];
      if (firstKey) {
        const el = document.getElementById('setting-item-' + settingKeyId(firstKey));
        if (el && el.scrollIntoView) { try { el.scrollIntoView({ block: 'center', behavior: 'smooth' }); } catch (e) { /* 忽略 */ } }
      }
    }
  }
  function resetSettingsDraft() {
    const sp = app.settingsPage;
    if (!sp.data) return;
    sp.draft = settingDraftFromValues(sp.data);
    sp.fieldErrors = {}; sp.saveError = null; sp.saveResult = null; sp.dirty = false;
    refreshSettingsView();
    toast('已重置为当前保存值（未保存修改已丢弃）。', 'info');
  }
  function buildSettingsContent() {
    const sp = app.settingsPage;
    const data = sp.data;
    const head = pageHead('设置',
      '按后端 schema 分组展示中文标签、说明、默认值、当前值与约束；保存调用 PUT /api/v1/settings（仅提交实际修改的可编辑项）。币种/时区留空保持未指定，不猜值、不做汇率换算或时区推断。',
      [btnLink('前往规则页全局主开关', '#/rules'), btnLink('返回数据中心', '#/data')]);
    if (sp.error && !data) return [head, errorBox(sp.error, function () { handleRoute(); })];
    const nodes = [];
    if (sp.error) nodes.push(errorBox(sp.error, function () { handleRoute(); }));
    nodes.push(alertEl('info', '设置保存后仅适用于之后的导入/新预览解析（广告活动名称分隔符、产品代码段序号、SKU 兜底、默认币种/时区/参考日、产品阶段与价值分层阈值等）；不会改写已导入数据、批次、快照、规则、复核或导出记录。规则主开关 rules.enabled 只读，请在规则与设置页用全局规则主开关控制。'));
    if (sp.saveError) {
      const fieldBits = Object.keys(sp.fieldErrors).map(function (k) { const it = settingItemByKey(k); return (it && it.label) ? it.label + '（' + k + '）' : k; });
      const errView = makeUiError(sp.saveError.code, sp.saveError.message, [sp.saveError.hint, fieldBits.length ? '涉及字段：' + fieldBits.join('、') : ''].filter(Boolean).join(' · '), sp.saveError.status, sp.saveError.details);
      nodes.push(h('div', { id: 'settingsSaveError' }, errorBox(errView, null)));
    }
    const saveResultNode = buildSettingsSaveResult();
    if (saveResultNode) nodes.push(saveResultNode);
    nodes.push(h('div', { class: 'panel settings-toolbar', id: 'settingsToolbar' },
      h('div', { class: 'panel-title-row' },
        h('div', null,
          h('div', { class: 'panel-title' }, '设置项管理（FR-47）'),
          h('div', { class: 'panel-sub' }, 'schema 版本 v' + ((data.meta && data.meta.settings_schema_version) || '—') + ' · 应用版本 ' + ((data.meta && data.meta.app_version) || '—') + ' · 模式 ' + ((data.meta && data.meta.mode) || '—') + ' · ' + ((data.meta && data.meta.storage) || '本地 settings 表') + ' · 保存只更新可编辑项，rules.enabled 只读。')),
        h('div', { class: 'field-row' },
          settingsDirtyBadge(),
          h('button', { type: 'button', id: 'settingsSaveBtn', class: 'btn btn-primary', disabled: !!sp.saving, onclick: saveSettings }, sp.saving ? '保存中…' : '保存设置'),
          h('button', { type: 'button', id: 'settingsResetBtn', class: 'btn', disabled: !!sp.saving || !sp.dirty, onclick: resetSettingsDraft }, '重置未保存修改'),
          h('button', { type: 'button', id: 'settingsRefreshBtn', class: 'btn', onclick: function () { handleRoute(); } }, '刷新')))));
    const groups = (data.groups && data.groups.length) ? data.groups : [];
    for (const g of groups) {
      const groupItems = (data.items || []).filter(function (i) { return i.group === g.id; });
      const groupNode = h('div', { class: 'panel settings-group', id: 'settings-group-' + g.id, 'data-settings-group': g.id },
        h('div', { class: 'panel-title-row' },
          h('div', null, h('div', { class: 'panel-title' }, g.label || g.id), h('div', { class: 'panel-sub' }, '分组 ' + g.id + ' · ' + groupItems.length + ' 项' + (g.id === 'product_code' ? ' · 修改后适用于之后导入/新预览的产品代码解析' : g.id === 'general' ? ' · 币种/时区留空保持未指定，不猜测' : g.id === 'value_tier' ? ' · 价值分层修改影响之后的排名/总览展示口径' : ''))),
          h('span', { class: 'badge badge-inactive' }, groupItems.length + ' 项')),
        groupItems.map(buildSettingItem));
      nodes.push(groupNode);
    }
    if (Array.isArray(data.readonly_keys) && data.readonly_keys.length) {
      nodes.push(h('div', { class: 'sub' }, '只读项：' + data.readonly_keys.join('、') + '（不随 PUT values 提交；rules.enabled 请使用规则页全局主开关）。'));
    }
    if (data.extra_values && Object.keys(data.extra_values).length) {
      nodes.push(h('div', { class: 'panel' }, h('div', { class: 'panel-title' }, '额外设置键（不在 schema，只读展示，不参与保存）'),
        h('div', { class: 'kv-grid' }, Object.keys(data.extra_values).map(function (k) { return kv(k, JSON.stringify(data.extra_values[k])); }))));
    }
    return [head, nodes];
  }
  function refreshSettingsView() {
    if (app.route !== 'settings' || !app.activeView || !app.activeView.isConnected) return;
    mount(app.activeView, buildSettingsContent());
    updateSettingsDirtyIndicator();
  }
  async function renderSettings(view, seq) {
    mount(view, h('div', { class: 'loading' }, '加载设置项…'));
    await loadSettingsPageData(true);
    if (seq !== app.renderSeq) return;
    mount(view, buildSettingsContent());
    updateSettingsDirtyIndicator();
  }

  // -------------------------------------------------------------------------
  // 启动
  // -------------------------------------------------------------------------
  function bindTopbar() {
    const scopeSel = document.getElementById('scopeSelect');
    if (scopeSel) scopeSel.addEventListener('change', function (e) { setScope(e.target.value); });
    const backupBtn = document.getElementById('backupBtn');
    if (backupBtn) backupBtn.addEventListener('click', function (e) { doBackup(e.currentTarget); });
    const shutdownBtn = document.getElementById('shutdownBtn');
    if (shutdownBtn) shutdownBtn.addEventListener('click', askShutdown);
  }
  async function boot() {
    app.token = (window.AOAS_SESSION_TOKEN || ((document.querySelector('meta[name="aoas-session-token"]') || {}).content) || '').trim();
    app.overviewChartMetric = lsGet('ui.overviewChartMetric', 'clicks') || 'clicks';
    app.detailChartMetric = lsGet('ui.detailChartMetric', 'clicks') || 'clicks';
    if (METRIC_SPEC_BY_KEY[app.overviewChartMetric] === undefined) app.overviewChartMetric = 'clicks';
    if (METRIC_SPEC_BY_KEY[app.detailChartMetric] === undefined) app.detailChartMetric = 'clicks';
    initDataFilters();
    bindTopbar();
    const view = document.getElementById('view');
    if (!app.token) {
      mount(view, errorBox(makeUiError('NO_TOKEN', '页面未注入会话凭据，无法调用本地接口。', '请从本地工作台地址（127.0.0.1）重新打开或刷新页面。')));
      updateBrand();
      return;
    }
    if (view) mount(view, h('div', { class: 'loading' }, '正在连接本地服务…'));
    await Promise.all([loadHealth(), refreshScopes()]);
    initFilters();
    renderScopeSelector();
    renderDataStatus();
    updateBrand();
    if (app.healthError) showTopError(app.healthError);
    resumeQueue();
    window.addEventListener('hashchange', handleRoute);
    document.addEventListener('focusout', function () {
      if (app.dataDirty && app.route === 'data') {
        setTimeout(function () { refreshDataView(false); }, 0);
      }
    });
    if (!location.hash || location.hash === '#' || location.hash === '#/') {
      try { history.replaceState(null, '', location.pathname + location.search + '#/overview'); } catch (e) { location.hash = '#/overview'; }
    }
    await handleRoute();
  }

  boot();
})();
