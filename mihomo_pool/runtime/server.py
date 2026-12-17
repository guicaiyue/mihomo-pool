"""HTTP server construction plus explicit background lifecycle management."""
import threading
from http.server import ThreadingHTTPServer

from mihomo_pool.adapters.web.handler import make_handler


class Lifecycle:
    """Explicitly start/stop runtime background workers."""

    def __init__(self, app, config, thread_factory=None, join_timeout=2):
        self.app = app
        self.config = config
        self.stop_event = threading.Event()
        self.threads = []
        self._thread_factory = thread_factory or threading.Thread
        self.join_timeout = join_timeout
        self.last_stop_errors = []
        self._started = False
        self._stopped = False

    def start(self):
        if self._started:
            return
        self._started = True
        self._stopped = False
        self.last_stop_errors = []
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

    def _log_stop_error(self, label, exc):
        self.last_stop_errors.append((label, repr(exc)))
        try:
            self.app.log("%s failed: %r" % (label, exc))
        except Exception:
            pass

    def _stop_pool_workers(self):
        pool = self.app.pool
        for name in ("stop_source_scheduler", "stop_autotest", "stop_singbox"):
            fn = getattr(pool, name, None)
            if callable(fn):
                try:
                    fn()
                except Exception as exc:
                    self._log_stop_error("stop %s" % name, exc)
        for attr in ("_cron_thread", "_auto_thread"):
            thread = getattr(pool, attr, None)
            if (thread is not None and thread is not threading.current_thread()
                    and callable(getattr(thread, "join", None))):
                try:
                    thread.join(timeout=self.join_timeout)
                except Exception as exc:
                    self._log_stop_error("join %s" % attr, exc)

    @staticmethod
    def _thread_is_alive(thread):
        check = getattr(thread, "is_alive", None)
        if not callable(check):
            return False
        try:
            return bool(check())
        except Exception:
            return True

    def stop(self):
        """Stop explicitly and idempotently; return False on live worker or stop error."""
        if self._stopped and not self.alive_threads:
            return not self.last_stop_errors
        self.stop_event.set()
        self.last_stop_errors = []
        self._stop_pool_workers()
        for thread in list(self.threads):
            if thread is threading.current_thread():
                continue
            join = getattr(thread, "join", None)
            if callable(join):
                try:
                    join(timeout=self.join_timeout)
                except Exception as exc:
                    self._log_stop_error(
                        "join %s" % getattr(thread, "name", "thread"), exc)
        alive = []
        for thread in self.threads:
            if self._thread_is_alive(thread):
                alive.append(thread)
        self.threads = alive
        if alive:
            # Do not reset _started while a worker is alive: start() must not spawn
            # a second startup/localnode pair behind an unfinished stop.
            self._started = True
            self._stopped = False
            try:
                self.app.log("lifecycle stop incomplete, still alive: %s"
                             % ", ".join(getattr(t, "name", "thread") for t in alive))
            except Exception:
                pass
            return False
        self._started = False
        self._stopped = True
        return not self.last_stop_errors

    @property
    def alive_threads(self):
        return [t for t in self.threads if self._thread_is_alive(t)]


class Server:
    """HTTP server handle with explicit background lifecycle hooks."""

    def __init__(self, httpd, app, config, lifecycle):
        self.httpd = httpd
        self.app = app
        self.config = config
        self.lifecycle = lifecycle
        self._serving = threading.Event()
        self._close_lock = threading.Lock()
        self._closed = False

    @property
    def server_address(self):
        return self.httpd.server_address

    @property
    def port(self):
        return self.httpd.server_address[1]

    def start_background(self):
        return self.lifecycle.start()

    def stop_background(self):
        return self.lifecycle.stop()

    def serve_forever(self):
        self._serving.set()
        try:
            return self.httpd.serve_forever()
        finally:
            self._serving.clear()

    def _close_httpd(self):
        with self._close_lock:
            if self._closed:
                return
            self._closed = True
            self.httpd.server_close()

    def shutdown(self):
        """Stop workers and the HTTP loop; safe before serve_forever starts."""
        ok = bool(self.lifecycle.stop())
        try:
            if self._serving.is_set():
                self.httpd.shutdown()
        finally:
            self._close_httpd()
        return ok

    def run(self):
        self.start_background()
        range_ = getattr(self.app.pool, "port_range", (0, 0))
        self.app.log("mihomo-pool serving on %s:%d (controller %s, ports %d-%d)"
                     % (self.config.host, self.config.port, self.config.controller,
                        range_[0], range_[1]))
        try:
            self.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            self.lifecycle.stop()
            self._close_httpd()


def make_server(app, config, host=None, port=None, lifecycle=None):
    """Construct HTTP server + lifecycle explicitly; does not start threads."""
    handler = make_handler(app, config)
    bind_host = config.host if host is None else host
    bind_port = config.port if port is None else port
    httpd = ThreadingHTTPServer((bind_host, bind_port), handler)
    life = lifecycle or Lifecycle(app, config)
    return Server(httpd, app, config, life)
