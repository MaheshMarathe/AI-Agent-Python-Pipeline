import os, re, json, time, pathlib, subprocess
import requests
import anthropic

# ---------- config ----------
WORKSPACE_ID = "Company Name"
REPO_SLUG = "sample_agent"
BASE = "main"
BB_EMAIL = "<Add your bitbucket email id>"
BB_API_TOKEN = "<Add your bitbucket token>"
CLONE_URL = "<Add clone url example : https://sampleuser@bitbucket.org/example/sample_agent.git>"
API = f"https://api.bitbucket.org/2.0/repositories/{WORKSPACE_ID}/{REPO_SLUG}"
#Please make sure to set below Environment variable before running this
AUTH = (os.environ.get("BB_USERNAME", ""), os.environ.get("BB_API_TOKEN", ""))

WORK = pathlib.Path("workspace")
MAX_ATTEMPTS = 3
MAX_WAIT_SECONDS = 24 * 3600
client = anthropic.Anthropic()


# ---------- helpers ----------
def sh(cmd, cwd=WORK, check=True):
    r = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=600)
    if check and r.returncode != 0:
        raise RuntimeError(f"{' '.join(cmd)} failed:\n{r.stdout}\n{r.stderr}")
    return r


def build():
    """Compile all .java files, then run the program. Returns (ok, log)."""
    (WORK / "out").mkdir(exist_ok=True)
    files = [str(p.relative_to(WORK)) for p in WORK.rglob("*.java")]
    if not files:
        return False, "No .java files found"
    r = sh(["javac", "-d", "out", *files], check=False)
    if r.returncode != 0:
        return False, (r.stdout + r.stderr)[-6000:]
    r = sh(["java", "-cp", "out", "Palindrome"], check=False)
    return r.returncode == 0, (r.stdout + r.stderr)[-6000:]


def propose_fix(log):
    files = {}
    for p in set(re.findall(r"([\w./\\-]+\.java)", log)):
        p = p.replace("\\", "/")
        f = WORK / p
        if f.is_file():
            files[p] = f.read_text(encoding="utf-8")
    resp = client.messages.create(
        model="claude-sonnet-5-5",
        max_tokens=4000,
        system=(
            "You fix Java build errors. Reply ONLY with JSON: "
            '{"path": "...", "new_content": "...", "explanation": "..."}. '
            "Make the smallest possible change. Return the full file content. "
            "Use forward slashes in path. Never touch tests or CI config."
        ),
        messages=[{"role": "user",
                   "content": f"Build log:\n{log}\n\nFiles:\n{json.dumps(files)}"}],
    )
    text = resp.content[0].text.strip()
    text = re.sub(r"^```(?:json)?|```$", "", text, flags=re.M).strip()
    return json.loads(text)


# ---------- Bitbucket API ----------
def create_pr(branch, title, description):
    r = requests.post(f"{API}/pullrequests", auth=AUTH, json={
        "title": title,
        "description": description,
        "source": {"branch": {"name": branch}},
        "destination": {"branch": {"name": BASE}},
        "close_source_branch": True,
    })
    r.raise_for_status()
    pr = r.json()
    return pr["id"], pr["links"]["html"]["href"]


def get_pr(pr_id):
    r = requests.get(f"{API}/pullrequests/{pr_id}", auth=AUTH)
    r.raise_for_status()
    return r.json()


def reviewer_decision(pr):
    """Returns 'approved', 'changes_requested' or 'pending'. Ignores the author."""
    author = pr["author"]["uuid"]
    others = [p for p in pr.get("participants", []) if p["user"]["uuid"] != author]
    if any(p.get("state") == "changes_requested" for p in others):
        return "changes_requested"
    if any(p.get("approved") for p in others):
        return "approved"
    return "pending"


def merge_pr(pr_id):
    r = requests.post(f"{API}/pullrequests/{pr_id}/merge", auth=AUTH,
                      json={"merge_strategy": "squash", "close_source_branch": True})
    r.raise_for_status()
    for _ in range(30):                       # merge can be asynchronous
        if get_pr(pr_id)["state"] == "MERGED":
            return True
        time.sleep(5)
    return False


# ---------- main flow ----------
def main():
    # 1. checkout
    if not WORK.exists():
        sh(["git", "clone", CLONE_URL, str(WORK)], cwd=".")
    sh(["git", "checkout", BASE])
    sh(["git", "pull"])

    # 2. build
    ok, log = build()
    if ok:
        return print("Build passes. Nothing to do.\n", log)
    print("Build FAILED:\n", log)

    # 3. bounded fix loop
    fix_branch = f"autofix/{int(time.time())}"
    sh(["git", "checkout", "-b", fix_branch])
    explanation = ""
    for attempt in range(1, MAX_ATTEMPTS + 1):
        fix = propose_fix(log)
        target = (WORK / fix["path"]).resolve()
        if WORK.resolve() not in target.parents:          # guardrail: no path escape
            raise RuntimeError("Model tried to write outside the repo")
        target.write_text(fix["new_content"], encoding="utf-8")
        explanation = fix["explanation"]
        ok, log = build()
        print(f"Attempt {attempt}: {'PASS' if ok else 'FAIL'}")
        if ok:
            break
    if not ok:
        return print("Could not fix after retries. Escalate to a human.\n", log)

    # 4. commit, push, open PR
    sh(["git", "commit", "-am", f"fix: {explanation[:60]}"])
    sh(["git", "push", "-u", "origin", fix_branch])
    pr_id, pr_url = create_pr(
        fix_branch, f"Auto-fix: {explanation[:60]}",
        f"{explanation}\n\nBuild and run pass locally after this change.")
    print("PR opened:", pr_url)

    # 5. wait for human review
    deadline = time.time() + MAX_WAIT_SECONDS
    while time.time() < deadline:
        pr = get_pr(pr_id)
        if pr["state"] == "DECLINED":
            return print("PR declined. Stopping.")
        if pr["state"] == "MERGED":
            break
        decision = reviewer_decision(pr)
        if decision == "changes_requested":
            return print("Changes requested. Stopping for a human.")
        if decision == "approved":
            break
        print("Waiting for approval...")
        time.sleep(30)
    else:
        return print("Timed out waiting for review.")

    # 6. merge (if not already merged by a human), then rebuild base branch
    if get_pr(pr_id)["state"] != "MERGED":
        if not merge_pr(pr_id):
            return print("Merge did not complete. Check the PR in Bitbucket.")
    sh(["git", "checkout", BASE])
    sh(["git", "pull"])
    ok, log = build()
    print("Post-merge build:", "PASS ✅" if ok else "FAIL ❌", "\n", log)


if __name__ == "__main__":
    main()