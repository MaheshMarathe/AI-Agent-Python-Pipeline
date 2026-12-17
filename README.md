# AI-Agent-Python-Pipeline
# Python - AI Agent

A set of Python automation scripts for development and Jira housekeeping tasks:

- **AI build-fix agent** (`src/SamplePipeline.py`): clones a Bitbucket repository, builds it, and, if the build fails, asks Claude for a fix. It applies the fix, rebuilds, opens a pull request, waits for a human reviewer to approve, then merges.
- **Jira attachment tools**: report how much storage a project's attachments use, back them up locally, then safely remove them from Jira after they are archived to OneDrive.

---

## Contents

| File | What it does | Changes anything? |
|---|---|---|
| `src/SamplePipeline.py` | AI agent that detects and fixes Java build failures, then raises a Bitbucket PR | Yes: pushes a branch, opens and merges a PR |
| `src/jira_attachment_size_report.py` | Reports total attachment storage for a Jira project | No (read-only) |
| `src/jira_attachment_cleanup.py` | Downloads, comments on, and deletes Jira attachments in bulk | Yes: posts comments and deletes attachments (only with `--confirm`) |
| `src/DownlaodJiraAttachments.py` | Interactive bulk downloader for attachments of a list of issues | No (read-only in Jira) |
| `src/FirstProgram.py` | Minimal Python example (adds two numbers) | No |
| `sample_agent/` | Sample Java repository (`Palindrome.java`) used as the agent's test target | — |
| `workspace/` | Working clone the agent builds in; created by `SamplePipeline.py` | — |
| `keys.txt`, `links.csv` | Input files for the attachment cleanup script | — |

---

## Requirements

- Python 3.9 or later
- Python packages:
  ```bash
  pip install requests anthropic
  ```
- For the AI agent only:
  - Java JDK (`javac` and `java` on `PATH`)
  - Git, with access to the target Bitbucket repository
  - An Anthropic API key
- For the Jira tools: a Jira Cloud account and an API token from
  <https://id.atlassian.com/manage-profile/security/api-tokens>

---

## 1. AI build-fix agent: `SamplePipeline.py`

### How it works

```
clone / pull main ──► build (javac + java)
                        │
              passes ───┴─── fails
                │              │
         "nothing to do"   create branch autofix/<timestamp>
                               │
                     ┌──► ask Claude for a fix (build log + affected files)
                     │         │
                     │    write the fix, rebuild
                     │         │
                     └─ fail ◄─┴─► pass (max 3 attempts)
                                    │
                        commit, push, open Bitbucket PR
                                    │
                    wait for a reviewer (polls every 30 s, up to 24 h)
                                    │
            approved ─► squash-merge ─► pull main ─► rebuild to confirm
            changes requested / declined / timeout ─► stop for a human
```

1. **Checkout**: clones the repository into `workspace/` (first run only), then checks out and pulls `main`.
2. **Build**: compiles every `.java` file into `workspace/out` and runs the `Palindrome` class.
3. **Fix loop**: on failure, the agent creates an `autofix/<timestamp>` branch and sends the build log, plus the source of each file the log mentions, to Claude (`claude-sonnet-5-5`). Claude returns JSON with the file path, the full new content, and an explanation. The agent writes the file and rebuilds, up to **3 attempts**.
4. **Pull request**: when the build passes, the agent commits, pushes, and opens a PR to `main` through the Bitbucket REST API.
5. **Human review**: the agent polls the PR every 30 seconds for up to 24 hours.
   - Approved by someone other than the author: the agent merges.
   - Changes requested, declined, or timed out: the agent stops and leaves it to a human.
6. **Merge and verify**: squash-merges the PR (unless a human already merged it), pulls `main`, and rebuilds to confirm the fix.

### Safety guardrails

- At most 3 fix attempts. After that it stops and asks for a human ("Escalate to a human").
- The model can only write files **inside** `workspace/`. Any path outside the repository raises an error.
- The model is told to make the smallest change and never to touch tests or CI config.
- Nothing merges without a reviewer's approval. The PR author's own approval is ignored.
- Every shell command has a 10-minute timeout.

### Configuration

Edit the constants at the top of `src/SamplePipeline.py`:

| Setting | Meaning |
|---|---|
| `WORKSPACE_ID` | Bitbucket workspace ID |
| `REPO_SLUG` | Repository slug (default `sample_agent`) |
| `BASE` | Target branch (default `main`) |
| `CLONE_URL` | HTTPS clone URL of the repository |
| `MAX_ATTEMPTS` | Number of fix attempts (default 3) |
| `MAX_WAIT_SECONDS` | How long to wait for review (default 24 h) |

Set these environment variables. Don't put credentials in the code.

```powershell
$env:ANTHROPIC_API_KEY = "<your Anthropic API key>"
$env:BB_USERNAME       = "<your Bitbucket username/email>"
$env:BB_API_TOKEN      = "<your Bitbucket API token>"
```

### Run

```powershell
python src/SamplePipeline.py
```

Run it from the project root: `workspace/` is created relative to the current directory.

### Trying it out

`sample_agent/src/Palindrome.java` contains a deliberate compile error (a missing semicolon). Push it to the target repository's `main` and run the agent. It should detect the failure, fix it, and open a PR.

### Current limitations

- The build is hard-coded for plain Java (`javac` plus running `Palindrome`). Maven, Gradle, or another main class needs changes to `build()`.
- Each attempt changes one file.
- Bitbucket Cloud only.

---

## 2. Jira attachment size report: `jira_attachment_size_report.py`

Read-only. It shows how much storage a Jira project's attachments use, so you can plan a cleanup.

```powershell
$env:JIRA_BASE  = "https://<your-domain>.atlassian.net"
$env:JIRA_EMAIL = "<your email>"
$env:JIRA_TOKEN = "<your API token>"

python src/jira_attachment_size_report.py --project ABC --top 25
```

| Option | Default | Meaning |
|---|---|---|
| `--project` | `ABC` | Jira project key |
| `--top` | `25` | How many of the largest tickets to list |
| `--csv` | `attachment_report.csv` | Output file |

**Output**
- Console: number of tickets with attachments, attachment count, and total size in bytes, GB and GiB.
- The top N tickets by attachment size, and totals by file type.
- `attachment_report.csv`: one row per attachment (issue key, attachment ID, filename, size, MIME type, created date).

It uses Jira Cloud's paginated `/rest/api/3/search/jql` endpoint and retries automatically on rate limiting (HTTP 429).

---

## 3. Jira attachment cleanup: `jira_attachment_cleanup.py`

Moves attachments out of Jira in four steps: **download → upload to OneDrive → comment → delete**.

### Input files

- `keys.txt`: issue keys, one per line or separated by spaces, commas or semicolons (for example `ABC-9722`). Lines that start with `#` are ignored.
- `links.csv`: `key,link` rows with each ticket's OneDrive share link. Only needed for the comment and delete steps. Rows without a real `http(s)` link are ignored.

### Steps

```powershell
# 1) Download every attachment into ./downloads/<KEY>_Attachments/ (with manifest.json)
python src/jira_attachment_cleanup.py download keys.txt --out ./downloads

# 2) Manually copy the <KEY>_Attachments folders to OneDrive, share each one,
#    and put the share links in links.csv

# 3) Post a comment on each ticket with its OneDrive link
python src/jira_attachment_cleanup.py comment keys.txt links.csv

# 4) Delete: dry run first, then for real
python src/jira_attachment_cleanup.py delete keys.txt links.csv --out ./downloads
python src/jira_attachment_cleanup.py delete keys.txt links.csv --out ./downloads --confirm
```

The comment posted in step 3 reads:
> As a part of storage cleanup activity the attachments from this ticket are removed and uploaded to one drive here `<link>`

### Safety guardrails

- **Deletion is permanent.** Without `--confirm`, `delete` only lists what it would remove.
- An attachment is deleted only if a local copy exists with **exactly the size Jira reports**, **and** the ticket has a valid link in `links.csv`.
- Downloads go to a `.part` file first and are size-checked before being kept. Re-running skips files that are already complete.
- Saved files are prefixed with the attachment ID, so two files with the same name on one ticket don't overwrite each other.
- One failed file doesn't stop the rest. Failures are listed at the end, and the command exits with code 1.

---

## 4. Bulk attachment downloader: `DownlaodJiraAttachments.py`

An interactive alternative to step 1 above. It prompts for your Jira domain, email, API token (hidden input), and an input file:

- **CSV**: must have an `Issue Key` column.
- **TXT**: one issue key per line.

```powershell
python src/DownlaodJiraAttachments.py
```

It saves files to `Bulk Attachments <timestamp>/` with an `attachments_report.csv`, logs to `jira_attachment_download_<timestamp>.log`, and writes `failed_downloads.log` if anything fails. It pauses briefly every 5 files to avoid rate limits.

> Note: this script saves files by their original name, so two attachments with the same name on different issues overwrite each other. Use `jira_attachment_cleanup.py download` when you need every file kept.

---

## Project structure

```
Python - AI Agent/
├── src/
│   ├── SamplePipeline.py              # AI build-fix agent (Claude + Bitbucket)
│   ├── jira_attachment_size_report.py # Read-only storage report
│   ├── jira_attachment_cleanup.py     # Download / comment / delete workflow
│   ├── DownlaodJiraAttachments.py     # Interactive bulk downloader
│   └── FirstProgram.py                # Python basics example
├── sample_agent/                      # Sample Java repo used as the agent's target
│   └── src/Palindrome.java
├── workspace/                         # Agent's working clone (generated)
├── downloads/                         # Downloaded attachments (generated)
├── keys.txt                           # Issue keys input
├── links.csv                          # key,link input for comment/delete
└── .vscode/launch.json                # VS Code "Python Debugger: Current File"
```

---

## Security notes

- Never commit API tokens. Every script reads credentials from environment variables, or prompts for them in `DownlaodJiraAttachments.py`.
- Keep generated and downloaded data out of Git: `downloads/`, `Bulk Attachments*/`, `workspace/`, `*.log` and `attachment_report.csv`.
- Use a Jira account that has only the permissions the task needs. The cleanup script's delete step needs permission to delete attachments.
