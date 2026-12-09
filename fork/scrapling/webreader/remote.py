"""Remote view of one tab, for a PC with no screen (WEB_READER_HEADLESS=1, e.g. Windows session 0).

login and wait_for_human there cannot show a window, so they open a one-time page on the PC's
Tailscale address instead: user opens the link on a phone or another PC, sees the tab, taps and
types into it, and presses 완료. The tab is a tab of the one shared profile, so the login lands in
the same profile every read and session uses: nothing is copied, the browser is never restarted.

- Listens only on the Tailscale address (100.64.0.0/10) and answers only Tailscale peers and this PC.
- Each view has its own random token in its path; it ends when user presses 완료, the tab closes,
  or after VIEW_IDLE_S without user looking. The listener stops when no view is left.
- What user sees is screenshots of the tab (CDP, nothing the page can notice); taps and keys go in
  as normal browser input events, the same way every browser_actions click does.
WEB_READER_REMOTE_HOST / WEB_READER_REMOTE_PORT override the address and port (default: the Tailscale IPv4, 47690).
WEB_READER_REMOTE_BIND=127.0.0.1 (or data/remote.json {"bind": "127.0.0.1"}): listen on this PC only and let Tailscale
pass the port in (`tailscale serve --bg --tcp 47690 tcp://127.0.0.1:47690`). For a PC whose security software
drops inbound connections to python (e.g. a bank security add-on); the link is the same.
"""

import asyncio
import ipaddress
import json
import os
import secrets
import socket
import time
from typing import Any, Dict, List, Optional

PORT = int(os.environ.get("WEB_READER_REMOTE_PORT") or 47690)
TAILNET = ipaddress.ip_network("100.64.0.0/10")
VIEW_IDLE_S = 30 * 60
KEYS = {"Enter", "Backspace", "Tab", "Escape", "ArrowDown", "ArrowUp", "ArrowLeft", "ArrowRight", "Delete"}


def tailscale_ip() -> Optional[str]:
    if os.environ.get("WEB_READER_REMOTE_HOST"):
        return os.environ["WEB_READER_REMOTE_HOST"]
    # The address this PC would use to reach Tailscale's own 100.100.100.100: its Tailscale IP. A UDP connect sends
    # nothing. (The host name does not always resolve to it.)
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("100.100.100.100", 53))
            ip = s.getsockname()[0]
        if ipaddress.ip_address(ip) in TAILNET:
            return ip
    except OSError:
        pass
    try:
        infos = socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)
    except OSError:
        infos = []
    for info in infos:
        ip = info[4][0]
        if ipaddress.ip_address(ip) in TAILNET:
            return ip
    return "127.0.0.1"  # no Tailscale: this PC only (or ssh -L 47690:127.0.0.1:47690 from another one)


def _bind() -> Optional[str]:
    if os.environ.get("WEB_READER_REMOTE_BIND"):
        return os.environ["WEB_READER_REMOTE_BIND"]
    from scrapling.webreader.paths import ROOT

    try:
        return json.loads((ROOT / "data" / "remote.json").read_text(encoding="utf-8")).get("bind")
    except (OSError, ValueError):
        return None


def _allowed_client(host: Optional[str]) -> bool:
    try:
        ip = ipaddress.ip_address(host or "")
    except ValueError:
        return False
    return ip in TAILNET or ip.is_loopback


class View:
    def __init__(self, page: Any, session_id: str, login_url: Optional[str]) -> None:
        self.token = secrets.token_urlsafe(24)
        self.session_id = session_id
        self.login_url = login_url  # set for login(): wait_for_human marks the login when user finishes
        self.pages: List[Any] = [page]  # popups (OAuth windows) stack on top while they are open
        self.done = asyncio.Event()
        self.seen = time.monotonic()
        self.opened = time.monotonic()
        self.lock = asyncio.Lock()
        page.on("popup", self._popup)

    def _popup(self, popup: Any) -> None:
        self.pages.append(popup)
        popup.on("popup", self._popup)

    @property
    def page(self) -> Optional[Any]:
        for p in reversed(self.pages):
            if not p.is_closed():
                return p
        return None


_PAGE = """<!doctype html><html lang="ko"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><meta name="referrer" content="no-referrer">
<title>web-reader 원격 화면</title><style>
body{margin:0;font:15px system-ui,sans-serif;background:#111;color:#eee}
header{position:sticky;top:0;background:#222;padding:6px 8px;z-index:2}
#u{font-size:12px;color:#aaa;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.row{display:flex;gap:6px;flex-wrap:wrap;margin-top:6px}
button{font:inherit;padding:7px 11px;border:0;border-radius:6px;background:#3a3a3a;color:#eee}
#done{background:#1f7a3a}#t{flex:1;min-width:150px;font:inherit;padding:7px;border-radius:6px;border:0}
#wrap{overflow:auto}#s{display:block;width:100%;touch-action:manipulation}#wrap.big #s{width:auto;max-width:none}
#msg{color:#f6c344;font-size:13px}
</style></head><body><header><div id="u">불러오는 중</div>
<div class="row"><input id="t" placeholder="입력할 글자" autocomplete="off" autocapitalize="off" spellcheck="false">
<button id="send">입력</button><button data-k="Enter">Enter</button><button data-k="Backspace">⌫</button><button data-k="Tab">Tab</button></div>
<div class="row"><button id="up">▲</button><button id="down">▼</button><button id="zoom">확대</button>
<button id="back">뒤로</button><button id="reload">새로고침</button><button id="done">완료</button></div>
<div id="msg"></div></header><div id="wrap"><img id="s" alt=""></div><script>
const B=location.pathname.replace(/\\/$/,''),img=document.getElementById('s'),msg=document.getElementById('msg');
let busy=false,ended=false,lastUrl='';
async function post(o){const r=await fetch(B+'/input',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(o)});
 const j=await r.json().catch(()=>({}));msg.textContent=j.error||'';if(j.ended)end();setTimeout(frame,250);return j}
function end(){ended=true;msg.textContent='끝났어요. 이 창은 닫아도 돼요.';document.querySelectorAll('button,input').forEach(e=>e.disabled=true)}
async function frame(){if(busy||ended||document.hidden)return;busy=true;try{const r=await fetch(B+'/frame',{cache:'no-store'});
 if(r.status===410){end();return}if(r.ok){const b=await r.blob();const o=img.src;img.src=URL.createObjectURL(b);if(o)URL.revokeObjectURL(o);
 const u=r.headers.get('X-Page');if(u&&u!==lastUrl){lastUrl=u;document.getElementById('u').textContent=decodeURIComponent(u)}}}catch(e){}finally{busy=false}}
setInterval(frame,700);frame();document.addEventListener('visibilitychange',frame);
img.addEventListener('click',e=>{const k=img.naturalWidth/img.clientWidth;post({type:'click',x:e.offsetX*k,y:e.offsetY*k})});
document.getElementById('send').onclick=()=>{const t=document.getElementById('t');if(t.value){post({type:'text',text:t.value});t.value=''}};
document.getElementById('t').addEventListener('keydown',e=>{if(e.key==='Enter'){e.preventDefault();document.getElementById('send').click()}});
document.querySelectorAll('[data-k]').forEach(b=>b.onclick=()=>post({type:'key',key:b.dataset.k}));
document.getElementById('up').onclick=()=>post({type:'scroll',dy:-500});document.getElementById('down').onclick=()=>post({type:'scroll',dy:500});
document.getElementById('zoom').onclick=()=>document.getElementById('wrap').classList.toggle('big');
document.getElementById('back').onclick=()=>post({type:'back'});document.getElementById('reload').onclick=()=>post({type:'reload'});
document.getElementById('done').onclick=()=>post({type:'done'});
</script></body></html>"""

_HEADERS = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer", "X-Frame-Options": "DENY",
            "X-Content-Type-Options": "nosniff", "Content-Security-Policy": "default-src 'self'; img-src 'self' blob:; script-src 'unsafe-inline'; style-src 'unsafe-inline'"}


class RemoteViews:
    def __init__(self) -> None:
        self.views: Dict[str, View] = {}
        self._server: Any = None
        self._task: Optional[asyncio.Task] = None
        self.host: Optional[str] = None

    def for_session(self, session_id: str) -> Optional[View]:
        return next((v for v in self.views.values() if v.session_id == session_id), None)

    async def open(self, page: Any, session_id: str, login_url: Optional[str] = None) -> Dict[str, Any]:
        old = self.for_session(session_id)
        if old:
            return {"view_url": self._url(old), "view": old}
        await self._start()
        view = View(page, session_id, login_url)
        self.views[view.token] = view
        return {"view_url": self._url(view), "view": view}

    def _url(self, view: View) -> str:
        return f"http://{self.host}:{PORT}/v/{view.token}"

    async def close(self, view: View) -> None:
        self.views.pop(view.token, None)
        view.done.set()
        if not self.views:
            await self._stop()

    async def expire(self) -> List[View]:
        """Views nobody looked at for VIEW_IDLE_S (or whose tab is gone) end; returns them so their sessions close."""
        gone = [v for v in self.views.values() if time.monotonic() - v.seen > VIEW_IDLE_S or v.page is None]
        for v in gone:
            await self.close(v)
        return gone

    async def _start(self) -> None:
        if self._task and not self._task.done():
            return
        import uvicorn
        from starlette.applications import Starlette
        from starlette.routing import Route

        self.host = tailscale_ip()
        if not self.host:
            raise ValueError("이 PC에서 Tailscale 주소(100.x)를 못 찾았어요. Tailscale이 켜져 있는지 봐 주세요.")
        app = Starlette(routes=[Route("/v/{token}", self._page), Route("/v/{token}/frame", self._frame),
                                Route("/v/{token}/input", self._input, methods=["POST"])])
        config = uvicorn.Config(app, host=_bind() or self.host, port=PORT, log_level="warning", lifespan="off", access_log=False)
        self._server = uvicorn.Server(config)
        self._server.install_signal_handlers = lambda: None  # type: ignore[method-assign]
        self._task = asyncio.get_running_loop().create_task(self._server.serve())
        for _ in range(50):
            await asyncio.sleep(0.1)
            if self._server.started:
                return
            if self._task.done():
                break
        raise ValueError(f"원격 화면을 {self.host}:{PORT}에 열지 못했어요(포트가 쓰이는 중이거나 막힘).")

    async def _stop(self) -> None:
        if self._server:
            self._server.should_exit = True
        if self._task:
            try:
                await asyncio.wait_for(self._task, 5)
            except Exception:
                pass
        self._server = self._task = None

    # ---------- HTTP ----------
    def _view(self, request: Any) -> Optional[View]:
        if not _allowed_client(request.client.host if request.client else None):
            return None
        token = request.path_params.get("token", "")
        for t, v in self.views.items():
            if secrets.compare_digest(t, token):
                v.seen = time.monotonic()
                return v
        return None

    async def _page(self, request: Any) -> Any:
        from starlette.responses import HTMLResponse, PlainTextResponse

        if not self._view(request):
            return PlainTextResponse("끝났거나 없는 링크예요.", status_code=404, headers=_HEADERS)
        return HTMLResponse(_PAGE, headers=_HEADERS)

    async def _frame(self, request: Any) -> Any:
        from starlette.responses import PlainTextResponse, Response
        from urllib.parse import quote

        view = self._view(request)
        page = view.page if view else None
        if page is None:
            return PlainTextResponse("ended", status_code=410, headers=_HEADERS)
        async with view.lock:  # type: ignore[union-attr]
            try:
                shot = await page.screenshot(type="jpeg", quality=60, scale="css", timeout=8000)
            except Exception:
                return PlainTextResponse("busy", status_code=503, headers=_HEADERS)
        return Response(shot, media_type="image/jpeg", headers={**_HEADERS, "X-Page": quote(page.url[:300], safe="")})

    async def _input(self, request: Any) -> Any:
        from starlette.responses import JSONResponse

        view = self._view(request)
        if not view:
            return JSONResponse({"ended": True}, status_code=410, headers=_HEADERS)
        try:
            body = json.loads(await request.body())
        except ValueError:
            return JSONResponse({"error": "bad input"}, status_code=400, headers=_HEADERS)
        kind = body.get("type")
        if kind == "done":
            view.done.set()
            return JSONResponse({"ended": True}, headers=_HEADERS)
        page = view.page
        if page is None:
            view.done.set()
            return JSONResponse({"ended": True}, headers=_HEADERS)
        try:
            async with view.lock:
                if kind == "click":
                    await page.mouse.click(float(body["x"]), float(body["y"]))
                elif kind == "text":
                    await page.keyboard.type(str(body.get("text", ""))[:500], delay=40)
                elif kind == "key" and body.get("key") in KEYS:
                    await page.keyboard.press(body["key"])
                elif kind == "scroll":
                    await page.mouse.wheel(0, max(-3000, min(3000, float(body.get("dy", 0)))))
                elif kind == "back":
                    await page.go_back(timeout=15000)
                elif kind == "reload":
                    await page.reload(timeout=15000)
                else:
                    return JSONResponse({"error": "모르는 입력"}, status_code=400, headers=_HEADERS)
        except Exception as e:
            return JSONResponse({"error": str(e).split("\n")[0][:120]}, headers=_HEADERS)
        return JSONResponse({"ok": True}, headers=_HEADERS)


REMOTE = RemoteViews()
