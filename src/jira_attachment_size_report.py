#!/usr/bin/env python3
"""
Total attachment storage for a Jira project (read-only: it never changes or deletes anything).

PowerShell setup (same as the cleanup script):
  $env:JIRA_EMAIL = "you@yourcompany.com"
  $env:JIRA_TOKEN = "<classic API token>"
Run:
  python jira_attachment_size_report.py                 # whole ABC project
  python jira_attachment_size_report.py --project ABC --top 25

Output:
  - Totals printed to the console (issues with attachments, attachments, bytes / GB / GiB)
  - Top N tickets by attachment size, and totals by file type
  - attachment_report.csv with one row per attachment (issue, id, file, size, type, created)
Notes:
  - Size is what Jira reports per attachment. Duplicate copies on different tickets count separately.
  - Atlassian's own Storage page can differ slightly (it also counts other content).
"""
import argparse, csv, os, sys, time
from collections import defaultdict
import requests

BASE = os.environ.get("JIRA_BASE", "https://yourorganization.atlassian.net").rstrip("/")
AUTH = (os.environ.get("JIRA_EMAIL", ""), os.environ.get("JIRA_TOKEN", ""))
S = requests.Session()
S.auth = AUTH
S.headers.update({"Accept": "application/json"})


def fetch_issues(jql):
    """Yield issues page by page using Jira Cloud's token-paginated search endpoint."""
    token = None
    page = 0
    while True:
        params = {"jql": jql, "fields": "attachment", "maxResults": 100}
        if token:
            params["nextPageToken"] = token
        for attempt in range(5):
            r = S.get(f"{BASE}/rest/api/3/search/jql", params=params, timeout=120)
            if r.status_code == 429:  # rate limited: wait and retry
                time.sleep(int(r.headers.get("Retry-After", "10")))
                continue
            r.raise_for_status()
            break
        else:
            sys.exit("Gave up after repeated rate-limit responses.")
        data = r.json()
        page += 1
        issues = data.get("issues", [])
        print(f"  page {page}: {len(issues)} issues", flush=True)
        for it in issues:
            yield it
        token = data.get("nextPageToken")
        if data.get("isLast", True) or not token:
            return


def fmt(n):
    return f"{n:,} bytes = {n/1e9:.2f} GB = {n/2**30:.2f} GiB"


def main():
    if not all(AUTH):
        sys.exit("Set JIRA_EMAIL and JIRA_TOKEN environment variables first.")
    ap = argparse.ArgumentParser()
    ap.add_argument("--project", default="ABC") #Here ABC is JIRA project
    ap.add_argument("--top", type=int, default=25)
    ap.add_argument("--csv", default="attachment_report.csv")
    a = ap.parse_args()

    jql = f"project = {a.project} AND attachments IS NOT EMPTY ORDER BY key ASC"
    print(f"Reading {a.project} from {BASE} ...")
    per_issue = defaultdict(int)
    per_type = defaultdict(lambda: [0, 0])
    total = count = 0
    with open(a.csv, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["Issue Key", "Attachment Id", "Filename", "Size (bytes)", "Mime type", "Created"])
        for it in fetch_issues(jql):
            for att in it["fields"].get("attachment") or []:
                size = int(att.get("size") or 0)
                total += size
                count += 1
                per_issue[it["key"]] += size
                ext = os.path.splitext(att.get("filename", ""))[1].lower() or "(none)"
                per_type[ext][0] += 1
                per_type[ext][1] += size
                w.writerow([it["key"], att.get("id"), att.get("filename"), size, att.get("mimeType"), att.get("created")])

    print("\n=== TOTAL ===")
    print(f"Project: {a.project}")
    print(f"Tickets with attachments: {len(per_issue):,}")
    print(f"Attachments: {count:,}")
    print(f"Total size: {fmt(total)}")
    print(f"\n=== Top {a.top} tickets by attachment size ===")
    for k, v in sorted(per_issue.items(), key=lambda x: -x[1])[: a.top]:
        print(f"  {k:<12} {v/1e6:>10.1f} MB")
    print("\n=== By file type (largest first) ===")
    for ext, (n, v) in sorted(per_type.items(), key=lambda x: -x[1][1])[:15]:
        print(f"  {ext:<8} {n:>6} files {v/1e9:>8.2f} GB")
    print(f"\nPer-attachment details saved to {os.path.abspath(a.csv)}")


if __name__ == "__main__":
    main()
