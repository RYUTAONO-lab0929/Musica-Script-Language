"""Non-blocking localhost socket server, polled from Live's main thread.

No threads: `poll()` accepts, reads, dispatches and writes whatever is ready right now and
returns at once. The surface calls it from Live's periodic `update_display` callback, so every
LOM access happens on the thread Live calls the script on [unverified: that this is Live's
main thread and how often it is called is not yet measured].
"""

import errno
import socket
import time

from .protocol import MAX_REQUEST_BYTES, encode

MAX_CLIENTS = 4
MAX_REQUESTS_PER_POLL = 32  # bound the work done in one UI tick
RECV_CHUNK = 65536
MAX_PENDING_OUT = 4 * 1024 * 1024
# A connection must send its first complete line within this many seconds, and is closed after
# this long without any complete line, so idle (unauthenticated) sockets cannot hold the
# MAX_CLIENTS slots.
# Both deadlines apply even while a reply is still queued. A client that stops reading is closed
# once nothing of its pending reply could be sent for SEND_STALL_TIMEOUT seconds, so a token
# holder that never reads cannot keep a slot either.
FIRST_LINE_TIMEOUT = 3.0
IDLE_TIMEOUT = 120.0
SEND_STALL_TIMEOUT = 30.0


class _Client:
    def __init__(self, sock, now):
        self.sock = sock
        self.opened = now
        self.last_line = None  # time of the last complete line
        self.inbuf = b""
        self.outbuf = b""
        self.send_progress = now  # last time outbuf was empty or a send made progress
        self.eof = False  # the peer will send nothing more
        self.closing = False  # close once outbuf is flushed


class BridgeServer:
    def __init__(self, dispatcher, host="127.0.0.1", port=9201, log=None, clock=None):
        if host != "127.0.0.1":
            raise ValueError("the bridge listens on 127.0.0.1 only")
        self.clock = clock if clock is not None else time.monotonic
        self.first_line_timeout = FIRST_LINE_TIMEOUT
        self.idle_timeout = IDLE_TIMEOUT
        self.send_stall_timeout = SEND_STALL_TIMEOUT
        self.dispatcher = dispatcher
        self.host = host
        self.port = port
        self.log = log
        self.listener = None
        self.clients = []

    def start(self):
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            # restart on the same port while old connections are in TIME_WAIT (Live restarts
            # the script when the control surface is re-selected). SO_REUSEPORT is not set: it
            # would let a second process bind the same port.
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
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
            self.clients.append(_Client(sock, self.clock()))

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

    def _queue(self, client, data):
        if not client.outbuf:
            client.send_progress = self.clock()  # the stall clock starts with the first byte
        client.outbuf += data

    def _dispatch(self, client, budget):
        while budget > 0 and not client.closing:
            nl = client.inbuf.find(b"\n")
            if nl < 0:
                if len(client.inbuf) > MAX_REQUEST_BYTES:
                    # never buffer more than one maximal request; answer and close
                    line, client.inbuf = client.inbuf, b""
                    response, _ = self.dispatcher.handle_line(line)
                    self._queue(client, encode(response))
                    client.closing = True
                return budget
            line, client.inbuf = client.inbuf[:nl], client.inbuf[nl + 1 :]
            budget -= 1
            client.last_line = self.clock()
            response, close = self.dispatcher.handle_line(line.rstrip(b"\r"))
            self._queue(client, encode(response))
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
            if sent:
                client.send_progress = self.clock()

    def _expired(self, client):
        now = self.clock()
        if client.last_line is None:
            return now - client.opened > self.first_line_timeout
        return now - client.last_line > self.idle_timeout

    def _stalled(self, client):
        return bool(client.outbuf) and self.clock() - client.send_progress > self.send_stall_timeout

    def _service(self, client, budget):
        if not (client.closing or client.eof):
            self._read(client)
        budget = self._dispatch(client, budget)
        if client.eof and b"\n" not in client.inbuf:
            client.closing = True
        if not client.closing and self._expired(client):
            client.closing = True  # whatever is queued is still flushed, within the stall limit
        self._write(client)
        if self._stalled(client):
            client.outbuf = b""  # the peer stopped reading: drop the reply and free the slot
            client.closing = True
        if client.closing and not client.outbuf:
            self._close(client)
        return budget

    def poll(self):
        """Do the I/O and work that is ready now; never blocks and never raises because of
        one client: a client whose handling fails is closed and the others are served."""
        if self.listener is None:
            return
        try:
            self._accept()
        except Exception as exc:
            self._log("accept failed: " + type(exc).__name__)
        budget = MAX_REQUESTS_PER_POLL
        for client in list(self.clients):
            try:
                budget = self._service(client, budget)
            except Exception as exc:
                self._log("closing a client after " + type(exc).__name__)
                self._close(client)

    def _log(self, text):
        if self.log is not None:
            try:
                self.log("MusicaScript bridge: " + text)
            except Exception:
                pass
