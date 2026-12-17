"""HTTP handler bound to an injected app/config; no module-level singletons."""
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler
from types import MappingProxyType

import mihomo_mgr as mgr_mod

from mihomo_pool.adapters.sources import fetch as fetch_mod
from mihomo_pool.adapters.web import views


def pool_import_and_reload(pool, data, name, **kwargs):
    """Import a source and reload atomically when the Pool supports it."""
    fn = getattr(pool, "add_source_and_reload", None)
    if callable(fn):
        return fn(data, name, **kwargs)
    snap_fn = getattr(pool, "_source_txn_snapshot", None)
    restore_fn = getattr(pool, "_source_txn_restore", None)
    snap = snap_fn() if callable(snap_fn) else None
    res = pool.add_source(data, name, **kwargs)
    try:
        reload_res = pool.reload()
    except Exception:
        if snap is not None and callable(restore_fn):
            restore_fn(snap, reload_old=True)
        raise
    return res, reload_res


class _Handler(BaseHTTPRequestHandler):
    server_version = "mihomo-pool/1.0"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        pass

    def _send(self, code, payload, ctype="application/json; charset=utf-8"):
        body = payload if isinstance(payload, bytes) else json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _json(self, code, obj):
        self._send(code, obj)

    def _error(self, code, msg):
        self._json(code, {"ok": False, "error": str(msg)})

    STATIC_TYPES = MappingProxyType({
        ".woff2": "font/woff2",
        ".woff": "font/woff",
        ".css": "text/css; charset=utf-8",
        ".js": "application/javascript; charset=utf-8",
        ".svg": "image/svg+xml",
        ".png": "image/png",
    })

    def _static(self, path):
        rel = urllib.parse.unquote(path[len("/static/"):])
        root = os.path.join(self._config.root, "static")
        full = os.path.realpath(os.path.join(root, rel))
        root_real = os.path.realpath(root)
        if full != root_real and not full.startswith(root_real + os.sep):
            return self._error(404, "not found")
        ext = os.path.splitext(full)[1].lower()
        ctype = self.STATIC_TYPES.get(ext)
        if not ctype or not os.path.isfile(full):
            return self._error(404, "not found")
        with open(full, "rb") as fh:
            body = fh.read()
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        if ext in (".woff2", ".woff"):
            self.send_header("Cache-Control", "public, max-age=604800")
        else:
            self.send_header("Cache-Control", "no-cache, must-revalidate")
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass
        return None

    def _body(self):
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0:
            return {}
        if length > self._config.max_import_bytes:
            raise ValueError("body 过大")
        return self.rfile.read(length)

    def _json_body(self):
        raw = self._body()
        if not raw:
            return {}
        try:
            data = json.loads(raw.decode("utf-8", "replace"))
        except ValueError:
            raise ValueError("JSON 解析失败") from None
        if not isinstance(data, dict):
            raise ValueError("请求体必须是 JSON 对象")
        return data

    def _authed(self, query):
        token = self._config.token
        if not token:
            return True
        header = self.headers.get("Authorization") or ""
        if header.startswith("Bearer ") and header[7:].strip() == token:
            return True
        if (self.headers.get("X-Token") or "").strip() == token:
            return True
        if (query.get("token") or [""])[0] == token:
            return True
        return False

    def _query(self):
        parsed = urllib.parse.urlsplit(self.path)
        try:
            query_text = parsed.query.encode("iso-8859-1").decode("utf-8")
        except (UnicodeEncodeError, UnicodeDecodeError):
            query_text = parsed.query
        return parsed.path, urllib.parse.parse_qs(query_text, keep_blank_values=True)

    def _learn(self):
        try:
            self._app.pool.learn_cf_base(self.headers.get("Host") or "")
        except Exception:
            pass

    def _send_download(self, disposition, body):
        self.send_response(200)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Disposition", disposition)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _serve_index(self):
        with open(os.path.join(self._config.root, "index.html"), "rb") as fh:
            return self._send(200, fh.read(), "text/html; charset=utf-8")

    def _serve_local_node(self):
        pool = self._app.pool
        try:
            text = pool.local_node_yaml(self._app.public_ip(), pool.cf_domain())
        except mgr_mod.LocalNodeUnavailable as exc:
            return self._error(409, str(exc))
        self._app.save_local_node_file(text)
        self._send_download("attachment; filename=local-node.yaml", text.encode("utf-8"))
        return None

    def _serve_local_merged(self, query):
        url = (query.get("url") or [""])[0].strip()
        if not url.startswith(("http://", "https://")):
            return self._error(400, "缺少 url 参数（你的机场订阅地址）")
        max_bytes = self._config.max_import_bytes
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "clash.meta/mihomo-pool"})
            with urllib.request.urlopen(req, timeout=25) as resp:
                raw = resp.read(max_bytes + 1)
        except Exception as exc:
            return self._error(502, "拉取订阅失败: %r" % exc)
        if len(raw) > max_bytes:
            return self._error(400, "订阅超过 10MB")
        pool = self._app.pool
        merged = pool.merged_yaml(raw.decode("utf-8-sig", "replace"),
                                  self._app.public_ip(), pool.cf_domain())
        self._send_download("attachment; filename=local-merged.yaml", merged.encode("utf-8"))
        return None

    def _get_health(self):
        pool = self._app.pool
        healthy = getattr(pool, "runtime_healthy", None)
        run_ok = healthy() if callable(healthy) else pool.runtime_ok
        return self._json(200, {"ok": True, "runtime_ok": run_ok,
                                "nodes": len(pool.node_list),
                                "ts": int(time.time())})

    def do_GET(self):
        try:
            self._learn()
            path, query = self._query()
            if path == "/" or path == "/index.html":
                return self._serve_index()
            if path == "/local-node.yaml":
                return self._serve_local_node()
            if path == "/local-merged.yaml":
                return self._serve_local_merged(query)
            if path == "/health":
                return self._get_health()
            if path.startswith("/static/"):
                return self._static(path)
            if not path.startswith("/api/"):
                return self._error(404, "not found")
            if not self._authed(query):
                return self._error(401, "token 无效")
            if path == "/api/v1/auth":
                state = views.auth_state(self._config.token)
                return self._json(200, {"ok": True, "auth_required": state["required"],
                                        "nodes": len(self._app.pool.node_list), **state})
            return self._route_get(path, query)
        except mgr_mod.PoolError as exc:
            return self._error(409, exc)
        except ValueError as exc:
            return self._error(400, exc)
        except Exception as exc:
            self._app.log("GET %s error: %r" % (path, exc))
            return self._error(500, exc)

    def do_POST(self):
        try:
            self._learn()
            path, query = self._query()
            if not path.startswith("/api/"):
                return self._error(404, "not found")
            if not self._authed(query):
                return self._error(401, "token 无效")
            return self._route_post(path, query)
        except mgr_mod.PoolError as exc:
            return self._error(409, exc)
        except ValueError as exc:
            return self._error(400, exc)
        except Exception as exc:
            self._app.log("POST %s error: %r" % (path, exc))
            return self._error(500, exc)

    def _route_get(self, path, query):
        if path == "/api/v1/status":
            return self._get_status()
        if path == "/api/v1/nodes":
            return self._get_nodes(query)
        if path == "/api/v1/portentries":
            return self._json(200, {"ok": True, **self._app.pool.port_entries_view()})
        if path == "/api/v1/listeners":
            budget = (query.get("budget") or [""])[0].strip()
            return self._json(200, {"ok": True, **self._app.pool.listeners_view(budget or None)})
        if path == "/api/v1/zones":
            return self._json(200, {"ok": True, **self._app.pool.zones_view()})
        if path == "/api/v1/pick" or path == "/api/v1/assign":
            return self._get_pick(query)
        if path == "/api/v1/settings":
            return self._json(200, {"ok": True, "settings": self._app.pool.settings})
        if path == "/api/v1/local":
            return self._json(200, {"ok": True, "local": self._app.local_view(self.headers)})
        if path == "/api/v1/config":
            return self._get_config()
        if path == "/api/v1/sources":
            return self._json(200, {"ok": True, **self._app.pool.sources_view()})
        if path == "/api/v1/chains/suggest":
            limit = (query.get("limit") or ["10"])[0]
            res = self._app.pool.suggest_chains(limit=int(limit) if str(limit).isdigit() else 10)
            return self._json(200, {"ok": True, **res})
        return self._error(404, "not found")

    def _get_status(self):
        st = self._app.pool.status()
        st["panel_version"] = self._app.panel_version
        st["auth"] = views.auth_state(self._config.token)
        return self._json(200, {"ok": True, "status": st})

    def _get_nodes(self, query):
        keywords = (query.get("keywords") or [""])[0]
        dedupe = views.query_flag((query.get("dedupe") or [""])[0], default=True)
        pool = self._app.pool
        node_list = getattr(pool, "node_list", None)
        return self._json(200, {"ok": True,
                                "nodes": pool.nodes_view(keywords, dedupe=dedupe),
                                "node_count": (len(pool.node_list)
                                               if isinstance(node_list, list) else None),
                                **pool.delays_stamp(),
                                "ipq_health": pool.ipq_health_view(),
                                "ip_ttl_s": mgr_mod.NODE_IP_TTL,
                                "ipq_ttl_s": mgr_mod.IPQ_TTL})

    def _get_pick(self, query):
        for legacy in ("keywords", "max_ms"):
            if ((query.get(legacy) or [""])[0] or "").strip():
                return self._error(
                    400, "v2 起 /api/v1/pick 按端口条目成员选，不接受 %s；"
                         "要按关键词/门限筛节点请用 /api/v1/nodes" % legacy)
        key = (query.get("key") or [""])[0]
        port = (query.get("port") or [""])[0]
        res = self._app.pool.pick(key=key or None, port=port or None)
        host = views.announce_host(self.headers)
        auth = ""
        if res.get("user"):
            auth = "%s:%s@" % (urllib.parse.quote(str(res["user"]), safe=""),
                               urllib.parse.quote(str(res.get("password") or ""), safe=""))
        res["proxy_url"] = "http://%s%s:%s" % (auth, host, res["port"])
        return self._json(200, {"ok": True, **res})

    def _get_config(self):
        pool = self._app.pool
        payload = pool.history_payload()
        return self._json(200, {"ok": True, "source": pool.source_meta_view(),
                                "runtime_ok": pool.runtime_ok,
                                "last_error": pool.last_error,
                                "history": payload["files"],
                                "history_usage": payload["usage"]})

    def _route_post(self, path, query):
        if path == "/api/v1/nodes/test":
            return self._post_nodes_test()
        if path == "/api/v1/nodes/chain":
            return self._post_nodes_chain()
        if path == "/api/v1/nodes/disable":
            return self._post_nodes_disable()
        if path == "/api/v1/settings":
            return self._post_settings()
        if path == "/api/v1/portentries/save":
            return self._post_portentries_save()
        if path == "/api/v1/chains/apply":
            return self._post_chains_apply()
        if path == "/api/v1/chains/probe":
            return self._post_chains_probe()
        if path == "/api/v1/portentries/probe":
            return self._post_portentries_probe()
        if path == "/api/v1/portentries/remove":
            return self._post_portentries_remove()
        if path == "/api/v1/portentries/toggle":
            return self._post_portentries_toggle()
        if path == "/api/v1/portentries/repair":
            return self._post_portentries_repair()
        if path == "/api/v1/zones/sync":
            return self._post_zones_sync()
        if path == "/api/v1/zones/preview":
            return self._post_zones_preview()
        if path == "/api/v1/reload":
            return self._post_reload()
        if path == "/api/v1/config/import_url":
            return self._post_import_url()
        if path == "/api/v1/config/import_path":
            return self._post_import_path()
        if path == "/api/v1/sources/remove":
            return self._post_sources_remove()
        if path == "/api/v1/sources/toggle":
            return self._post_sources_toggle()
        if path == "/api/v1/sources/refresh":
            return self._post_sources_refresh()
        if path == "/api/v1/sources/cron":
            return self._post_sources_cron()
        if path == "/api/v1/nodes/bulk":
            return self._post_nodes_bulk()
        if path == "/api/v1/nodes/export":
            return self._post_nodes_export()
        if path == "/api/v1/history/restore":
            return self._post_history_restore()
        return self._error(404, "not found")

    def _post_nodes_test(self):
        body = self._json_body()
        scoped = []
        if "node" in body:
            node = body.get("node")
            if not isinstance(node, str) or not node.strip():
                return self._error(400, "node 需为非空节点名")
            scoped.append(node.strip())
        if "nodes" in body:
            nodes = body.get("nodes")
            if not isinstance(nodes, list):
                return self._error(400, "nodes 需为节点名数组")
            if not nodes:
                return self._error(400, "nodes 不能为空")
            for item in nodes:
                if not isinstance(item, str) or not item.strip():
                    return self._error(400, "nodes 里每一项都需是非空节点名")
                if item.strip() not in scoped:
                    scoped.append(item.strip())
        pool = self._app.pool
        if body.get("analyze_only"):
            if not scoped:
                return self._error(400, "analyze_only 需要同时给 node 或 nodes")
            ipq = pool.analyze_delays(scoped)
            return self._json(200, {"ok": True, "scope": scoped,
                                    "ipq": ipq, "analyzed": len(scoped)})
        res = pool.refresh_delays(nodes=scoped) if scoped else pool.refresh_delays()
        counts = pool.last_test_counts(names=scoped) if scoped else pool.last_test_counts()
        return self._json(200, {"ok": True, "delays": res, "count": len(res),
                                "ipq": getattr(res, "ipq", None),
                                "scope": scoped,
                                "chains": getattr(res, "chains", None),
                                **counts})

    def _post_nodes_chain(self):
        body = self._json_body()
        node = body.get("node")
        if not isinstance(node, str) or not node.strip():
            return self._error(400, "缺少 node（目标节点名）")
        via = body.get("via")
        if via is None:
            via = ""
        elif not isinstance(via, str):
            return self._error(400, "via 需为中转节点名字符串")
        if body.get("clear"):
            via = ""
        res = self._app.pool.set_node_chain(node.strip(), via.strip())
        return self._json(200, {"ok": True, **res})

    def _post_nodes_disable(self):
        body = self._json_body()
        node = str(body.get("node") or "").strip()
        if not node:
            return self._error(400, "缺少 node")
        disabled = bool(body.get("disabled", True))
        pool = self._app.pool
        report = None
        report_fn = getattr(pool, "set_node_disabled_with_report", None)
        if callable(report_fn):
            report = report_fn(node, disabled)
        else:
            pool.set_node_disabled(node, disabled)
        try:
            reload_res = pool.reload()
        except Exception:
            if callable(report_fn):
                report_fn(node, not disabled)
            else:
                pool.set_node_disabled(node, not disabled)
            raise
        payload = {"ok": True, "node": node, "disabled": disabled, "reload": reload_res}
        if report is not None:
            payload["saved"] = report.get("saved", True)
            payload["write"] = report.get("write")
        return self._json(200, payload)

    def _post_settings(self):
        body = self._json_body()
        report = self._app.pool.update_settings_with_report(body)
        return self._json(200, {"ok": True, "settings": report["settings"],
                                "zone_sync": report.get("zone_sync"),
                                "saved": report.get("saved", True),
                                "write": report.get("write")})

    def _post_portentries_save(self):
        body = self._json_body()
        res = self._app.pool.save_port_entry(body)
        return self._json(200, {"ok": True, **res})

    def _post_chains_apply(self):
        body = self._json_body()
        pool = self._app.pool
        plans = body.get("plans")
        if isinstance(plans, list) and plans:
            res = pool.apply_chain_plans(
                plans, str(body.get("name_prefix") or "链式"),
                try_each=bool(body.get("try_each", True)))
            return self._json(200, {"ok": True, **res})
        pairs = body.get("pairs")
        if not isinstance(pairs, list) or not pairs:
            return self._error(400, "plans 或 pairs 至少给一个")
        res = pool.create_chain_entries(pairs, str(body.get("name_prefix") or "链式"))
        return self._json(200, {"ok": True, **res})

    def _post_chains_probe(self):
        body = self._json_body()
        target = str(body.get("target") or "").strip()
        transit = str(body.get("transit") or "").strip()
        if not target:
            return self._error(400, "缺少 target（目标节点）")
        if not transit:
            return self._error(400, "缺少 transit（中转节点）")
        res = self._app.pool.probe_chain(target, transit)
        return self._json(200, {"ok": True, **res})

    def _post_portentries_probe(self):
        body = self._json_body()
        pool = self._app.pool
        res = pool.probe_port_entry(body.get("port"),
                                    user=body.get("user"), password=body.get("password"))
        return self._json(200, {"ok": True, **res})

    def _post_portentries_remove(self):
        body = self._json_body()
        res = self._app.pool.remove_port_entry(body.get("port"))
        return self._json(200, {"ok": True, **res})

    def _post_portentries_toggle(self):
        body = self._json_body()
        res = self._app.pool.toggle_port_entry(body.get("port"),
                                               bool(body.get("enabled", True)))
        return self._json(200, {"ok": True, **res})

    def _post_portentries_repair(self):
        body = self._json_body()
        res = self._app.pool.repair_port_entry(body.get("port"))
        return self._json(200, {"ok": True, **res})

    def _post_zones_sync(self):
        res = self._app.pool.sync_country_zones()
        return self._json(200, {"ok": True, **res})

    def _post_zones_preview(self):
        body = self._json_body()
        res = self._app.pool.preview_country_zones(body.get("threshold_ms"))
        return self._json(200, {"ok": True, **res})

    def _post_reload(self):
        res = self._app.pool.reload()
        return self._json(200, {"ok": True, **res})

    def _post_import_url(self):
        body = self._json_body()
        url = str(body.get("url") or "").strip()
        if not url.startswith(("http://", "https://")):
            return self._error(400, "URL 需为 http(s)")
        cron = body.get("cron")
        if cron is not None:
            if not isinstance(cron, str):
                return self._error(400, "cron 需为字符串（5 段：分 时 日 月 周）")
            try:
                cron = mgr_mod.normalize_cron(cron)
                if cron:
                    mgr_mod.cron_next_run(cron, time.time())
            except ValueError as exc:
                return self._error(400, str(exc))
            if not cron:
                cron = None
        try:
            fetched = self._app.fetch_source(url)
        except mgr_mod.SourceFetchError as exc:
            if getattr(exc, "convert", None) is not None:
                return self._json(400, {"ok": False, "error": str(exc),
                                        "convert": exc.convert})
            return self._error(400, str(exc))
        data = fetched["data"]
        name = os.path.basename(urllib.parse.urlsplit(url).path) or "subscription.yaml"
        if cron:
            res, reload_res = pool_import_and_reload(self._app.pool, data, name,
                                                     url=url, cron=cron)
        else:
            res, reload_res = pool_import_and_reload(self._app.pool, data, name, url=url)
        return self._json(200, {"ok": True, **res, "reload": reload_res,
                                "convert": None})

    def _post_import_path(self):
        body = self._json_body()
        fp = os.path.abspath(str(body.get("path") or ""))
        if not os.path.isfile(fp):
            return self._error(400, "文件不存在: %s" % fp)
        max_bytes = self._config.max_import_bytes
        with open(fp, "rb") as fh:
            data = fh.read(max_bytes + 1)
        if len(data) > max_bytes:
            return self._error(400, "配置超过 10MB")
        if not mgr_mod.Pool.looks_like_clash(data):
            return self._error(
                400, "这个文件不是 Clash 配置（拿到的是 HTML 或别的格式）；"
                     "本地文件请先转成 Clash YAML，或把内容挂成 URL 交给 subconverter。")
        res, reload_res = pool_import_and_reload(self._app.pool, data, os.path.basename(fp))
        return self._json(200, {"ok": True, **res, "reload": reload_res})

    def _post_sources_remove(self):
        body = self._json_body()
        pool = self._app.pool
        res = pool.remove_source(str(body.get("id") or ""))
        reload_res = pool.reload()
        return self._json(200, {"ok": True, **res, "reload": reload_res})

    def _post_sources_toggle(self):
        body = self._json_body()
        pool = self._app.pool
        res = pool.set_source_enabled(str(body.get("id") or ""),
                                      bool(body.get("enabled", True)))
        reload_res = pool.reload()
        return self._json(200, {"ok": True, **res, "reload": reload_res})

    def _post_sources_refresh(self):
        body = self._json_body()
        return self._refresh_sources(body.get("id"))

    def _post_sources_cron(self):
        body = self._json_body()
        source_id = str(body.get("id") or "").strip()
        if not source_id:
            return self._error(400, "缺少 id")
        if "cron" not in body and not body.get("clear"):
            return self._error(400, "缺少 cron（清空请传空字符串或 clear:true）")
        cron = "" if body.get("clear") else body.get("cron")
        if cron is None:
            cron = ""
        if not isinstance(cron, str):
            return self._error(400, "cron 需为字符串（5 段：分 时 日 月 周）")
        res = self._app.pool.set_source_cron(source_id, cron)
        return self._json(200, {"ok": True, **res})

    def _post_nodes_bulk(self):
        body = self._json_body()
        names = body.get("nodes") or []
        if not isinstance(names, list):
            return self._error(400, "nodes 需为数组")
        disabled = bool(body.get("disabled", True))
        pool = self._app.pool
        res = pool.set_nodes_disabled(names, disabled)
        reload_res = pool.reload()
        return self._json(200, {"ok": True, **res, "reload": reload_res})

    def _post_nodes_export(self):
        body = self._json_body()
        nodes = body.get("nodes")
        if not isinstance(nodes, list):
            return self._error(400, "nodes 需为数组")
        res = self._app.pool.export_config(nodes, str(body.get("filename") or ""))
        return self._json(200, {"ok": True, **res})

    def _post_history_restore(self):
        body = self._json_body()
        name = os.path.basename(str(body.get("file") or ""))
        fp = os.path.join(self._config.root, "configs", "history", name)
        if not os.path.isfile(fp):
            return self._error(400, "历史文件不存在")
        with open(fp, "rb") as fh:
            data = fh.read()
        res, reload_res = pool_import_and_reload(self._app.pool, data, name)
        return self._json(200, {"ok": True, **res, "reload": reload_res})

    def _refresh_sources(self, source_id=None):
        pool = self._app.pool
        fn = getattr(pool, "refresh_url_sources", None)
        if callable(fn):
            try:
                res = fn(source_id, trigger="manual", fetcher=self._app.fetch_source)
            except ValueError as exc:
                return self._error(400, str(exc))
            return self._json(200, res)
        targets = [s for s in pool.sources if s.get("url")]
        if source_id:
            targets = [s for s in targets if s.get("id") == source_id]
            if not targets:
                return self._error(400, "该来源没有订阅地址，无法刷新")
        if not targets:
            return self._error(400, "没有带订阅地址的来源")
        results = self._refresh_fallback_results(targets)
        ok = [r for r in results if r["ok"]]
        reload_res = None
        if ok:
            try:
                reload_res = pool.reload()
            except Exception as exc:
                return self._json(200, {"ok": False, "error": "刷新后重载失败: %s" % exc,
                                        "results": results})
        saved = all(r.get("saved", True) for r in results)
        write = next((r.get("write") for r in results
                      if r.get("saved") is False), None)
        return self._json(200, {"ok": True, "results": results, "reload": reload_res,
                                "saved": saved, "write": write})

    def _refresh_fallback_results(self, targets):
        results = []
        for src in targets:
            convert = None
            try:
                fetched = self._app.fetch_source(src["url"])
                data = fetched["data"]
                res = self._app.pool.add_source(
                    data, src.get("name") or "subscription.yaml",
                    url=src["url"], source_id=src["id"], merge=False)
                results.append({"id": src["id"], "ok": True,
                                "nodes": res["source"].get("nodes"), "action": res["action"],
                                "saved": res.get("saved", True),
                                "write": res.get("write"),
                                "convert": None})
            except mgr_mod.SourceFetchError as exc:
                convert = getattr(exc, "convert", None)
                results.append({"id": src["id"], "ok": False,
                                "error": str(exc)[:200], "convert": convert})
            except Exception as exc:
                results.append({"id": src["id"], "ok": False, "error": str(exc)[:200],
                                "convert": convert})
        return results


def make_handler(app, config):
    """Bind a handler class to an explicit app/config; fail closed if invalid."""
    if app is None or config is None:
        raise ValueError("make_handler 需要显式 app 与 config")
    if getattr(app, "pool", None) is None:
        raise ValueError("app.pool 不能为空")
    if getattr(app, "config", None) is not config:
        raise ValueError("app.config 与传入 config 不一致")
    for attr in ("root", "port", "token", "max_import_bytes"):
        if not hasattr(config, attr):
            raise ValueError("config 缺少字段 %s" % attr)
    if not isinstance(config.root, str) or not config.root.strip():
        raise ValueError("config.root 不能为空")
    if isinstance(config.port, bool) or not isinstance(config.port, int) \
            or not 0 <= config.port <= 65535:
        raise ValueError("config.port 必须是 0-65535 的整数")
    if not isinstance(config.token, str):
        raise ValueError("config.token 必须是字符串")
    if isinstance(config.max_import_bytes, bool) \
            or not isinstance(config.max_import_bytes, int) \
            or config.max_import_bytes <= 0:
        raise ValueError("config.max_import_bytes 必须是正整数")

    class BoundHandler(_Handler):
        _app = app
        _config = config

    BoundHandler.__name__ = "Handler"
    BoundHandler.__qualname__ = "Handler"
    return BoundHandler
