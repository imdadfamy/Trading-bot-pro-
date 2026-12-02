"""Dependency-free, localhost-only development API. No execution routes."""
from __future__ import annotations
import json
import os
from hmac import compare_digest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from .service import Service


def handler_factory(service: Service, operator_key: str | None = None, runner=None):
    preview = Path(__file__).resolve().parents[2] / "web" / "preview"
    class Handler(BaseHTTPRequestHandler):
        def _static(self, filename, content_type):
            data = (preview / filename).read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy", "default-src 'self'; script-src 'self'; style-src 'self'; connect-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'")
            self.end_headers()
            self.wfile.write(data)

        def _download(self, data, filename, content_type):
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(data)

        def _json(self, status, payload):
            data = json.dumps(payload, default=str, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            origin = self.headers.get("Origin")
            if origin in {"http://localhost:3000", "http://127.0.0.1:3000"}:
                self.send_header("Access-Control-Allow-Origin", origin)
                self.send_header("Vary", "Origin")
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(data)

        def _authorized(self):
            candidate = self.headers.get("X-Operator-Key") or ""
            return bool(operator_key and candidate and compare_digest(candidate, operator_key))

        def do_GET(self):
            path = urlsplit(self.path).path
            static_files = {"/": ("index.html", "text/html; charset=utf-8"),
                            "/preview.css": ("preview.css", "text/css; charset=utf-8"),
                            "/preview.js": ("preview.js", "text/javascript; charset=utf-8"),
                            "/labels.json": ("labels.json", "application/json; charset=utf-8")}
            if path in static_files:
                return self._static(*static_files[path])
            if path in {"/settings", "/audit", "/audit/integrity", "/export/signals.csv", "/orders/intents", "/accounts", "/accounts/systems"} and not self._authorized():
                return self._json(403, {"error": "Operator authentication required"})
            if path == "/export/signals.csv":
                from .exports import signals_csv
                return self._download(signals_csv(service.store), "signals.csv", "text/csv; charset=utf-8")
            if path == "/autopilot/report.md":
                from . import weekly_report
                raw = (parse_qs(urlsplit(self.path).query).get("days") or ["7"])[0]
                days = int(raw) if raw.isdigit() else 7
                text = weekly_report.build_report(service.store, days=days)["markdown"]
                return self._download(text.encode("utf-8"), f"rapport-{days}-jours.md", "text/markdown; charset=utf-8")
            if path == "/accounts":
                return self._json(200, service.accounts.list())
            if path == "/accounts/systems":
                try:
                    return self._json(200, {"systems": service.accounts.systems((parse_qs(urlsplit(self.path).query).get("id") or [""])[0])})
                except (ValueError, KeyError) as exc:
                    return self._json(400, {"error": str(exc)})
            if path == "/audit":
                return self._json(200, service.store.journal.events(100))
            if path == "/audit/integrity":
                return self._json(200, {"valid": service.store.journal.verify_audit()})
            if path == "/settings":
                return self._json(200, service.settings())
            try:
                self._json(200, service.read(path, parse_qs(urlsplit(self.path).query)))
            except KeyError:
                self._json(404, {"error": "Unknown route"})

        def do_POST(self):
            if not self._authorized():
                return self._json(403, {"error": "Operator authentication required"})
            if urlsplit(self.path).path == "/risk/kill-switch":
                service.store.set_killed()
                return self._json(200, {"killed": True})
            if urlsplit(self.path).path == "/autopilot/close-all":
                from . import autopilot
                try:
                    size = int(self.headers.get("Content-Length", "0"))
                    if size <= 0 or size > 1024:
                        return self._json(413, {"error": "Invalid request size"})
                    body = json.loads(self.rfile.read(size))
                    if body.get("confirm") != autopilot.CLOSE_ALL_PHRASE:
                        return self._json(409, {"error": f"Confirmation phrase missing or wrong. Type exactly: {autopilot.CLOSE_ALL_PHRASE}"})
                    if runner is None or runner.autopilot.executor is None:
                        return self._json(409, {"error": "The MT5 execution bridge is unavailable in this process"})
                    author = self.headers.get("X-Operator-Name", "local-operator")
                    service.store.state_set("autopilot_close_request", json.dumps({"author": author}))
                    service.store.journal.log("autopilot.close_requested", "global", {"author": author})
                    return self._json(200, {"requested": True})
                except (ValueError, TypeError, AttributeError, json.JSONDecodeError) as exc:
                    return self._json(400, {"error": str(exc)})
            if urlsplit(self.path).path == "/autopilot/mode":
                from . import autopilot
                try:
                    size = int(self.headers.get("Content-Length", "0"))
                    if size <= 0 or size > 1024:
                        return self._json(413, {"error": "Invalid request size"})
                    body = json.loads(self.rfile.read(size))
                    mode = body.get("mode")
                    if mode == "demo_auto" and body.get("confirm") != autopilot.DEMO_AUTO_PHRASE:
                        return self._json(409, {"error": f"Confirmation phrase missing or wrong. Type exactly: {autopilot.DEMO_AUTO_PHRASE}"})
                    available = runner is not None and runner.autopilot.executor is not None
                    result = autopilot.set_mode(service.store, mode, author=self.headers.get("X-Operator-Name", "local-operator"),
                                                execution_available=available)
                    if mode in ("observe", "demo_auto") and runner is not None:
                        runner.start()
                    return self._json(200, {**result, "status": autopilot.status(service.store)})
                except PermissionError as exc:
                    return self._json(409, {"error": str(exc)})
                except (ValueError, TypeError, AttributeError, json.JSONDecodeError) as exc:
                    return self._json(400, {"error": str(exc)})
            if urlsplit(self.path).path == "/validation/freeze":
                from . import validation
                try:
                    size = int(self.headers.get("Content-Length", "0"))
                    if size <= 0 or size > 4096:
                        return self._json(413, {"error": "Invalid request size"})
                    body = json.loads(self.rfile.read(size))
                    if body.get("confirm") != validation.FREEZE_PHRASE:
                        return self._json(409, {"error": f"Confirmation phrase missing or wrong. Type exactly: {validation.FREEZE_PHRASE}"})
                    overrides = body.get("criteria") if isinstance(body.get("criteria"), dict) else None
                    start = body.get("new_period_start") if isinstance(body.get("new_period_start"), str) and body.get("new_period_start") else None
                    record = validation.freeze(service.store, overrides=overrides, new_period_start=start,
                                               author=self.headers.get("X-Operator-Name", "local-operator"),
                                               retain="all" if body.get("retain") == "all" else "explorer")
                    return self._json(201, {"record": record})
                except (ValueError, TypeError, AttributeError, json.JSONDecodeError) as exc:
                    return self._json(400, {"error": str(exc)})
            if urlsplit(self.path).path in ("/accounts", "/accounts/test", "/accounts/update", "/accounts/recheck", "/accounts/delete",
                                            "/accounts/systems", "/accounts/main"):
                route, author = urlsplit(self.path).path, self.headers.get("X-Operator-Name", "local-operator")
                try:
                    size = int(self.headers.get("Content-Length", "0"))
                    if size <= 0 or size > (16384 if route == "/accounts/systems" else 4096):
                        return self._json(413, {"error": "Invalid request size"})
                    body = json.loads(self.rfile.read(size))
                    accounts = service.accounts
                    if route == "/accounts/main":
                        return self._json(200, {"account": accounts.set_main(str(body.get("id", "")), author),
                                                "restart": "Relance l'application : le pilote se connecte à ce compte au démarrage."})
                    if route == "/accounts/systems":
                        from . import autopilot
                        patch = body.get("patch") if isinstance(body.get("patch"), dict) else {}
                        solo_on = isinstance(patch.get("solo"), dict) and patch["solo"].get("enabled") is True
                        grid_on = isinstance(patch.get("grid"), dict) and patch["grid"].get("enabled") is True
                        phrase = autopilot.DEMO_AUTO_PHRASE if solo_on else autopilot.GRID_PHRASE
                        if (solo_on or grid_on) and body.get("confirm") != phrase:
                            return self._json(409, {"error": f"Confirmation phrase missing or wrong. Type exactly: {phrase}"})
                        return self._json(200, {"systems": accounts.set_systems(str(body.get("id", "")), body.get("patch") or {}, author)})
                    if route == "/accounts":
                        return self._json(201, {"account": accounts.create(body, author)})
                    if route == "/accounts/test":
                        return self._json(200, {"check": accounts.test(body)})
                    if route == "/accounts/update":
                        return self._json(200, {"account": accounts.update(str(body.get("id", "")), body.get("patch") or {}, author)})
                    if route == "/accounts/recheck":
                        return self._json(200, {"account": accounts.recheck(str(body.get("id", "")), author)})
                    accounts.delete(str(body.get("id", "")), author)
                    return self._json(200, {"deleted": True})
                except (ValueError, TypeError, KeyError, AttributeError, json.JSONDecodeError) as exc:
                    return self._json(400, {"error": str(exc)})
                except (RuntimeError, OSError) as exc:  # a refused connection, MetaTrader missing, a disk problem
                    return self._json(409, {"error": str(exc)})
            if urlsplit(self.path).path == "/autopilot/grid":
                from . import autopilot
                try:
                    size = int(self.headers.get("Content-Length", "0"))
                    if size <= 0 or size > 1024:
                        return self._json(413, {"error": "Invalid request size"})
                    body = json.loads(self.rfile.read(size))
                    action, author = body.get("action"), self.headers.get("X-Operator-Name", "local-operator")
                    if action not in ("start", "stop", "stop_close"):
                        return self._json(400, {"error": "action must be start, stop or stop_close"})
                    if action == "start":
                        if body.get("confirm") != autopilot.GRID_PHRASE:
                            return self._json(409, {"error": f"Confirmation phrase missing or wrong. Type exactly: {autopilot.GRID_PHRASE}"})
                        if runner is None or runner.autopilot.executor is None:
                            return self._json(409, {"error": "The MT5 execution bridge is unavailable in this process"})
                        if not autopilot.get_config(service.store)["grid"]["symbols"]:
                            return self._json(409, {"error": "Choose at least one instrument for the grid in the settings first"})
                    autopilot.set_config(service.store, {"grid": {"enabled": action == "start"}}, author=author)
                    if action == "start" and service.store.killed(for_grid=True):  # starting the grid is the deliberate act that lifts an emergency stop
                        service.store.release_killed(author=author, reason="grid started")
                    if action == "stop_close":  # the cycle that is open is closed at market by the pilot's next pass
                        from datetime import datetime, timezone
                        service.store.state_set("grid:close_request", json.dumps({"author": author, "at": datetime.now(timezone.utc).isoformat()}))
                    service.store.journal.log("autopilot.grid_switched", "global", {"action": action, "author": author})
                    return self._json(200, {"action": action, "status": autopilot.status(service.store)})
                except (PermissionError, ValueError, TypeError, AttributeError, json.JSONDecodeError) as exc:
                    return self._json(400, {"error": str(exc)})
            if urlsplit(self.path).path == "/experiments":
                try:
                    size = int(self.headers.get("Content-Length", "0"))
                    if size <= 0 or size > 8192:
                        return self._json(413, {"error": "Invalid request size"})
                    data = json.loads(self.rfile.read(size))
                    from .experiments import ExperimentManager
                    identifier = ExperimentManager(service.store).draft(data)
                    return self._json(201, {"id": identifier, "status": "draft"})
                except (ValueError, TypeError, json.JSONDecodeError) as exc:
                    return self._json(400, {"error": str(exc)})
            self._json(404, {"error": "Unknown or unavailable operation"})

        def do_PATCH(self):
            if not self._authorized():
                return self._json(403, {"error": "Operator authentication required"})
            if urlsplit(self.path).path == "/autopilot/config":
                from . import autopilot
                try:
                    size = int(self.headers.get("Content-Length", "0"))
                    if size <= 0 or size > 4096:
                        return self._json(413, {"error": "Invalid request size"})
                    patch = json.loads(self.rfile.read(size))
                    if not isinstance(patch, dict):
                        raise ValueError("Settings must be an object")
                    config = autopilot.set_config(service.store, patch, author=self.headers.get("X-Operator-Name", "local-operator"))
                    return self._json(200, {"config": config})
                except (ValueError, TypeError, json.JSONDecodeError) as exc:
                    return self._json(400, {"error": str(exc)})
            if urlsplit(self.path).path != "/settings":
                return self._json(404, {"error": "Unknown route"})
            try:
                size = int(self.headers.get("Content-Length", "0"))
                if size <= 0 or size > 8192:
                    return self._json(413, {"error": "Invalid settings size"})
                payload = json.loads(self.rfile.read(size))
                result = service.update_settings(payload["settings"], payload["expected_version"],
                                                 self.headers.get("X-Operator-Name", "local-operator"))
                self._json(200, result)
            except (ValueError, KeyError, TypeError, json.JSONDecodeError) as exc:
                self._json(400, {"error": str(exc)})
            except RuntimeError as exc:
                self._json(409, {"error": str(exc)})

        def do_OPTIONS(self):
            self.send_response(204)
            origin = self.headers.get("Origin")
            if origin in {"http://localhost:3000", "http://127.0.0.1:3000"}:
                self.send_header("Access-Control-Allow-Origin", origin)
                self.send_header("Access-Control-Allow-Headers", "X-Operator-Key, X-Operator-Name, Content-Type")
                self.send_header("Access-Control-Allow-Methods", "GET, POST, PATCH, OPTIONS")
            self.end_headers()

        def log_message(self, format, *args):
            # Never log request headers or operator keys.
            return
    return Handler


def main():
    import argparse
    from .local_env import load_local_env
    load_local_env()
    parser = argparse.ArgumentParser(description="Local observation API only")
    parser.add_argument("--database", default=os.getenv("TIP_DB", "data/trading.db"))
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--no-autopilot", action="store_true", help="Do not start the automatic research pilot thread")
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error("Invalid port")
    service = Service(args.database)
    runner = None
    if not args.no_autopilot:
        from . import autopilot, autopilot_runtime
        from .accounts import AccountService
        folder = Path(args.database).resolve().parent
        accounts = AccountService(service.store, folder / "vault", folder / "terminals")
        main = None
        try:
            main = accounts.main_connection()  # the account chosen as main in the registry: its login, its password from the vault, its MetaTrader
        except (OSError, RuntimeError, ValueError) as exc:
            print(f"Compte principal du registre illisible, repli sur .env.local : {exc}")
        try:
            fetch = autopilot_runtime.mt5_fetcher(account=main)
        except (ImportError, RuntimeError) as exc:
            fetch = None
            print(f"Pilote automatique indisponible : {exc}")
        if fetch is not None:
            try:
                executor = autopilot_runtime.mt5_executor(account=main)
            except (ImportError, RuntimeError):
                executor = None
            pilot = autopilot.Autopilot(service.store, fetch=fetch,
                                        model_setup=autopilot_runtime.model_setup_provider(service),
                                        executor=executor, limits_provider=service.limits,
                                        risk_provider=lambda: service.settings()["settings"]["risk"])
            runner = autopilot.AutopilotRunner(pilot, report_dir=Path(args.database).parent / "reports")
            accounts.lock = pilot._lock  # one MetaTrader user at a time: a connection check never interrupts the pilot halfway
            service.accounts = accounts
            pilot.accounts = service.accounts  # the other connected DEMO accounts run their own switched-on systems through the pilot's loop
            if main is None:
                try:
                    login, server, _ = autopilot_runtime.credentials_from_env()
                    service.accounts.ensure_primary(login=login, server=server, terminal_path=service.accounts.primary_terminal)
                except (ValueError, RuntimeError, KeyError):
                    pass  # no account configured in .env.local either: the registry simply starts empty
            runner.start()  # follows the persisted mode: stays idle while it is "off", resumes after a restart
    server = ThreadingHTTPServer(("127.0.0.1", args.port), handler_factory(service, os.getenv("TIP_OPERATOR_KEY"), runner))
    print(f"Local API: http://127.0.0.1:{args.port} (read-only analysis, no broker orders)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
