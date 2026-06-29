"""Local web panel for kmemo — a review desk for the four-layer memory store.

Zero external deps (stdlib http.server only) so it runs inside the Hermes venv
with no install and works fully offline. Reuses the same store + db resolution
as cli.py (_get_store), so the web view and the CLI see identical state.

  hermes kmemo serve [--port 8765] [--no-open]

Endpoints:
  GET  /                          -> the single-page panel (embedded HTML)
  GET  /api/status                -> counts + db path
  GET  /api/proposals             -> pending proposals (full fields)
  GET  /api/entries?layer&status  -> entries (default status=active)
  GET  /api/routes                -> topic -> target routing table
  POST /api/approve {id}          -> apply proposal to entries
  POST /api/reject  {id}          -> archive proposal as rejected
"""

from __future__ import annotations

import json
import os
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs


# ---------------------------------------------------------------------------
# store resolution — identical logic to cli._get_store
# ---------------------------------------------------------------------------

def _open_store():
    import yaml
    from hermes_constants import get_hermes_home
    import importlib.util

    hermes_home = str(get_hermes_home())
    db_path = hermes_home + "/kmemo.db"
    config_path = get_hermes_home() / "config.yaml"
    if config_path.exists():
        try:
            with open(config_path, encoding="utf-8-sig") as f:
                cfg = yaml.safe_load(f) or {}
            kc = (cfg.get("plugins", {}) or {}).get("kmemo", {}) or {}
            raw = kc.get("db_path", db_path)
            db_path = str(raw).replace("$HERMES_HOME", hermes_home).replace(
                "${HERMES_HOME}", hermes_home)
        except Exception:
            pass

    store_file = os.path.join(os.path.dirname(__file__), "store.py")
    spec = importlib.util.spec_from_file_location("_kmemo_store_serve", store_file)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.KmemoStore(db_path=db_path), db_path


# ---------------------------------------------------------------------------
# request handler
# ---------------------------------------------------------------------------

def _make_handler(db_path: str):
    # one store per server; sqlite opened with check_same_thread=False
    store, _ = _open_store()
    lock = threading.Lock()

    class Handler(BaseHTTPRequestHandler):
        # silence default logging to keep the terminal clean
        def log_message(self, *a):  # noqa: N802
            pass

        def _send(self, code, body, ctype="application/json; charset=utf-8"):
            data = body if isinstance(body, bytes) else body.encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)

        def _json(self, obj, code=200):
            self._send(code, json.dumps(obj, ensure_ascii=False),
                       "application/json; charset=utf-8")

        def do_GET(self):  # noqa: N802
            path = urlparse(self.path)
            route = path.path
            try:
                if route == "/" or route == "/index.html":
                    self._send(200, PAGE, "text/html; charset=utf-8")
                elif route == "/api/status":
                    with lock:
                        c = store.counts()
                        # 留库不注入的计数 (shelved + dropped)
                        shelved = store.list_entries(status="shelved", limit=500)
                        dropped = store.list_entries(status="dropped", limit=500)
                    c["shelved"] = len(shelved)
                    c["dropped"] = len(dropped)
                    c["db_path"] = db_path
                    self._json(c)
                elif route == "/api/proposals":
                    with lock:
                        rows = store.list_proposals(status="pending")
                    self._json({"proposals": rows})
                elif route == "/api/entries":
                    q = parse_qs(path.query)
                    layer = (q.get("layer") or [None])[0] or None
                    status = (q.get("status") or ["active"])[0] or "active"
                    with lock:
                        rows = store.list_entries(layer=layer, status=status, limit=500)
                    self._json({"entries": rows})
                elif route == "/api/routes":
                    with lock:
                        rows = store.list_routes()
                    self._json({"routes": rows})
                else:
                    self._json({"error": "not found"}, 404)
            except Exception as e:  # pragma: no cover
                self._json({"error": str(e)}, 500)

        def do_POST(self):  # noqa: N802
            route = urlparse(self.path).path
            try:
                length = int(self.headers.get("Content-Length", 0))
                raw = self.rfile.read(length) if length else b"{}"
                payload = json.loads(raw or b"{}")
                pid = int(payload.get("id"))
            except Exception:
                self._json({"error": "bad request"}, 400)
                return
            try:
                if route == "/api/approve":
                    with lock:
                        r = store.approve_proposal(pid)
                    self._json({"ok": True, "result": r})
                elif route == "/api/reject":
                    with lock:
                        r = store.reject_proposal(pid)
                    self._json({"ok": True, "result": r})
                else:
                    self._json({"error": "not found"}, 404)
            except ValueError as e:
                self._json({"ok": False, "error": str(e)}, 409)
            except Exception as e:  # pragma: no cover
                self._json({"ok": False, "error": str(e)}, 500)

    return Handler


def run_server(port: int = 8765, open_browser: bool = True) -> None:
    store, db_path = _open_store()
    store.close()  # _make_handler opens its own long-lived store
    handler = _make_handler(db_path)
    httpd = ThreadingHTTPServer(("127.0.0.1", port), handler)
    url = f"http://127.0.0.1:{port}/"
    print(f"\n  kmemo panel -> {url}")
    print(f"  db          -> {db_path}")
    print("  Ctrl-C to stop.\n")
    if open_browser:
        try:
            webbrowser.open(url)
        except Exception:
            pass
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n  kmemo panel stopped.\n")
    finally:
        httpd.server_close()


# ---------------------------------------------------------------------------
# embedded single-page panel — functional tool desk, offline-safe fonts
# layout: single column, Meta -> User -> Agent -> Route top to bottom;
#         each entry = content (left) + self-check (right).
# ---------------------------------------------------------------------------

PAGE = r"""<!DOCTYPE html>
<html lang="zh">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<title>kmemo · 记忆审阅台</title>
<style>
  :root{
    --bg:#f5f6f8; --card:#ffffff; --card-edge:#e2e6ec;
    --ink:#1c2430; --ink-soft:#3f4b5b; --muted:#6b7480;
    --accent:#2563c4; --accent-soft:#eaf1fc;
    --ok:#1f8a4c; --ok-bg:#e7f5ec; --no:#c2402f; --no-bg:#fbeceb;
    --meta:#0d7a7a; --user:#2563c4; --agent:#7048c0; --route:#b07a16;
    --rule:#eaedf1;
    --shadow:0 1px 2px rgba(28,36,48,.06),0 1px 1px rgba(28,36,48,.04);
    --shadow-lift:0 4px 14px -6px rgba(28,36,48,.18);
    --ui:-apple-system,'Segoe UI Variable','Segoe UI',Roboto,'Microsoft YaHei UI','Microsoft YaHei',sans-serif;
    --mono:'Cascadia Mono',Consolas,'SFMono-Regular','DejaVu Sans Mono',monospace;
  }
  *{box-sizing:border-box}
  html,body{margin:0;padding:0}
  body{
    background:var(--bg); color:var(--ink); font-family:var(--ui);
    -webkit-font-smoothing:antialiased; line-height:1.55; font-size:15px;
    min-height:100vh; touch-action:pan-y;
  }
  .wrap{position:relative; max-width:1600px; margin:0 auto; padding:0 clamp(24px,4vw,56px) 80px}

  /* ---- header ---- */
  header{display:flex; align-items:center; gap:18px; flex-wrap:wrap;
         padding:26px 0 18px; border-bottom:1px solid var(--card-edge); margin-bottom:24px}
  .brand{display:flex; align-items:baseline; gap:12px}
  .mark{font-size:26px; font-weight:700; letter-spacing:-.02em; line-height:1}
  .mark .k{color:var(--accent)}
  .tag{font-size:11px; font-weight:600; letter-spacing:.16em; text-transform:uppercase;
       color:var(--muted)}
  .sub{margin:0; color:var(--ink-soft); font-size:13px}
  .dbline{margin-left:auto; font-family:var(--mono); font-size:12px; color:var(--muted);
          word-break:break-all; max-width:48%; text-align:right}

  /* ---- status ribbon ---- */
  .ribbon{display:grid; grid-template-columns:repeat(6,1fr); gap:12px; margin:0 0 22px}
  .stat{background:var(--card); border:1px solid var(--card-edge); border-radius:10px;
        padding:14px 16px; box-shadow:var(--shadow); position:relative}
  .stat .n{font-size:27px; font-weight:700; line-height:1; letter-spacing:-.02em; color:var(--ink)}
  .stat .l{font-size:11.5px; font-weight:600; color:var(--muted); margin-top:7px; letter-spacing:.01em; white-space:nowrap}
  .stat.pending .n{color:var(--accent)}
  .stat.pending.has{border-color:var(--accent); background:var(--accent-soft)}
  .stat.pending.has::after{content:""; position:absolute; top:13px; right:13px;
        width:8px; height:8px; border-radius:50%; background:var(--accent);
        box-shadow:0 0 0 0 rgba(37,99,196,.5); animation:pulse 2s infinite}
  @keyframes pulse{0%{box-shadow:0 0 0 0 rgba(37,99,196,.45)}
    70%{box-shadow:0 0 0 9px rgba(37,99,196,0)}100%{box-shadow:0 0 0 0 rgba(37,99,196,0)}}
  .stat.shelf .n{color:var(--muted)}

  /* ---- tabs ---- */
  nav{display:flex; gap:6px; margin:0 0 14px; border-bottom:1px solid var(--card-edge)}
  .tab{appearance:none; border:0; background:none; cursor:pointer;
       font-family:var(--ui); font-size:14px; font-weight:600;
       color:var(--muted); padding:10px 16px; border-bottom:2px solid transparent;
       transition:color .15s, border-color .15s; touch-action:manipulation}
  .tab:hover{color:var(--ink)}
  .tab.on{color:var(--accent); border-bottom-color:var(--accent)}
  .tab .badge{display:inline-block; margin-left:7px; min-width:18px; padding:1px 6px;
      font-size:11px; font-weight:700; border-radius:9px; background:var(--accent); color:#fff;
      text-align:center; letter-spacing:0}

  /* ---- panels ---- */
  .panel{display:none; animation:rise .4s ease both}
  .panel.on{display:block}
  @keyframes rise{from{opacity:0; transform:translateY(8px)}to{opacity:1; transform:none}}

  .sectitle{font-size:12px; font-weight:600; letter-spacing:.02em;
            color:var(--muted); margin:0 0 16px}

  /* ---- entries: status toggle ---- */
  .filters{display:flex; gap:8px; margin:0 0 20px; flex-wrap:wrap; align-items:center}
  .filters .lbl{font-size:12px; color:var(--muted); margin-right:4px}
  .fchip{appearance:none; border:1px solid var(--card-edge); background:var(--card);
         cursor:pointer; font-family:var(--ui); font-size:13px; font-weight:500;
         padding:7px 15px; border-radius:20px; color:var(--ink-soft);
         touch-action:manipulation; transition:.15s}
  .fchip:hover{border-color:var(--accent); color:var(--accent)}
  .fchip.on{background:var(--accent); color:#fff; border-color:var(--accent)}

  /* ---- layer section ---- */
  .lsec{margin:0 0 30px}
  .lhead{display:flex; align-items:baseline; gap:11px; margin:0 0 13px;
         padding-bottom:9px; border-bottom:2px solid var(--rule)}
  .lhead .dot{width:11px; height:11px; border-radius:3px; flex:none}
  .lhead .name{font-size:16px; font-weight:700; letter-spacing:-.01em}
  .lhead .cn{font-size:13px; color:var(--ink-soft); font-weight:600; white-space:nowrap}
  .lhead .cnt{margin-left:auto; font-family:var(--mono); font-size:12px; color:var(--muted); white-space:nowrap}
  .lhead .desc{flex-basis:100%; font-size:12px; color:var(--muted); margin-top:2px; line-height:1.5}
  .meta .dot{background:var(--meta)} .user .dot{background:var(--user)}
  .agent .dot{background:var(--agent)} .route .dot{background:var(--route)}
  .meta .name{color:var(--meta)} .user .name{color:var(--user)}
  .agent .name{color:var(--agent)} .route .name{color:var(--route)}

  /* ---- entry row: content (left) + self-check matrix (right) ---- */
  .erow{display:grid; grid-template-columns:1fr 360px; gap:0;
        background:var(--card); border:1px solid var(--card-edge);
        border-left:3px solid var(--muted); border-radius:10px;
        box-shadow:var(--shadow); margin:0 0 10px; overflow:hidden;
        animation:rise .3s ease both; transition:box-shadow .15s}
  .erow:hover{box-shadow:var(--shadow-lift)}
  .erow.meta{border-left-color:var(--meta)} .erow.user{border-left-color:var(--user)}
  .erow.agent{border-left-color:var(--agent)} .erow.shelved{opacity:.86; border-left-style:dashed}
  .ebody{padding:15px 18px}
  .ehead{display:flex; align-items:center; gap:8px; flex-wrap:wrap; margin-bottom:9px}
  .id{font-family:var(--mono); font-size:11.5px; color:var(--muted)}
  .pill{font-size:10.5px; font-weight:700; letter-spacing:.03em; text-transform:uppercase;
        padding:2px 9px; border-radius:20px; line-height:1.5}
  .pill.meta{color:#0a5e5e; background:#e3f3f3} .pill.user{color:#1d4fa0; background:var(--accent-soft)}
  .pill.agent{color:#5a36a0; background:#efe9fa}
  .pill.st-shelved{color:#7a5a12; background:#f7efdc} .pill.st-dropped{color:#a82e1f; background:var(--no-bg)}
  .src{font-family:var(--mono); font-size:11px; color:var(--muted)}
  .ekey{font-size:15px; font-weight:700; color:var(--ink); letter-spacing:-.01em;
        margin:2px 0 8px; line-height:1.4}
  .erow.meta .ekey{color:var(--meta)} .erow.user .ekey{color:var(--user)}
  .erow.agent .ekey{color:var(--agent)}
  .content{font-size:13px; line-height:1.6; color:var(--ink-soft);
           white-space:pre-wrap; word-break:break-word;
           padding-left:11px; border-left:2px solid var(--rule)}

  /* self-check matrix: 3 standard cells in a row, each pass=green / fail=red */
  .echeck{padding:12px 14px; background:#fafbfc; border-left:1px solid var(--rule);
          display:flex; flex-direction:column; gap:9px}
  .cgrid{display:grid; grid-template-columns:repeat(3,1fr); gap:7px}
  .cell{border-radius:7px; padding:8px 9px; border:1px solid transparent;
        display:flex; flex-direction:column; gap:3px; min-height:54px; justify-content:center}
  .cell .ck{font-size:10px; font-weight:700; letter-spacing:.04em; text-transform:uppercase;
            color:var(--muted); line-height:1.2}
  .cell .cv{font-size:12.5px; font-weight:700; line-height:1.25}
  .cell.pass{background:var(--ok-bg); border-color:#bfe3cc}
  .cell.pass .cv{color:var(--ok)}
  .cell.fail{background:var(--no-bg); border-color:#f0cdc8}
  .cell.fail .cv{color:var(--no)}
  .cell.neutral{background:#eef1f4; border-color:#e0e4e9}
  .cell.neutral .cv{color:var(--muted)}
  .echeck .note{font-size:11.5px; line-height:1.55; color:var(--ink-soft)}
  .echeck .note .nl{font-weight:700; color:var(--muted); font-size:10px;
                    letter-spacing:.06em; text-transform:uppercase; margin-right:5px}
  .echeck .tgt{font-family:var(--mono); font-size:11.5px; color:var(--accent)}

  /* ---- routes ---- */
  .route-row{display:flex; align-items:baseline; gap:12px; padding:14px 16px;
         background:var(--card); border:1px solid var(--card-edge);
         border-left:3px solid var(--route); border-radius:10px;
         box-shadow:var(--shadow); font-size:14px; flex-wrap:wrap; margin:0 0 10px}
  .route-row .topic{font-weight:700; color:var(--ink)}
  .route-row .arrow{color:var(--route); font-weight:700}
  .route-row .target{color:var(--accent); font-family:var(--mono); font-size:13px}
  .route-row .note{color:var(--muted); font-size:12px; flex-basis:100%}
  .route-row .trig{color:var(--muted); font-size:11.5px}

  /* ---- proposal cards ---- */
  #review-list{display:flex; flex-direction:column; gap:10px}
  .card{position:relative; background:var(--card); border:1px solid var(--card-edge);
        border-left:3px solid var(--muted); border-radius:10px; padding:16px 18px;
        box-shadow:var(--shadow); animation:rise .3s ease both; transition:box-shadow .15s}
  .card:hover{box-shadow:var(--shadow-lift)}
  .card.meta{border-left-color:var(--meta)} .card.user{border-left-color:var(--user)}
  .card.agent{border-left-color:var(--agent)}
  .chead{display:flex; align-items:center; gap:8px; flex-wrap:wrap; margin-bottom:11px}
  .pill.add{color:#15703d; background:var(--ok-bg)} .pill.update{color:#8a5d0e; background:#faf2e0}
  .pill.remove{color:#a82e1f; background:var(--no-bg)}
  .diff{font-family:var(--mono); font-size:13px; white-space:pre-wrap; word-break:break-word;
        background:#f7f9fb; border:1px solid var(--rule); border-radius:7px;
        padding:11px 13px; margin:8px 0; line-height:1.55}
  .diff .plus{color:var(--ok)} .diff .minus{color:var(--no)}
  .rationale{color:var(--ink-soft); font-size:13.5px; margin:8px 0 4px;
             padding-left:12px; border-left:2px solid var(--rule)}
  .meta-row{font-family:var(--mono); font-size:11.5px; color:#5a6573; margin-top:10px}
  .acts{display:flex; gap:10px; margin-top:14px}
  .btn{appearance:none; cursor:pointer; font-family:var(--ui); font-size:13px; font-weight:600;
       padding:9px 18px; min-height:42px;
       border-radius:8px; border:1px solid; transition:transform .12s, background .15s, box-shadow .15s;
       touch-action:manipulation}
  .btn:active{transform:translateY(1px) scale(.985)}
  .btn.approve{color:#fff; border-color:var(--ok); background:var(--ok)}
  .btn.approve:hover{box-shadow:0 3px 10px -3px rgba(31,138,76,.5)}
  .btn.reject{color:var(--no); border-color:var(--card-edge); background:var(--card)}
  .btn.reject:hover{background:var(--no-bg); border-color:var(--no)}

  .empty{text-align:center; padding:48px 20px; color:var(--muted)}
  .empty .big{font-size:16px; color:var(--ink-soft)}
  .empty .sm{font-size:12px; color:var(--muted); margin-top:8px}

  /* toast */
  #toast{position:fixed; left:50%; bottom:30px; transform:translateX(-50%) translateY(60px);
    background:var(--ink); color:#fff; font-size:13px; font-weight:500;
    padding:12px 22px; border-radius:9px; box-shadow:0 12px 30px -12px rgba(0,0,0,.5);
    opacity:0; transition:.28s; z-index:50; pointer-events:none; max-width:88vw}
  #toast.show{transform:translateX(-50%) translateY(0); opacity:1}
  #toast.err{background:var(--no)}

  footer{margin-top:40px; padding-top:16px; border-top:1px solid var(--card-edge);
    font-family:var(--mono); font-size:11px; color:var(--muted); letter-spacing:.04em}

  @media(max-width:900px){
    .ribbon{grid-template-columns:repeat(3,1fr)}
    .erow{grid-template-columns:1fr}
    .echeck{border-left:0; border-top:1px solid var(--rule)}
    .dbline{max-width:100%; text-align:left; margin-left:0}
  }
</style>
</head>
<body>
<div class="wrap">
  <header>
    <div class="brand">
      <div class="mark"><span class="k">k</span>memo</div>
      <div class="tag">memory harness</div>
    </div>
    <div class="sub">四层记忆 · 提案门控 · 准入留痕</div>
    <div class="dbline" id="dbline">—</div>
  </header>

  <div class="ribbon" id="ribbon">
    <div class="stat pending" id="s-pending"><div class="n">·</div><div class="l">待审 pending</div></div>
    <div class="stat"><div class="n" id="n-meta">·</div><div class="l">Meta · 元规则</div></div>
    <div class="stat"><div class="n" id="n-user">·</div><div class="l">User · 用户</div></div>
    <div class="stat"><div class="n" id="n-agent">·</div><div class="l">Agent · 身份</div></div>
    <div class="stat"><div class="n" id="n-routes">·</div><div class="l">Route · 路由</div></div>
    <div class="stat shelf"><div class="n" id="n-shelf">·</div><div class="l">留库不注入</div></div>
  </div>

  <nav>
    <button class="tab on" data-p="memory">记忆全景</button>
    <button class="tab" data-p="review">审阅队列<span class="badge" id="rev-badge" style="display:none">0</span></button>
  </nav>

  <!-- ===== memory panorama: single column Meta -> User -> Agent -> Route ===== -->
  <section class="panel on" id="p-memory">
    <div class="filters">
      <span class="lbl">显示</span>
      <button class="fchip on" data-s="active">注入中 active</button>
      <button class="fchip" data-s="shelved">已留库 shelved</button>
      <button class="fchip" data-s="dropped">已弃用 dropped</button>
    </div>
    <div id="memory-body"></div>
  </section>

  <!-- ===== review queue ===== -->
  <section class="panel" id="p-review">
    <div class="sectitle">Pending proposals — 唯一写入路径,approve 才落盘</div>
    <div id="review-list"></div>
  </section>

  <footer>kmemo v0.1 · 本地审阅台 · 127.0.0.1 · 不出网</footer>
</div>
<div id="toast"></div>

<script>
const $ = s => document.querySelector(s);
const esc = s => (s==null?"":String(s)).replace(/[&<>]/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;"}[c]));
let curStatus = "active";

const LAYERS = [
  {k:"meta",  name:"Meta",  cn:"元规则",
   desc:"跨一切领域的母规则/理念,能向下衍生 User 级规则,影响学习/创作/协作/变现所有事。"},
  {k:"user",  name:"User",  cn:"用户",
   desc:"从 Meta 衍生出来、关于「用户这个人」的具体要求(仍泛用,但在某类事情上)。只描述「我是谁」。"},
  {k:"agent", name:"Agent", cn:"身份/风格",
   desc:"这个 AI 作为 AI 的身份和风格 —— 它是谁、怎么说话做事。不是经验笔记、不是环境记录。"},
];

function toast(msg, err){
  const t=$("#toast"); t.textContent=msg; t.className="show"+(err?" err":"");
  setTimeout(()=>t.className=t.className.replace("show",""),2600);
}
async function api(path,opts){
  const r=await fetch(path,opts); const j=await r.json();
  if(!r.ok && j.error) throw new Error(j.error);
  return j;
}
function fmtDiff(d){
  if(!d) return "";
  return esc(d).split("\n").map(l=>{
    if(l.trimStart().startsWith("+")) return '<span class="plus">'+l+'</span>';
    if(l.trimStart().startsWith("-")) return '<span class="minus">'+l+'</span>';
    return l;
  }).join("\n");
}
function prov(e){
  try{ return JSON.parse(e.provenance||"{}"); }catch(_){ return {}; }
}

async function loadStatus(){
  try{
    const c=await api("/api/status");
    $("#dbline").textContent="db · "+c.db_path;
    $("#n-meta").textContent=c.meta; $("#n-user").textContent=c.user;
    $("#n-agent").textContent=c.agent; $("#n-routes").textContent=c.routes;
    $("#n-shelf").textContent=(c.shelved||0)+(c.dropped||0);
    $("#s-pending .n").textContent=c.pending;
    $("#s-pending").classList.toggle("has",c.pending>0);
    const b=$("#rev-badge");
    if(c.pending>0){b.style.display="inline-block"; b.textContent=c.pending;}
    else b.style.display="none";
  }catch(e){ toast("状态读取失败: "+e.message,true); }
}

function cell(label, state, val){
  return '<div class="cell '+state+'"><div class="ck">'+label+'</div>'+
         '<div class="cv">'+val+'</div></div>';
}
function entryRow(e, i){
  const p = prov(e);
  const sc = p.self_check || "";
  const c = p.checks || {};
  const has = ("q1" in c);
  // strip a leading markdown heading from content when it just repeats the key
  let body = e.content || "";
  if(e.key){
    const m = body.match(/^\s*#{1,6}\s*(.+?)\s*(\n|$)/);
    if(m && m[1].trim() === e.key.trim()){
      body = body.slice(m[0].length).replace(/^\s*\n/, "");
    }
  }
  // three-column self-check matrix: Q1 泛用性 / 归本层 / Q2 底线
  let grid;
  if(has){
    grid = '<div class="cgrid">'+
      cell("Q1 泛用性", c.q1?"pass":"fail", c.q1?"✓ 通过":"✕ 不通过")+
      cell("归本层", c.layer_ok?"pass":"fail", c.layer_ok?"✓ 是":"✕ 否")+
      cell("Q2 底线", c.q2?"pass":"neutral", c.q2?"✓ 是":"— 否")+
    '</div>';
  } else {
    grid = '<div class="note"><span class="nl">自检</span>'+
           (sc?esc(sc):'<span style="color:#aab2bd">—</span>')+'</div>';
  }
  const noteBlock = (has && sc) ? '<div class="note"><span class="nl">判语</span>'+esc(sc)+'</div>' : "";
  const tgt = p.target ? '<div class="tgt">↳ 不该在本层 → '+esc(p.target)+'</div>' : "";
  const stPill = (curStatus!=="active")
    ? '<span class="pill st-'+curStatus+'">'+esc(curStatus)+'</span>' : "";
  const src = p.migrated_from ? '<span class="src">'+esc(p.migrated_from)+'</span>' : "";
  return '<div class="erow '+esc(e.layer)+(curStatus!=="active"?" shelved":"")+
         '" style="animation-delay:'+(i*30)+'ms">'+
    '<div class="ebody">'+
      '<div class="ehead"><span class="id">#'+e.id+'</span>'+
      '<span class="pill '+esc(e.layer)+'">'+esc(e.layer)+'</span>'+stPill+src+'</div>'+
      (e.key ? '<div class="ekey">'+esc(e.key)+'</div>' : "")+
      '<div class="content">'+esc(body)+'</div>'+
    '</div>'+
    '<div class="echeck">'+grid+noteBlock+tgt+'</div>'+
  '</div>';
}

async function loadMemory(){
  const wrap=$("#memory-body");
  try{
    // fetch the three content layers for the chosen status, plus routes (active view only)
    const [me,us,ag] = await Promise.all([
      api("/api/entries?status="+curStatus+"&layer=meta"),
      api("/api/entries?status="+curStatus+"&layer=user"),
      api("/api/entries?status="+curStatus+"&layer=agent"),
    ]);
    const buckets = {meta:me.entries, user:us.entries, agent:ag.entries};
    let html = "";
    for(const L of LAYERS){
      const rows = buckets[L.k] || [];
      html += '<div class="lsec '+L.k+'">'+
        '<div class="lhead"><span class="dot"></span>'+
        '<span class="name">'+L.name+'</span>'+
        '<span class="cn">'+L.cn+'</span>'+
        '<span class="cnt">'+rows.length+' 条</span>'+
        '<span class="desc">'+L.desc+'</span></div>';
      html += rows.length
        ? rows.map((e,i)=>entryRow(e,i)).join("")
        : '<div class="empty"><div class="sm">本层暂无 '+curStatus+' 条目</div></div>';
      html += '</div>';
    }
    // Route segment last — only meaningful for active view
    if(curStatus==="active"){
      const {routes}=await api("/api/routes");
      html += '<div class="lsec route"><div class="lhead"><span class="dot"></span>'+
        '<span class="name">Route</span><span class="cn">路由</span>'+
        '<span class="cnt">'+routes.length+' 条</span>'+
        '<span class="desc">topic → skill 指路牌。还没成 topic 的零散事先挂个 skill 放着,'+
        '首要目标先从默认加载分出去。</span></div>';
      html += routes.length ? routes.map(r=>
        '<div class="route-row"><span class="topic">'+esc(r.topic)+'</span>'+
        (r.trigger?'<span class="trig">['+esc(r.trigger)+']</span>':'')+
        '<span class="arrow">→</span><span class="target">'+esc(r.target)+'</span>'+
        (r.note?'<span class="note">'+esc(r.note)+'</span>':'')+'</div>'
      ).join("") : '<div class="empty"><div class="sm">尚未定义路由</div></div>';
      html += '</div>';
    }
    wrap.innerHTML = html;
  }catch(e){ wrap.innerHTML='<div class="empty"><div class="big">读取失败</div></div>';
    toast(e.message,true); }
}

async function loadReview(){
  const wrap=$("#review-list");
  try{
    const {proposals}=await api("/api/proposals");
    if(!proposals.length){
      wrap.innerHTML='<div class="empty"><div class="big">队列已空,记忆是干净的。</div>'+
        '<div class="sm">no pending proposals</div></div>'; return;
    }
    wrap.innerHTML=proposals.map((p,i)=>{
      const diff=p.diff?'<div class="diff">'+fmtDiff(p.diff)+'</div>'
        :'<div class="content">'+esc(p.proposed_content)+'</div>';
      const rat=p.rationale?'<div class="rationale">'+esc(p.rationale)+'</div>':'';
      return '<div class="card '+esc(p.target_layer)+'" style="animation-delay:'+(i*55)+'ms">'+
        '<div class="chead"><span class="id">#'+p.id+'</span>'+
        '<span class="pill '+esc(p.action)+'">'+esc(p.action)+'</span>'+
        '<span class="pill '+esc(p.target_layer)+'">'+esc(p.target_layer)+'</span></div>'+
        diff+rat+
        '<div class="meta-row">source · '+esc(p.source)+
        (p.source_session?' · session '+esc(p.source_session):'')+
        '  ·  '+esc(p.created_at)+'</div>'+
        '<div class="acts">'+
        '<button class="btn approve" onclick="decide('+p.id+',1)">✓ 通过 approve</button>'+
        '<button class="btn reject" onclick="decide('+p.id+',0)">✕ 拒绝 reject</button>'+
        '</div></div>';
    }).join("");
  }catch(e){ wrap.innerHTML='<div class="empty"><div class="big">读取失败</div></div>';
    toast(e.message,true); }
}

async function decide(id,ok){
  try{
    const r=await api(ok?"/api/approve":"/api/reject",
      {method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({id})});
    toast(ok?("已通过 #"+id+(r.result&&r.result.entry_id?" → 条目 #"+r.result.entry_id:"")):("已拒绝 #"+id));
    await loadStatus(); await loadReview();
    if(curPanel==="memory") loadMemory();
  }catch(e){ toast(e.message,true); }
}

let curPanel="memory";
document.querySelectorAll(".tab").forEach(t=>t.onclick=()=>{
  document.querySelectorAll(".tab").forEach(x=>x.classList.remove("on"));
  document.querySelectorAll(".panel").forEach(x=>x.classList.remove("on"));
  t.classList.add("on"); curPanel=t.dataset.p;
  $("#p-"+curPanel).classList.add("on");
  if(curPanel==="memory") loadMemory();
  else loadReview();
});

document.querySelectorAll(".fchip").forEach(c=>c.onclick=()=>{
  document.querySelectorAll(".fchip").forEach(x=>x.classList.remove("on"));
  c.classList.add("on"); curStatus=c.dataset.s; loadMemory();
});

loadStatus(); loadMemory();
setInterval(loadStatus, 8000);  // keep ribbon fresh
</script>
</body>
</html>
"""
