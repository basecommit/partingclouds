"""Save GitHub traffic and PyPI download counts to CSV files on a data branch.

GitHub keeps only 14 days of traffic, so this runs daily and merges each day into
files that keep growing. It talks only to the REST API (no git clone), so it does not
add to the clone counts it records.

Environment:
  REPO           owner/name
  TRAFFIC_TOKEN  token that can read traffic (fine-grained: Administration read-only)
  GITHUB_TOKEN   token that can write contents (the workflow's own)
  DATA_BRANCH    branch the CSVs live on (default: traffic-data)
  PYPI_PACKAGE   package name on PyPI (optional)
"""

from __future__ import annotations

import base64
import csv
import io
import json
import os
import sys
import urllib.error
import urllib.request
from datetime import datetime, timezone

API = "https://api.github.com"
CURRENT: dict[str, str] = {}  # path -> text last read from the branch


def request(url: str, token: str | None = None, method: str = "GET", body: dict | None = None):
    headers = {"Accept": "application/vnd.github+json", "User-Agent": "traffic-archive"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status, json.loads(resp.read() or b"null")
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read() or b"null")


def read_csv(repo: str, branch: str, path: str, token: str):
    """(rows, sha) for a CSV on the branch; ([], None) if it doesn't exist yet."""
    status, data = request(f"{API}/repos/{repo}/contents/{path}?ref={branch}", token)
    if status == 404:
        return [], None
    if status != 200:
        sys.exit(f"reading {path}: HTTP {status}: {data}")
    text = base64.b64decode(data["content"]).decode()
    CURRENT[path] = text
    return list(csv.DictReader(io.StringIO(text))), data["sha"]


def write_csv(repo: str, branch: str, path: str, token: str, fields: list[str], rows: list[dict],
              sha: str | None, message: str) -> None:
    out = io.StringIO()
    writer = csv.DictWriter(out, fieldnames=fields, lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    if CURRENT.get(path) == out.getvalue():
        return  # unchanged: no empty commit
    body = {"message": message, "branch": branch,
            "content": base64.b64encode(out.getvalue().encode()).decode()}
    if sha:
        body["sha"] = sha
    status, data = request(f"{API}/repos/{repo}/contents/{path}", token, "PUT", body)
    if status not in (200, 201):
        sys.exit(f"writing {path}: HTTP {status}: {data}")


def merge_daily(old: list[dict], new: list[dict]) -> list[dict]:
    """Rows keyed by date; the API's figures win, since recent days are still filling in."""
    by_date = {r["date"]: r for r in old}
    by_date.update({r["date"]: r for r in new})
    return [by_date[d] for d in sorted(by_date)]


def traffic(repo: str, token: str, kind: str) -> list[dict]:
    status, data = request(f"{API}/repos/{repo}/traffic/{kind}?per=day", token)
    if status != 200:
        sys.exit(f"traffic/{kind}: HTTP {status}: {data}\n"
                 "TRAFFIC_TOKEN needs read access to this repository's Administration permission.")
    return [{"date": e["timestamp"][:10], "count": e["count"], "uniques": e["uniques"]} for e in data[kind]]


def popular(repo: str, token: str, kind: str, key: str, today: str) -> list[dict]:
    status, data = request(f"{API}/repos/{repo}/traffic/popular/{kind}", token)
    if status != 200:
        sys.exit(f"traffic/popular/{kind}: HTTP {status}: {data}")
    return [{"snapshot": today, key: e[key], "count": e["count"], "uniques": e["uniques"]} for e in data]


def pypi_daily(package: str) -> list[dict]:
    status, data = request(f"https://pypistats.org/api/packages/{package}/overall?mirrors=false")
    if status != 200:
        print(f"pypistats: HTTP {status}, skipping", file=sys.stderr)
        return []
    return [{"date": e["date"], "downloads": e["downloads"]} for e in data["data"]]


def main() -> None:
    repo = os.environ["REPO"]
    read_token = os.environ.get("TRAFFIC_TOKEN")
    write_token = os.environ["GITHUB_TOKEN"]
    branch = os.environ.get("DATA_BRANCH", "traffic-data")
    package = os.environ.get("PYPI_PACKAGE")
    if not read_token:
        sys.exit("TRAFFIC_TOKEN is not set: add it as a repository secret.")
    today = datetime.now(timezone.utc).date().isoformat()
    message = f"Traffic for {today}"

    for kind in ("clones", "views"):
        old, sha = read_csv(repo, branch, f"{kind}.csv", write_token)
        rows = merge_daily(old, traffic(repo, read_token, kind))
        write_csv(repo, branch, f"{kind}.csv", write_token, ["date", "count", "uniques"], rows, sha, message)
        print(f"{kind}: {len(rows)} days")

    # Referrers and paths are 14-day totals, not daily: keep one snapshot per run.
    for kind, key in (("referrers", "referrer"), ("paths", "path")):
        old, sha = read_csv(repo, branch, f"{kind}.csv", write_token)
        rows = [r for r in old if r["snapshot"] != today] + popular(repo, read_token, kind, key, today)
        write_csv(repo, branch, f"{kind}.csv", write_token, ["snapshot", key, "count", "uniques"], rows, sha, message)
        print(f"{kind}: {len(rows)} rows")

    if package:
        new = pypi_daily(package)
        if new:
            old, sha = read_csv(repo, branch, "pypi.csv", write_token)
            rows = merge_daily(old, new)
            write_csv(repo, branch, "pypi.csv", write_token, ["date", "downloads"], rows, sha, message)
            print(f"pypi: {len(rows)} days")


if __name__ == "__main__":
    main()
