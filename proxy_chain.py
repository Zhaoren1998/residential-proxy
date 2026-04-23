#!/usr/bin/env python3
"""HTTP proxy chain: local -> ladder(6738) -> residential proxy(204.0.30.217:44001) -> target"""

import socket
import threading
import base64

LOCAL_PORT = 18888
LADDER_HOST = '127.0.0.1'
LADDER_PORT = 6738
PROXY_HOST = '207.168.116.104'
PROXY_PORT = 2333
PROXY_AUTH = base64.b64encode(b'kgv57arca80:ETgAb1v').decode()


def pipe(src, dst):
    """Bidirectional data forwarding"""
    try:
        while True:
            data = src.recv(32768)
            if not data:
                break
            dst.sendall(data)
    except Exception:
        pass
    finally:
        try:
            src.close()
        except:
            pass


def build_tunnel():
    """Build tunnel through ladder to residential proxy"""
    ladder = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    ladder.settimeout(10)
    ladder.connect((LADDER_HOST, LADDER_PORT))

    # CONNECT to residential proxy through ladder
    ladder.send(f'CONNECT {PROXY_HOST}:{PROXY_PORT} HTTP/1.1\r\n'
                f'Host: {PROXY_HOST}:{PROXY_PORT}\r\n\r\n'.encode())
    resp = ladder.recv(1024).decode()
    if '200' not in resp:
        ladder.close()
        raise ConnectionError(f"Failed to connect to residential proxy: {resp.strip()}")

    ladder.settimeout(None)
    return ladder


def handle_connect(client, target_host, target_port):
    """Handle HTTPS CONNECT requests"""
    try:
        tunnel = build_tunnel()

        # Send CONNECT to target through residential proxy (with auth)
        tunnel.send(f'CONNECT {target_host}:{target_port} HTTP/1.1\r\n'
                    f'Host: {target_host}:{target_port}\r\n'
                    f'Proxy-Authorization: Basic {PROXY_AUTH}\r\n\r\n'.encode())
        resp = tunnel.recv(1024).decode()
        if '200' not in resp:
            client.send(b'HTTP/1.1 502 Bad Gateway\r\n\r\n')
            client.close()
            tunnel.close()
            return

        # Tell client tunnel is ready
        client.send(b'HTTP/1.1 200 Connection Established\r\n\r\n')

        # Forward data
        t1 = threading.Thread(target=pipe, args=(client, tunnel), daemon=True)
        t2 = threading.Thread(target=pipe, args=(tunnel, client), daemon=True)
        t1.start()
        t2.start()
    except Exception as e:
        try:
            client.send(b'HTTP/1.1 502 Bad Gateway\r\n\r\n')
            client.close()
        except:
            pass


def handle_http(client, request_data):
    """Handle plain HTTP requests"""
    try:
        tunnel = build_tunnel()

        # Insert Proxy-Authorization header before the empty line
        parts = request_data.split(b'\r\n\r\n', 1)
        headers = parts[0].decode()
        body = parts[1] if len(parts) > 1 else b''

        auth_line = f'Proxy-Authorization: Basic {PROXY_AUTH}\r\n'
        modified = headers + '\r\n' + auth_line + '\r\n'

        tunnel.send(modified.encode() + body)

        # Forward data
        t1 = threading.Thread(target=pipe, args=(client, tunnel), daemon=True)
        t2 = threading.Thread(target=pipe, args=(tunnel, client), daemon=True)
        t1.start()
        t2.start()
    except Exception:
        try:
            client.close()
        except:
            pass


def main():
    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    server.bind(('127.0.0.1', LOCAL_PORT))
    server.listen(200)
    print(f'[ProxyChain] Listening on 127.0.0.1:{LOCAL_PORT}')
    print(f'[ProxyChain] Chain: client -> {LADDER_HOST}:{LADDER_PORT} -> {PROXY_HOST}:{PROXY_PORT} -> target')

    while True:
        try:
            client, addr = server.accept()
            data = client.recv(65536)
            if not data:
                client.close()
                continue

            # Parse first line
            lines = data.split(b'\r\n')
            first_line = lines[0].decode().strip()

            if first_line.startswith('CONNECT'):
                parts = first_line.split()
                if len(parts) >= 2:
                    target = parts[1]
                    host, port = target.rsplit(':', 1)
                    threading.Thread(
                        target=handle_connect,
                        args=(client, host, int(port)),
                        daemon=True
                    ).start()
                else:
                    client.close()
            else:
                threading.Thread(
                    target=handle_http,
                    args=(client, data),
                    daemon=True
                ).start()
        except Exception as e:
            print(f'[ProxyChain] Accept error: {e}')


if __name__ == '__main__':
    main()
