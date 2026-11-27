"""GitHub API client — public endpoints, stdlib only, no auth required.

Uses urllib (stdlib). An optional GITHUB_TOKEN is honoured when set, but
public repos work without one. Every call is a real tool call recorded in
the trace; failures are reported, never silently retried forever.
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request

API = "https://api.github.com"
USER_AGENT = "BREAKGLASS/1.0 (fail-safe CI triage agent)"


class GitHubError(Exception):
    pass


def _headers() -> dict:
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": USER_AGENT,
    }
    token = os.environ.get("GITHUB_TOKEN", "").strip()
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


def _get_json(url: str, timeout: int = 20) -> dict | list:
    req = urllib.request.Request(url, headers=_headers())
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raise GitHubError(f"GitHub API {exc.code} on {url}") from exc
    except urllib.error.URLError as exc:
        raise GitHubError(f"network error calling {url}: {exc.reason}") from exc


def get_run(repo: str, run_id: int) -> dict:
    """GET /repos/{repo}/actions/runs/{run_id}."""
    return _get_json(f"{API}/repos/{repo}/actions/runs/{run_id}")


def list_runs(repo: str, branch: str | None = None, per_page: int = 10) -> list:
    """GET /repos/{repo}/actions/runs — previous outcomes for flaky checks."""
    url = f"{API}/repos/{repo}/actions/runs?per_page={per_page}"
    if branch:
        url += f"&branch={branch}"
    data = _get_json(url)
    return data.get("workflow_runs", []) if isinstance(data, dict) else []


def get_run_logs(repo: str, run_id: int, timeout: int = 30) -> str:
    """GET /repos/{repo}/actions/runs/{run_id}/logs (zip download URL).

    Returns the log text. Public repos need no token; the endpoint returns
    a 302 to a temporary zip URL, which urllib follows.
    """
    import io
    import zipfile

    url = f"{API}/repos/{repo}/actions/runs/{run_id}/logs"
    req = urllib.request.Request(url, headers=_headers())
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
    except urllib.error.HTTPError as exc:
        raise GitHubError(f"GitHub API {exc.code} fetching logs") from exc
    except urllib.error.URLError as exc:
        raise GitHubError(f"network error fetching logs: {exc.reason}") from exc
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as zf:
            texts = []
            for name in zf.namelist():
                texts.append(f"## file: {name}\n" +
                            zf.read(name).decode("utf-8", "replace"))
            return "\n".join(texts)
    except zipfile.BadZipFile:
        return raw.decode("utf-8", "replace")
