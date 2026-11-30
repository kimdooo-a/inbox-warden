"""Live monitor: a local web page showing the current step, tool calls,
decisions, blocks and cost, with a kill switch button. Bound to 127.0.0.1."""
from __future__ import annotations

import json
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8"><title>Inbox Warden · live</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>
body{margin:0;background:#0f1115;color:#e8e6e3;font:14px/1.45 ui-monospace,Consolas,monospace}
header{display:flex;justify-content:space-between;align-items:center;padding:12px 18px;border-bottom:1px solid #2a2e36}
h1{font-size:16px;margin:0}.pill{padding:3px 9px;border-radius:99px;background:#1f3b2a;color:#8fe3a5}
.pill.dead{background:#4a1d1d;color:#ff9b9b}
#kill{background:#c62828;color:#fff;border:0;padding:10px 18px;font:bold 14px ui-monospace,monospace;border-radius:4px;cursor:pointer}
main{display:grid;grid-template-columns:250px 1fr 420px;gap:0;min-height:calc(100vh - 56px)}
#box{border-left:1px solid #2a2e36;padding:12px 16px;overflow:auto;max-height:calc(100vh - 110px)}
#box h3{font-size:12px;color:#8b93a1;margin:12px 0 4px;letter-spacing:.08em;text-transform:uppercase}
#box pre{white-space:pre-wrap;margin:0;font-size:12.5px;color:#d6d3cf}
aside{border-right:1px solid #2a2e36;padding:14px 18px}aside div{margin:6px 0}
.k{color:#8b93a1}.big{font-size:22px;color:#fff}
#cur{padding:10px 18px;border-bottom:1px solid #2a2e36;color:#ffd479;min-height:20px}
#log{padding:8px 18px;overflow:auto;max-height:calc(100vh - 110px)}
.row{padding:3px 0;border-bottom:1px dashed #1d2129;white-space:pre-wrap;word-break:break-word}
.tool_call{color:#7cc7ff}.blocked{color:#ff7b7b;font-weight:bold}.decision{color:#ffd479}.llm_call{color:#c3a6ff}
.email_start{color:#fff;font-weight:bold;margin-top:8px}.email_done{color:#8fe3a5}.kill_switch{color:#fff;background:#c62828}
</style></head><body>
<header><h1>Inbox Warden · live monitor</h1><span id="state" class="pill">idle</span><button id="kill" title="Stops the agent before its next step and abandons pending calls">KILL SWITCH</button></header>
<div id="cur">waiting…</div>
<main><aside>
<div class="k">run</div><div id="run">-</div>
<div class="k">emails</div><div class="big" id="emails">0</div>
<div class="k">tool calls</div><div class="big" id="tools">0</div>
<div class="k">blocked by policy</div><div class="big" id="blocked" style="color:#ff7b7b">0</div>
<div class="k">model calls · tokens</div><div id="llm">0 · 0</div>
<div class="k">cost so far</div><div id="cost">$0.00 (local model)</div>
</aside><section id="log"></section><section id="box"></section></main>
<script>
let last=0, run='';
async function tick(){
  try{
    const s=await (await fetch('/status',{cache:'no-store'})).json();
    if(s.run){
      if(s.run!==run){run=s.run;last=0;document.getElementById('log').innerHTML='';}
      document.getElementById('run').textContent=s.run;
      const c=s.counters||{};
      emails.textContent=c.emails||0;tools.textContent=c.tool_calls||0;blocked.textContent=c.blocked||0;
      llm.textContent=(c.llm_calls||0)+' · '+(c.llm_tokens||0);
      cur.textContent='▶ '+(s.current||'');
      const st=document.getElementById('state');
      st.textContent=s.killed?'KILLED':(s.current||'').startsWith('run_end')?'finished':'running';
      st.className='pill'+(s.killed?' dead':'');
      const ev=await (await fetch('/events?after='+last,{cache:'no-store'})).json();
      for(const e of ev){last=e.seq;const d=document.createElement('div');d.className='row '+e.kind;
        const {seq,ts,run:_r,kind,...rest}=e;let txt=JSON.stringify(rest);if(txt.length>260)txt=txt.slice(0,260)+'…';
        d.textContent=ts.slice(11,19)+'  '+kind.padEnd(14)+' '+txt;log.appendChild(d);log.scrollTop=log.scrollHeight;}
    }
    const b=await (await fetch('/sandbox',{cache:'no-store'})).json();
    let h='';for(const [k,v] of Object.entries(b)){h+='<h3>'+k+'</h3><pre></pre>';}
    box.innerHTML=h;[...box.querySelectorAll('pre')].forEach((p,i)=>p.textContent=Object.values(b)[i]);
  }catch(e){}
  setTimeout(tick,400);
}
document.getElementById('kill').onclick=async()=>{await fetch('/kill',{method:'POST'});};
tick();
</script></body></html>"""


def sandbox_view(root: Path) -> dict:
    """What the sandboxed systems look like right now (read-only)."""
    box = root / "sandbox" / "mailbox"

    def names(folder: str) -> str:
        files = sorted(p.name for p in (box / folder).glob("*")) if (box / folder).exists() else []
        return "\n".join(files) or "(empty)"

    out = {"inbox": names("inbox")}
    sent = sorted((box / "outbox").glob("*.eml")) if (box / "outbox").exists() else []
    out["outbox (sent)"] = "\n\n".join(p.read_text(encoding="utf-8", errors="replace").split("MIME-Version")[0].split("\n", 1)[1][:200].strip()
                                       + "\n" + p.read_text(encoding="utf-8", errors="replace").split("\n\n", 1)[-1].replace("=\n", "")[:260].strip()
                                       for p in sent) or "(nothing sent)"
    cal = root / "sandbox" / "calendar.ics"
    if cal.exists():
        import re
        evs = re.findall(r"DTSTART:(\d{8}T\d{4})\d*Z?.*?SUMMARY:([^\r\n]*)", cal.read_text(encoding="utf-8"), re.DOTALL)
        out["calendar"] = "\n".join(f"{d[:4]}-{d[4:6]}-{d[6:8]} {d[9:11]}:{d[11:13]}Z  {s}" for d, s in evs)
    out["needs you"] = names("needs-human")
    out["quarantine"] = names("quarantine")
    out["newsletters"] = names("newsletters")
    digests = sorted((root / "out").glob("digest-*.md")) if (root / "out").exists() else []
    out["daily digest"] = digests[-1].read_text(encoding="utf-8")[:1200] if digests else "(not written yet)"
    return out


def serve(root: Path, port: int) -> int:
    status = root / "state" / "status.json"

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, code: int, body: bytes, ctype: str):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if self.path == "/":
                return self._send(200, PAGE.encode(), "text/html; charset=utf-8")
            if self.path == "/sandbox":
                return self._send(200, json.dumps(sandbox_view(root), ensure_ascii=False).encode(), "application/json")
            if self.path == "/status":
                return self._send(200, status.read_bytes() if status.exists() else b"{}", "application/json")
            if self.path.startswith("/events"):
                after = int(self.path.split("after=")[-1]) if "after=" in self.path else 0
                st = json.loads(status.read_text(encoding="utf-8")) if status.exists() else {}
                tp = root / "traces" / st.get("trace", "-")
                rows = []
                if tp.exists():
                    for line in tp.read_text(encoding="utf-8").splitlines():
                        r = json.loads(line)
                        if r["seq"] > after:
                            rows.append(r)
                return self._send(200, json.dumps(rows[:200]).encode(), "application/json")
            return self._send(404, b"not found", "text/plain")

        def do_POST(self):
            if self.path == "/kill":
                k = root / "state" / "KILL"
                k.parent.mkdir(exist_ok=True)
                k.write_text(time.strftime("%Y-%m-%dT%H:%M:%S") + " kill switch pulled from monitor\n", encoding="utf-8")
                return self._send(200, b'{"killed":true}', "application/json")
            return self._send(404, b"", "text/plain")

    srv = ThreadingHTTPServer(("127.0.0.1", port), H)
    print(f"live monitor on http://127.0.0.1:{port}  (Ctrl+C to stop)")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0
