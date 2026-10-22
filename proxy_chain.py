#!/usr/bin/env python3
"""HTTP proxy chain: local(18888) -> ladder(15732) -> residential proxy -> target"""

import socket
import threading
import base64
import time

LOCAL_PORT = 18888
LADDER_HOST = '127.0.0.1'
LADDER_PORT = 15732
PROXY_HOST = '204.0.30.237'
PROXY_PORT = 44001
PROXY_AUTH = 'bkxMNmFkNmMyZWUxZGI0ZTp0ZmpGaVB2Nm1LZVZ4MVJ1NWI='

HANDSHAKE_TIMEOUT = 10   # timeout for each CONNECT handshake
RETRIES = 5              # attempts to build the full chain before giving up
RETRY_DELAY = 0.3        # doubled after each failed attempt


def log(msg):
    print(f'[{time.strftime("%Y-%m-%d %H:%M:%S")}] {msg}', flush=True)


def enable_keepalive(sock):
    """TCP keepalive so dead peers are detected without killing idle streams"""
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
    sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    if hasattr(socket, 'TCP_KEEPALIVE'):  # macOS: idle seconds before probing
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_KEEPALIVE, 30)


def recv_headers(sock):
    """Read until the end of an HTTP response header block"""
    data = b''
    while b'\r\n\r\n' not in data:
        chunk = sock.recv(4096)
        if not chunk:
            break
        data += chunk
        if len(data) > 65536:
            break
    return data


def status_line(resp):
    return resp.split(b'\r\n', 1)[0].decode(errors='replace').strip()


def is_200(resp):
    parts = status_line(resp).split()
    return len(parts) >= 2 and parts[1] == '200'


def build_tunnel():
    """Build tunnel through ladder to residential proxy"""
    ladder = socket.create_connection((LADDER_HOST, LADDER_PORT), HANDSHAKE_TIMEOUT)
    try:
        ladder.settimeout(HANDSHAKE_TIMEOUT)
        ladder.sendall(f'CONNECT {PROXY_HOST}:{PROXY_PORT} HTTP/1.1\r\n'
                       f'Host: {PROXY_HOST}:{PROXY_PORT}\r\n\r\n'.encode())
        resp = recv_headers(ladder)
        if not is_200(resp):
            raise ConnectionError(f'hop1 ladder->proxy: {status_line(resp) or "no response"}')
        return ladder
    except Exception:
        ladder.close()
        raise


def build_chain(target_host, target_port):
    """Full chain to target, retried on transient upstream failures"""
    last_err = None
    for attempt in range(1, RETRIES + 1):
        tunnel = None
        try:
            tunnel = build_tunnel()
            tunnel.sendall(f'CONNECT {target_host}:{target_port} HTTP/1.1\r\n'
                           f'Host: {target_host}:{target_port}\r\n'
                           f'Proxy-Authorization: Basic {PROXY_AUTH}\r\n\r\n'.encode())
            resp = recv_headers(tunnel)
            if not is_200(resp):
                raise ConnectionError(f'hop2 proxy->target: {status_line(resp) or "no response"}')
            tunnel.settimeout(None)
            enable_keepalive(tunnel)
            if attempt > 1:
                log(f'{target_host}:{target_port} ok on attempt {attempt}')
            return tunnel
        except Exception as e:
            last_err = e
            if tunnel:
                tunnel.close()
            log(f'{target_host}:{target_port} attempt {attempt}/{RETRIES} failed: {e}')
            if attempt < RETRIES:
                time.sleep(RETRY_DELAY * 2 ** (attempt - 1))
    raise ConnectionError(last_err)


def pipe(src, dst):
    """One direction of forwarding; on EOF half-close so the other direction can finish"""
    try:
        while True:
            data = src.recv(65536)
            if not data:
                break
            dst.sendall(data)
    except OSError:
        pass
    try:
        dst.shutdown(socket.SHUT_WR)
    except OSError:
        pass


def relay(client, tunnel):
    """Forward both directions; close sockets only after both are done"""
    t = threading.Thread(target=pipe, args=(tunnel, client), daemon=True)
    t.start()
    pipe(client, tunnel)
    t.join()
    for s in (client, tunnel):
        try:
            s.close()
        except OSError:
            pass


def handle_connect(client, target_host, target_port):
    """Handle HTTPS CONNECT requests"""
    try:
        tunnel = build_chain(target_host, target_port)
    except Exception:
        try:
            client.sendall(b'HTTP/1.1 502 Bad Gateway\r\n\r\n')
        except OSError:
            pass
        client.close()
        return
    try:
        client.sendall(b'HTTP/1.1 200 Connection Established\r\n\r\n')
    except OSError:
        client.close()
        tunnel.close()
        return
    relay(client, tunnel)


def handle_http(client, request_data):
    """Handle plain HTTP requests"""
    try:
        tunnel = build_tunnel()
        tunnel.settimeout(None)
        enable_keepalive(tunnel)
    except Exception as e:
        log(f'http request failed: {e}')
        try:
            client.sendall(b'HTTP/1.1 502 Bad Gateway\r\n\r\n')
        except OSError:
            pass
        client.close()
        return

    # Insert Proxy-Authorization header before the empty line
    parts = request_data.split(b'\r\n\r\n', 1)
    headers = parts[0]
    body = parts[1] if len(parts) > 1 else b''
    auth_line = f'Proxy-Authorization: Basic {PROXY_AUTH}'.encode()
    try:
        tunnel.sendall(headers + b'\r\n' + auth_line + b'\r\n\r\n' + body)
    except OSError:
        client.close()
        tunnel.close()
        return
    relay(client, tunnel)


def handle_client(client):
    """Read the first request off a new client and dispatch it"""
    try:
        client.settimeout(HANDSHAKE_TIMEOUT)
        data = client.recv(65536)
        client.settimeout(None)
        enable_keepalive(client)
    except OSError:
        client.close()
        return
    if not data:
        client.close()
        return

    first_line = data.split(b'\r\n', 1)[0].decode(errors='replace').strip()
    if first_line.startswith('CONNECT'):
        parts = first_line.split()
        if len(parts) < 2 or ':' not in parts[1]:
            client.close()
            return
        host, port = parts[1].rsplit(':', 1)
        handle_connect(client, host, int(port))
    else:
        handle_http(client, data)


def main():
    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    server.bind(('127.0.0.1', LOCAL_PORT))
    server.listen(200)
    log(f'[ProxyChain] Listening on 127.0.0.1:{LOCAL_PORT}')
    log(f'[ProxyChain] Chain: client -> {LADDER_HOST}:{LADDER_PORT} -> {PROXY_HOST}:{PROXY_PORT} -> target')

    while True:
        try:
            client, _ = server.accept()
            threading.Thread(target=handle_client, args=(client,), daemon=True).start()
        except Exception as e:
            log(f'[ProxyChain] Accept error: {e}')


if __name__ == '__main__':
    main()
