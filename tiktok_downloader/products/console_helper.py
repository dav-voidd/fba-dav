"""A small script you paste into YOUR OWN Chrome (F12 → Console) on affiliate.shopee.ph → Custom Link.

It fills the page's own form one link at a time (with its sub ID), clicks Get Link, reads the short link,
and at the end shows all short links in order in a box with a Copy button. Nothing is installed and no
login is shared: it runs inside your normal, logged-in Shopee tab, at a gentle pace."""

from __future__ import annotations

import json

_JS = r"""(async () => {
const ITEMS = __ITEMS__;
const sleep = ms => new Promise(r => setTimeout(r, ms));
const setVal = (el, v) => { const p = el.tagName === 'TEXTAREA' ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
  Object.getOwnPropertyDescriptor(p, 'value').set.call(el, v);
  el.dispatchEvent(new Event('input', {bubbles: true})); el.dispatchEvent(new Event('change', {bubbles: true})); };
if (!location.href.includes('affiliate.shopee.ph/offer/custom_link')) { alert('Open affiliate.shopee.ph → Offer → Custom Link first, then paste this again.'); return; }
const box = document.createElement('div');
box.style.cssText = 'position:fixed;right:16px;bottom:16px;z-index:99999;background:#fff;border:2px solid #C8102E;border-radius:12px;padding:12px;width:420px;font:13px sans-serif;box-shadow:0 8px 30px #0003';
box.innerHTML = '<b style="color:#C8102E">fba-dav shortener</b> <span id="fbaS"></span><textarea id="fbaO" style="width:100%;height:220px;margin-top:8px;font:12px monospace"></textarea><button id="fbaC" style="margin-top:6px;background:#C8102E;color:#fff;border:0;border-radius:8px;padding:6px 14px">Copy all</button>';
document.body.appendChild(box);
const status = t => document.getElementById('fbaS').textContent = t;
document.getElementById('fbaC').onclick = () => { const o = document.getElementById('fbaO'); o.select(); document.execCommand('copy'); status('copied ✓'); };
const done = {}; const out = [];
for (let i = 0; i < ITEMS.length; i++) {
  const [link, sub] = ITEMS[i]; const key = link + '|' + sub;
  status((i + 1) + ' / ' + ITEMS.length + '…');
  if (!done[key]) {
    let short = '';
    for (let attempt = 0; attempt < 2 && !short; attempt++) {
      document.querySelector('.ant-modal-close')?.click(); await sleep(400);
      setVal(document.querySelector('textarea.ant-input:not([disabled])'), link);
      setVal(document.getElementById('customLink_sub_id1'), sub || '');
      await sleep(300);
      const before = (document.querySelector('.success-modal-content textarea') || {}).value || '';
      [...document.querySelectorAll('button')].find(b => b.innerText.trim() === 'Get Link').click();
      for (let k = 0; k < 60; k++) { await sleep(250); const o = document.querySelector('.success-modal-content textarea'); if (o && o.value.trim() && o.value !== before) { short = o.value.trim(); break; } }
      document.querySelector('.ant-modal-close')?.click();
      await sleep(1200);
    }
    done[key] = short || 'FAILED ' + link;
  }
  out.push(done[key]);
  document.getElementById('fbaO').value = out.join('\n');
}
const failed = out.filter(x => x.startsWith('FAILED')).length;
status('done: ' + (out.length - failed) + ' / ' + out.length + (failed ? ' (' + failed + ' failed)' : ' ✓'));
})();"""


def script(items: list[tuple[str, str]]) -> str:
    """items = [(link, sub_id or "")] in order."""
    clean = [[link.split("#")[0].strip(), (sub or "").strip()] for link, sub in items if link.strip()]
    return _JS.replace("__ITEMS__", json.dumps(clean))
