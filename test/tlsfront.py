#!/usr/bin/env python3
"""TLS front for functional tests only. Answers PostgreSQL's SSLRequest with 'S', switches to TLS and relays to a plaintext
upstream (the core). It is not the production front; it only lets the probes exercise the verify-full path (connect by hostaddr,
check the certificate against the host name) against a core on the same machine.
With a DDL role prefix, a session whose startup user starts with that prefix gets the `_dleam.lane=ddl` startup parameter, as the
production front does on its TCP endpoint (the lane is chosen by role there); every other session is a data connection.
usage: tlsfront.py <listen_port> <upstream_port> <cert.pem> <key.pem> [ddl_role_prefix]"""
import socket, ssl, sys, threading, struct

lp, up, crt, key = int(sys.argv[1]), int(sys.argv[2]), sys.argv[3], sys.argv[4]
PREFIX = sys.argv[5].encode() if len(sys.argv) > 5 else b""
ADD = b"_dleam.lane\0ddl\0"
ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER); ctx.load_cert_chain(crt, key)

def rd(s, n):
    b = b""
    while len(b) < n:
        d = s.recv(n - len(b))
        if not d: raise OSError("closed")
        b += d
    return b

def pipe(a, b):
    try:
        while (d := a.recv(65536)): b.sendall(d)
    except OSError: pass
    for s in (a, b):
        try: s.shutdown(socket.SHUT_RDWR)
        except OSError: pass

def handle(c):
    try:
        hdr = c.recv(8)
        if len(hdr) < 8 or struct.unpack("!II", hdr) != (8, 80877103): c.close(); return   # not an SSLRequest
        c.sendall(b"S"); t = ctx.wrap_socket(c, server_side=True)
        u = socket.create_connection(("127.0.0.1", up))
        ln, = struct.unpack("!I", rd(t, 4)); body = rd(t, ln - 4)
        if PREFIX and struct.unpack("!I", body[:4])[0] == 196608:   # StartupMessage 3.0: key\0value\0 ... \0
            kv = body[4:-1].split(b"\0"); params = dict(zip(kv[0::2], kv[1::2]))
            if params.get(b"user", b"").startswith(PREFIX): body = body[:-1] + ADD + b"\0"
        u.sendall(struct.pack("!I", len(body) + 4) + body)
        threading.Thread(target=pipe, args=(t, u), daemon=True).start(); pipe(u, t)
    except Exception: c.close()

s = socket.socket(); s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1); s.bind(("127.0.0.1", lp)); s.listen(1024)
while True:
    c, _ = s.accept(); threading.Thread(target=handle, args=(c,), daemon=True).start()
