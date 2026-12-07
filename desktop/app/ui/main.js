// The main window: the sessions, and the subtitles of the one chosen with the controls under them.
// Laid out and drawn like the Mac app (ios/LiveTransMac/MacContentView.swift and
// ios/LiveTrans/SubtitleViews.swift), inside Windows' own window frame.

let state = null; // the engine's snapshot, kept up to date by events
let options = null;

showProblem = (text) => showToast(tf('操作没有完成：{error}', { error: text }));

function update(patch) {
  run('update_settings', { patch });
}

function currentSession() {
  return state.sessions.sessions.find((s) => s.id === state.sessions.current);
}

function hasSubtitles() {
  return state.transcript.subtitles.length > 0;
}

function sourceName(source) {
  return { mic: t('麦克风'), computer: t('电脑声音'), both: t('两者都听') }[source] ?? source;
}

// MARK: - Toast and dialogs

let toastTimer = null;
function showToast(text) {
  $('toast-text').textContent = text;
  $('toast').hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { $('toast').hidden = true; }, 8000);
}

/// A Windows content dialog. `buttons` are [label, value, accent]; resolves to the value chosen,
/// or null for Escape.
function dialog(title, body, buttons, wide = false) {
  return new Promise((resolve) => {
    const layer = $('dialog-layer');
    const close = (value) => {
      layer.hidden = true;
      layer.replaceChildren();
      document.removeEventListener('keydown', keys, true);
      resolve(value);
    };
    const keys = (event) => {
      if (event.key === 'Escape') { event.stopPropagation(); close(null); }
      if (event.key === 'Enter' && !event.isComposing) {
        const accent = buttons.find((b) => b[2]);
        if (accent) { event.stopPropagation(); event.preventDefault(); close(accent[1]); }
      }
    };
    const box = element('div', { className: 'dialog' + (wide ? ' wide' : ''), role: 'dialog' },
      element('div', { className: 'content' }, element('h2', { text: title }), body),
      element('div', { className: 'buttons' }, buttons.map(([label, value, accent]) =>
        element('button', { className: 'button' + (accent ? ' accent' : ''), text: label, onclick: () => close(value) }))),
    );
    layer.replaceChildren(box);
    layer.hidden = false;
    document.addEventListener('keydown', keys, true);
    const input = box.querySelector('input');
    if (input) { input.focus(); input.select(); } else box.querySelector('.button.accent, .button')?.focus();
  });
}

async function renameSession(session) {
  const input = element('input', { type: 'text', value: session.title || '', placeholder: t('名称') });
  const answer = await dialog(t('重命名会话'), input, [[t('取消'), null], [t('保存'), 'save', true]]);
  if (answer === 'save') run('rename_session', { id: session.id, title: input.value });
}

function selectText(text) {
  dialog(t('选择文字'), element('div', { className: 'text selectable', text }), [[t('全部复制'), 'copy'], [t('完成'), null, true]], true)
    .then((answer) => { if (answer === 'copy') run('copy_text', { text }); });
}

// MARK: - Sessions

function sessionName(session) {
  return session.title || t('新会话');
}

function sessionDate(session) {
  return new Date(session.updatedAt * 1000).toLocaleString(document.documentElement.lang, { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' });
}

function renderSessions() {
  const list = $('session-list');
  const { sessions, current, listening } = state.sessions;
  list.replaceChildren(...sessions.map((session) => {
    const item = element('li', {
      className: 'nav-item' + (session.id === current ? ' selected' : ''),
      role: 'option',
      onclick: () => run('open_session', { id: session.id }),
      oncontextmenu: (event) => { event.preventDefault(); sessionMenu(session); },
    },
      element('div', { className: 'lines' },
        element('span', { className: 'name', text: sessionName(session) }),
        element('span', { className: 'caption', text: sessionDate(session) })),
      session.id === listening ? element('span', { className: 'dot', title: t('正在听') }) : null,
    );
    item.setAttribute('aria-selected', session.id === current);
    return item;
  }));
  renderHeader();
}

function sessionMenu(session) {
  const empty = session.count === 0;
  popupMenu([
    { text: t('重命名…'), enabled: !empty, action: () => renameSession(session) },
    { text: t('复制全部字幕'), enabled: !empty, action: () => run('copy_session', { id: session.id }) },
    'separator',
    { text: t('删除'), action: () => run('delete_session', { id: session.id }) },
  ]);
}

// MARK: - Transcript

function nearBottom(node) {
  return node.scrollHeight - node.scrollTop - node.clientHeight < 48;
}

function subtitleRow(source, translation, waiting, live) {
  const showSource = state.settings.show_source || !translation;
  const row = element('div', { className: 'row' + (live ? ' live' : '') + (translation || waiting ? '' : ' only-source') },
    showSource ? element('div', { className: 'source', text: source }) : null,
    translation ? element('div', { className: 'translation', text: translation }) : null,
    !translation && waiting ? element('span', { className: 'ring small' }) : null,
  );
  row.addEventListener('contextmenu', (event) => {
    event.preventDefault();
    const text = translation ? `${source}\n\n${translation}` : source;
    popupMenu([
      { text: t('拷贝'), action: () => run('copy_text', { text }) },
      { text: t('选择文字…'), action: () => selectText(text) },
    ]);
  });
  return row;
}

// Only the rows that changed are drawn again, so a long session stays quick.
let drawnSession = null;
let drawnRows = [];

function renderTranscript() {
  const box = $('transcript');
  const follow = nearBottom(box) || drawnSession !== state.transcript.sessionId;
  const rows = $('rows');
  if (drawnSession !== state.transcript.sessionId) {
    rows.replaceChildren();
    drawnRows = [];
    drawnSession = state.transcript.sessionId;
  }
  const subtitles = state.transcript.subtitles;
  const key = (s) => `${s.id}|${s.translation}|${s.translating}|${state.settings.show_source}`;
  // Rows only ever go at the end, or leave from the start once there are too many.
  const ids = new Set(subtitles.map((s) => s.id));
  while (drawnRows.length && !ids.has(drawnRows[0].id)) drawnRows.shift().node.remove();
  subtitles.forEach((subtitle, index) => {
    const drawn = drawnRows[index];
    if (drawn && drawn.id === subtitle.id && drawn.key === key(subtitle)) return;
    const node = subtitleRow(subtitle.source, subtitle.translation, subtitle.translating, false);
    const entry = { id: subtitle.id, key: key(subtitle), node };
    if (drawn) {
      drawn.node.replaceWith(node);
      drawnRows[index] = entry;
    } else {
      rows.append(node);
      drawnRows.push(entry);
    }
  });
  while (drawnRows.length > subtitles.length) drawnRows.pop().node.remove();
  renderLive(follow);
}

function renderLive(follow) {
  const box = $('transcript');
  follow = follow ?? nearBottom(box);
  box.querySelector('.row.live')?.remove();
  if (state.live.source) $('rows').append(subtitleRow(state.live.source, state.live.translation, false, true));
  renderPlaceholder();
  if (follow) box.scrollTop = box.scrollHeight;
}

function renderPlaceholder() {
  const nothing = !hasSubtitles() && !state.live.source;
  const placeholder = $('placeholder');
  placeholder.hidden = !nothing;
  if (!nothing) return;
  const status = state.status.state;
  placeholder.textContent = status === 'listening' ? t('正在听…')
    : status === 'loading' ? (state.status.task?.message || t('准备中…'))
    : t('点下方的“开始听”。在设置里可以选择听麦克风还是电脑声音。');
}

// MARK: - Header, controls and status

function statusText() {
  const status = state.status.state;
  if (status === 'loading') return t('准备中…');
  if (status !== 'listening') return '';
  const source = sourceName(state.settings.audio_source);
  return state.settings.translate ? tf('正在听{source}并翻译', { source }) : tf('正在听{source}', { source });
}

function renderHeader() {
  const session = currentSession();
  $('session-title').textContent = session ? sessionName(session) : t('新会话');
  $('session-status').textContent = statusText();
  const shown = state.settings.overlay.visible;
  const overlay = $('overlay-toggle');
  overlay.classList.toggle('on', shown);
  overlay.title = (shown ? t('隐藏悬浮字幕') : t('在所有窗口上方显示字幕')) + ' (Ctrl+Shift+F)';
  $('copy').disabled = !hasSubtitles();
  $('new-session').disabled = !hasSubtitles();
}

function renderControls() {
  const on = state.settings.translate;
  const translate = $('translate-switch');
  translate.classList.toggle('on', on);
  translate.title = (on ? t('翻译已开，点一下只显示原文') : t('翻译已关，点一下开始翻译')) + ' (Ctrl+Shift+T)';
  translate.setAttribute('aria-label', t('翻译') + ': ' + (on ? t('开') : t('关，只显示原文')));
  const status = state.status;
  const listen = $('listen');
  const listening = status.state === 'listening';
  listen.innerHTML = icon(listening ? 'stop' : 'mic');
  listen.append(status.state === 'idle' ? t('开始听') : status.state === 'loading' ? t('准备中…') : t('停止'));
  listen.classList.toggle('stop', listening);
  listen.disabled = status.state === 'loading';
  listen.title = 'Ctrl+L';
  $('task').hidden = !status.task;
  if (status.task) {
    $('task-message').textContent = status.task.message;
    const bar = $('task-bar');
    const known = status.task.progress !== null && status.task.progress !== undefined;
    bar.classList.toggle('indeterminate', !known);
    bar.firstElementChild.style.width = known ? `${Math.round(status.task.progress * 100)}%` : '';
    // While getting ready, which may mean a long download, it can be called off.
    $('task-cancel').hidden = status.state !== 'loading';
  }
  $('notice').hidden = !status.notice;
  $('notice-text').textContent = status.notice || '';
  renderHeader();
  renderPlaceholder();
}

/// Starts listening, first asking before a large download as the Mac app does.
async function toggleListening() {
  if (state.status.state === 'idle') {
    const status = await call('model_status').catch(() => null);
    const asr = status?.asr.find((m) => m.id === state.settings.asr_size);
    if (asr && !asr.present) {
      const message = tf('首次使用需要下载约 {size}（{name}），之后保存在这台电脑上。识别在这台电脑上进行，音频不会上传。', { size: gigabytes(asr.bytes), name: asr.name });
      const answer = await dialog(t('下载语音模型？'), element('p', { text: message }), [[t('取消'), null], [t('下载'), 'download', true]]);
      if (answer !== 'download') return;
    }
  }
  run('toggle_listening');
}

/// Settings are a window of their own, with tabs, as on the Mac.
function openSettings(page) {
  run('open_settings', { page: page ?? null });
}

function gigabytes(bytes) {
  return (bytes / 1e9).toFixed(1) + ' GB';
}

function toggleOverlay() {
  update({ overlay: { visible: !state.settings.overlay.visible } });
}

function copyAll() {
  if (hasSubtitles()) run('copy_session', { id: state.sessions.current });
}

// MARK: - Keyboard

// The shortcuts of the Mac app's Subtitles menu, with Ctrl for ⌘.
function shortcut(event) {
  if (!$('dialog-layer').hidden) return;
  if (!event.ctrlKey || event.altKey) return;
  const key = event.key.toLowerCase();
  const actions = event.shiftKey
    ? { t: () => run('set_translate', { on: !state.settings.translate }), f: toggleOverlay, c: copyAll }
    : { n: () => hasSubtitles() && run('new_session'), l: () => state.status.state !== 'loading' && toggleListening(), ',': () => openSettings() };
  if (actions[key]) {
    event.preventDefault();
    actions[key]();
  }
}

// MARK: - Start

function renderAll() {
  renderSessions();
  renderTranscript();
  renderControls();
}

function setIcons() {
  $('new-session').innerHTML = icon('compose');
  $('new-session').title = t('新会话') + ' (Ctrl+N)';
  $('overlay-toggle').innerHTML = icon('floating');
  $('copy').innerHTML = icon('copy');
  $('copy').title = t('复制全部字幕') + ' (Ctrl+Shift+C)';
  $('open-settings').innerHTML = icon('gear');
  $('open-settings').title = t('设置') + ' (Ctrl+,)';
  for (const id of ['notice-close', 'toast-close']) $(id).innerHTML = icon('close');
}

async function start() {
  await applyLook();
  await loadStrings();
  setIcons();
  [state, options] = await Promise.all([loadSnapshot(), call('options')]);
  drawnSession = null;
  renderAll();

  $('listen').addEventListener('click', toggleListening);
  $('task-cancel').addEventListener('click', () => run('toggle_listening'));
  $('new-session').addEventListener('click', () => run('new_session'));
  $('translate-switch').addEventListener('click', () => run('set_translate', { on: !state.settings.translate }));
  $('overlay-toggle').addEventListener('click', toggleOverlay);
  $('copy').addEventListener('click', copyAll);
  $('notice-close').addEventListener('click', () => run('dismiss_notice'));
  $('toast-close').addEventListener('click', () => { $('toast').hidden = true; });
  $('open-settings').addEventListener('click', () => openSettings());
  document.addEventListener('keydown', shortcut);

  const { listen } = tauri.event;
  await listen('sessions', (event) => { state.sessions = event.payload; renderSessions(); });
  await listen('transcript', (event) => { state.transcript = event.payload; renderTranscript(); renderHeader(); });
  await listen('live', (event) => { state.live = event.payload; renderLive(); });
  await listen('status', (event) => {
    state.status = event.payload;
    renderControls();
  });
  await listen('settings', (event) => {
    const before = state.settings;
    state.settings = event.payload;
    if (before.show_source !== state.settings.show_source) drawnSession = null;
    renderTranscript();
    renderControls();
  });
  await listen('language', async () => {
    await loadStrings();
    setIcons();
    drawnSession = null;
    renderAll();
  });
  // From the floating subtitles' menu.
  await listen('confirm-start', () => toggleListening());
}

start().catch((error) => {
  logProblem(`the main window could not start: ${error?.stack || error}`);
  document.body.append(element('div', { className: 'infobar error', style: 'position:fixed;left:24px;right:24px;bottom:24px' },
    element('span', { className: 'infobar-icon' }), element('span', { className: 'selectable', text: tf('LiveTrans 无法启动：{error}', { error: String(error) }) })));
});
