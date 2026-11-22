#!/usr/bin/env python3
"""Bootstrap GitLab CI/CD variables and daily Pipeline Schedule for wh40k-11e.

Uses only the Python standard library to configure a GitLab project via REST API v4.

Example:
  export GITLAB_ADMIN_TOKEN="<token with api scope>"
  export GITLAB_SYNC_TOKEN="<project access token with write_repository scope>"
  python3 tools/setup_gitlab_ci.py --cron "0 6 * * *" --ref main
"""

from __future__ import annotations

import argparse
import json
import os
import ssl
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

SCHEDULE_DESCRIPTION = "Daily Wahapedia 11e Sync"


def detect_origin() -> tuple[str, str]:
    """Detect (base_url, project_path) from git remote origin."""
    out = subprocess.check_output(["git", "remote", "get-url", "origin"], text=True).strip()
    if out.startswith("git@"):
        # git@host:group/project.git
        host_part, path_part = out[4:].split(":", 1)
        base = f"https://{host_part}"
        proj = path_part.removesuffix(".git")
        return base, proj
    parsed = urllib.parse.urlparse(out)
    base = f"{parsed.scheme}://{parsed.netloc}"
    proj = parsed.path.lstrip("/").removesuffix(".git")
    return base, proj


class GitLabClient:
    def __init__(self, base_url: str, token: str, insecure: bool = False) -> None:
        self.api_base = f"{base_url.rstrip('/')}/api/v4"
        self.token = token
        self.ctx = ssl._create_unverified_context() if insecure else ssl.create_default_context()

    def request(self, method: str, path: str, payload: dict[str, Any] | None = None) -> Any:
        url = f"{self.api_base}{path}"
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        headers = {
            "PRIVATE-TOKEN": self.token,
            "Accept": "application/json",
        }
        if data is not None:
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, context=self.ctx, timeout=30) as resp:
                body = resp.read().decode("utf-8")
                return json.loads(body) if body else None
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")
            raise RuntimeError(f"GitLab API {method} {path} failed ({exc.code}): {detail}") from exc


def upsert_variable(
    client: GitLabClient,
    proj_enc: str,
    key: str,
    value: str,
    masked: bool = True,
    protected: bool = True,
    dry_run: bool = False,
) -> None:
    if dry_run:
        print(f"[dry-run] Would upsert CI/CD variable {key} (masked={masked}, protected={protected})")
        return

    existing_keys = {v["key"] for v in client.request("GET", f"/projects/{proj_enc}/variables")}
    payload = {
        "key": key,
        "value": value,
        "masked": masked,
        "protected": protected,
        "raw": True,
    }
    if key in existing_keys:
        client.request("PUT", f"/projects/{proj_enc}/variables/{urllib.parse.quote(key, safe='')}", payload)
        print(f"Updated CI/CD variable: {key}")
    else:
        client.request("POST", f"/projects/{proj_enc}/variables", payload)
        print(f"Created CI/CD variable: {key}")


def upsert_schedule(
    client: GitLabClient,
    proj_enc: str,
    description: str,
    ref: str,
    cron: str,
    cron_timezone: str,
    dry_run: bool = False,
) -> int | None:
    if dry_run:
        print(f"[dry-run] Would upsert Pipeline Schedule {description!r} ({cron} {cron_timezone}) on {ref}")
        return None

    schedules = client.request("GET", f"/projects/{proj_enc}/pipeline_schedules")
    existing = next((s for s in schedules if s.get("description") == description), None)
    payload = {
        "description": description,
        "ref": ref,
        "cron": cron,
        "cron_timezone": cron_timezone,
        "active": True,
    }
    if existing:
        sid = int(existing["id"])
        client.request("PUT", f"/projects/{proj_enc}/pipeline_schedules/{sid}", payload)
        print(f"Updated Pipeline Schedule #{sid}: {description} ({cron} {cron_timezone} on {ref})")
        return sid

    created = client.request("POST", f"/projects/{proj_enc}/pipeline_schedules", payload)
    sid = int(created["id"])
    print(f"Created Pipeline Schedule #{sid}: {description} ({cron} {cron_timezone} on {ref})")
    return sid


def main() -> int:
    default_url, default_proj = detect_origin()
    parser = argparse.ArgumentParser(
        description="Configure GitLab CI variables and daily Wahapedia sync schedule."
    )
    parser.add_argument("--gitlab-url", default=default_url, help=f"GitLab base URL (default: {default_url})")
    parser.add_argument("--project", default=default_proj, help=f"Project path (default: {default_proj})")
    parser.add_argument("--ref", default="main", help="Target branch for the schedule (default: main)")
    parser.add_argument("--cron", default="0 6 * * *", help="Cron expression (default: '0 6 * * *' daily 06:00)")
    parser.add_argument("--timezone", default="UTC", help="Cron timezone (default: UTC)")
    parser.add_argument("--admin-token", default=os.environ.get("GITLAB_ADMIN_TOKEN", ""), help="GitLab token with 'api' scope")
    parser.add_argument("--sync-token", default=os.environ.get("GITLAB_SYNC_TOKEN", ""), help="Token stored in GITLAB_SYNC_TOKEN (write_repository)")
    parser.add_argument("--insecure", action="store_true", help="Skip TLS verification (for self-signed certs)")
    parser.add_argument("--dry-run", action="store_true", help="Print planned changes without calling mutating APIs")
    parser.add_argument("--trigger", action="store_true", help="Trigger the pipeline schedule immediately after setup")
    args = parser.parse_args()

    if not args.admin_token and not args.dry_run:
        print("Error: set GITLAB_ADMIN_TOKEN (with 'api' scope) or pass --admin-token.", file=sys.stderr)
        return 1

    proj_enc = urllib.parse.quote(args.project, safe="")
    print(f"Target GitLab project: {args.gitlab_url}/{args.project}")

    if args.dry_run:
        if args.sync_token:
            upsert_variable(None, proj_enc, "GITLAB_SYNC_TOKEN", args.sync_token, dry_run=True)  # type: ignore[arg-type]
        else:
            print("[dry-run] GITLAB_SYNC_TOKEN not provided; variable step would be skipped.")
        upsert_schedule(None, proj_enc, SCHEDULE_DESCRIPTION, args.ref, args.cron, args.timezone, dry_run=True)  # type: ignore[arg-type]
        return 0

    client = GitLabClient(args.gitlab_url, args.admin_token, insecure=args.insecure)
    proj_info = client.request("GET", f"/projects/{proj_enc}")
    print(f"Verified project #{proj_info['id']}: {proj_info['path_with_namespace']}")

    runners = client.request("GET", f"/projects/{proj_enc}/runners?scope=active")
    print(f"Active runners available: {len(runners)}")
    if not runners:
        print("WARNING: No active GitLab Runners found for this project. Attach a Docker runner to run pipelines.")

    if args.sync_token:
        upsert_variable(client, proj_enc, "GITLAB_SYNC_TOKEN", args.sync_token, masked=True, protected=True)
    else:
        print("Note: --sync-token / GITLAB_SYNC_TOKEN not supplied; skipping CI variable upsert.")

    sid = upsert_schedule(client, proj_enc, SCHEDULE_DESCRIPTION, args.ref, args.cron, args.timezone)
    if args.trigger and sid is not None:
        client.request("POST", f"/projects/{proj_enc}/pipeline_schedules/{sid}/play")
        print(f"Triggered Pipeline Schedule #{sid} immediately.")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
