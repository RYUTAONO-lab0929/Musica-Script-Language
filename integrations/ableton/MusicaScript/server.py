"""Non-blocking localhost socket server, polled from Live's main thread.

No threads: `poll()` accepts, reads, dispatches and writes whatever is ready right now and
returns at once. The surface calls it from Live's periodic `update_display` callback, so every
LOM access happens on the thread Live calls the script on [unverified: that this is Live's
main thread and how often it is called is not yet measured].
"""

import errno
import socket

from .protocol import MAX_REQUEST_BYTES, encode

MAX_CLIENTS = 4
MAX_REQUESTS_PER_POLL = 32  # bound the work done in one UI tick
RECV_CHUNK = 65536
MAX_PENDING_OUT = 4 * 1024 * 1024


class _Client:
    def __init__(self, sock):
        self.sock = sock
        self.inbuf = b""
        self.outbuf = b""
        self.eof = False  # the peer will send nothing more
        self.closing = False  # close once outbuf is flushed


class BridgeServer:
    def __init__(self, dispatcher, host="127.0.0.1", port=9201, log=None):
        if host != "127.0.0.1":
            raise ValueError("the bridge listens on 127.0.0.1 only")
        self.dispatcher = dispatcher
        self.host = host
        self.port = port
        self.log = log
        self.listener = None
        self.clients = []

    def start(self):
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            sock.bind((self.host, self.port))
            sock.listen(MAX_CLIENTS)
            sock.setblocking(False)
        except Exception:
            sock.close()
            raise
        self.listener = sock
        self.port = sock.getsockname()[1]
        return self.port

    def stop(self):
        for c in list(self.clients):
            self._close(c)
        if self.listener is not None:
            self.listener.close()
            self.listener = None

    def _close(self, client):
        try:
            client.sock.close()
        except OSError:
            pass
        if client in self.clients:
            self.clients.remove(client)

    def _accept(self):
        while True:
            try:
                sock, _ = self.listener.accept()
            except (BlockingIOError, InterruptedError):
                return
            except OSError as exc:
                if exc.errno in (errno.EAGAIN, errno.EWOULDBLOCK):
                    return
                raise
            if len(self.clients) >= MAX_CLIENTS:
                sock.close()
                continue
            sock.setblocking(False)
            self.clients.append(_Client(sock))

    def _read(self, client):
        while True:
            try:
                data = client.sock.recv(RECV_CHUNK)
            except (BlockingIOError, InterruptedError):
                return
            except OSError:
                client.closing = True
                client.outbuf = b""
                return
            if not data:
                client.eof = True
                return
            client.inbuf += data
            if len(client.inbuf) > MAX_REQUEST_BYTES + 1 and b"\n" not in client.inbuf:
                return  # oversized line: handled in _dispatch

    def _dispatch(self, client, budget):
        while budget > 0 and not client.closing:
            nl = client.inbuf.find(b"\n")
            if nl < 0:
                if len(client.inbuf) > MAX_REQUEST_BYTES:
                    # never buffer more than one maximal request; answer and close
                    line, client.inbuf = client.inbuf, b""
                    response, _ = self.dispatcher.handle_line(line)
                    client.outbuf += encode(response)
                    client.closing = True
                return budget
            line, client.inbuf = client.inbuf[:nl], client.inbuf[nl + 1 :]
            budget -= 1
            response, close = self.dispatcher.handle_line(line.rstrip(b"\r"))
            client.outbuf += encode(response)
            if close or len(client.outbuf) > MAX_PENDING_OUT:
                client.closing = True
                client.inbuf = b""
        return budget

    def _write(self, client):
        while client.outbuf:
            try:
                sent = client.sock.send(client.outbuf)
            except (BlockingIOError, InterruptedError):
                return
            except OSError:
                client.outbuf = b""
                client.closing = True
                return
            client.outbuf = client.outbuf[sent:]

    def poll(self):
        """Do the I/O and work that is ready now; never blocks."""
        if self.listener is None:
            return
        self._accept()
        budget = MAX_REQUESTS_PER_POLL
        for client in list(self.clients):
            if not (client.closing or client.eof):
                self._read(client)
            budget = self._dispatch(client, budget)
            if client.eof and b"\n" not in client.inbuf:
                client.closing = True
            self._write(client)
            if client.closing and not client.outbuf:
                self._close(client)
