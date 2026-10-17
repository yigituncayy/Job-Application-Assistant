// Called over CDP by the engine (Runtime.evaluate in this worker).
self.eaaMoveToCaptchaWindow = async (url) => {
  const bare = u => String(u || '').split('#')[0];
  const tabs = (await chrome.tabs.query({})).filter(t => bare(t.url) === bare(url) || bare(t.pendingUrl) === bare(url));
  if (!tabs.length) return 'no-tab';
  const tab = tabs[tabs.length - 1];
  const {captchaWindow} = await chrome.storage.session.get('captchaWindow').catch(() => ({}));
  let target = null;
  if (captchaWindow) { try { target = await chrome.windows.get(captchaWindow); } catch (e) { target = null; } }
  if (target && target.id !== tab.windowId) {
    await chrome.tabs.move(tab.id, {windowId: target.id, index: -1});
    return 'moved';
  }
  if (target) return 'already';
  const win = await chrome.windows.create({tabId: tab.id, focused: false});
  await chrome.storage.session.set({captchaWindow: win.id}).catch(() => {});
  return 'new-window';
};
