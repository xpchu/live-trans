// The Settings window, laid out as the Mac app's (ios/LiveTransMac/MacSettingsView.swift and
// ios/LiveTrans/SettingsView.swift): the same tabs, sections, wording and footnotes. What only
// Windows has (the microphone device, the local translation model, where models are kept) follows
// the same look.

let state = null;
let options = null;
let devices = [];
let openaiModels = [];
let modelStatus = null;
let page = new URLSearchParams(location.search).get('page') || 'general';
let working = false; // getting models, testing, or preparing the local model
const isWindows = navigator.userAgent.includes('Windows');

showProblem = (text) => {
  $('toast-text').textContent = tf('操作没有完成：{error}', { error: text });
  $('toast').hidden = false;
  setTimeout(() => { $('toast').hidden = true; }, 8000);
};

function update(patch) {
  run('update_settings', { patch });
}

function gigabytes(bytes) {
  return (bytes / 1e9).toFixed(1) + ' GB';
}

// MARK: - Form parts, as SwiftUI draws a grouped Form

/// A section: an optional header, its rows on a rounded panel, and grey footnotes under it.
function section(header, rows, ...footer) {
  const notes = footer.flat().filter(Boolean);
  return element('section', { className: 'section' },
    header ? element('h3', { text: header }) : null,
    element('div', { className: 'rows' }, rows.filter(Boolean)),
    notes.length ? element('div', { className: 'footer' }, notes.map((text) => element('p', { text }))) : null,
  );
}

/// A label on the left and its control on the right.
function row(label, ...control) {
  return element('div', { className: 'form-row' },
    element('span', { className: 'form-label', text: label }),
    element('div', { className: 'form-value' }, ...control));
}

function picker(label, choices, value, onchange, attributes = {}) {
  const node = element('select', { onchange: (event) => onchange(event.target.value), 'aria-label': label, ...attributes });
  for (const [name, option] of choices) node.append(element('option', { value: String(option), text: name }));
  node.value = String(value);
  return row(label, node);
}

function toggle(label, value, onchange, attributes = {}) {
  const input = element('input', { type: 'checkbox', role: 'switch', checked: value, 'aria-label': label, onchange: (event) => onchange(event.target.checked), ...attributes });
  const node = element('label', { className: 'form-row clickable' },
    element('span', { className: 'form-label', text: label }),
    element('span', { className: 'switch' }, input, element('span', { className: 'track' })));
  return node;
}

function segmented(label, choices, value, onchoose) {
  return row(label, element('div', { className: 'segmented', role: 'radiogroup', 'aria-label': label }, choices.map(([name, option]) =>
    element('button', { text: name, className: option === value ? 'selected' : '', role: 'radio', 'aria-checked': String(option === value), onclick: () => onchoose(option) }))));
}

/// A text field as macOS shows one in a form: its label on the left, the text on the right.
function textField(label, value, onchange, placeholder, type = 'text') {
  const input = element('input', { type, value: value || '', placeholder: placeholder || '', spellcheck: false, autocomplete: 'off', 'aria-label': label, onchange: (event) => onchange(event.target.value) });
  return row(label, input);
}

function labeled(label, text) {
  return row(label, element('span', { className: 'form-info selectable', text }));
}

/// Borderless buttons on one line, the first at the left and the rest at the right.
function buttons(first, ...rest) {
  return element('div', { className: 'form-row' }, first, element('span', { className: 'spacer' }), rest.filter(Boolean));
}

function link(label, onclick, attributes = {}) {
  return element('button', { className: 'borderless', text: label, onclick, ...attributes });
}

function note(text) {
  return text ? element('div', { className: 'form-row note selectable', text }) : null;
}

// MARK: - Pages

const TABS = [
  ['general', '通用', 'gear'],
  ['sound', '声音', 'wave'],
  ['recognition', '识别', 'chip'],
  ['translation', '翻译', 'translate'],
  ['floating', '悬浮字幕', 'windows'],
];

function generalPage() {
  const s = state.settings;
  return [
    section(t('语言'), [
      picker(t('说话的语言'), options.sourceLanguages.map((o) => [t(o.label), o.value]), s.source_language, (v) => update({ source_language: v })),
      picker(t('翻译成'), options.targetLanguages.map((o) => [o.label, o.value]), s.target_language, (v) => update({ target_language: v })),
    ]),
    section(t('字幕'), [
      toggle(t('翻译字幕'), s.translate, (on) => run('set_translate', { on })),
      toggle(t('边说边翻译'), s.live_translate, (on) => update({ live_translate: on })),
      toggle(t('显示原文'), s.show_source, (on) => update({ show_source: on })),
    ]),
    section(t('界面'), [
      picker(t('界面语言'), [[t('跟随系统'), 'auto'], ['简体中文', 'zh'], ['English', 'en']], s.ui_language, (v) => update({ ui_language: v })),
    ]),
    section(t('关于'), [
      labeled(t('版本'), state.version),
      buttons(link(t('打开设置和会话文件夹'), () => run('open_path', { target: state.paths.config })), link(t('打开日志文件夹'), () => run('open_path', { target: state.paths.logs }))),
    ]),
  ];
}

function soundPage() {
  const s = state.settings;
  return [
    section('', [
      segmented(t('听'), [[t('麦克风'), 'mic'], [t('电脑声音'), 'computer'], [t('两者都听'), 'both']], s.audio_source, (v) => update({ audio_source: v })),
    ], t('正在听时更改，会马上重新开始听。电脑声音是默认扬声器或耳机正在播放的全部声音，Windows 上不能只听某个 app。'),
    s.audio_source === 'both' ? t('两者都听时，外放的声音可能被麦克风收进去，同一段话会识别两遍，建议戴耳机。') : null),
    s.audio_source !== 'computer' ? section(t('麦克风'), [
      picker(t('设备'), [[t('系统默认'), ''], ...devices.map((d) => [d, d])], s.mic_device || '', (v) => update({ mic_device: v || null })),
      isWindows ? buttons(null, link(t('打开 Windows 麦克风隐私设置…'), () => run('open_path', { target: 'ms-settings:privacy-microphone' }))) : null,
    ], t('没有声音时，到 Windows 设置里确认已经允许桌面应用使用麦克风。')) : null,
  ];
}

function recognitionPage() {
  const s = state.settings;
  const asr = options.asrModels.find((m) => m.id === s.asr_size);
  const present = modelStatus?.asr.find((m) => m.id === s.asr_size)?.present;
  const mirror = s.use_mirror ?? state.defaultMirror;
  const sizes = { '0.6b': t('0.6B（更快）'), '1.7b': t('1.7B（更准）') };
  return [
    section(t('语音模型'), [
      picker(t('模型'), options.asrModels.map((m) => [sizes[m.id] ?? m.name, m.id]), s.asr_size, (v) => update({ asr_size: v })),
      labeled(t('运行在'), t('显卡（Vulkan）')),
      labeled(t('将使用'), asr ? tf('{name} · 下载约 {size} · 约需显存 {memory} GB', { name: asr.name, size: gigabytes(asr.bytes), memory: asr.memoryGb }) : ''),
      labeled(t('状态'), modelStatus ? (present ? t('已下载') : t('未下载，开始听时下载')) : '…'),
    ], t('用 llama.cpp 在显卡上运行；没有合适的显卡时用处理器，会慢一些。正在听时切换模型，会重新开始听。')),
    section('', [
      toggle(t('使用 hf-mirror.com 下载模型'), mirror, (on) => update({ use_mirror: on })),
      textField(t('模型文件夹'), s.models_dir, (v) => update({ models_dir: v.trim() || null }), state.paths.models),
      buttons(null, link(t('在资源管理器中打开'), () => run('open_path', { target: state.paths.models }))),
    ], t('识别在这台电脑上进行，音频不会上传。字幕文字会发送给你选择的翻译服务。')),
  ];
}

const THINKING_NAMES = { off: '关闭', default: '服务默认', minimal: '极低', low: '低', medium: '中', high: '高', xhigh: '很高', max: '最高' };

function thinkingName(level, model) {
  const name = t(THINKING_NAMES[level] ?? level);
  // Where thinking can't be turned off, say that this is as low as it goes.
  if (model && !model.thinkingOff && level === model.efforts?.[0]) return tf('{name}（最低，无法关闭）', { name });
  return name;
}

// What the selected model will really use, as the engine works it out.
function effectiveThinking(model, level) {
  const efforts = model.efforts || [];
  if (level === 'off' && (model.thinkingOff || !efforts.length)) return 'off';
  return efforts.includes(level) ? level : (efforts[0] || 'off');
}

function keyField(name) {
  const saved = state.keys[name];
  const environment = name === 'claude' ? 'ANTHROPIC_API_KEY' : 'OPENAI_API_KEY';
  const placeholder = saved ? t('已保存（输入新的可替换，清空后回车可删除）')
    : state.keys[name + 'FromEnvironment'] ? tf('已从环境变量 {variable} 读取', { variable: environment })
    : name === 'claude' ? 'sk-ant-…' : t('本地服务一般不需要');
  return textField('API Key', '', async (value) => {
    try {
      await call('set_api_key', { name, key: value });
      state.keys[name] = value.trim() !== '';
      render();
    } catch (_) { /* shown already */ }
  }, placeholder, 'password');
}

async function serviceAction(command) {
  working = true;
  render();
  try {
    const result = await call(command);
    if (command === 'list_models' && state.settings.provider === 'openai') openaiModels = result;
  } catch (_) { /* the message line says what went wrong */ }
  working = false;
  if (command === 'prepare_local_model') modelStatus = await call('model_status').catch(() => modelStatus);
  render();
}

function translationPage() {
  const s = state.settings;
  const rows = [picker(t('服务'), [['Claude', 'claude'], [t('OpenAI 兼容接口'), 'openai'], [t('本地模型（在这台电脑上）'), 'local']], s.provider, (v) => { openaiModels = []; update({ provider: v }); })];
  let footer;
  if (s.provider === 'local') {
    const presets = options.translationPresets;
    const preset = presets.find((p) => p.id === s.local_model);
    const asr = options.asrModels.find((m) => m.id === s.asr_size);
    rows.push(picker(t('模型'), [...presets.map((p) => [p.name, p.id]), [t('自定义 GGUF 文件'), 'custom']], s.local_model, (v) => update({ local_model: v })));
    if (preset) {
      const present = modelStatus?.translation.find((p) => p.id === preset.id)?.present;
      rows.push(labeled(t('大小'), tf('下载约 {size}，约需显存 {memory} GB', { size: gigabytes(preset.bytes), memory: preset.memoryGb })));
      rows.push(labeled(t('状态'), modelStatus ? (present ? t('已下载') : t('未下载，第一次翻译时下载')) : '…'));
    } else {
      rows.push(textField(t('模型文件'), s.local_custom, (v) => update({ local_custom: v.trim() }), t('.gguf 文件路径或下载地址')));
    }
    rows.push(buttons(link(t('下载并加载'), () => serviceAction('prepare_local_model'), { disabled: working }), link(t('测试'), () => serviceAction('test_service'), { disabled: working })));
    footer = [
      t('翻译模型也在这台电脑上运行，文字不会离开这台电脑。Qwen3.5 小模型默认不思考，适合实时字幕。'),
      preset ? tf('显存：翻译模型约 {memory} GB，加上语音识别模型约 {asr} GB。显存不够时会用内存和处理器，速度会慢很多。', { memory: preset.memoryGb, asr: asr.memoryGb })
        : t('显存需求取决于模型大小：Q4 量化的模型大约是文件大小再加 0.5 GB。'),
    ];
  } else {
    const claude = s.provider === 'claude';
    rows.push(keyField(s.provider));
    if (!claude) rows.push(textField(t('接口地址'), s.openai_base_url, (v) => update({ openai_base_url: v.trim() }), t('接口地址，如 https://example.com/v1'), 'url'));
    const models = claude ? s.claude_models : openaiModels;
    const current = claude ? s.claude_model : s.openai_model;
    const setModel = (v) => update(claude ? { claude_model: v } : { openai_model: v.trim() });
    if (models.length) {
      const choices = models.map((m) => [m.name, m.id]);
      if (!models.some((m) => m.id === current)) choices.unshift([current || '', current || '']);
      rows.push(picker(t('模型'), choices, current, setModel));
    } else {
      rows.push(textField(t('模型'), current, setModel, ''));
    }
    const model = claude ? s.claude_models.find((m) => m.id === s.claude_model) : null;
    const levels = model ? [...(model.thinkingOff || !(model.efforts || []).length ? ['off'] : []), ...(model.efforts || [])]
      : claude ? ['off', ...options.efforts] : options.openaiThinking;
    const level = claude ? s.claude_thinking : s.openai_thinking;
    rows.push(picker(t('思考强度'), levels.map((l) => [thinkingName(l, model), l]), model ? effectiveThinking(model, level) : level,
      (v) => update(claude ? { claude_thinking: v } : { openai_thinking: v })));
    rows.push(buttons(link(t('获取模型'), () => serviceAction('list_models'), { disabled: working }), link(t('测试'), () => serviceAction('test_service'), { disabled: working })));
    footer = [
      t('字幕要快，建议关闭思考，或选最低档。点“获取模型”后，这里只显示所选模型支持的档位。'),
      state.status.persistentKeys ? t('API Key 加密保存在 Windows 凭据管理器里。') : t('这个版本不会保存 API Key，退出后需要重新填写。'),
    ];
  }
  rows.push(working ? element('div', { className: 'form-row note' }, element('span', { className: 'ring small' })) : note(state.status.serviceStatus));
  return [section(t('翻译服务'), rows, footer)];
}

function floatingPage() {
  const o = state.settings.overlay;
  const percent = (value) => (value >= 1 ? t('不透明') : Math.round(value * 100) + '%');
  const opacities = options.opacities.map((v) => [percent(v), v]);
  const chosen = options.opacities.find((v) => Math.abs(v - o.opacity) < 0.001);
  if (chosen === undefined) opacities.push([percent(o.opacity), o.opacity]);
  return [
    section('', [
      picker(t('背景透明度'), opacities, chosen ?? o.opacity, (v) => update({ overlay: { opacity: Number(v) } })),
      picker(t('字号'), [[t('小'), 20], [t('较小'), 24], [t('中'), 28], [t('大'), 34], [t('特大'), 42]], o.font_size, (v) => update({ overlay: { font_size: Number(v) } })),
      picker(t('文字颜色'), [[t('白色'), 'white'], [t('黄色'), 'yellow'], [t('青色'), 'cyan'], [t('绿色'), 'green']], o.color, (v) => update({ overlay: { color: v } })),
      toggle(t('显示原文'), state.settings.show_source, (on) => update({ show_source: on })),
      buttons(null, link(t('悬浮字幕回到默认位置'), () => run('reset_overlay'))),
    ], t('悬浮字幕在所有窗口上方，全屏播放的视频上也能看到。拖动上边缘移动，拖动边缘或角调整大小，右键点它有更多选项。在主窗口工具栏里打开（Ctrl+Shift+F）。')),
  ];
}

const PAGES = { general: generalPage, sound: soundPage, recognition: recognitionPage, translation: translationPage, floating: floatingPage };

function renderTabs() {
  $('tabs').replaceChildren(...TABS.map(([id, label, name]) =>
    element('button', { className: 'tab' + (id === page ? ' selected' : ''), role: 'tab', 'aria-selected': String(id === page), onclick: () => showPage(id), html: icon(name, 'tab-icon') },
      element('span', { text: t(label) }))));
  // The window is named after the tab, as macOS names its Settings windows.
  const title = t(TABS.find(([id]) => id === page)[1]);
  document.title = title;
  tauri.window.getCurrentWindow().setTitle(title).catch(() => {});
}

function render() {
  if (!state) return;
  renderTabs();
  const box = $('page');
  const scroll = box.scrollTop;
  try {
    box.replaceChildren(...PAGES[page]().filter(Boolean));
  } catch (error) {
    // A page that cannot be drawn says so, instead of staying blank.
    logProblem(`settings page ${page}: ${error?.stack || error}`);
    box.replaceChildren(section('', [note(tf('这一页无法显示：{error}', { error: String(error) }))]));
  }
  box.scrollTop = scroll;
}

/// Whether someone is typing, so that an update does not take their text away.
function busy() {
  const active = document.activeElement;
  return active && active.tagName === 'INPUT' && active.type !== 'checkbox';
}

function showPage(id) {
  if (!PAGES[id]) return;
  page = id;
  $('page').scrollTop = 0;
  render();
}

async function refresh() {
  [devices, modelStatus] = await Promise.all([call('devices').catch(() => []), call('model_status').catch(() => null)]);
  render();
}

async function start() {
  await applyLook();
  await loadStrings();
  $('toast-close').innerHTML = icon('close');
  $('toast-close').addEventListener('click', () => { $('toast').hidden = true; });
  [state, options] = await Promise.all([loadSnapshot(), call('options')]);
  render();
  refresh();
  document.addEventListener('keydown', (event) => {
    if (event.key === 'Escape' && !busy()) tauri.window.getCurrentWindow().close();
  });

  const { listen } = tauri.event;
  await listen('status', (event) => { state.status = event.payload; if (!busy()) render(); });
  await listen('settings', (event) => { state.settings = event.payload; if (!busy()) render(); });
  await listen('language', async () => { await loadStrings(); render(); });
  // Asked for again while open: the main window's toolbar, or the floating subtitles' menu.
  await listen('settings-page', (event) => { if (event.payload) showPage(event.payload); });
  window.addEventListener('focus', refresh);
}

start().catch((error) => {
  logProblem(`the settings window could not start: ${error?.stack || error}`);
  document.body.append(note(tf('设置无法打开：{error}', { error: String(error) })));
});
