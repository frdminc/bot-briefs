#!/usr/bin/env python3
"""Plain-HTTP -> HTTPS reverse forwarder for the Mac MCP endpoints over Tailscale.

Listens on 127.0.0.1:18800 (only). Each client connection carries ONE request:
the request head is rewritten (Host -> real upstream host, Connection: close),
then bytes are piped verbatim both ways to
https://<mac>.<tailnet>.ts.net:8443 via the tailscaled SOCKS5 proxy
(localhost:1055) with full TLS verification + SNI. The response is streamed
byte-for-byte (SSE / chunked pass through unbuffered); only its Connection
header is forced to "close". No headers or bodies are logged.
GET /__fwd_health is answered locally (200 "ok").
"""
import asyncio, json, os, ssl, struct, sys, time

LISTEN_HOST = "127.0.0.1"
LISTEN_PORT = int(os.environ.get("MAC_FWD_PORT", "18800"))
UP_HOST = os.environ.get("MAC_FWD_UPSTREAM_HOST", "<mac>.<tailnet>.ts.net")
UP_PORT = int(os.environ.get("MAC_FWD_UPSTREAM_PORT", "8443"))
SOCKS_HOST, SOCKS_PORT = "127.0.0.1", 1055
# Hermes MCP moved from the Mac to <vps-ssh-alias> (Dec 2026 migration). <vps-ssh-alias>'s public Funnel
# :8443 /hermes-mcp route cannot be created (tailnet policy does not allow Funnel on
# <vps-ssh-alias>), so /hermes-mcp* is sent over a plain loopback SSH tunnel
# (127.0.0.1:18791 -> <vps-ssh-alias> 127.0.0.1:18791, hermes-mcp-auth Caddy). That Caddy only
# accepts /mcp and /hermes-mcp, so /hermes-mcp/mcp is rewritten to /mcp.
HERMES_HOST = "127.0.0.1"
HERMES_PORT = int(os.environ.get("HERMES_TUNNEL_PORT", "18791"))


def is_hermes(target: bytes) -> bool:
    p = target.split(b"?", 1)[0]
    return p == b"/hermes-mcp" or p.startswith(b"/hermes-mcp/")


def hermes_target(target: bytes) -> bytes:
    p, sep, q = target.partition(b"?")
    if p == b"/hermes-mcp/mcp" or p.startswith(b"/hermes-mcp/mcp/"):
        p = b"/mcp" + p[len(b"/hermes-mcp/mcp"):]
    return p + sep + q
MAX_HEAD = 64 * 1024

# --- Hermes session repair (added 2026-12-24) -------------------------------------
# mcp-remote 0.19.1 with --transport http-only first runs a "fallback test" handshake
# (clientInfo mcp-remote-fallback-test) on a throwaway transport, then opens the real
# transport WITHOUT a handshake and forwards the client's own initialize /
# notifications/initialized / tools/list concurrently. Hermes (<vps-ssh-alias>) requires the
# Mcp-Session-Id from initialize on every later request, so notifications/initialized
# and sometimes tools/list arrive with no session id -> 400 "Missing session ID",
# and the Grok Bot host marks hermes-box failed_to_load.
# Repair, for /hermes-mcp* only:
#   * remember the session id returned by each successful initialize;
#   * a POST without a session id whose body is an initialize is passed through;
#   * any other POST without a session id gets the newest remembered session id
#     (waiting briefly if an initialize is still in flight);
#   * if the upstream answers 404 "Session not found" for an injected id, drop it
#     and retry once with the next remembered session id.
# Session ids are never logged.
HERMES_SESSIONS = []          # newest last
HERMES_INIT_INFLIGHT = 0
HERMES_MAX_SESSIONS = 16
HERMES_MAX_BODY = 4 * 1024 * 1024
HERMES_WAIT_FOR_INIT = 10.0


def _hdr(head: bytes, name: bytes):
    for l in head[:-4].split(b"\r\n")[1:]:
        if b":" in l and l.split(b":", 1)[0].strip().lower() == name:
            return l.split(b":", 1)[1].strip()
    return None


def _add_hdr(head: bytes, line: bytes) -> bytes:
    return head[:-2] + line + b"\r\n\r\n"


def _remember_session(sid: bytes):
    if sid in HERMES_SESSIONS:
        HERMES_SESSIONS.remove(sid)
    HERMES_SESSIONS.append(sid)
    del HERMES_SESSIONS[:-HERMES_MAX_SESSIONS]


async def _read_body(reader, head: bytes):
    te = (_hdr(head, b"transfer-encoding") or b"").lower()
    if b"chunked" in te:
        body = b""
        while True:
            size_line = await reader.readuntil(b"\r\n")
            size = int(size_line.split(b";", 1)[0].strip(), 16)
            body += size_line
            if size == 0:
                while True:
                    l = await reader.readuntil(b"\r\n")
                    body += l
                    if l == b"\r\n":
                        return body, True
            body += await reader.readexactly(size + 2)
            if len(body) > HERMES_MAX_BODY:
                raise ValueError("body too large")
    cl = _hdr(head, b"content-length")
    n = int(cl) if cl else 0
    if n > HERMES_MAX_BODY:
        raise ValueError("body too large")
    return (await reader.readexactly(n) if n else b""), False


def _decode_chunked(body: bytes) -> bytes:
    out = b""
    i = 0
    while True:
        j = body.index(b"\r\n", i)
        size = int(body[i:j].split(b";", 1)[0].strip(), 16)
        i = j + 2
        if size == 0:
            return out
        out += body[i:i + size]
        i += size + 2


def _is_initialize(body: bytes, chunked: bool) -> bool:
    try:
        raw = _decode_chunked(body) if chunked else body
        j = json.loads(raw or b"null")
    except Exception:
        return False
    msgs = j if isinstance(j, list) else [j]
    return any(isinstance(m, dict) and m.get("method") == "initialize" for m in msgs)


async def _read_response(ur):
    rhead = await ur.readuntil(b"\r\n\r\n")
    te = (_hdr(rhead, b"transfer-encoding") or b"").lower()
    cl = _hdr(rhead, b"content-length")
    if b"chunked" in te:
        body, _ = await _read_body(ur, rhead)
    elif cl is not None:
        body = await ur.readexactly(int(cl))
    else:
        body = await ur.read()
    return rhead, body


def _status_of(rhead: bytes) -> bytes:
    return rhead.split(b"\r\n", 1)[0].split(b" ")[1] if b" " in rhead else b"?"

CONNECT_TIMEOUT = 20
# After the box resumes from a pause, tailscaled holds dead DERP/control
# connections for ~45-60s and SOCKS connects fail. Retry within this window,
# nudging tailscaled with `debug rebind` (rate-limited) so it reconnects sooner.
RETRY_WINDOW = float(os.environ.get("MAC_FWD_RETRY_WINDOW", "60"))
ATTEMPT_TIMEOUT = 8
REBIND_MIN_INTERVAL = 15
TS_CLI = ["/home/box/.local/bin/tailscale", "--socket=/home/box/.local/share/tailscale/tailscaled.sock"]
_last_rebind = 0.0
HOP = {b"connection", b"keep-alive", b"proxy-connection", b"proxy-authorization", b"te", b"upgrade"}

SSL_CTX = ssl.create_default_context()  # verifies certs + hostname
SSL_CTX.set_alpn_protocols(["http/1.1"])


def log(msg):
    print(f"{time.strftime('%Y-%m-%dT%H:%M:%S%z')} {msg}", flush=True)


async def read_head(reader):
    data = await reader.readuntil(b"\r\n\r\n")
    if len(data) > MAX_HEAD:
        raise ValueError("head too large")
    return data


def rewrite_request_head(head: bytes, hermes: bool = False) -> tuple[bytes, bytes, bytes]:
    lines = head[:-4].split(b"\r\n")
    method, target, version = lines[0].split(b" ", 2)
    if target.startswith(b"http://") or target.startswith(b"https://"):
        # absolute-form -> origin-form
        rest = target.split(b"://", 1)[1]
        target = b"/" + rest.split(b"/", 1)[1] if b"/" in rest else b"/"
    out = [b" ".join((method, target, b"HTTP/1.1"))]
    conn_tokens = set()
    for l in lines[1:]:
        if b":" in l and l.split(b":", 1)[0].strip().lower() == b"connection":
            conn_tokens |= {t.strip().lower() for t in l.split(b":", 1)[1].split(b",")}
    for l in lines[1:]:
        if not l or b":" not in l:
            continue
        name = l.split(b":", 1)[0].strip().lower()
        if name in HOP or name == b"host" or name in conn_tokens:
            continue
        out.append(l)
    if hermes:
        target = hermes_target(target)
        out[0] = b" ".join((method, target, b"HTTP/1.1"))
        out.insert(1, b"Host: " + HERMES_HOST.encode() + b":%d" % HERMES_PORT)
        out.append(b"Connection: close")
        return b"\r\n".join(out) + b"\r\n\r\n", method, target
    hostval = UP_HOST.encode() + (b"" if UP_PORT == 443 else b":%d" % UP_PORT)
    out.insert(1, b"Host: " + hostval)
    out.append(b"Connection: close")
    return b"\r\n".join(out) + b"\r\n\r\n", method, target


def rewrite_response_head(head: bytes) -> bytes:
    lines = head[:-4].split(b"\r\n")
    out = [lines[0]]
    for l in lines[1:]:
        if b":" in l and l.split(b":", 1)[0].strip().lower() in (b"connection", b"keep-alive"):
            continue
        out.append(l)
    out.append(b"Connection: close")
    return b"\r\n".join(out) + b"\r\n\r\n"


async def socks5_tls_connect(timeout=CONNECT_TIMEOUT):
    CONNECT_TIMEOUT = timeout
    r, w = await asyncio.wait_for(asyncio.open_connection(SOCKS_HOST, SOCKS_PORT), CONNECT_TIMEOUT)
    try:
        w.write(b"\x05\x01\x00")
        await w.drain()
        resp = await asyncio.wait_for(r.readexactly(2), CONNECT_TIMEOUT)
        if resp != b"\x05\x00":
            raise ConnectionError(f"socks5 auth negotiation failed: {resp!r}")
        hb = UP_HOST.encode()
        w.write(b"\x05\x01\x00\x03" + bytes([len(hb)]) + hb + struct.pack(">H", UP_PORT))
        await w.drain()
        hdr = await asyncio.wait_for(r.readexactly(4), CONNECT_TIMEOUT)
        if hdr[1] != 0:
            raise ConnectionError(f"socks5 connect failed, rep={hdr[1]}")
        atyp = hdr[3]
        if atyp == 1:
            await r.readexactly(4 + 2)
        elif atyp == 4:
            await r.readexactly(16 + 2)
        elif atyp == 3:
            n = (await r.readexactly(1))[0]
            await r.readexactly(n + 2)
        await asyncio.wait_for(w.start_tls(SSL_CTX, server_hostname=UP_HOST), CONNECT_TIMEOUT)
        return r, w
    except BaseException:
        w.close()
        raise


async def ts_rebind():
    global _last_rebind
    now = time.monotonic()
    if now - _last_rebind < REBIND_MIN_INTERVAL:
        return
    _last_rebind = now
    try:
        p = await asyncio.create_subprocess_exec(*TS_CLI, "debug", "rebind",
                                                 stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
        await asyncio.wait_for(p.wait(), 10)
        log(f"tailscale debug rebind -> rc={p.returncode}")
    except Exception as e:
        log(f"tailscale debug rebind failed: {type(e).__name__}: {e}")


async def connect_with_retry():
    deadline = time.monotonic() + RETRY_WINDOW
    attempt = 0
    while True:
        attempt += 1
        left = deadline - time.monotonic()
        try:
            rw = await socks5_tls_connect(max(2.0, min(ATTEMPT_TIMEOUT, left)))
            if attempt > 1:
                log(f"upstream connect ok after {attempt} attempts")
            return rw
        except ssl.SSLCertVerificationError:
            raise
        except Exception as e:
            left = deadline - time.monotonic()
            log(f"upstream connect error (attempt {attempt}, {left:.0f}s left): {type(e).__name__}: {e}")
            if left <= 1:
                raise
            await ts_rebind()
            await asyncio.sleep(min(3.0, max(0.0, deadline - time.monotonic() - 1)))


async def pipe(src, dst):
    try:
        while True:
            chunk = await src.read(65536)
            if not chunk:
                break
            dst.write(chunk)
            await dst.drain()
    except (ConnectionError, asyncio.IncompleteReadError, ssl.SSLError, OSError):
        pass
    finally:
        try:
            if dst.can_write_eof():
                dst.write_eof()
        except Exception:
            pass


async def simple_response(w, status, body):
    w.write(b"HTTP/1.1 %s\r\nContent-Type: text/plain\r\nContent-Length: %d\r\nConnection: close\r\n\r\n%s"
            % (status, len(body), body))
    try:
        await w.drain()
    except Exception:
        pass


async def _hermes_exchange(h, body):
    ur, uw = await asyncio.wait_for(asyncio.open_connection(HERMES_HOST, HERMES_PORT), CONNECT_TIMEOUT)
    try:
        uw.write(h + body)
        await uw.drain()
        return await asyncio.wait_for(_read_response(ur), 300)
    finally:
        uw.close()


async def handle_hermes(cr, cw, head, new_head, method, set_status):
    """Hermes path with session repair."""
    global HERMES_INIT_INFLIGHT
    body, chunked = await asyncio.wait_for(_read_body(cr, head), 60)
    is_post = method == b"POST"
    has_sid = _hdr(head, b"mcp-session-id") is not None
    is_init = is_post and _is_initialize(body, chunked)
    inject = is_post and not has_sid and not is_init
    if is_init:
        HERMES_INIT_INFLIGHT += 1
    try:
        if is_init or inject:
            candidates = [None]
            if inject:
                deadline = time.monotonic() + HERMES_WAIT_FOR_INIT
                while not HERMES_SESSIONS and HERMES_INIT_INFLIGHT > 0 and time.monotonic() < deadline:
                    await asyncio.sleep(0.02)
                candidates = list(reversed(HERMES_SESSIONS)) or [None]
            tries = candidates[:3]
            for idx, sid in enumerate(tries):
                h = new_head if sid is None else _add_hdr(new_head, b"Mcp-Session-Id: " + sid)
                try:
                    rhead, rbody = await _hermes_exchange(h, body)
                except Exception as e:
                    log(f"hermes upstream error: {type(e).__name__}: {e}")
                    await simple_response(cw, b"502 Bad Gateway", f"forwarder upstream error: {type(e).__name__}\n".encode())
                    set_status(b"502(local)")
                    return
                status = _status_of(rhead)
                if is_init and status == b"200":
                    rs = _hdr(rhead, b"mcp-session-id")
                    if rs:
                        _remember_session(rs)
                if inject and sid is not None and status == b"404" and idx < len(tries) - 1:
                    if sid in HERMES_SESSIONS:
                        HERMES_SESSIONS.remove(sid)
                    continue
                set_status(status + (b" sid-injected" if (inject and sid is not None) else b""))
                cw.write(rewrite_response_head(rhead))
                cw.write(rbody)
                await cw.drain()
                return
            return
        # GET / DELETE etc.: stream as before
        uw = None
        try:
            try:
                ur, uw = await asyncio.wait_for(asyncio.open_connection(HERMES_HOST, HERMES_PORT), CONNECT_TIMEOUT)
            except Exception as e:
                log(f"upstream connect gave up: {type(e).__name__}: {e}")
                await simple_response(cw, b"502 Bad Gateway", f"forwarder upstream error: {type(e).__name__}\n".encode())
                set_status(b"502(local)")
                return
            uw.write(new_head + body)
            await uw.drain()
            up_task = asyncio.create_task(pipe(cr, uw))
            try:
                rhead = await ur.readuntil(b"\r\n\r\n")
            except (asyncio.IncompleteReadError, asyncio.LimitOverrunError):
                up_task.cancel()
                await simple_response(cw, b"502 Bad Gateway", b"forwarder: bad upstream response\n")
                set_status(b"502(local)")
                return
            set_status(_status_of(rhead))
            cw.write(rewrite_response_head(rhead))
            await cw.drain()
            await pipe(ur, cw)
            up_task.cancel()
        finally:
            if uw is not None:
                uw.close()
    finally:
        if is_init:
            HERMES_INIT_INFLIGHT -= 1


# --- Beeper routes (added 2026-12-24) ---------------------------------------------
# /beeper-ro[/mcp] and /beeper-rw[/mcp] proxy to the box-local Beeper Server
# (127.0.0.1:23374/v0/mcp) so Grok Bot can reach Beeper through
# `npx -y mcp-remote@latest http://127.0.0.1:18800/beeper-{ro,rw}/mcp --transport http-only --allow-http`,
# the same runner the working box connectors use. The bearer token is read from
# ~/.beeper/targets/server.json (reloaded when the file mtime changes) and injected
# as Authorization; it is never logged. The read-only route hides the WRITE tools
# (same 15 names as beeper-mcp-bridge) from tools/list and blocks tools/call for them.
# Beeper Server is stateless here (no Mcp-Session-Id issued or required), so no
# session repair is needed. Responses are buffered (Beeper answers are finite;
# GET/DELETE return 405) and re-sent with Content-Length.
BEEPER_HOST = "127.0.0.1"
BEEPER_PORT = int(os.environ.get("BEEPER_MCP_PORT", "23374"))
BEEPER_TOKEN_PATH = os.path.expanduser("~/.beeper/targets/server.json")
BEEPER_WRITE = {"send_message", "edit_message", "delete_message", "upload_file", "archive_chat",
                "set_chat_reminder", "clear_chat_reminder", "create_chat", "start_chat", "focus_app",
                "add_reaction", "remove_reaction", "react", "mark_read", "mark_unread"}
_BEEPER_TOK = {"mtime": None, "tok": None}


def beeper_route(target: bytes):
    p = target.split(b"?", 1)[0]
    for pre, ro in ((b"/beeper-ro", True), (b"/beeper-rw", False)):
        if p == pre or p == pre + b"/" or p.startswith(pre + b"/"):
            return ro
    return None


def beeper_token():
    st = os.stat(BEEPER_TOKEN_PATH)
    key = (st.st_mtime_ns, st.st_size, st.st_ino)
    if _BEEPER_TOK["tok"] is None or _BEEPER_TOK["mtime"] != key:
        with open(BEEPER_TOKEN_PATH) as f:
            tok = json.load(f)["auth"]["accessToken"]
        _BEEPER_TOK["tok"] = tok
        _BEEPER_TOK["mtime"] = key
    return _BEEPER_TOK["tok"]


def _beeper_request_head(head: bytes, method: bytes, body_len: int, chunked: bool) -> bytes:
    lines = head[:-4].split(b"\r\n")
    out = [b" ".join((method, b"/v0/mcp", b"HTTP/1.1")),
           b"Host: " + BEEPER_HOST.encode() + b":%d" % BEEPER_PORT]
    drop = HOP | {b"host", b"authorization", b"content-length", b"accept-encoding"}
    if chunked:
        drop = drop | {b"transfer-encoding"}
    conn_tokens = set()
    for l in lines[1:]:
        if b":" in l and l.split(b":", 1)[0].strip().lower() == b"connection":
            conn_tokens |= {t.strip().lower() for t in l.split(b":", 1)[1].split(b",")}
    for l in lines[1:]:
        if not l or b":" not in l:
            continue
        name = l.split(b":", 1)[0].strip().lower()
        if name in drop or name in conn_tokens:
            continue
        out.append(l)
    out.append(b"Authorization: Bearer " + beeper_token().encode())
    out.append(b"Content-Length: %d" % body_len)
    out.append(b"Connection: close")
    return b"\r\n".join(out) + b"\r\n\r\n"


def _json_response(status: bytes, obj) -> tuple[bytes, bytes]:
    body = json.dumps(obj).encode()
    head = (b"HTTP/1.1 " + status + b"\r\nContent-Type: application/json\r\nContent-Length: %d\r\n"
            b"Connection: close\r\n\r\n" % len(body))
    return head, body


def _filter_tools_obj(obj):
    changed = False
    msgs = obj if isinstance(obj, list) else [obj]
    for m in msgs:
        if isinstance(m, dict) and isinstance(m.get("result"), dict) and isinstance(m["result"].get("tools"), list):
            tools = m["result"]["tools"]
            kept = [t for t in tools if not (isinstance(t, dict) and t.get("name") in BEEPER_WRITE)]
            if len(kept) != len(tools):
                m["result"]["tools"] = kept
                changed = True
    return obj, changed


def _filter_tools_response(ctype: bytes, body: bytes) -> bytes:
    if not body.strip():
        return body
    try:
        if b"text/event-stream" in ctype.lower():
            out = []
            for line in body.split(b"\n"):
                stripped = line.rstrip(b"\r")
                if stripped.startswith(b"data:"):
                    try:
                        j = json.loads(stripped[5:].strip() or b"null")
                        j, changed = _filter_tools_obj(j)
                        if changed:
                            eol = b"\r" if line.endswith(b"\r") else b""
                            line = b"data: " + json.dumps(j).encode() + eol
                    except Exception:
                        pass
                out.append(line)
            return b"\n".join(out)
        j = json.loads(body)
        j, changed = _filter_tools_obj(j)
        return json.dumps(j).encode() if changed else body
    except Exception:
        return body


def _rebuild_response_head(rhead: bytes, body_len: int) -> bytes:
    lines = rhead[:-4].split(b"\r\n")
    out = [lines[0]]
    for l in lines[1:]:
        if b":" in l and l.split(b":", 1)[0].strip().lower() in (b"connection", b"keep-alive", b"content-length", b"transfer-encoding"):
            continue
        out.append(l)
    out.append(b"Content-Length: %d" % body_len)
    out.append(b"Connection: close")
    return b"\r\n".join(out) + b"\r\n\r\n"


async def handle_beeper(cr, cw, head, method, readonly, set_status):
    body, chunked = await asyncio.wait_for(_read_body(cr, head), 60)
    raw = _decode_chunked(body) if chunked else body
    if method == b"POST" and readonly:
        try:
            j = json.loads(raw or b"null")
        except Exception:
            j = None
        msgs = j if isinstance(j, list) else [j]
        blocked = [m for m in msgs if isinstance(m, dict) and m.get("method") == "tools/call"
                   and isinstance(m.get("params"), dict) and m["params"].get("name") in BEEPER_WRITE]
        if blocked:
            errs = [{"jsonrpc": "2.0", "id": m.get("id"),
                     "error": {"code": -32601, "message": "blocked: bridge is read-only"}}
                    for m in blocked if "id" in m]
            if not errs:
                rhead, rbody = b"HTTP/1.1 202 Accepted\r\nContent-Length: 0\r\n\r\n", b""
            else:
                rhead, rbody = _json_response(b"200 OK", errs if isinstance(j, list) else errs[0])
            set_status(b"200(ro-blocked)" if errs else b"202(ro-blocked)")
            cw.write(rhead)
            cw.write(rbody)
            await cw.drain()
            return
    try:
        h = _beeper_request_head(head, method, len(raw), chunked)
    except Exception as e:
        log(f"beeper token unavailable: {type(e).__name__}")
        await simple_response(cw, b"502 Bad Gateway", b"forwarder: beeper token unavailable\n")
        set_status(b"502(local)")
        return
    uw = None
    try:
        try:
            ur, uw = await asyncio.wait_for(asyncio.open_connection(BEEPER_HOST, BEEPER_PORT), CONNECT_TIMEOUT)
            uw.write(h + raw)
            await uw.drain()
            rhead, rbody = await asyncio.wait_for(_read_response(ur), 300)
        except Exception as e:
            log(f"beeper upstream error: {type(e).__name__}")
            await simple_response(cw, b"502 Bad Gateway", f"forwarder upstream error: {type(e).__name__}\n".encode())
            set_status(b"502(local)")
            return
        if readonly and method == b"POST":
            rbody = _filter_tools_response(_hdr(rhead, b"content-type") or b"", rbody)
        set_status(_status_of(rhead))
        cw.write(_rebuild_response_head(rhead, len(rbody)))
        cw.write(rbody)
        await cw.drain()
    finally:
        if uw is not None:
            uw.close()


async def handle(cr, cw):
    uw = None
    t0 = time.monotonic()
    method = target = b"?"
    status = b"?"
    def set_status(v):
        nonlocal status
        status = v
    try:
        try:
            head = await asyncio.wait_for(read_head(cr), 60)
        except (asyncio.IncompleteReadError, asyncio.TimeoutError, asyncio.LimitOverrunError, ValueError):
            return
        # peek at the request target to choose the upstream
        try:
            _t = head[:-4].split(b"\r\n")[0].split(b" ", 2)[1]
            if _t.startswith(b"http://") or _t.startswith(b"https://"):
                _rest = _t.split(b"://", 1)[1]
                _t = b"/" + _rest.split(b"/", 1)[1] if b"/" in _rest else b"/"
        except Exception:
            _t = b"?"
        hermes = is_hermes(_t)
        new_head, method, target = rewrite_request_head(head, hermes)
        if target == b"/__fwd_health":
            await simple_response(cw, b"200 OK", b"ok\n")
            set_status(b"200(local)")
            return
        if hermes:
            await handle_hermes(cr, cw, head, new_head, method, set_status)
            return
        beeper_ro = beeper_route(_t)
        if beeper_ro is not None:
            await handle_beeper(cr, cw, head, method, beeper_ro, set_status)
            return
        try:
            ur, uw = await connect_with_retry()
        except Exception as e:
            log(f"upstream connect gave up: {type(e).__name__}: {e}")
            await simple_response(cw, b"502 Bad Gateway", f"forwarder upstream error: {type(e).__name__}\n".encode())
            set_status(b"502(local)")
            return
        uw.write(new_head)
        await uw.drain()
        up_task = asyncio.create_task(pipe(cr, uw))  # request body (any framing) streamed as-is
        try:
            rhead = await ur.readuntil(b"\r\n\r\n")
        except (asyncio.IncompleteReadError, asyncio.LimitOverrunError) as e:
            up_task.cancel()
            await simple_response(cw, b"502 Bad Gateway", b"forwarder: bad upstream response\n")
            set_status(b"502(local)")
            return
        set_status(_status_of(rhead))
        cw.write(rewrite_response_head(rhead))
        await cw.drain()
        await pipe(ur, cw)  # streams until upstream closes (Connection: close)
        up_task.cancel()
    except Exception as e:
        log(f"handler error: {type(e).__name__}: {e}")
    finally:
        for w in (uw, cw):
            if w is not None:
                try:
                    w.close()
                except Exception:
                    pass
        # path only (no query string), never headers
        path = target.split(b"?", 1)[0].decode("latin-1", "replace")
        log(f"{method.decode('latin-1','replace')} {path} -> {status.decode('latin-1','replace')} {time.monotonic()-t0:.2f}s")


async def main():
    srv = await asyncio.start_server(handle, LISTEN_HOST, LISTEN_PORT, limit=MAX_HEAD, reuse_address=True)
    log(f"listening on {LISTEN_HOST}:{LISTEN_PORT} -> https://{UP_HOST}:{UP_PORT} via socks5 {SOCKS_HOST}:{SOCKS_PORT}")
    async with srv:
        await srv.serve_forever()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        sys.exit(0)
