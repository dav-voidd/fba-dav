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


_PANEL = r"""(()=>{
if(!location.href.includes('affiliate.shopee.ph/offer/custom_link')){alert('Open affiliate.shopee.ph → Offer → Custom Link first, then click the bookmark again.');return;}
if(document.getElementById('fbaP')){document.getElementById('fbaP').remove();}
const P=document.createElement('div');P.id='fbaP';
P.style.cssText='position:fixed;right:16px;top:80px;z-index:99999;background:#fff;border:2px solid #C8102E;border-radius:12px;padding:12px;width:460px;font:13px sans-serif;box-shadow:0 8px 30px #0003';
P.innerHTML='<b style="color:#C8102E">fba-dav shortener</b> <span id="fbaS" style="color:#6E5A61"></span><span id="fbaX" style="float:right;cursor:pointer">✕</span>'
+'<div style="display:flex;gap:6px;margin-top:8px"><textarea id="fbaL" placeholder="Links, one per line" style="flex:1;height:150px;font:11px monospace"></textarea>'
+'<textarea id="fbaU" placeholder="Sub IDs (optional), same order" style="flex:1;height:150px;font:11px monospace"></textarea></div>'
+'<button id="fbaGo" style="margin-top:6px;background:#C8102E;color:#fff;border:0;border-radius:8px;padding:6px 14px">Shorten</button> '
+'<button id="fbaC" style="margin-top:6px;border:1px solid #C8102E;color:#C8102E;background:#fff;border-radius:8px;padding:6px 14px">Copy result</button>'
+'<textarea id="fbaO" placeholder="Short links appear here, in order" style="width:100%;height:150px;margin-top:6px;font:11px monospace"></textarea>';
document.body.appendChild(P);
const $=id=>document.getElementById(id);const st=t=>$('fbaS').textContent=t;
$('fbaX').onclick=()=>P.remove();
$('fbaC').onclick=()=>{$('fbaO').select();document.execCommand('copy');st('copied ✓');};
const sleep=ms=>new Promise(r=>setTimeout(r,ms));
const setVal=(el,v)=>{const p=el.tagName==='TEXTAREA'?HTMLTextAreaElement.prototype:HTMLInputElement.prototype;Object.getOwnPropertyDescriptor(p,'value').set.call(el,v);el.dispatchEvent(new Event('input',{bubbles:true}));el.dispatchEvent(new Event('change',{bubbles:true}));};
const vis=e=>{const r=e.getBoundingClientRect();const c=getComputedStyle(e);return r.width>40&&r.height>40&&c.visibility!=='hidden'&&c.display!=='none'&&c.opacity!=='0';};
const captchaUp=()=>{
 const els=[...document.querySelectorAll('iframe,div,section,img,canvas')].filter(e=>!P.contains(e));
 return els.some(e=>{const t=((e.id||'')+' '+(typeof e.className==='string'?e.className:'')+' '+(e.src||'')).toLowerCase();
  return /captcha|anti-?bot|anti-?crawler|slider-?verify/.test(t)&&vis(e);})
  ||/verify (you are|that you're) (a )?human|drag the slider|slide to verify|security check|i'?m not a robot/i.test(document.body.innerText.slice(0,20000));};
let actx=null;const beep=()=>{try{actx=actx||new (window.AudioContext||window.webkitAudioContext)();
 [0,0.25,0.5].forEach(t=>{const o=actx.createOscillator(),g=actx.createGain();o.frequency.value=1200;o.connect(g);g.connect(actx.destination);
 g.gain.setValueAtTime(0.3,actx.currentTime+t);o.start(actx.currentTime+t);o.stop(actx.currentTime+t+0.15);});}catch(e){}};
const waitCaptcha=async()=>{
 if(!captchaUp())return false;
 const T=document.title;let n=0;P.style.borderColor='#FFB020';
 const B=document.createElement('div');B.id='fbaCap';
 B.style.cssText='position:fixed;left:0;right:0;top:0;z-index:100000;background:#C8102E;color:#fff;font:bold 18px sans-serif;padding:14px;text-align:center';
 B.textContent='CAPTCHA: solve it below. The shortener waits and continues by itself.';document.body.appendChild(B);
 try{if(Notification.permission==='granted')new Notification('fba-dav: Captcha check!');else Notification.requestPermission();}catch(e){}
 while(captchaUp()){if(n%5===0)beep();document.title=(n%2?'CAPTCHA!':T);st('paused: captcha');n++;await sleep(1000);}
 B.remove();document.title=T;P.style.borderColor='#C8102E';await sleep(1500);return true;};
$('fbaGo').onclick=async()=>{
 const L=$('fbaL').value.split('\n').map(x=>x.trim().split('#')[0]).filter(Boolean);
 const U=$('fbaU').value.split('\n').map(x=>x.trim()).filter(Boolean);
 if(!L.length){st('paste links first');return;}
 if(U.length&&U.length!==L.length){st(L.length+' links but '+U.length+' sub IDs');return;}
 const done={},out=[];
 for(let i=0;i<L.length;i++){
  const link=L[i],sub=U[i]||'',key=link+'|'+sub;st((i+1)+' / '+L.length+'…');
  if(!done[key]){let s='';
   for(let a=0;a<2&&!s;a++){
    if(await waitCaptcha())a=0;
    document.querySelector('.ant-modal-close')?.click();await sleep(400);
    setVal(document.querySelector('textarea.ant-input:not([disabled])'),link);
    setVal(document.getElementById('customLink_sub_id1'),sub);await sleep(300);
    const before=(document.querySelector('.success-modal-content textarea')||{}).value||'';
    [...document.querySelectorAll('button')].find(b=>b.innerText.trim()==='Get Link').click();
    for(let k=0;k<60;k++){await sleep(250);if(captchaUp())break;const o=document.querySelector('.success-modal-content textarea');if(o&&o.value.trim()&&o.value!==before){s=o.value.trim();break;}}
    if(!s&&await waitCaptcha()){a=-1;continue;}   /* captcha came up: same link again once it's solved */
    document.querySelector('.ant-modal-close')?.click();await sleep(1200);}
   done[key]=s||('FAILED '+link);}
  out.push(done[key]);$('fbaO').value=out.join('\n');}
 const f=out.filter(x=>x.startsWith('FAILED')).length;st('done: '+(out.length-f)+' / '+out.length+(f?' ('+f+' failed)':' ✓'));};
})();"""


def bookmarklet() -> str:
    """One-time Chrome bookmark: click it on the Custom Link page to get a paste-and-shorten panel."""
    from urllib.parse import quote
    code = " ".join(line.strip() for line in _PANEL.splitlines())
    return "javascript:" + quote(code, safe="(){}[]=>;,.'+!&|?:*/\\-_~@$")


def setup_page(path) -> "Path":
    """A small page with the button to drag onto Chrome's bookmarks bar (one-time setup)."""
    from html import escape
    from pathlib import Path
    path = Path(path)
    path.write_text(f"""<!doctype html><meta charset="utf-8"><title>fba-dav shortener setup</title>
<body style="font:16px Segoe UI,sans-serif;max-width:640px;margin:60px auto;color:#22161A">
<h2 style="color:#C8102E">fba-dav shortener · one-time setup</h2>
<p>1. Show the bookmarks bar: press <b>Ctrl+Shift+B</b>.</p>
<p>2. <b>Drag this red button</b> up onto the bookmarks bar:</p>
<p><a href="{escape(bookmarklet(), quote=True)}" style="display:inline-block;background:#C8102E;color:#fff;
padding:10px 18px;border-radius:10px;text-decoration:none;font-weight:bold">🔗 fba-dav shortener</a></p>
<p>3. Every time: open <b>affiliate.shopee.ph → Offer → Custom Link</b>, click <b>🔗 fba-dav shortener</b>
on the bookmarks bar, paste the links (and sub IDs), press <b>Shorten</b>, then <b>Copy result</b>.</p>
<p>If a <b>captcha</b> shows up, it beeps and shows a red banner. Solve it; the shortener goes on by itself.</p>
<p style="color:#C8102E"><b>Updated version:</b> if you already have the button, delete the old one and drag this one again.</p>
<p style="color:#6E5A61">It only fills the Custom Link form on that page, one link at a time, in your own logged-in Chrome.</p>
</body>""", encoding="utf-8")
    return path
