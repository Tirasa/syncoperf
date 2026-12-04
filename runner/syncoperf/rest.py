# SPDX-License-Identifier: Apache-2.0
"""Minimal Syncope REST client used for readiness probing and seeding."""

import base64
import http.client
import json
import threading
import time
import urllib.parse
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any, Callable, Dict, List, Optional, Tuple

from .util import log, warn


class ProbeResult:
    __slots__ = ("elapsed_seconds", "attrs", "attempts", "self_elapsed_seconds")

    def __init__(
        self,
        elapsed_seconds: float,
        attrs: List[str],
        attempts: int,
        self_elapsed_seconds: Optional[float],
    ) -> None:
        self.elapsed_seconds = elapsed_seconds
        self.attrs = attrs
        self.attempts = attempts
        self.self_elapsed_seconds = self_elapsed_seconds


class SeedResult:
    __slots__ = ("created", "skipped", "errors", "elapsed_seconds", "throughput")

    def __init__(
        self,
        created: int,
        skipped: int,
        errors: int,
        elapsed_seconds: float,
        throughput: float,
    ) -> None:
        self.created = created
        self.skipped = skipped
        self.errors = errors
        self.elapsed_seconds = elapsed_seconds
        self.throughput = throughput


class SyncopeRest:
    def __init__(
        self,
        base_url: str,
        user: str,
        password: str,
        *,
        timeout: float = 60.0,
        username_prefix: str = "perf",
        user_password: str = "password123",
        email_domain: str = "example.com",
    ) -> None:
        parsed = urllib.parse.urlsplit(base_url)
        if parsed.scheme not in ("http", "https"):
            raise ValueError(f"unsupported base URL scheme: {base_url}")
        self.scheme = parsed.scheme
        self.host = parsed.hostname or "127.0.0.1"
        self.port = parsed.port or (443 if parsed.scheme == "https" else 80)
        self.base_path = parsed.path.rstrip("/")
        self.user = user
        self.password = password
        self.timeout = timeout
        self.username_prefix = username_prefix
        self.user_password = user_password
        self.email_domain = email_domain
        self.authorization = "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode()
        self._local = threading.local()
        self._closed = False

    # ------------------------------------------------------------------ HTTP
    def _new_connection(self) -> http.client.HTTPConnection:
        if self.scheme == "https":
            return http.client.HTTPSConnection(self.host, self.port, timeout=self.timeout)
        return http.client.HTTPConnection(self.host, self.port, timeout=self.timeout)

    def _connection(self) -> http.client.HTTPConnection:
        conn = getattr(self._local, "conn", None)
        if conn is None:
            conn = self._new_connection()
            self._local.conn = conn
        return conn

    def _request_on(
        self,
        conn: http.client.HTTPConnection,
        method: str,
        path: str,
        body: Optional[str] = None,
        headers: Optional[Dict[str, str]] = None,
    ) -> Tuple[int, Dict[str, str], bytes]:
        request_headers = {
            "Authorization": self.authorization,
            "Accept": "application/json",
        }
        if body is not None:
            request_headers["Content-Type"] = "application/json"
        if headers:
            request_headers.update(headers)
        encoded = body.encode("utf-8") if body is not None else None
        conn.request(method, self.base_path + path, body=encoded, headers=request_headers)
        response = conn.getresponse()
        data = response.read()
        return response.status, {key.lower(): value for key, value in response.getheaders()}, data

    def request(
        self,
        method: str,
        path: str,
        body: Optional[str] = None,
        headers: Optional[Dict[str, str]] = None,
        *,
        reuse: bool = False,
    ) -> Tuple[int, Dict[str, str], bytes]:
        conn = self._connection() if reuse else self._new_connection()
        try:
            return self._request_on(conn, method, path, body, headers)
        finally:
            if not reuse:
                conn.close()

    def close(self) -> None:
        self._closed = True
        conn = getattr(self._local, "conn", None)
        if conn is not None:
            conn.close()
            self._local.conn = None

    # ------------------------------------------------------------- readiness
    def wait_self(self, timeout: float) -> float:
        start = time.monotonic()
        last = None
        while time.monotonic() - start < timeout:
            try:
                status, _, body = self.request("GET", "/users/self")
                last = (status, body[:200])
                if status == 200:
                    return time.monotonic() - start
            except (OSError, http.client.HTTPException) as exc:
                last = ("connection", str(exc))
            time.sleep(0.2)
        raise TimeoutError(f"Syncope did not answer /users/self within {timeout}s (last: {last})")

    def probe_user(self, attrs: List[str], timeout: float) -> ProbeResult:
        """Wait until an authenticated user create/delete succeeds.

        The content loader can finish after the HTTP port is open and after /users/self
        starts answering, so a write probe is the only reliable readiness signal.
        """
        start = time.monotonic()
        attempts = 0
        current = list(attrs)
        self_elapsed = None
        last: Any = None

        while time.monotonic() - start < timeout:
            attempts += 1
            if self_elapsed is None:
                try:
                    status, _, _ = self.request("GET", "/users/self")
                    if status == 200:
                        self_elapsed = time.monotonic() - start
                except (OSError, http.client.HTTPException):
                    pass

            username = "syncope-perf-probe-" + uuid.uuid4().hex
            try:
                status, _, body = self.create_user(username, current)
            except (OSError, http.client.HTTPException) as exc:
                last = ("connection", str(exc))
                time.sleep(0.2)
                continue

            if status in (201, 204):
                key = self._read_key(username)
                if key:
                    try:
                        self.request("DELETE", f"/users/{urllib.parse.quote(key)}",
                                     headers={"Prefer": "return-no-content"})
                    except (OSError, http.client.HTTPException) as exc:
                        warn(f"probe cleanup failed: {exc}")
                return ProbeResult(time.monotonic() - start, current, attempts, self_elapsed)

            if status == 400:
                try:
                    payload = json.loads(body)
                except json.JSONDecodeError:
                    payload = None
                missing = self._required_values(payload)
                new_attrs = [name for name in missing if name not in current]
                if new_attrs:
                    current.extend(new_attrs)
                    log(f"Probe discovered required attributes: {', '.join(new_attrs)}")
                    continue
                last = (status, body[:500])
                # Invalid values cannot be fixed by adding attributes.
                if payload and any(
                    isinstance(item, dict) and item.get("type") == "InvalidValues"
                    for item in (payload if isinstance(payload, list) else [payload])
                ):
                    raise RuntimeError(f"cannot create probe user with attributes {current}: {body[:1000]}")
            elif status == 401:
                raise RuntimeError(
                    "Syncope rejected the admin credentials (HTTP 401); "
                    "check admin username/password and production mode"
                )
            elif status not in (403, 404, 409, 500, 502, 503, 504):
                raise RuntimeError(f"unexpected probe response {status}: {body[:1000]}")

            last = (status, body[:500])
            time.sleep(0.2)

        raise TimeoutError(
            f"Syncope did not accept a probe user within {timeout}s "
            f"after {attempts} attempts (last: {last})"
        )

    @staticmethod
    def _required_values(payload: Any) -> List[str]:
        items = payload if isinstance(payload, list) else [payload]
        result: List[str] = []
        for item in items:
            if not isinstance(item, dict):
                continue
            if item.get("type") != "RequiredValuesMissing":
                continue
            for element in item.get("elements", []):
                name = str(element).split(":", 1)[0].strip()
                if name and " " not in name and name not in result:
                    result.append(name)
        return result

    # ---------------------------------------------------------------- users
    def create_user(self, username: str, attrs: List[str]) -> Tuple[int, Dict[str, str], bytes]:
        payload = {
            "_class": "org.apache.syncope.common.lib.request.UserCR",
            "realm": "/",
            "username": username,
            "password": self.user_password,
            "plainAttrs": [
                {"schema": attr, "values": [self.attr_value(attr, username)]}
                for attr in attrs
            ],
        }
        return self.request(
            "POST",
            "/users",
            json.dumps(payload),
            {"Prefer": "return-no-content"},
        )

    def _read_key(self, username: str) -> Optional[str]:
        try:
            status, _, body = self.request("GET", f"/users/{urllib.parse.quote(username)}?details=false")
        except (OSError, http.client.HTTPException):
            return None
        if status != 200:
            return None
        try:
            return json.loads(body).get("key")
        except json.JSONDecodeError:
            return None

    def user_count(self) -> int:
        status, _, body = self.request("GET", "/users?realm=/&page=0&size=1")
        if status != 200:
            raise RuntimeError(f"cannot count users: HTTP {status}: {body[:500]}")
        return int(json.loads(body).get("totalCount", 0))

    def plain_schemas(self) -> List[Dict[str, Any]]:
        """Read all plain schemas, page by page (the API rejects oversized pages)."""
        results: List[Dict[str, Any]] = []
        page = 0
        size = 100
        while True:
            status, _, body = self.request("GET", f"/schemas/PLAIN?page={page}&size={size}")
            if status != 200:
                return results
            try:
                payload = json.loads(body)
            except json.JSONDecodeError:
                return results
            if not isinstance(payload, list):
                return results
            results.extend(payload)
            if len(payload) < size:
                return results
            page += 1

    def attr_value(self, schema: str, username: str) -> str:
        email = f"{username}@{self.email_domain}"
        return {
            "email": email,
            "userId": email,
            "fullname": f"Perf {username}",
            "firstname": "Perf",
            "surname": "User",
        }.get(schema, username)

    # ---------------------------------------------------------------- seeding
    def seed_users(
        self,
        count: int,
        attrs: List[str],
        workers: int,
        *,
        progress: Optional[Callable[[int, int, float], None]] = None,
    ) -> SeedResult:
        start = time.monotonic()
        counter = {"done": 0, "created": 0, "skipped": 0, "errors": 0}
        lock = threading.Lock()
        error_samples: List[str] = []

        def one(index: int) -> None:
            username = f"{self.username_prefix}{index:06d}"
            last_error = None
            for attempt in range(3):
                try:
                    status, _, body = self._seed_request(username, attrs)
                    with lock:
                        counter["done"] += 1
                        if status in (201, 204):
                            counter["created"] += 1
                        elif status == 409:
                            counter["skipped"] += 1
                        else:
                            counter["errors"] += 1
                            if len(error_samples) < 10:
                                error_samples.append(f"{username}: HTTP {status} {body[:300]!r}")
                        self._maybe_progress(counter, count, start, progress, lock)
                    return
                except (OSError, http.client.HTTPException) as exc:
                    last_error = exc
                    self._reset_connection()
                    time.sleep(0.1 * (attempt + 1))
            with lock:
                counter["done"] += 1
                counter["errors"] += 1
                if len(error_samples) < 10:
                    error_samples.append(f"{username}: {last_error}")
                self._maybe_progress(counter, count, start, progress, lock)

        with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="syncope-seed") as executor:
            futures = [executor.submit(one, index) for index in range(count)]
            for future in as_completed(futures):
                future.result()

        elapsed = time.monotonic() - start
        if counter["errors"]:
            raise RuntimeError(
                f"{counter['errors']} seed requests failed; examples: {error_samples}"
            )
        return SeedResult(
            created=counter["created"],
            skipped=counter["skipped"],
            errors=counter["errors"],
            elapsed_seconds=elapsed,
            throughput=count / elapsed if elapsed > 0 else 0.0,
        )

    def _seed_request(self, username: str, attrs: List[str]) -> Tuple[int, Dict[str, str], bytes]:
        payload = {
            "_class": "org.apache.syncope.common.lib.request.UserCR",
            "realm": "/",
            "username": username,
            "password": self.user_password,
            "plainAttrs": [
                {"schema": attr, "values": [self.attr_value(attr, username)]}
                for attr in attrs
            ],
        }
        conn = self._connection()
        try:
            return self._request_on(
                conn,
                "POST",
                "/users",
                json.dumps(payload),
                {"Prefer": "return-no-content"},
            )
        except (OSError, http.client.HTTPException):
            self._reset_connection()
            raise

    def _reset_connection(self) -> None:
        conn = getattr(self._local, "conn", None)
        if conn is not None:
            try:
                conn.close()
            except OSError:
                pass
            self._local.conn = None

    @staticmethod
    def _maybe_progress(
        counter: Dict[str, int],
        total: int,
        start: float,
        progress: Optional[Callable[[int, int, float], None]],
        lock: threading.Lock,
    ) -> None:
        done = counter["done"]
        if progress is None:
            return
        step = max(1, total // 20)
        if done % step == 0 or done == total:
            progress(done, total, time.monotonic() - start)
