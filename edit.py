"""Tiny local editor for the profile card.  Run: python edit.py   (opens http://127.0.0.1:8765)

Edit rows in the browser, Save writes profile.json, "Save & rebuild" also regenerates
the SVGs with live stats (uses your `gh auth token`, so private repos are counted).
Binds to localhost only.
"""
import json
import os
import subprocess
import sys
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
PORT = 8765

PAGE = """<!doctype html><meta charset=utf-8><meta name=viewport content="width=device-width,initial-scale=1">
<title>Profile card editor</title>
<style>
:root{--bg:#fff;--fg:#1f2328;--mut:#656d76;--line:#d0d7de;--acc:#0969da}
@media(prefers-color-scheme:dark){:root{--bg:#0d1117;--fg:#e6edf3;--mut:#8b949e;--line:#30363d;--acc:#58a6ff}}
body{font:15px system-ui;background:var(--bg);color:var(--fg);max-width:820px;margin:0 auto;padding:16px}
h1{font-size:20px}.sec{border:1px solid var(--line);border-radius:8px;padding:12px;margin:12px 0}
.row{display:grid;grid-template-columns:1fr 2fr auto;gap:6px;margin:4px 0}
input{font:14px ui-monospace,Consolas,monospace;padding:6px;border:1px solid var(--line);border-radius:6px;background:var(--bg);color:var(--fg);min-width:0}
.title{font-weight:600;width:100%;box-sizing:border-box;margin-bottom:6px}
button{font:inherit;padding:6px 12px;border-radius:6px;border:1px solid var(--line);background:var(--bg);color:var(--fg);cursor:pointer}
button.p{background:var(--acc);border-color:var(--acc);color:#fff}
.bar{display:flex;gap:8px;flex-wrap:wrap;margin:12px 0;align-items:center}small{color:var(--mut)}
img{max-width:100%;border-radius:12px;margin-top:8px}
</style>
<h1>Profile card editor</h1>
<small>Empty key = blank line. Use <code>.</code> in a key for sub-keys (Languages.Real). Placeholders:
{uptime} {repos} {stars} {followers} {commits} {loc} {adds} {dels}</small>
<div id=secs></div>
<div class=bar>
  <button onclick="addSec()">+ Section</button>
  <button class=p onclick="save(false)">Save</button>
  <button class=p onclick="save(true)">Save &amp; rebuild</button>
  <small id=msg></small>
</div>
<img id=prev alt="card preview" src="/svg/dark_mode.svg">
<script>
let data={sections:[]};
const esc=s=>s.replace(/&/g,'&amp;').replace(/"/g,'&quot;').replace(/</g,'&lt;');
function draw(){
  secs.innerHTML=data.sections.map((s,i)=>`<div class=sec>
    <input class=title value="${esc(s.title)}" oninput="data.sections[${i}].title=this.value">
    ${s.rows.map((r,j)=>`<div class=row>
      <input placeholder=key value="${esc(r[0])}" oninput="data.sections[${i}].rows[${j}][0]=this.value">
      <input placeholder=value value="${esc(r[1])}" oninput="data.sections[${i}].rows[${j}][1]=this.value">
      <button onclick="data.sections[${i}].rows.splice(${j},1);draw()">✕</button></div>`).join('')}
    <button onclick="data.sections[${i}].rows.push(['','']);draw()">+ Row</button>
    <button onclick="data.sections.splice(${i},1);draw()">Delete section</button></div>`).join('');
}
function addSec(){data.sections.push({title:'New section',rows:[['','']]});draw()}
async function save(rebuild){
  msg.textContent=rebuild?'Saving and rebuilding (about a minute)...':'Saving...';
  const r=await fetch('/save?rebuild='+(rebuild?1:0),{method:'POST',body:JSON.stringify(data)});
  const t=await r.text();msg.textContent=r.ok?(rebuild?'Rebuilt. ':'Saved. ')+t:'Error: '+t;
  prev.src='/svg/dark_mode.svg?'+Date.now();
}
fetch('/profile').then(r=>r.json()).then(d=>{data=d;draw()});
</script>"""


class Handler(BaseHTTPRequestHandler):
    def _send(self, body, ctype="text/plain", code=200):
        body = body.encode() if isinstance(body, str) else body
        self.send_response(code)
        self.send_header("Content-Type", ctype + "; charset=utf-8" if ctype.startswith("text") else ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = self.path.split("?")[0]
        if path == "/":
            self._send(PAGE, "text/html")
        elif path == "/profile":
            with open(os.path.join(HERE, "profile.json"), encoding="utf-8") as f:
                self._send(f.read(), "application/json")
        elif path in ("/svg/dark_mode.svg", "/svg/light_mode.svg"):
            try:
                with open(os.path.join(HERE, path[5:]), "rb") as f:
                    self._send(f.read(), "image/svg+xml")
            except FileNotFoundError:
                self._send("not built yet", code=404)
        else:
            self._send("not found", code=404)

    def do_POST(self):
        if self.path.split("?")[0] != "/save":
            return self._send("not found", code=404)
        try:
            data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            secs = [
                {"title": str(s["title"]), "rows": [[str(k), str(v)] for k, v in s["rows"]]}
                for s in data["sections"]
            ]
        except (ValueError, KeyError, TypeError):
            return self._send("bad data", code=400)
        with open(os.path.join(HERE, "profile.json"), "w", encoding="utf-8") as f:
            json.dump({"sections": secs}, f, indent=2, ensure_ascii=False)
            f.write("\n")
        if "rebuild=1" not in self.path:
            return self._send("profile.json written")
        try:
            token = subprocess.run(["gh", "auth", "token"], capture_output=True, text=True, check=True).stdout.strip()
            env = {**os.environ, "GH_TOKEN": token}
            out = subprocess.run([sys.executable, "build.py"], cwd=HERE, env=env,
                                 capture_output=True, text=True, timeout=600)
        except (OSError, subprocess.SubprocessError) as e:
            return self._send(f"rebuild failed: {e}", code=500)
        if out.returncode:
            return self._send(out.stderr[-500:] or "build failed", code=500)
        self._send("SVGs regenerated")

    def log_message(self, *a):
        pass


if __name__ == "__main__":
    srv = HTTPServer(("127.0.0.1", PORT), Handler)
    print(f"Editor at http://127.0.0.1:{PORT}  (Ctrl+C to stop)")
    webbrowser.open(f"http://127.0.0.1:{PORT}")
    srv.serve_forever()
