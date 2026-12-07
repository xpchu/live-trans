// What both windows share: talking to the app, the interface language, icons, and reporting
// problems. Plain JavaScript on purpose: no build step, nothing to download.

const tauri = window.__TAURI__;

let strings = {};
const t = (text) => strings[text] ?? text;
const tf = (text, values) => t(text).replace(/\{(\w+)\}/g, (_, name) => values[name] ?? '');
const $ = (id) => document.getElementById(id);

// Problems go to ui.log in the logs folder: a failed command, or a script error that would
// otherwise only show in DevTools, which an installed app does not have.
function logProblem(message) {
  tauri.core.invoke('ui_log', { level: 'error', message: String(message) }).catch(() => {});
}
window.addEventListener('error', (event) => logProblem(`${event.message} (${event.filename}:${event.lineno})`));
window.addEventListener('unhandledrejection', (event) => logProblem(`unhandled: ${event.reason?.stack || event.reason}`));

// Set by each page to show a failed command to the person, rather than doing nothing.
let showProblem = () => {};

/// Runs a command of the app. A failure is logged and shown, then passed on to the caller.
async function call(command, args = {}) {
  try {
    return await tauri.core.invoke(command, args);
  } catch (error) {
    logProblem(`${command} failed: ${error}`);
    showProblem(String(error));
    throw error;
  }
}

/// The same, for actions nobody waits for: the failure has been shown already.
function run(command, args = {}) {
  call(command, args).catch(() => {});
}

async function loadStrings() {
  const result = await call('strings');
  strings = result.strings;
  document.documentElement.lang = result.english ? 'en' : 'zh-CN';
  for (const node of document.querySelectorAll('[data-t]')) node.textContent = t(node.dataset.t);
  for (const node of document.querySelectorAll('[data-t-title]')) {
    node.title = t(node.dataset.tTitle);
    node.setAttribute('aria-label', node.title);
  }
}

/// The engine is ready before the windows are made, but a page that still finds nothing tries
/// again for a few seconds before giving up.
async function loadSnapshot() {
  for (let attempt = 0; ; attempt++) {
    try {
      return await tauri.core.invoke('snapshot');
    } catch (error) {
      if (attempt >= 20) {
        logProblem(`snapshot failed: ${error}`);
        throw error;
      }
      await new Promise((resolve) => setTimeout(resolve, 250));
    }
  }
}

function element(tag, attributes = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(attributes)) {
    if (value === undefined || value === null || value === false) continue;
    if (key.startsWith('on')) node.addEventListener(key.slice(2), value);
    else if (key === 'text') node.textContent = value;
    else if (key === 'html') node.innerHTML = value;
    else if (key in node && key !== 'list' && key !== 'role') node[key] = value;
    else node.setAttribute(key, value);
  }
  for (const child of children.flat()) {
    if (child !== null && child !== undefined && child !== false) node.append(child);
  }
  return node;
}

// MARK: - Native menus

let openMenu = null;

/// Shows a menu of the system's own kind. `items` are {text, action, enabled, checked,
/// accelerator}, {items: [...]} for a submenu, 'separator', or {header} for a dimmed title.
async function popupMenu(items, at) {
  const { Menu } = tauri.menu;
  const convert = (item) => {
    if (item === 'separator') return { item: 'Separator' };
    if (item.header) return { text: item.header, enabled: false };
    if (item.items) return { text: item.text, enabled: item.enabled !== false, items: item.items.map(convert) };
    const converted = { text: item.text, enabled: item.enabled !== false, action: item.action };
    if (item.checked !== undefined) converted.checked = item.checked;
    if (item.accelerator) converted.accelerator = item.accelerator;
    return converted;
  };
  try {
    if (openMenu) openMenu.close().catch(() => {});
    openMenu = await Menu.new({ items: items.map(convert) });
    const position = at ? new tauri.dpi.LogicalPosition(at.x, at.y) : undefined;
    await openMenu.popup(position);
  } catch (error) {
    logProblem(`menu failed: ${error}`);
    showProblem(String(error));
  }
}

/// A choice in a submenu, ticked when it is the current one.
const choice = (text, checked, action) => ({ text, checked, action });

// MARK: - Icons

// Drawn on a 20 × 20 grid in the outline style of the SF Symbols the Mac app uses, in the text colour.
const ICON_PATHS = {
  compose: '<path d="M9 3.5H5.5a2 2 0 0 0-2 2v9a2 2 0 0 0 2 2h9a2 2 0 0 0 2-2V11"/><path d="M14.6 2.9a1.6 1.6 0 0 1 2.3 2.3L10 12.1l-3 .8.8-3z"/>',
  copy: '<rect x="6.5" y="6.5" width="10" height="11" rx="2"/><path d="M13.5 6.5V5a2 2 0 0 0-2-2h-6a2 2 0 0 0-2 2v8a2 2 0 0 0 2 2h1"/>',
  gear: '<circle cx="10" cy="10" r="2.4"/><circle cx="10" cy="10" r="5.6"/><circle cx="10" cy="10" r="7" stroke-width="2.6" stroke-dasharray="2.3 3.2"/>',
  floating: '<rect x="2.5" y="3.5" width="15" height="11" rx="2"/><path d="M6 11h8M7.5 8.5h5"/><path d="M7 17h6"/>',
  more: '<circle cx="4.5" cy="10" r=".9" fill="currentColor"/><circle cx="10" cy="10" r=".9" fill="currentColor"/><circle cx="15.5" cy="10" r=".9" fill="currentColor"/>',
  back: '<path d="M16.5 10h-13M8.5 5l-5 5 5 5"/>',
  close: '<path d="M5 5l10 10M15 5 5 15"/>',
  mic: '<rect x="7" y="2.5" width="6" height="10" rx="3"/><path d="M4.5 9.5a5.5 5.5 0 0 0 11 0M10 15v2.5"/>',
  stop: '<rect x="5" y="5" width="10" height="10" rx="2" fill="currentColor"/>',
  warning: '<path d="M10 3 2.5 16.5h15z" stroke-linejoin="round"/><path d="M10 8v4"/><circle cx="10" cy="14.2" r=".6" fill="currentColor"/>',
  error: '<circle cx="10" cy="10" r="7.5"/><path d="M7.5 7.5l5 5M12.5 7.5l-5 5"/>',
  wave: '<path d="M3 8v4M6 5v10M9 7v6M12 3v14M15 6v8M18 9v2"/>',
  chip: '<rect x="5.5" y="5.5" width="9" height="9" rx="1.5"/><rect x="8" y="8" width="4" height="4" rx=".5"/><path d="M8 2.5v3M12 2.5v3M8 14.5v3M12 14.5v3M2.5 8h3M2.5 12h3M14.5 8h3M14.5 12h3"/>',
  translate: '<path d="M2.5 4.5h8M6.5 3v1.5M4.5 4.5c.6 3 2.7 5.4 5.5 6.5M8.5 4.5c-.6 3-2.7 5.4-5.5 6.5"/><path d="m10 17 3.5-8.5L17 17M11.2 14.2h4.6"/>',
  windows: '<rect x="2.5" y="2.5" width="11" height="9" rx="1.5"/><rect x="6.5" y="8.5" width="11" height="9" rx="1.5"/>',
};

function icon(name, className = 'icon') {
  return `<svg class="${className}" viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.3" stroke-linecap="round" aria-hidden="true">${ICON_PATHS[name]}</svg>`;
}

// MARK: - Look

/// Mica behind the main window's sidebar where Windows 11 offers it.
async function applyLook() {
  try {
    const look = await call('appearance');
    document.documentElement.classList.toggle('backdrop', look.backdrop);
  } catch (_) { /* drawn opaque */ }
}

// Menus of the page itself make no sense in an app, except for editing text.
document.addEventListener('contextmenu', (event) => {
  const editable = event.target.closest('input, textarea, [contenteditable="true"]');
  if (!editable) event.preventDefault();
});
