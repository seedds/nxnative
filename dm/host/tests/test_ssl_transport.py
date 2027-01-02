#!/usr/bin/env python3
"""Test local nn::ssl setup in offline and LAN modes and TLS 1.2 transport on loopback.

The keys live in a private temporary folder and are deleted after the run; nothing reaches the keychain or the system trust settings.
"""
import argparse
import contextlib
import os
from pathlib import Path
import socket
import ssl
import subprocess
import tempfile
import threading
import time


def command(args, folder):
    subprocess.run(args, cwd=folder, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("executable", type=Path)
    args = parser.parse_args()
    executable = args.executable.resolve()
    with tempfile.TemporaryDirectory(prefix="t_ssl-") as folder:
        root = Path(folder)
        os.chmod(root, 0o700)
        command(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", "ca.key", "-out", "ca.pem", "-days", "1", "-subj", "/CN=nxnative ephemeral TLS test CA"], folder)
        command(["openssl", "req", "-new", "-newkey", "rsa:2048", "-nodes", "-keyout", "server.key", "-out", "server.csr", "-subj", "/CN=localhost"], folder)
        (root / "extensions.cnf").write_text("subjectAltName=DNS:localhost,IP:127.0.0.1\nbasicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature,keyEncipherment\nextendedKeyUsage=serverAuth\n")
        command(["openssl", "x509", "-req", "-in", "server.csr", "-CA", "ca.pem", "-CAkey", "ca.key", "-CAcreateserial", "-out", "server.pem", "-days", "1", "-extfile", "extensions.cnf"], folder)
        for key in root.glob("*.key"):
            key.chmod(0o600)
        command(["openssl", "pkcs12", "-export", "-in", "server.pem", "-inkey", "server.key", "-out", "client.p12", "-passout", "pass:nxnative-test"], folder)
        for mode in ("offline", "lan"):
            result = subprocess.run([str(executable), str(root / "ca.pem"), mode, str(root / "client.p12")], timeout=15)
            if result.returncode:
                return result.returncode
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        tls.minimum_version = tls.maximum_version = ssl.TLSVersion.TLSv1_2
        tls.set_alpn_protocols(["http/1.1", "h2"])
        tls.load_cert_chain(root / "server.pem", root / "server.key")
        names = []
        resumed = []
        clean_closes = []
        lock = threading.Lock()

        def on_sni(connection, name, context):
            with lock:
                names.append(name)

        tls.set_servername_callback(on_sni)
        server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        server.bind(("127.0.0.1", 0))
        server.listen(16)
        server.settimeout(0.1)
        stop = threading.Event()
        workers = []

        def serve(connection):
            with contextlib.suppress(ssl.SSLError, OSError, TimeoutError):
                connection.settimeout(3)
                time.sleep(0.025)  # Make the client's nonblocking handshake take a real readiness path.
                with tls.wrap_socket(connection, server_side=True) as stream:
                    with lock:
                        resumed.append(bool(stream.session_reused))
                    time.sleep(0.12)
                    stream.sendall(b"HELLO")
                    message = stream.recv(4)
                    if message == b"ECHO":
                        stream.sendall(b"AB")
                        time.sleep(0.01)
                        stream.sendall(b"CD")
                        stream.unwrap()  # Send a real close_notify; the client must report orderly TLS EOF.
                    elif message == b"CLOS":
                        # Verify the client sends a clean TLS close_notify before closing TCP on Connection::Destroy.
                        tail = stream.recv(1)
                        if tail == b"":
                            with lock:
                                clean_closes.append(True)
                    elif message == b"HALF":
                        stream.unwrap()  # Send close_notify while keeping TCP open briefly so Poll must see TLS EOF without waiting for TCP FIN.
                        time.sleep(0.15)
                    elif message == b"WAIT":
                        time.sleep(1)
                    elif message == b"ABRT":
                        raw = stream.detach()  # Intentionally omit close_notify to test authenticated-stream truncation.
                        os.close(raw)
                    elif message == b"BULK":
                        time.sleep(0.15)
                        size = 2 * 1024 * 1024
                        received = bytearray()
                        while len(received) < size:
                            part = stream.recv(min(65536, size - len(received)))
                            if not part:
                                break
                            received.extend(part)
                        expected = (bytes(range(251)) * ((size + 250) // 251))[:size]
                        stream.sendall(b"GOOD" if received == expected else b"FAIL")
            connection.close()

        def accept():
            while not stop.is_set():
                try:
                    connection, _ = server.accept()
                except socket.timeout:
                    continue
                except OSError:
                    break
                thread = threading.Thread(target=serve, args=(connection,), daemon=True)
                workers.append(thread)
                thread.start()

        listener = threading.Thread(target=accept, daemon=True)
        listener.start()
        try:
            result = subprocess.run([str(executable), str(root / "ca.pem"), str(server.getsockname()[1])], timeout=45)
            if result.returncode:
                return result.returncode
            # Give CLOS worker a brief moment to record orderly client close_notify
            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline:
                with lock:
                    if clean_closes:
                        break
                time.sleep(0.01)
            with lock:
                if "localhost" not in names:
                    raise AssertionError("server never received the expected SNI")
                if "127.0.0.1" in names:
                    raise AssertionError("IP literal must not be sent in SNI (RFC 6066)")
                if not clean_closes:
                    raise AssertionError("server never received client TLS close_notify on Connection::Destroy")
                if not any(resumed):
                    raise AssertionError("server never observed a resumed TLS session")
            print("test TLS server: saw SNI localhost, no IP SNI, client close_notify, and session resumption")
            return 0
        finally:
            stop.set()
            server.close()
            listener.join(1)
            for worker in workers:
                worker.join(0.2)


if __name__ == "__main__":
    raise SystemExit(main())
