"""Bounded HTTPS adapter shared by the cloud CLI and local MCP tools."""

from __future__ import annotations

from decimal import Decimal
import hashlib
import ipaddress
import json
import os
import re
import tempfile
import time
import uuid
from pathlib import Path, PurePosixPath
from urllib.parse import quote, unquote, urlsplit
from agentcad import __version__

JSON_LIMIT = 8 * 1024 * 1024
SCRIPT_LIMIT = SPEC_LIMIT = 256 * 1024
IMPORT_LIMIT = 20 * 1024 * 1024
STEP_LIMIT = 150 * 1024 * 1024
MESH_LIMIT = 32 * 1024 * 1024
ACTIVITY_CURSOR = re.compile(r"^[0-9]{20}_job_[0-9a-f]{24}\.json$")
PERSONAL_KEY = re.compile(r"^acad_sk_[0-9a-f]{24}\.[A-Za-z0-9_-]{43}$")
MESH_FORMATS = {"stl", "obj", "glb"}
OPERATIONS = {"billing_prices", "billing_top_up", "billing_top_up_status", "billing", "billing_statement", "create_project", "projects", "project", "run", "import_step", "measure", "inspect",
              "check_spec", "render", "diff", "export", "job", "download", "activity", "stage", "change", "change_download", "retention", "retention_preview", "retention_set"}


class CloudError(Exception):
    def __init__(self, reason, message, **details):
        super().__init__(message)
        self.reason, self.message, self.details = reason, message, details

    def payload(self, operation):
        return {"command": "cloud", "mode": "cloud", "operation": operation, "status": "error",
                "reason": self.reason, "message": self.message, **self.details,
                "more_at": "agentcad docs cloud"}


def _id(value, prefix):
    if not isinstance(value, str) or not re.fullmatch(prefix + r"_[0-9a-f]{24}", value):
        raise CloudError("invalid_reference", f"Use the returned {prefix} ID, not a local path.")
    return value


def _version(value):
    if type(value) is not int or value < 1:
        raise CloudError("invalid_version", "Version must be a positive integer.")
    return value


def _local_path(value, cwd=None):
    if not isinstance(value, str) or not value or "\x00" in value:
        raise CloudError("invalid_file", "Supply an explicit local file path.")
    base = Path(cwd).expanduser().resolve() if cwd else Path.cwd()
    if not base.is_dir():
        raise CloudError("invalid_directory", "cwd must name an existing directory.")
    path = Path(value).expanduser()
    return path if path.is_absolute() else base / path


def _input(value, limit, cwd=None, suffixes=None):
    path = _local_path(value, cwd)
    try:
        if not path.is_file():
            raise CloudError("invalid_file", "The selected file is missing or is not a regular file.")
        if suffixes and path.suffix.lower() not in suffixes:
            raise CloudError("invalid_file", "Use a file ending in " + " or ".join(suffixes) + ".")
        with path.open("rb") as source:
            data = source.read(limit + 1)
    except OSError:
        raise CloudError("invalid_file", "The selected file could not be read.") from None
    if not data or len(data) > limit:
        raise CloudError("invalid_file", f"The file must be nonempty and no larger than {limit} bytes.")
    if len(path.name) > 128 or not path.name.isprintable() or "\\" in unquote(path.name) or "/" in unquote(path.name):
        raise CloudError("invalid_file", "Use a simple filename no longer than 128 characters.")
    return path.name, data


class CloudClient:
    def __init__(self, api_url, key_id, secret, *, credential=None, transport=None):
        try:
            parsed = urlsplit(api_url)
            loopback = parsed.hostname == "localhost"
            try:
                loopback = loopback or ipaddress.ip_address(parsed.hostname).is_loopback
            except ValueError:
                pass
            valid = (isinstance(api_url, str) and api_url.isprintable() and api_url.strip() == api_url
                     and parsed.hostname and parsed.port != 0 and parsed.username is None and parsed.password is None
                     and parsed.path in {"", "/"} and not parsed.query and not parsed.fragment
                     and (parsed.scheme == "https" or (parsed.scheme == "http" and loopback)))
        except (ValueError, TypeError):
            valid = False
        if not valid:
            raise CloudError("invalid_config", "AGENTCAD_API_URL must be an HTTPS origin without credentials, a path, query, or fragment. HTTP is allowed only for loopback development.")
        if credential is not None:
            from agentcad.account import CREDENTIAL
            if not isinstance(credential, str) or not (CREDENTIAL.fullmatch(credential) or PERSONAL_KEY.fullmatch(credential)):
                raise CloudError("invalid_config", "Use an API key from account settings or reconnect with agentcad account connect.")
        elif not isinstance(key_id, str) or not re.fullmatch(r"key_[0-9a-f]{24}", key_id) or not isinstance(secret, str) or not 20 <= len(secret) <= 128:
            raise CloudError("invalid_config", "Set the issued AGENTCAD_KEY_ID and AGENTCAD_KEY_SECRET in the process environment.")
        try:
            import httpx
        except ImportError:
            raise CloudError("missing_dependency", "Install the cloud extra: pip install 'agentcad[cloud]' (included with agentcad[mcp]).") from None
        self.httpx, self.secret = httpx, credential or secret
        headers = {"Authorization": "Bearer " + credential} if credential else {"X-AgentCAD-Key-ID": key_id, "X-AgentCAD-Key-Secret": secret}
        self.http = httpx.Client(base_url=api_url.rstrip("/"), transport=transport, timeout=30,
                                 follow_redirects=False, headers={**headers,
                                 "X-AgentCAD-Client-Mode": "api", "X-AgentCAD-Client-Version": __version__,
                                 "X-AgentCAD-Client-Source": "api"})

    @classmethod
    def from_env(cls):
        values = [os.environ.get(name) for name in ("AGENTCAD_API_URL", "AGENTCAD_KEY_ID", "AGENTCAD_KEY_SECRET")]
        personal_key = os.environ.get("AGENTCAD_API_KEY")
        if personal_key is not None:
            if not values[0] or any(values[1:]):
                raise CloudError("invalid_config", "Set AGENTCAD_API_URL and AGENTCAD_API_KEY together; unset pilot KEY_ID and KEY_SECRET when using a personal key.")
            return cls(values[0], None, None, credential=personal_key)
        if not any(values[1:]):
            from agentcad.account import AccountState, AccountError
            try:
                saved = AccountState().load()
            except AccountError as error:
                raise CloudError(error.reason, error.message) from None
            if saved.get("credential"):
                if values[0] and values[0].rstrip("/") != saved.get("api_url"):
                    raise CloudError("profile_origin_mismatch", "The saved connection belongs to another cloud API. Use its original API or a separate AGENTCAD_ACCOUNT_STATE profile.")
                return cls(saved.get("api_url"), None, None, credential=saved["credential"])
        if not all(values):
            raise CloudError("missing_config", "Run agentcad account connect, approve in the browser, then agentcad account status. Existing pilot credentials can still use AGENTCAD_API_URL, AGENTCAD_KEY_ID, and AGENTCAD_KEY_SECRET.")
        return cls(*values)

    @staticmethod
    def _topup_result(data, *, expected_environment, require_link=True):
        if data.get("status") != "success" or data.get("currency") != "USD" or data.get("environment") != expected_environment or not isinstance(data.get("top_up_id"), str) or not re.fullmatch(r"tup_[0-9a-f]{24}", data["top_up_id"]) or data.get("checkout_state") not in {"creating", "open", "paid", "expired"} or not isinstance(data.get("amount_usd"), str) or not re.fullmatch(r"(?:0|[1-9]\d{0,3})(?:\.\d{1,2})?", data["amount_usd"]):
            raise CloudError("invalid_checkout_response", "The service did not return a verified checkout.")
        url = data.get("checkout_url")
        if url is not None:
            if not isinstance(url, str):
                raise CloudError("invalid_checkout_response", "The checkout link could not be verified.")
            parsed = urlsplit(url)
            if parsed.scheme != "https" or parsed.netloc != "checkout.stripe.com" or parsed.username or parsed.password:
                raise CloudError("invalid_checkout_response", "The checkout link could not be verified.")
        elif require_link:
            raise CloudError("invalid_checkout_response", "The checkout link could not be verified.")
        return data

    def billing_top_up(self, amount_usd, idempotency_key, accepted_credit_terms_version, *, test_mode=False):
        if type(test_mode) is not bool or not isinstance(amount_usd, str) or not re.fullmatch(r"(?:0|[1-9]\d{0,3})(?:\.\d{1,2})?", amount_usd) or not Decimal("10") <= Decimal(amount_usd) <= Decimal("1000") or not isinstance(idempotency_key, str) or not re.fullmatch(r"[A-Za-z0-9_.:-]{16,128}", idempotency_key) or not isinstance(accepted_credit_terms_version, str) or not 1 <= len(accepted_credit_terms_version) <= 80:
            raise CloudError("invalid_top_up", "Use a USD amount from 10 to 1000, a saved 16–128 character request key, and the reviewed credit terms version.")
        expected_environment = "test" if test_mode else "live"
        try:
            payload = {"amount_usd": amount_usd, "idempotency_key": idempotency_key, "accepted_credit_terms_version": accepted_credit_terms_version}
            if test_mode:
                payload["test_mode"] = True
            data = self._topup_result(self._request("POST", "/v1/billing/top-ups", json=payload), expected_environment=expected_environment)
            if Decimal(data["amount_usd"]) != Decimal(amount_usd):
                raise CloudError("invalid_checkout_response", "The checkout amount does not match the reviewed amount.")
            return data
        except CloudError as error:
            error.details.update(idempotency_key=idempotency_key, test_mode=test_mode)
            raise

    def billing_top_up_status(self, top_up_id, *, test_mode=False):
        if type(test_mode) is not bool or not isinstance(top_up_id, str) or not re.fullmatch(r"tup_[0-9a-f]{24}", top_up_id):
            raise CloudError("invalid_top_up", "Use the top_up_id returned by checkout.")
        expected_environment = "test" if test_mode else "live"
        params = {"test_mode": "true"} if test_mode else None
        data = self._topup_result(self._request("GET", "/v1/billing/top-ups/" + top_up_id, params=params), expected_environment=expected_environment, require_link=False)
        if data["top_up_id"] != top_up_id or not isinstance(data.get("credited_usd"), str) or not re.fullmatch(r"(?:0|[1-9]\d{0,3})(?:\.\d{1,2})?", data["credited_usd"]) or type(data.get("dispute_open")) is not bool:
            raise CloudError("invalid_checkout_response", "The service did not return a verified payment receipt.")
        if Decimal(data["credited_usd"])>Decimal(data["amount_usd"]) or (data["checkout_state"]!="paid" and Decimal(data["credited_usd"])!=0):
            raise CloudError("invalid_checkout_response", "The payment receipt has inconsistent confirmation.")
        return data

    def billing_prices(self):
        """Read the published compute rate and maximum charge before submitting."""
        return self._request("GET", "/v1/billing/prices")

    def billing(self):
        """Read USD promotional/paid credit separately. A read never starts payment."""
        data = self._request("GET", "/v1/billing")
        amounts = ["signup_credit_usd", "trial_credit_usd", "paid_credit_usd", "reserved_credit_usd", "available_credit_usd", "amount_due_usd", "payment_shortfall_usd"]
        if data.get("status") != "success" or data.get("currency") != "USD" or data.get("environment") != "live" or type(data.get("spending_blocked")) is not bool or data.get("billing_mode") not in {"trial", "prepaid", "free_preview"} or type(data.get("payments_enabled")) is not bool or any(not isinstance(data.get(k), str) or not re.fullmatch(r"(?:0|[1-9]\d{0,17})(?:\.\d{1,12})?", data[k]) for k in amounts):
            raise CloudError("invalid_billing_response", "The service did not return a verified balance. Retry the same read; no payment was started.")
        return data

    def billing_statement(self, limit=50, before=None):
        if type(limit) is not int or not 1 <= limit <= 100 or (before is not None and (not isinstance(before, str) or not re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{6}Z\|[A-Za-z0-9_.:-]{1,128}", before))):
            raise CloudError("invalid_billing_query", "Use a limit from 1 to 100 and the exact returned next_cursor.")
        data = self._request("GET", "/v1/billing/statement", params={"limit": limit, **({"before": before} if before else {})})
        if data.get("status") != "success" or data.get("currency") != "USD" or not isinstance(data.get("entries"), list) or len(data["entries"]) > limit or (data.get("next_cursor") is not None and not isinstance(data["next_cursor"], str)):
            raise CloudError("invalid_billing_response", "The service did not return a verified statement. Retry the same read.")
        return data

    def retention(self):
        return self._request("GET", "/v1/retention")

    def retention_preview(self, delete_after_seconds):
        self._retention_duration(delete_after_seconds)
        return self._request("POST", "/v1/retention/preview", json={"delete_after_seconds": delete_after_seconds})

    @staticmethod
    def _retention_duration(value):
        if value is not None and (type(value) is not int or value not in (3600, 86400, 604800, 2592000)):
            raise CloudError("invalid_retention", "Use 3600, 86400, 604800, 2592000 seconds, or null for Keep.")

    def retention_set(self, delete_after_seconds, expected_revision, confirmation):
        self._retention_duration(delete_after_seconds)
        if type(expected_revision) is not int or expected_revision < 0 or not isinstance(confirmation, str) or not re.fullmatch(r"[0-9a-f]{64}", confirmation):
            raise CloudError("invalid_retention_confirmation", "Use the revision and confirmation returned by a fresh policy preview.")
        return self._request("PUT", "/v1/retention", json={"delete_after_seconds": delete_after_seconds,
            "expected_revision": expected_revision, "confirmation": confirmation})

    def activity(self, limit=25, cursor=None):
        if type(limit) is not int or not 1 <= limit <= 100 or (cursor is not None and (not isinstance(cursor, str) or not ACTIVITY_CURSOR.fullmatch(cursor))):
            raise CloudError("invalid_activity_query", "Use a limit from 1 to 100 and the returned activity cursor.")
        data = self._request("GET", "/v1/activity", params={"limit": limit, **({"cursor": cursor} if cursor else {})})
        next_cursor = data.get("next_cursor")
        if not isinstance(data.get("items"), list) or len(data["items"]) > limit or (next_cursor is not None and (not isinstance(next_cursor, str) or not ACTIVITY_CURSOR.fullmatch(next_cursor))):
            raise CloudError("invalid_response", "The activity response is invalid. Retry the same request.")
        if next_cursor:
            data["next_actions"] = [f"agentcad cloud activity --limit {limit} --cursor {next_cursor}"]
        data["more_at"] = "agentcad docs cloud"
        return data

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.http.close()

    def _redact(self, value):
        if isinstance(value, str):
            return value.replace(self.secret, "<redacted>")
        if isinstance(value, dict):
            return {self._redact(key): self._redact(item) for key, item in value.items()}
        if isinstance(value, list):
            return [self._redact(item) for item in value]
        return value

    def _response_error(self, response, raw):
        if 300 <= response.status_code < 400:
            raise CloudError("redirect_not_allowed", "The API redirected the request. Check AGENTCAD_API_URL; credentials were not forwarded.", http_status=response.status_code)
        if response.is_error:
            try:
                detail = json.loads(raw).get("detail", "API request rejected")
            except (ValueError, AttributeError, RecursionError):
                detail = "API request rejected"
            reason = detail.get("reason", "http_error") if isinstance(detail, dict) else "http_error"
            message = detail.get("message", "API request rejected") if isinstance(detail, dict) else str(detail)
            details = {"http_status": response.status_code}
            if response.status_code == 402 and isinstance(detail, dict) and isinstance(detail.get("billing"), dict):
                details["billing"] = self._redact(detail["billing"])
            raise CloudError(self._redact(str(reason))[:80], self._redact(str(message))[:500], **details)

    def _request(self, method, path, **kwargs):
        try:
            with self.http.stream(method, path, **kwargs) as response:
                raw = bytearray()
                for chunk in response.iter_bytes():
                    raw.extend(chunk)
                    if len(raw) > JSON_LIMIT:
                        raise CloudError("response_too_large", "API JSON exceeds the 8 MiB client limit.")
                self._response_error(response, raw)
                try:
                    result = json.loads(raw)
                    if not isinstance(result, dict):
                        raise ValueError()
                    json.dumps(result, allow_nan=False)
                except (ValueError, UnicodeError, RecursionError):
                    raise CloudError("invalid_response", "The API did not return a finite JSON object.") from None
                return self._redact(result)
        except self.httpx.HTTPError:
            reason = "request_outcome_unknown" if method == "POST" else "request_failed"
            raise CloudError(reason, "The API response was not received. Retry the same submission with its idempotency key; poll the same job rather than submitting again.") from None

    def _project_route(self, project):
        return f"/v1/projects/{_id(project, 'prj')}"

    def _version_route(self, project, version):
        return self._project_route(project) + f"/versions/{_version(version)}"

    def _submit(self, path, *, kind, idempotency_key=None, **kwargs):
        retry_key = uuid.uuid4().hex if idempotency_key is None else idempotency_key
        if not isinstance(retry_key, str) or not re.fullmatch(r"[A-Za-z0-9._:-]{1,128}", retry_key):
            raise CloudError("invalid_idempotency_key", "Use 1 to 128 letters, digits, or . _ : - for the retry key.")
        try:
            result = self._request("POST", path, headers={"Idempotency-Key": retry_key}, **kwargs)
            if (result.get("status") not in {"queued", "running", "succeeded", "failed"}
                    or result.get("kind") != kind):
                raise CloudError("invalid_response", "The API did not return the expected cloud job.")
            try:
                _id(result.get("id"), "job")
                _id(result.get("project_id"), "prj")
                if result["project_id"] != path.split("/")[3]:
                    raise CloudError("invalid_response", "The API returned a job for another project.")
            except CloudError:
                raise CloudError("invalid_response", "The API returned an invalid project or job reference.") from None
        except CloudError as exc:
            exc.details["idempotency_key"] = self._redact(retry_key)
            raise
        result["idempotency_key"] = retry_key
        if result.get("id"):
            result.update(next_actions=[f"agentcad cloud job {result['project_id']} {result['id']} --wait"], more_at="agentcad docs cloud")
        return result

    def create_project(self, name, runtime="build123d"):
        if not isinstance(name, str) or not name.strip() or len(name) > 100 or runtime not in {"build123d", "cadquery"}:
            raise CloudError("invalid_project", "Supply a short project name and runtime build123d or cadquery.")
        try:
            return self._request("POST", "/v1/projects", json={"name": name, "runtime": runtime})
        except CloudError as exc:
            if exc.reason == "request_outcome_unknown":
                exc.message = "Project creation may have succeeded. Check cloud_projects before creating another project."
            raise

    def projects(self):
        return self._request("GET", "/v1/projects")

    def project(self, project):
        return self._request("GET", self._project_route(project))

    def run(self, project, script, label, *, cwd=None, idempotency_key=None, export_glb=False):
        route = self._project_route(project)
        if not isinstance(label, str) or not re.fullmatch(r"[A-Za-z](?:[A-Za-z0-9 _-]{0,62}[A-Za-z0-9_-])?", label):
            raise CloudError("invalid_label", "Use 1 to 64 ASCII letters, digits, spaces, _ or -; start with a letter and do not end with a space.")
        if type(export_glb) is not bool:
            raise CloudError("invalid_export", "export_glb must be a boolean.")
        name, data = _input(script, SCRIPT_LIMIT, cwd, (".py",))
        try:
            data.decode("utf-8")
            if b"\x00" in data:
                raise ValueError()
        except (ValueError, UnicodeError):
            raise CloudError("invalid_script", "The script must be UTF-8 Python source without NUL bytes.") from None
        result = self._submit(route + "/runs", kind="run", idempotency_key=idempotency_key,
                              data={"label": label, **({"export_glb": "true"} if export_glb else {})},
                              files={"file": (name, data, "text/x-python")})
        if export_glb and result.get("export_glb") is not True:
            raise CloudError("build_export_unconfirmed",
                             "The host did not confirm the GLB request. Preserve this job and poll it; do not submit another build. Use a matching host build for build-time GLB.",
                             job=result, idempotency_key=result["idempotency_key"])
        return result

    @staticmethod
    def _changes_opt_in(experimental_changes):
        if experimental_changes is not True:
            raise CloudError("experimental_changes_required", "WIP: explicitly supply experimental_changes=true on every change call.")

    def stage(self, project, script, label, *, cwd=None, idempotency_key=None,
              experimental_changes=False, requirements_file=None):
        """Submit one staged attempt; preserve the caller-known key before network work."""
        self._changes_opt_in(experimental_changes)
        if not isinstance(idempotency_key, str) or not re.fullmatch(r"[A-Za-z0-9._:-]{1,128}", idempotency_key):
            raise CloudError("invalid_idempotency_key", "Save and supply an Idempotency-Key before submitting a staged change.")
        route = self._project_route(project)
        if not isinstance(label, str) or not re.fullmatch(r"[A-Za-z](?:[A-Za-z0-9 _-]{0,62}[A-Za-z0-9_-])?", label):
            raise CloudError("invalid_label", "Use a short run label starting with a letter and without trailing spaces.")
        name, source = _input(script, SCRIPT_LIMIT, cwd, (".py",))
        try:
            source.decode("utf-8")
            if b"\x00" in source:
                raise ValueError()
        except (ValueError, UnicodeError):
            raise CloudError("invalid_script", "Supply nonempty UTF-8 Python without NUL bytes.") from None
        data = {"label": label, "experimental_changes": "true"}
        if requirements_file is not None:
            _, raw = _input(requirements_file, SPEC_LIMIT, cwd)
            try:
                requirements = json.loads(raw)
                if not isinstance(requirements, dict):
                    raise ValueError()
                encoded = json.dumps(requirements, allow_nan=False)
                if len(encoded.encode()) > SPEC_LIMIT:
                    raise ValueError()
            except (ValueError, UnicodeError, RecursionError):
                raise CloudError("invalid_requirements", "Requirements must be a finite JSON object no larger than 256 KiB.") from None
            data["requirements"] = encoded
        result = self._submit(route + "/changes/runs", kind="staged_run", idempotency_key=idempotency_key,
                              data=data, files={"file": (name, source, "text/x-python")})
        result["next_actions"] = [f"agentcad cloud job {project} {result['id']} --wait --experimental-changes"]
        return result

    def change(self, project, revision, *, experimental_changes=False):
        self._changes_opt_in(experimental_changes)
        if not isinstance(revision, str) or not re.fullmatch(r"r_[0-9a-f]{32}", revision):
            raise CloudError("invalid_revision", "Use the returned retained revision ID.")
        result = self._request("GET", self._project_route(project) + f"/changes/{revision}?experimental_changes=true")
        if (result.get("revision_id") != revision or result.get("project_id") != project
                or result.get("promotion_mode") != "staged" or result.get("current_advanced") is not False):
            raise CloudError("invalid_response", "The API returned a mismatched staged revision.")
        return result

    def change_download(self, project, revision, destination, *, kind="step", cwd=None,
                        overwrite=False, experimental_changes=False):
        self._changes_opt_in(experimental_changes)
        if kind not in {"step", "source"} or type(overwrite) is not bool:
            raise CloudError("invalid_artifact", "Choose diagnostic step or saved source, with boolean overwrite.")
        route = self._project_route(project) + f"/changes/{revision}"
        if not isinstance(revision, str) or not re.fullmatch(r"r_[0-9a-f]{32}", revision):
            raise CloudError("invalid_revision", "Use the returned retained revision ID.")
        try:
            artifact = self._request("GET", route + f"/artifact-info/{kind}?experimental_changes=true")
            if (artifact.get("project_id") != project or artifact.get("revision_id") != revision
                    or artifact.get("kind") != kind):
                raise CloudError("invalid_artifact", "The API returned mismatched artifact metadata.")
            experimental = artifact.get("experimental_changes")
        except CloudError as error:
            if error.details.get("http_status") != 404:
                raise
            # Compatibility with the original staged API. New hosts expose an
            # artifact-only metadata read, independent of receipt availability.
            change = self.change(project, revision, experimental_changes=True)
            artifact = change.get("artifacts", {}).get("geometry" if kind == "step" else "source")
            experimental = change.get("experimental_changes")
        if not isinstance(artifact, dict) or artifact.get("available") is not True:
            raise CloudError("artifact_unavailable", "This candidate has no available artifact of that kind; accepted geometry is never substituted.")
        path, digest, size = (artifact.get(k) for k in ("path", "sha256", "size_bytes"))
        limit = STEP_LIMIT if kind == "step" else SCRIPT_LIMIT
        if (not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest)
                or type(size) is not int or not 0 < size <= limit):
            raise CloudError("invalid_artifact", "The API returned an invalid retained artifact binding.")
        suffix = "geometry/output.step" if kind == "step" else "source.py"
        route = self._project_route(project) + f"/changes/{revision}/artifacts/{suffix}?experimental_changes=true"
        result = self._download_artifact(route, project, destination, kind=kind, cwd=cwd, overwrite=overwrite,
                                         limit=limit, expected_hash=digest, expected_size=size)
        return {**result, "revision_id": revision, "diagnostic": True,
                "experimental_changes": experimental}

    def import_step(self, project, file, *, cwd=None, idempotency_key=None):
        route = self._project_route(project)
        name, data = _input(file, IMPORT_LIMIT, cwd, (".step", ".stp"))
        return self._submit(route + "/imports", kind="import", idempotency_key=idempotency_key,
                            files={"file": (name, data, "model/step")})

    def measure(self, project, version):
        return self._request("GET", self._version_route(project, version) + "/measure")

    def export(self, project, version, formats, *, idempotency_key=None):
        route = self._version_route(project, version)
        if (not isinstance(formats, list) or not 1 <= len(formats) <= 3
                or any(not isinstance(fmt, str) or fmt not in MESH_FORMATS for fmt in formats)
                or len(set(formats)) != len(formats)):
            raise CloudError("invalid_formats", "Choose each format once from stl, obj, glb; supply a nonempty list.")
        return self._submit(route + "/exports", kind="export", idempotency_key=idempotency_key,
                            json={"formats": sorted(formats)})

    def inspect(self, project, version, *, ids=False, summary=False, limit=100, validate_only=False, idempotency_key=None):
        route = self._version_route(project, version)
        if any(type(value) is not bool for value in (ids, summary, validate_only)) or type(limit) is not int or not 1 <= limit <= 1000 or (validate_only and (ids or summary)):
            raise CloudError("invalid_options", "Use boolean inspection options and limit 1 to 1000; validate_only cannot be combined with ids or summary.")
        return self._submit(route + "/inspect", kind="inspect", idempotency_key=idempotency_key,
                            json={"ids": ids, "summary": summary, "limit": limit, "validate_only": validate_only})

    def check_spec(self, project, version, spec_file, *, cwd=None, idempotency_key=None):
        route = self._version_route(project, version)
        _, data = _input(spec_file, SPEC_LIMIT, cwd)
        try:
            spec = json.loads(data)
            if not isinstance(spec, dict):
                raise ValueError()
            json.dumps(spec, allow_nan=False)
        except (ValueError, UnicodeError, RecursionError):
            raise CloudError("invalid_spec", "The selected spec must be a finite JSON object.") from None
        return self._submit(route + "/check-spec", kind="check_spec", idempotency_key=idempotency_key, json=spec)

    def render(self, project, version, *, idempotency_key=None):
        return self._submit(self._version_route(project, version) + "/render", kind="render", idempotency_key=idempotency_key, json={})

    def diff(self, project, from_version, to_version, *, idempotency_key=None):
        route = self._project_route(project)
        return self._submit(route + "/diff", kind="diff", idempotency_key=idempotency_key,
                            json={"from_version": _version(from_version), "to_version": _version(to_version)})

    def job(self, project, job, *, wait_seconds=0, experimental_changes=False):
        route = self._project_route(project) + f"/jobs/{_id(job, 'job')}"
        if type(wait_seconds) is not int or not 0 <= wait_seconds <= 60:
            raise CloudError("invalid_wait", "wait_seconds must be an integer from 0 to 60. Poll the same job again if it is still running.")
        if type(experimental_changes) is not bool:
            raise CloudError("invalid_options", "experimental_changes must be a boolean.")
        flag = "?experimental_changes=true" if experimental_changes else ""
        deadline = time.monotonic() + wait_seconds
        result = None
        while True:
            timeout = min(30, max(0.1, deadline - time.monotonic())) if wait_seconds else 30
            try:
                result = self._request("GET", route + flag, timeout=timeout)
            except CloudError as exc:
                # A final bounded GET can outlast the remaining wait window.
                # Preserve only an actual authorized pending response, as the
                # hosted MCP bridge does; the caller can poll the same job again.
                if (result is not None and result.get("status") in {"queued", "running"} and wait_seconds
                        and time.monotonic() >= deadline and exc.reason == "request_failed"
                        and exc.details.get("http_status") is None):
                    break
                raise

            if result.get("status") in {"succeeded", "failed"} or time.monotonic() >= deadline:
                break
            time.sleep(min(2, max(0, deadline - time.monotonic())))
            if time.monotonic() >= deadline:
                break
        if result.get("kind") == "staged_run" and result.get("revision_id"):
            try:
                result["change"] = self.change(project, result["revision_id"], experimental_changes=experimental_changes)
            except CloudError as exc:
                exc.details["job"] = result
                raise
        if result.get("status") == "succeeded":
            try:
                if result.get("result_url"):
                    result["result"] = self._request("GET", route + "/result")
                elif result.get("measure_url"):
                    result["measurement"] = self.measure(project, result.get("version"))
            except CloudError as exc:
                exc.details["job"] = result
                raise
        elif result.get("status") in {"queued", "running"}:
            result.update(next_actions=[f"agentcad cloud job {project} {job} --wait" + (" --experimental-changes" if experimental_changes else "")], more_at="agentcad docs cloud")
        return result

    def download(self, project, destination, *, job=None, kind="step", version=None, path=None, cwd=None, overwrite=False):
        route = self._project_route(project)
        if kind not in {"step", "render", "report"} | MESH_FORMATS or type(overwrite) is not bool:
            raise CloudError("invalid_artifact", "Choose artifact kind step, render, report, stl, obj, or glb.")
        if job is not None:
            if version is not None or path is not None:
                raise CloudError("invalid_artifact", "Choose a job or a version/path reference, not both.")
            _id(job, "job")
            if kind == "step":
                record = self._request("GET", route + f"/jobs/{job}")
                artifact = record.get("artifact", {})
                if record.get("status") != "succeeded" or artifact.get("project") != project:
                    raise CloudError("artifact_unavailable", "This job has no completed STEP download.")
                version, path = artifact.get("version"), artifact.get("path")
            else:
                filename = "output." + kind if kind in MESH_FORMATS else "iso.png" if kind == "render" else "result.json"
                route += f"/jobs/{job}/artifacts/" + filename
        elif version is None or path is None or kind != "step":
            raise CloudError("invalid_artifact", "STEP needs a version/path reference or job ID; render/report/mesh needs a job ID.")
        if kind == "step":
            _version(version)
            if (not isinstance(path, str) or len(path) > 256 or "\\" in path or path.startswith("/")
                    or any(part in {".", ".."} for part in path.split("/")) or path != PurePosixPath(path).as_posix()
                    or not path.endswith("/output.step")):
                raise CloudError("invalid_artifact", "Use the returned version-relative output.step path.")
            route += f"/versions/{version}/artifacts/{quote(path, safe='/')}"
        limit = STEP_LIMIT if kind == "step" else MESH_LIMIT if kind in MESH_FORMATS else JSON_LIMIT
        return self._download_artifact(route, project, destination, kind=kind, cwd=cwd, overwrite=overwrite, limit=limit)

    def _download_artifact(self, route, project, destination, *, kind, cwd, overwrite, limit,
                           expected_hash=None, expected_size=None):
        target = _local_path(destination, cwd)
        if not target.parent.is_dir() or target.is_symlink() or target.is_dir():
            raise CloudError("invalid_destination", "Choose a file in an existing directory; symlinks and directories are not download destinations.")
        if target.exists() and not overwrite:
            raise CloudError("destination_exists", "The destination exists. Choose a new filename or explicitly set overwrite.")
        temporary = None
        try:
            with self.http.stream("GET", route) as response:
                if response.status_code >= 300:
                    raw = bytearray()
                    for chunk in response.iter_bytes():
                        raw.extend(chunk)
                        if len(raw) > JSON_LIMIT:
                            raise CloudError("response_too_large", "API error exceeds the client limit.")
                    self._response_error(response, raw)
                digest, size = hashlib.sha256(), 0
                try:
                    declared = response.headers.get("Content-Length") if not response.headers.get("Content-Encoding") else None
                    expected = int(declared) if declared is not None else None
                except ValueError:
                    raise CloudError("invalid_response", "The API returned an invalid artifact length.") from None
                if expected is not None and (expected < 0 or expected > limit):
                    raise CloudError("artifact_too_large", "Artifact exceeds the client download limit.")
                with tempfile.NamedTemporaryFile(dir=target.parent, prefix=".agentcad-download-", delete=False) as output:
                    temporary = Path(output.name)
                    for chunk in response.iter_bytes():
                        size += len(chunk)
                        if size > limit:
                            raise CloudError("artifact_too_large", "Artifact exceeds the client download limit.")
                        digest.update(chunk)
                        output.write(chunk)
                if size == 0:
                    raise CloudError("invalid_response", "The API returned an empty artifact.")
                if expected is not None and size != expected:
                    raise CloudError("invalid_response", "The artifact ended before its declared length. No partial destination was published.")
                if expected_size is not None and (size != expected_size or digest.hexdigest() != expected_hash):
                    raise CloudError("artifact_mismatch", "Retained artifact bytes do not match the saved size/hash. No destination was published.")
                if overwrite:
                    os.replace(temporary, target)
                else:
                    os.link(temporary, target)
                return {"command": "cloud", "status": "success", "project": project, "kind": kind,
                        "destination": str(target.absolute()), "bytes": size, "sha256": digest.hexdigest()}
        except self.httpx.HTTPError:
            raise CloudError("download_failed", "The download was interrupted. No partial destination was published; retry this download.") from None
        except FileExistsError:
            raise CloudError("destination_exists", "The destination exists. Choose a new filename or explicitly set overwrite.") from None
        except OSError:
            raise CloudError("download_failed", "The destination could not be written. Check its directory and permissions.") from None
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)


def cloud_call(operation, *, client_mode="remote_cli", **kwargs):
    """One execution path for CLI and MCP, without changing the process directory."""
    if operation not in OPERATIONS:
        return CloudError("invalid_operation", "Unknown cloud operation.").payload(operation)
    try:
        with CloudClient.from_env() as client:
            client.http.headers["X-AgentCAD-Client-Mode"] = client_mode
            client.http.headers["X-AgentCAD-Client-Source"] = "mcp_client" if client_mode == "local_mcp" else "cli"
            result = getattr(client, operation)(**kwargs)
            result.setdefault("command", "cloud")
            result.setdefault("status", "success")
            return client._redact({**result, "mode": "cloud", "operation": operation})
    except CloudError as exc:
        return exc.payload(operation)
