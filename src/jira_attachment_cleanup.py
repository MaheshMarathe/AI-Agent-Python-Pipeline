#!/usr/bin/env python3
"""
Bulk Jira attachment cleanup: download -> (you upload to OneDrive) -> comment -> delete.

Setup
  pip install requests
  export JIRA_BASE="https://yourcompany.atlassian.net"
  export JIRA_EMAIL="you@yourcompany.com"
  export JIRA_TOKEN="<API token from https://id.atlassian.com/manage-profile/security/api-tokens>"

Input files
  keys.txt   one issue key per line, e.g. ABC-9722
  links.csv  key,onedrive_link   (only needed for the comment and delete steps)

Steps
  1) python jira_attachment_cleanup.py download keys.txt --out ./downloads
       Saves each ticket's files into ./downloads/<KEY>_Attachments/ and writes manifest.json
       with the id, name and size Jira reported. Re-running skips files already complete.
  2) Copy the <KEY>_Attachments folders into your synced OneDrive folder, share each
     folder, and put the share links in links.csv.
  3) python jira_attachment_cleanup.py comment keys.txt links.csv
       Posts: "As a part of storage cleanup activity the attachments from this ticket are
       removed and uploaded to one drive here <Link>"
  4) python jira_attachment_cleanup.py delete keys.txt links.csv --out ./downloads            (dry run)
     python jira_attachment_cleanup.py delete keys.txt links.csv --out ./downloads --confirm  (deletes)
       Deletion is PERMANENT. It only removes an attachment if the local file exists with the
       exact size Jira reported, and the ticket has an entry in links.csv.
"""
import argparse, csv, json, os, re, sys
import requests

BASE = os.environ.get("JIRA_BASE", "https://yourcompany.atlassian.net").rstrip("/")
AUTH = (os.environ.get("JIRA_EMAIL", ""), os.environ.get("JIRA_TOKEN", ""))
KEY_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]*-\d+$")
S = requests.Session()
S.auth = AUTH
S.headers.update({"Accept": "application/json"})


def read_keys(path):
    """Read issue keys. Accepts one per line OR several per line separated by spaces/commas/semicolons."""
    keys = []
    with open(path, encoding="utf-8-sig") as f:
        for line in f:
            if line.strip().startswith("#"):
                continue
            for tok in re.split(r"[\s,;]+", line.strip()):
                if tok and KEY_RE.match(tok) and tok.upper() not in keys:
                    keys.append(tok.upper())
                elif tok and not KEY_RE.match(tok):
                    print(f"WARNING: ignoring '{tok}' in {path} (not an issue key like ABC-1234)")
    print(f"Read {len(keys)} issue key(s) from {path}: {', '.join(keys)}")
    return keys


def read_links(path):
    """Read key,link rows. Rows without a real http(s) link (blank or placeholder) are IGNORED,
    so they can never count as 'uploaded' for the comment or delete steps."""
    links, skipped = {}, []
    with open(path, newline="", encoding="utf-8-sig") as f:
        for r in csv.reader(f):
            if len(r) < 2 or r[0].strip().lower() in ("key", "issue key", ""):
                continue
            key, link = r[0].strip().upper(), r[1].strip()
            if link.lower().startswith(("http://", "https://")):
                links[key] = link
            else:
                skipped.append(key)
    print(f"Read {len(links)} valid link(s) from {path}" + (f"; {len(skipped)} row(s) without a real link ignored" if skipped else ""))
    return links


def attachments(key):
    r = S.get(f"{BASE}/rest/api/3/issue/{key}", params={"fields": "attachment"}, timeout=60)
    r.raise_for_status()
    return r.json()["fields"].get("attachment", [])


def folder(out, key):
    return os.path.join(out, f"{key}_Attachments")


def safe_name(att):
    # prefix with the attachment id so duplicate file names on one ticket never overwrite each other
    return f"{att['id']}_{att['filename']}"


def cmd_download(a):
    problems = []
    for key in read_keys(a.keys):
        try:
            atts = attachments(key)
        except Exception as e:
            print(f"[{key}] ERROR reading issue: {e}")
            problems.append((key, "issue", str(e)))
            continue
        d = folder(a.out, key)
        os.makedirs(d, exist_ok=True)
        manifest = []
        for att in atts:
            path = os.path.join(d, safe_name(att))
            want = int(att["size"])
            try:
                if os.path.exists(path) and os.path.getsize(path) == want:
                    print(f"[{key}] skip (already complete) {att['filename']}")
                else:
                    print(f"[{key}] downloading {att['filename']} ({want/1e6:.1f} MB)")
                    tmp = path + ".part"
                    with S.get(att["content"], stream=True, timeout=120, headers={"Accept": "*/*"}) as r:
                        r.raise_for_status()
                        with open(tmp, "wb") as f:
                            for chunk in r.iter_content(1 << 20):
                                f.write(chunk)
                    got = os.path.getsize(tmp)
                    if got != want:
                        raise IOError(f"size mismatch: got {got} bytes, Jira says {want}")
                    os.replace(tmp, path)
                manifest.append({"id": att["id"], "filename": att["filename"], "size": want, "local": os.path.basename(path)})
            except Exception as e:
                # one failed file must never stop the remaining files or tickets
                print(f"[{key}] FAILED {att['filename']}: {e}")
                problems.append((key, att["filename"], str(e)))
                if os.path.exists(path + ".part"):
                    os.remove(path + ".part")
        with open(os.path.join(d, "manifest.json"), "w", encoding="utf-8") as f:
            json.dump(manifest, f, indent=2)
        print(f"[{key}] {len(manifest)} of {len(atts)} attachment(s) saved in {d}")
    if problems:
        print("\nSUMMARY: some items FAILED. Do NOT delete these tickets' attachments until they are fixed:")
        for k, fn, err in problems:
            print(f"  {k}  {fn}  {err}")
        sys.exit(1)
    print("\nSUMMARY: all attachments downloaded and size-checked.")


def cmd_comment(a):
    links = read_links(a.links)
    for key in read_keys(a.keys):
        link = links.get(key)
        if not link:
            print(f"[{key}] no link in {a.links}, skipped")
            continue
        text = ("As a part of storage cleanup activity the attachments from this ticket are removed "
                "and uploaded to one drive here ")
        body = {"body": {"type": "doc", "version": 1, "content": [{"type": "paragraph", "content": [
            {"type": "text", "text": text},
            {"type": "text", "text": link, "marks": [{"type": "link", "attrs": {"href": link}}]}]}]}}
        r = S.post(f"{BASE}/rest/api/3/issue/{key}/comment", json=body, timeout=60)
        print(f"[{key}] comment {'posted' if r.ok else 'FAILED ' + str(r.status_code) + ' ' + r.text[:200]}")


def cmd_delete(a):
    links = read_links(a.links)
    for key in read_keys(a.keys):
        if key not in links:
            print(f"[{key}] no OneDrive link recorded, NOT deleting")
            continue
        d = folder(a.out, key)
        try:
            atts = attachments(key)
        except Exception as e:
            print(f"[{key}] ERROR reading issue: {e}")
            continue
        for att in atts:
            path = os.path.join(d, safe_name(att))
            ok = os.path.exists(path) and os.path.getsize(path) == int(att["size"])
            if not ok:
                print(f"[{key}] KEEP {att['filename']}: local copy missing or size mismatch")
                continue
            if not a.confirm:
                print(f"[{key}] DRY RUN would delete {att['filename']} (id {att['id']})")
                continue
            r = S.delete(f"{BASE}/rest/api/3/attachment/{att['id']}", timeout=60)
            print(f"[{key}] {'deleted' if r.status_code == 204 else 'FAILED ' + str(r.status_code)} {att['filename']}")


def main():
    if not all(AUTH):
        sys.exit("Set JIRA_EMAIL and JIRA_TOKEN environment variables first.")
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    d = sub.add_parser("download"); d.add_argument("keys"); d.add_argument("--out", default="./downloads"); d.set_defaults(fn=cmd_download)
    c = sub.add_parser("comment"); c.add_argument("keys"); c.add_argument("links"); c.set_defaults(fn=cmd_comment)
    x = sub.add_parser("delete"); x.add_argument("keys"); x.add_argument("links"); x.add_argument("--out", default="./downloads")
    x.add_argument("--confirm", action="store_true", help="actually delete (otherwise dry run)"); x.set_defaults(fn=cmd_delete)
    a = p.parse_args()
    a.fn(a)


if __name__ == "__main__":
    main()