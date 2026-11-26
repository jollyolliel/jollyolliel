"""A tiny single-page console served at / - handy for testing without the ESP32."""

PAGE = """<!doctype html><meta charset=utf-8><meta name=viewport content="width=device-width,initial-scale=1">
<title>Jarvis</title>
<style>
:root{color-scheme:light dark;--bg:#fff;--fg:#1a1a1a;--mut:#777;--card:#f2f2f4;--acc:#2f6fed}
@media(prefers-color-scheme:dark){:root{--bg:#111;--fg:#eee;--mut:#999;--card:#1d1d21;--acc:#6b9bff}}
body{margin:0;background:var(--bg);color:var(--fg);font:16px/1.4 system-ui,sans-serif;display:flex;flex-direction:column;height:100dvh}
header{padding:10px 16px;display:flex;gap:8px;align-items:center;border-bottom:1px solid var(--card)}
header b{flex:1}input,button{font:inherit;padding:8px 10px;border-radius:8px;border:1px solid var(--card);background:var(--card);color:var(--fg)}
button{cursor:pointer;background:var(--acc);color:#fff;border:0}#log{flex:1;overflow:auto;padding:16px;display:flex;flex-direction:column;gap:10px}
.m{max-width:85%;padding:8px 12px;border-radius:12px;background:var(--card);white-space:pre-wrap}.me{align-self:flex-end;background:var(--acc);color:#fff}
.ev{align-self:center;color:var(--mut);font-size:14px}form{display:flex;gap:8px;padding:12px 16px;border-top:1px solid var(--card)}form input{flex:1}
</style>
<header><b>Jarvis</b><input id=tok type=password placeholder="device token" size=14><span id=st class=ev></span></header>
<div id=log></div>
<form id=f><input id=q placeholder="Say something…" autocomplete=off autofocus><button>Send</button></form>
<script>
const $=s=>document.querySelector(s),log=$('#log');let tok=localStorage.jt||'';$('#tok').value=tok;
$('#tok').onchange=e=>{tok=e.target.value;localStorage.jt=tok};
const add=(t,c)=>{const d=document.createElement('div');d.className='m '+c;d.textContent=t;log.append(d);log.scrollTop=1e9;return d};
const api=(p,o={})=>fetch(p,{...o,headers:{...(o.headers||{}),Authorization:'Bearer '+tok,'Content-Type':'application/json'}}).then(r=>r.json());
$('#f').onsubmit=async e=>{e.preventDefault();const t=$('#q').value.trim();if(!t)return;$('#q').value='';add(t,'me');
 const w=add('…','');try{const r=await api('/v1/ask',{method:'POST',body:JSON.stringify({text:t,channel:'text'})});w.textContent=r.reply||r.error||JSON.stringify(r)}catch(x){w.textContent='error: '+x}};
async function poll(){try{const r=await api('/v1/events?client=web');if(r.events)for(const ev of r.events){
 const d=add('['+ev.kind+'] '+ev.text,'ev');if(ev.kind=='approval'){const b=document.createElement('button');b.textContent='Approve';b.onclick=async()=>{const a=await api('/v1/approvals/accept',{method:'POST',body:'{}'});b.replaceWith(document.createTextNode(a.text||a.error))};d.append(' ',b)}}
 $('#st').textContent=r.approvals?r.approvals+' awaiting approval':''}catch(x){}setTimeout(poll,4000)}
poll();
</script>"""
