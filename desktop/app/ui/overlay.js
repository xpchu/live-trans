// The floating subtitles: above every other window, translucent, the latest subtitles with the
// translation large and the original small above it. Follows FloatingSubtitlesView and the
// right-click menu in ios/LiveTransMac/FloatingPanel.swift.

const appWindow = tauri.window.getCurrentWindow();

const COLORS = { white: '#ffffff', yellow: '#ffdb4d', cyan: '#73e6ff', green: '#8cf28c' };
const SHORT_LINE_COLUMNS = 40;
const ROW_LIMIT = 60; // older ones are in the main window

let state = null;
let options = null;
let drawing = 0;

// The window never takes the focus, so problems can only go to the log; the menu's first line
// shows the engine's own notices.
showProblem = () => {};

function update(patch) {
  run('update_settings', { patch });
}

function applyAppearance() {
  const o = state.settings.overlay;
  const style = document.documentElement.style;
  style.setProperty('--opacity', o.opacity);
  style.setProperty('--font-size', o.font_size + 'px');
  style.setProperty('--color', COLORS[o.color] || '#ffffff');
}

function showingSource() {
  // Without translation, the original text is all there is to show.
  return state.settings.show_source || !state.settings.translate;
}

async function draw() {
  const ticket = ++drawing;
  const settings = state.settings;
  const translating = settings.translate;
  const lines = $('lines');
  const fitsWindow = Math.floor(lines.clientWidth / (settings.overlay.font_size / 2));
  const limit = Math.max(4, Math.min(SHORT_LINE_COLUMNS, fitsWindow));
  const recent = state.transcript.subtitles.slice(-ROW_LIMIT).map((s) => ({ source: s.source, translation: s.translation }));
  let rows;
  try {
    rows = await tauri.core.invoke('layout_rows', { rows: recent, limit, translating, showSource: showingSource() });
  } catch (error) {
    logProblem(`layout_rows failed: ${error}`);
    rows = recent;
  }
  if (ticket !== drawing) return; // a newer drawing is on its way
  const entries = rows.map((row) => entry(row.source, translating ? row.translation : '', false));
  if (state.live.source) entries.push(entry(state.live.source, translating ? state.live.translation : '', true));
  lines.replaceChildren(...entries);
  $('message').hidden = entries.length > 0;
  $('message').textContent = message();
}

function entry(source, translation, live) {
  return element('div', { className: 'entry' + (live ? ' live' : '') },
    showingSource() || !translation ? element('div', { className: 'source', text: source }) : null,
    translation ? element('div', { className: 'translation', text: translation }) : null);
}

function message() {
  const status = state.status;
  if (status.state === 'loading') return status.task?.message || t('准备中…');
  if (status.state === 'listening') return t('正在听…');
  return t('已停止。在 LiveTrans 主窗口点“开始听”。');
}

// MARK: - The right-click menu

function sourceName(source) {
  return { mic: t('麦克风'), computer: t('电脑声音'), both: t('两者都听') }[source] ?? source;
}

/// What is going on, as the first line of the menu.
function statusLine() {
  const status = state.status;
  if (status.notice) return status.notice.length > 80 ? status.notice.slice(0, 79) + '…' : status.notice;
  if (status.state === 'idle') return t('未在听');
  if (status.state === 'loading') return status.task?.message || t('准备中…');
  const source = sourceName(state.settings.audio_source);
  return state.settings.translate ? tf('正在听{source}并翻译', { source }) : tf('正在听{source}', { source });
}

async function toggleListening() {
  if (state.status.state === 'idle') {
    // The first, large download is confirmed in the main window, as on the Mac.
    const status = await call('model_status').catch(() => null);
    if (status && !status.asr.find((m) => m.id === state.settings.asr_size)?.present) {
      run('confirm_start');
      return;
    }
  }
  run('toggle_listening');
}

async function showMenu() {
  const s = state.settings;
  const o = s.overlay;
  const listening = state.status.state === 'listening';
  const hasSubtitles = state.transcript.subtitles.length > 0;
  const sizes = { '0.6b': t('0.6B（更快）'), '1.7b': t('1.7B（更准）') };
  const percent = (value) => (value >= 1 ? t('不透明') : Math.round(value * 100) + '%');
  await call('focus_overlay', { focus: true }).catch(() => {});
  await popupMenu([
    { header: statusLine() },
    'separator',
    { text: listening ? t('停止') : t('开始听'), enabled: state.status.state !== 'loading', action: toggleListening },
    'separator',
    { header: t('听什么') },
    { text: t('声音来源'), items: ['mic', 'computer', 'both'].map((v) => choice(sourceName(v), s.audio_source === v, () => update({ audio_source: v }))) },
    { text: t('识别模型'), items: options.asrModels.map((m) => choice(sizes[m.id] ?? m.name, s.asr_size === m.id, () => update({ asr_size: m.id }))) },
    'separator',
    { header: t('翻译') },
    { text: t('翻译字幕'), checked: s.translate, action: () => run('set_translate', { on: !s.translate }) },
    { text: t('边说边翻译'), checked: s.live_translate, enabled: s.translate, action: () => update({ live_translate: !s.live_translate }) },
    { text: t('说话的语言'), items: options.sourceLanguages.map((l) => choice(t(l.label), s.source_language === l.value, () => update({ source_language: l.value }))) },
    { text: t('翻译成'), enabled: s.translate, items: options.targetLanguages.map((l) => choice(l.label, s.target_language === l.value, () => update({ target_language: l.value }))) },
    'separator',
    { header: t('字幕') },
    { text: t('显示原文'), checked: s.show_source, action: () => update({ show_source: !s.show_source }) },
    { text: t('背景透明度'), items: options.opacities.map((v) => choice(percent(v), Math.abs(o.opacity - v) < 0.001, () => update({ overlay: { opacity: v } }))) },
    { text: t('字号'), items: [[t('小'), 20], [t('较小'), 24], [t('中'), 28], [t('大'), 34], [t('特大'), 42]].map(([name, v]) => choice(name, o.font_size === v, () => update({ overlay: { font_size: v } }))) },
    { text: t('文字颜色'), items: [[t('白色'), 'white'], [t('黄色'), 'yellow'], [t('青色'), 'cyan'], [t('绿色'), 'green']].map(([name, v]) => choice(name, o.color === v, () => update({ overlay: { color: v } }))) },
    { text: t('新会话（清空字幕）'), enabled: hasSubtitles, action: () => run('new_session') },
    { text: t('复制全部字幕'), enabled: hasSubtitles, action: () => run('copy_session', { id: state.sessions.current }) },
    { text: t('恢复默认位置和大小'), action: () => run('reset_overlay') },
    'separator',
    { text: t('打开主窗口'), action: () => run('show_main') },
    { text: t('设置…'), action: () => run('open_settings', { page: null }) },
    { text: t('关闭悬浮字幕'), action: () => update({ overlay: { visible: false } }) },
    { text: t('退出 LiveTrans'), action: () => run('quit') },
  ]);
  run('focus_overlay', { focus: false });
}

// MARK: - Start

async function start() {
  await loadStrings();
  $('close').innerHTML = icon('close').replace('stroke-width="1.3"', 'stroke-width="2.6"');
  [state, options] = await Promise.all([loadSnapshot(), call('options')]);
  applyAppearance();
  draw();

  $('close').addEventListener('click', () => update({ overlay: { visible: false } }));
  // Dragged by anywhere on the panel, as on the Mac.
  $('frame').addEventListener('mousedown', (event) => {
    if (event.button === 0 && !event.target.closest('button')) appWindow.startDragging().catch(logProblem);
  });
  for (const edge of document.querySelectorAll('.edge')) {
    edge.addEventListener('mousedown', (event) => {
      if (event.button !== 0) return;
      event.preventDefault();
      appWindow.startResizeDragging(edge.dataset.edge).catch(logProblem);
    });
  }
  document.addEventListener('contextmenu', (event) => { event.preventDefault(); showMenu(); });
  window.addEventListener('resize', draw);

  const { listen } = tauri.event;
  await listen('transcript', (event) => { state.transcript = event.payload; draw(); });
  await listen('sessions', (event) => { state.sessions = event.payload; });
  await listen('live', (event) => { state.live = event.payload; draw(); });
  await listen('status', (event) => { state.status = event.payload; draw(); });
  await listen('settings', (event) => { state.settings = event.payload; applyAppearance(); draw(); });
  await listen('language', async () => { await loadStrings(); options = await call('options'); draw(); });
}

start().catch((error) => logProblem(`the floating subtitles could not start: ${error?.stack || error}`));
