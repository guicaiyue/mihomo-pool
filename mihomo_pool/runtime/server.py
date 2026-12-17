"""HTTP server construction plus explicit background lifecycle management."""
import threading
from http.server import ThreadingHTTPServer

from mihomo_pool.adapters.web.handler import make_handler


class Lifecycle:
    """Explicitly start/stop runtime background workers."""

    def __init__(self, app, config, thread_factory=None):
        self.app = app
        self.config = config
        self.stop_event = threading.Event()
        self.threads = []
        self._thread_factory = thread_factory or threading.Thread
        self._started = False

    def start(self):
        if self._started:
            return
        self._started = True
        self.stop_event.clear()
        self._spawn("startup", self._startup_worker)
        self._start_scheduler()
        self._spawn("localnode", self._localnode_worker)

    def _spawn(self, name, target):
        thread = self._thread_factory(target=target, name=name, daemon=True)
        self.threads.append(thread)
        thread.start()

    def _startup_worker(self):
        self.app.pool.startup()
        try:
            self.app.pool.ensure_singbox()
        except Exception as exc:
            self.app.log("sing-box startup failed: %r" % exc)

    def _start_scheduler(self):
        try:
            self.app.pool.ensure_source_scheduler()
        except Exception as exc:
            self.app.log("source cron scheduler not started: %r" % exc)

    def _localnode_worker(self):
        if not self.stop_event.is_set():
            self.app.save_local_node_file()

    def _stop_pool_workers(self):
        pool = self.app.pool
        for name in ("stop_source_scheduler", "stop_autotest", "stop_singbox"):
            fn = getattr(pool, name, None)
            if callable(fn):
                try:
                    fn()
                except Exception:
                    pass
        for attr in ("_cron_thread", "_auto_thread"):
            thread = getattr(pool, attr, None)
            if (thread is not None and thread is not threading.current_thread()
                    and callable(getattr(thread, "join", None))):
                try:
                    thread.join(timeout=2)
                except Exception:
                    pass

    def stop(self):
        self.stop_event.set()
        self._stop_pool_workers()
        for thread in list(self.threads):
            if thread is threading.current_thread():
                continue
            try:
                thread.join(timeout=2)
            except Exception:
                pass
        self.threads = [t for t in self.threads
                        if callable(getattr(t, "is_alive", None)) and t.is_alive()]
        self._started = False

    @property
    def alive_threads(self):
        return [t for t in self.threads
                if callable(getattr(t, "is_alive", None)) and t.is_alive()]


class Server:
    """HTTP server handle with explicit background lifecycle hooks."""

    def __init__(self, httpd, app, config, lifecycle):
        self.httpd = httpd
        self.app = app
        self.config = config
        self.lifecycle = lifecycle

    @property
    def server_address(self):
        return self.httpd.server_address

    @property
    def port(self):
        return self.httpd.server_address[1]

    def start_background(self):
        self.lifecycle.start()

    def stop_background(self):
        self.lifecycle.stop()

    def serve_forever(self):
        return self.httpd.serve_forever()

    def shutdown(self):
        try:
            self.lifecycle.stop()
        finally:
            self.httpd.shutdown()
            self.httpd.server_close()

    def run(self):
        self.start_background()
        range_ = getattr(self.app.pool, "port_range", (0, 0))
        self.app.log("mihomo-pool serving on %s:%d (controller %s, ports %d-%d)"
                     % (self.config.host, self.config.port, self.config.controller,
                        range_[0], range_[1]))
        try:
            self.httpd.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            self.lifecycle.stop()
            self.httpd.server_close()


def make_server(app, config, host=None, port=None, lifecycle=None):
    """Construct HTTP server + lifecycle explicitly; does not start threads."""
    handler = make_handler(app, config)
    bind_host = config.host if host is None else host
    bind_port = config.port if port is None else port
    httpd = ThreadingHTTPServer((bind_host, bind_port), handler)
    life = lifecycle or Lifecycle(app, config)
    return Server(httpd, app, config, life)
