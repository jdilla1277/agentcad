"""Loopback-only viewer process. Run via project_viewer.ensure_service()."""
from __future__ import annotations

import hashlib
import json
import re
import secrets
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from agentcad import __version__
from agentcad import project_viewer as live
from agentcad.project_viewer_page import FAVICON_SVG, PAGE
from agentcad.versioning import atomic_write_json
from agentcad import reviews
from agentcad.project import ProjectError


def _version_label(record: dict, version_key: str, version_num: int) -> str:
    label = (record.get("version_labels") or {}).get(version_key)
    if not label and (record.get("latest") or {}).get("version") == version_num:
        label = record["latest"].get("label")
    return label or f"v{version_num}"


def _ordered_versions(record: dict, *, active_version: int | None = None) -> list[dict]:
    """Return recorded build versions ordered newest-first for the live header."""
    raw_versions = record.get("versions") or {}
    parsed: list[tuple[int, str]] = []
    for key in raw_versions:
        if isinstance(key, str) and key.isdigit():
            parsed.append((int(key), key))
    parsed.sort(key=lambda item: item[0], reverse=True)
    return [
        {
            "version": num,
            "label": _version_label(record, key, num),
            "active": active_version == num,
        }
        for num, key in parsed
    ]


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, config):
        super().__init__(("127.0.0.1", config["port"]), Handler)
        self.secret = config["secret"]
        self.instance = secrets.token_hex(16)
        # Short-lived leases survive ordinary service restarts, so an open
        # command need not race an existing tab's first reconnecting heartbeat.
        self.clients = live.read_json(live.runtime_dir() / "clients.json", {})
        self.claims = {}
        self.guard = threading.Lock()

    def persist_clients(self):
        now = time.time()
        self.clients = {
            token: {client: seen for client, seen in clients.items() if 0 <= now - seen < 90}
            for token, clients in self.clients.items()
        }
        self.clients = {token: clients for token, clients in self.clients.items() if clients}
        atomic_write_json(live.runtime_dir() / "clients.json", self.clients)


class Handler(BaseHTTPRequestHandler):
    def setup(self):
        super().setup()
        self.connection.settimeout(5)

    def log_message(self, *args):
        pass  # URLs contain private project capabilities.

    def reply(self, status, body, kind="application/json"):
        data = json.dumps(body).encode() if kind == "application/json" else body
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "SAMEORIGIN")
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(data)

    def allowed(self):
        origin = f"http://127.0.0.1:{self.server.server_port}"
        if (self.headers.get("Host") != origin.removeprefix("http://")
                or self.headers.get("Origin", origin) != origin
                or self.headers.get("Sec-Fetch-Site") == "cross-site"):
            self.reply(403, {"error": "Local same-origin requests only"})
            return False
        return True

    def admin(self):
        if self.headers.get("Authorization") != f"Bearer {self.server.secret}":
            self.reply(403, {"error": "Unauthorized"})
            return False
        return True

    def evict_project_clients(self, token):
        with self.server.guard:
            removed = self.server.clients.pop(token, None)
            self.server.claims.pop(token, None)
            if removed:
                self.server.persist_clients()

    def do_GET(self):
        if not self.allowed():
            return
        path = urlsplit(self.path).path
        if path in ("/favicon.svg", "/favicon.ico"):
            self.reply(200, FAVICON_SVG.encode("utf-8"), "image/svg+xml")
            return
        if path == "/health":
            if self.admin():
                from agentcad.commands.feedback import _resolve_feedback_url

                self.reply(200, {"protocol": live.PROTOCOL, "instance": self.server.instance,
                                 "version": __version__, "cad_loaded": "OCP" in sys.modules,
                                 "feedback_recipient": _resolve_feedback_url()})
            return
        match = re.fullmatch(r"/projects/([a-f0-9]{64})/(.*)", path)
        if not match:
            self.reply(404, {"error": "Unknown project"})
            return
        token, route = match.groups()
        try:
            record = live.read_json(live.project_record(token))
            if record and (Path(record["root"]).resolve() != Path(record["root"]) or not Path(record["root"]).is_dir()):
                self.evict_project_clients(token)
                self.reply(403, {"error": "Project path changed"})
                return
            if record is None:
                self.evict_project_clients(token)
                self.reply(404, {"error": "Unknown project"})
            elif route == "":
                self.reply(200, PAGE.encode(), "text/html; charset=utf-8")
            elif route == "review/comments":
                root = self.review_root(token, record)
                if root is not None:
                    self.reply(200, {"comments": reviews.list_comments(root)})
            elif route == "feedback/policy":
                root = self.feedback_root(token, record)
                if root is not None:
                    from agentcad.feedback_policy import sharing_policy
                    from agentcad.commands.feedback import _resolve_feedback_url
                    self.reply(200, sharing_policy(root, _resolve_feedback_url()))
            elif route == "state":
                query = parse_qs(urlsplit(self.path).query)
                client = query.get("client", [""])[0]
                view_id = query.get("view", [None])[0]
                version_param = query.get("version", [None])[0]
                revision = query.get("revision", [None])[0]
                # Only unpinned live-following tabs count as reusable clients for /open.
                # Pinned ?view=, ?version=, and ?revision= tabs stay fixed and must not
                # block new builds or views from opening a live-following tab.
                is_pinned = (
                    view_id is not None
                    or version_param is not None
                    or revision is not None
                )
                if not is_pinned and re.fullmatch(r"[a-zA-Z0-9-]{1,64}", client):
                    with self.server.guard:
                        now = time.time()
                        clients = self.server.clients.setdefault(token, {})
                        clients[client] = now
                        self.server.clients[token] = {key: seen for key, seen in clients.items() if now - seen < 90}
                        self.server.claims.pop(token, None)
                        self.server.persist_clients()
                if view_id is not None:
                    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,80}", view_id):
                        self.reply(400, {"error": "Invalid canonical view id"})
                        return
                    view_item = (record.get("views") or {}).get(view_id)
                    if view_item is None:
                        self.reply(404, {"error": "Unknown viewer"})
                        return
                    self.reply(200, {
                        "latest": view_item,
                        "pinned_view": view_item,
                        "viewer_config": view_item.get("viewer_config"),
                        "latest_build": record.get("latest"),
                        "attempt": record.get("attempt"),
                        "versions": _ordered_versions(record, active_version=None),
                    })
                    return
                if version_param is not None:
                    if not re.fullmatch(r"\d+", version_param):
                        self.reply(400, {"error": "Invalid version number"})
                        return
                    if version_param not in (record.get("versions") or {}):
                        self.reply(404, {"error": "Unknown viewer"})
                        return
                    version_num = int(version_param)
                    version_item = {
                        "version": version_num,
                        "label": _version_label(record, version_param, version_num),
                        "artifact": f"artifacts/{version_param}/viewer.html",
                    }
                    self.reply(200, {
                        "latest": version_item,
                        "pinned_version": version_item,
                        "latest_build": record.get("latest"),
                        "attempt": record.get("attempt"),
                        "versions": _ordered_versions(record, active_version=version_num),
                    })
                    return
                latest_item = record.get("active") or record.get("latest") or record.get("last_view")
                result = {
                    "latest": latest_item,
                    "viewer_config": record.get("viewer_config"),
                    "viewer_config_reset_nonce": record.get("viewer_config_reset_nonce"),
                    "latest_build": record.get("latest"),
                    "attempt": record.get("attempt"),
                }
                if record.get("experimental_changes") or (revision and record.get("working_snapshots")):
                    from agentcad.working_viewer import state
                    if revision is not None and not re.fullmatch(r"r_[a-f0-9]{32}", revision):
                        self.reply(400, {"error": "Use an exact retained revision ID for a pin"})
                        return
                    result.update(state(record["root"], record, revision))
                    if revision is not None:
                        result["viewer_config"] = (record.get("revision_viewer_configs") or {}).get(revision)
                shown = result.get("latest")
                active_version = (
                    shown.get("version")
                    if isinstance(shown, dict)
                    and not shown.get("view_id")
                    and not shown.get("revision_id")
                    and isinstance(shown.get("version"), int)
                    else None
                )
                result["versions"] = _ordered_versions(record, active_version=active_version)
                self.reply(200, result)
            elif record.get("working_snapshots") and re.fullmatch(r"evidence/r_[a-f0-9]{32}\.json", route):
                from agentcad.working_viewer import evidence
                self.reply(200, evidence(record["root"], route[9:-5]))
            elif route in record.get("revision_artifacts", {}):
                from agentcad.working_viewer import artifact
                self.reply(200, artifact(record["root"], record["revision_artifacts"][route]), "text/html; charset=utf-8")
            elif (view_match := re.fullmatch(r"views/([a-zA-Z0-9_-]{1,80})/viewer\.html", route)):
                view_item = (record.get("views") or {}).get(view_match[1])
                if view_item is None:
                    self.reply(404, {"error": "Unknown viewer"})
                    return
                root = Path(record["root"])
                state_dir = root / ".agentcad"
                views_dir = state_dir / "views"
                file = root / view_item["html"]
                if (
                    root.resolve() != root
                    or state_dir.resolve() != state_dir
                    or views_dir.resolve() != views_dir
                    or file.resolve() != file
                    or not file.resolve().is_relative_to(views_dir.resolve())
                ):
                    self.reply(403, {"error": "Viewer path changed"})
                    return
                data = file.read_bytes()
                if hashlib.sha256(data).hexdigest() != view_item["sha256"]:
                    self.reply(503, {"error": "Viewer artifact changed; reopen the view"})
                    return
                self.reply(200, data, "text/html; charset=utf-8")
            else:
                artifact = re.fullmatch(r"artifacts/(\d+)/viewer.html", route)
                source = record.get("versions", {}).get(artifact[1]) if artifact else None
                if source is None:
                    self.reply(404, {"error": "Unknown viewer"})
                    return
                file = Path(source)
                root = Path(record["root"])
                # Serve only this exact registered snapshot; never source,
                # metadata, directory listings, or redirected symlinks.
                if file.resolve() != file or file.parent.parent != root or root.resolve() != root:
                    self.reply(403, {"error": "Viewer path changed"})
                    return
                self.reply(200, file.read_bytes(), "text/html; charset=utf-8")
        except (OSError, ValueError, RuntimeError, ProjectError):
            self.reply(503, {"error": "Viewer artifact unavailable; retry after rebuilding"})

    def do_POST(self):
        if not self.allowed():
            return
        feedback = re.fullmatch(r"/projects/([a-f0-9]{64})/feedback/(policy|diagnostics)", urlsplit(self.path).path)
        if feedback:
            self.feedback_post(*feedback.groups())
            return
        review = re.fullmatch(r"/projects/([a-f0-9]{64})/review/(.*)", urlsplit(self.path).path)
        if review:
            self.review_post(*review.groups())
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 <= length <= 4096:
                raise ValueError()
            payload = json.loads(self.rfile.read(length))
            route = urlsplit(self.path).path
            leaving = re.fullmatch(r"/projects/([a-f0-9]{64})/leave", route)
            if leaving:
                client = payload.get("client", "")
                if not isinstance(client, str):
                    raise ValueError()
                with self.server.guard:
                    self.server.clients.get(leaving[1], {}).pop(client, None)
                    self.server.persist_clients()
                self.reply(200, {"status": "disconnected"})
                return
            if not self.admin():
                return
            if route == "/stop":
                self.reply(200, {"status": "stopping"})
                threading.Thread(target=self.server.shutdown, daemon=True).start()
                return
            token = payload.get("project", "")
            if not re.fullmatch(r"[a-f0-9]{64}", token):
                raise ValueError()
            record = live.read_json(live.project_record(token), {})
            if not record.get("latest") and not record.get("experimental_changes") and not record.get("views"):
                self.reply(404, {"error": "Unknown project"})
                return
            with self.server.guard:
                now = time.monotonic()
                if route == "/open":
                    reused = (any(0 <= time.time() - seen < 90 for seen in self.server.clients.get(token, {}).values())
                              or now - self.server.claims.get(token, float('-inf')) < 5)
                    if not reused:
                        self.server.claims[token] = now
                    self.reply(200, {"reused": reused, "version": (record.get("latest") or {}).get("version")})
                elif route == "/release":
                    self.server.claims.pop(token, None)
                    self.reply(200, {"status": "released"})
                else:
                    self.reply(404, {"error": "Unknown operation"})
        except (ValueError, TypeError, AttributeError):
            self.reply(400, {"error": "Invalid request"})

    def feedback_root(self, token, record):
        if not secrets.compare_digest(self.headers.get("X-AgentCAD-Feedback-Token", ""), token):
            self.reply(403, {"error": "Invalid feedback capability"})
            return None
        if not record:
            self.reply(404, {"error": "Unknown project"})
            return None
        root = Path(record["root"])
        for path in (root, root / ".agentcad", root / ".agentcad/feedback-sharing.json", root / ".agentcad/feedback"):
            if path.resolve() != path:
                self.reply(403, {"error": "Feedback path changed"})
                return None
        if not root.is_dir():
            self.reply(403, {"error": "Project path changed"})
            return None
        return root

    def feedback_post(self, token, route):
        try:
            root = self.feedback_root(token, live.read_json(live.project_record(token)))
            if root is None:
                return
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 2_000_000:
                raise ValueError("Feedback request is too large or empty")
            body = json.loads(self.rfile.read(length))
            if not isinstance(body, dict) or body.get("human_authorized") is not True:
                raise ValueError("Explicit human authorization is required")
            from agentcad.commands.feedback import _resolve_feedback_url, _send_remote, deliver_payload
            # A choice is valid only for the recipient displayed to the human.
            if body.get("recipient") != _resolve_feedback_url():
                raise ValueError("Recipient changed; review the sharing panel again")
            if route == "policy":
                from agentcad.feedback_policy import set_sharing_policy
                self.reply(200, set_sharing_policy(root, _resolve_feedback_url(), body.get("enabled")))
            else:
                payload = body.get("payload")
                if not isinstance(payload, dict) or not payload:
                    raise ValueError("Reviewed diagnostic payload must be a nonempty JSON object")
                self.reply(200, deliver_payload(root, payload, _send_remote))
        except (ValueError, TypeError) as exc:
            self.reply(400, {"error": str(exc)})
        except OSError:
            self.reply(503, {"error": "Feedback unavailable; retry shortly"})

    def review_root(self, token, record):
        # A project capability grants access only to that project's reviews.
        if not secrets.compare_digest(self.headers.get("X-AgentCAD-Review-Token", ""), token):
            self.reply(403, {"message": "Invalid review capability"})
            return None
        if not record:
            self.reply(404, {"message": "Unknown project"})
            return None
        root = Path(record["root"])
        if root.resolve() != root or not root.is_dir():
            self.reply(403, {"message": "Project path changed"})
            return None
        for path in (
            root / ".agentcad", root / ".agentcad/reviews",
            root / ".agentcad/reviews/comments.json",
            root / ".agentcad/reviews/screenshots", root / ".agentcad/reviews-write.lock",
        ):
            if path.resolve() != path:
                self.reply(403, {"message": "Review path changed"})
                return None
        return root

    def review_post(self, token, route):
        try:
            root = self.review_root(token, live.read_json(live.project_record(token)))
            if root is None:
                return
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 2_000_000:
                raise ValueError("Review request is too large or empty")
            payload = json.loads(self.rfile.read(length))
            if not isinstance(payload, dict):
                raise ValueError("Review request must be an object")
            if route == "comments":
                comment = reviews.create_comment(
                    root, payload, status="open" if payload.get("send") is True else "draft"
                )
                self.reply(201, {"comment": comment})
                return
            if route == "submit":
                self.reply(200, reviews.submit_drafts(root, payload.get("comment_ids")))
                return
            match = re.fullmatch(r"comments/(C\d+)/(update|delete|reply|resolve|reopen)", route)
            if not match:
                self.reply(404, {"message": "Unknown review operation"})
                return
            comment_id, action = match.groups()
            if action == "update":
                comment = reviews.update_draft_comment(root, comment_id, payload)
            elif action == "delete":
                comment = reviews.delete_draft_comment(root, comment_id)
            elif action == "reply":
                comment = reviews.reply_to_comment(root, comment_id, payload.get("message", ""), actor="human")
            else:
                comment = reviews.transition_comment(root, comment_id, action, actor="human", message=payload.get("message"))
            self.reply(200, {"comment": comment})
        except KeyError:
            self.reply(404, {"message": "Comment not found"})
        except ValueError as exc:
            self.reply(400, {"message": str(exc)})
        except TypeError:
            self.reply(400, {"message": "Invalid comment request"})
        except OSError:
            self.reply(503, {"message": "Review unavailable; retry shortly"})


def main():
    # An OS lock is held for the process lifetime, including socket shutdown.
    with live.locked("service"):
        config = live.configuration()
        with Server(config) as server:
            config["port"] = server.server_port
            with live.locked():
                atomic_write_json(live.runtime_dir() / "config.json", config)
            server.serve_forever(poll_interval=0.1)


if __name__ == "__main__":
    main()
