// Moves a tab into the CAPTCHA window. Loaded by mover.html, which the
// engine opens over CDP (an MV3 worker sleeps after 30 s idle; a page does not).
//
// THE WORK WINDOW KEEPS THE FOCUS. New tabs open in the last focused window:
// once the CAPTCHA window had it, every next job opened INSIDE it and the
// move answered "already" -- work and waiting forms mixed (2026-10-18). A
// window holding a LinkedIn tab is the work window, never the CAPTCHA one,
// and after each move the work window is focused again.
const bare = u => String(u || '').split('#')[0];
const isWork = w => (w.tabs || []).some(t => /linkedin\.com\//i.test(t.url || t.pendingUrl || ''));

async function focusWork(except) {
  const wins = await chrome.windows.getAll({populate: true});
  const work = wins.find(w => w.id !== except && w.type === 'normal' && isWork(w));
  // NEVER OVER ANOTHER APP. focused:true raises the window over whatever the
  // user is doing (a game, 2026-10-27). Only when the browser already has the
  // OS focus is the work window re-focused; otherwise it is still the last
  // focused browser window (the CAPTCHA window opens unfocused).
  if (work && !work.focused && wins.some(w => w.focused)) await chrome.windows.update(work.id, {focused: true});
}

// Selects a tab INSIDE its own window; the window is neither focused nor raised.
globalThis.eaaShowTab = async (url) => {
  const tabs = (await chrome.tabs.query({})).filter(t => bare(t.url) === bare(url) || bare(t.pendingUrl) === bare(url));
  if (!tabs.length) return 'no-tab';
  await chrome.tabs.update(tabs[tabs.length - 1].id, {active: true});
  return 'shown';
};

globalThis.eaaMoveToCaptchaWindow = async (url) => {
  const tabs = (await chrome.tabs.query({})).filter(t => bare(t.url) === bare(url) || bare(t.pendingUrl) === bare(url));
  if (!tabs.length) return 'no-tab';
  const tab = tabs[tabs.length - 1];
  const {captchaWindow} = await chrome.storage.session.get('captchaWindow').catch(() => ({}));
  let target = null;
  if (captchaWindow) {
    try { target = await chrome.windows.get(captchaWindow, {populate: true}); } catch (e) { target = null; }
  }
  if (target && isWork(target)) target = null;  // never the work window
  let result;
  if (target && target.id !== tab.windowId) {
    await chrome.tabs.move(tab.id, {windowId: target.id, index: -1});
    result = 'moved';
  } else if (target) {
    result = 'already';
  } else {
    const win = await chrome.windows.create({tabId: tab.id, focused: false});
    await chrome.storage.session.set({captchaWindow: win.id}).catch(() => {});
    result = 'new-window';
  }
  const {captchaWindow: now} = await chrome.storage.session.get('captchaWindow').catch(() => ({}));
  await focusWork(now).catch(() => {});
  return result;
};
