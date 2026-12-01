"""Share the test window's timer with its voice subprocess over a local socket."""
import json
import os
import socket
import socketserver
import tempfile
import threading


class TimerBridge:
    def __init__(self, timer, timer_notice=None):
        self.directory = tempfile.TemporaryDirectory(prefix="voice-timer-")
        self.path = os.path.join(self.directory.name, "timer.sock")

        class Handler(socketserver.StreamRequestHandler):
            def handle(self):
                try:
                    request = json.loads(self.rfile.readline())
                    if request['method'] == 'snapshot':
                        result = timer.snapshot()
                    elif request['method'] == 'apply':
                        args = request['args']
                        result = timer.apply(**args)
                        if timer_notice is not None:
                            timer_notice(args['action'], result)
                    else:
                        raise ValueError('지원하지 않는 타이머 요청')
                    reply = {'result': result}
                except (ValueError, KeyError, TypeError) as error:
                    reply = {'error': str(error)}
                self.wfile.write((json.dumps(reply)+'\n').encode())

        self.server = socketserver.ThreadingUnixStreamServer(self.path, Handler)
        self.server.daemon_threads = True
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=1)
        self.directory.cleanup()


class TimerProxy:
    external_status = True

    def __init__(self, path):
        self.path = path
        self.changed = threading.Event()

    def request(self, method, **args):
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
            connection.settimeout(2)
            connection.connect(self.path)
            connection.sendall((json.dumps({'method': method, 'args': args})+'\n').encode())
            with connection.makefile('r') as source:
                reply = json.loads(source.readline())
        if 'error' in reply:
            raise ValueError(reply['error'])
        return reply['result']

    def snapshot(self):
        return self.request('snapshot')

    def apply(self, action, seconds=None, expected_revision=None):
        return self.request('apply', action=action, seconds=seconds, expected_revision=expected_revision)

    def poll_events(self):
        return []  # The owning test window displays events once.

    def wait(self, seconds):
        self.changed.wait(seconds)
        self.changed.clear()

    def wake(self):
        self.changed.set()


def runtime_timer():
    from timer_controller import PresentationTimer
    path = os.environ.get('VOICE_TIMER_SOCKET')
    return TimerProxy(path) if path else PresentationTimer()
