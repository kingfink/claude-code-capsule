# claude-code-capsule

Run Claude Code in Docker with one volume per identity, so logins never mix.

**Not a sandbox.** A capsule mounts the directory you launch it from read-write and has unrestricted network access. Launch it from a project directory, never from `~`.

## Setup

```
docker build -t ccc .
echo 'source /path/to/claude-code-capsule/bin/ccc-identities.sh' >> ~/.zshrc
cp bin/ccc-identities.local.sh.example bin/ccc-identities.local.sh
```

Add a wrapper per identity to `bin/ccc-identities.local.sh` (gitignored), then open a new zsh:

```
ccc-acme() { ccc-run acme --env-file "$HOME/.config/ccc/acme.env" "$@"; }
```

## Usage

```
cd ~/clients/acme && ccc-acme        # run Claude (/login once per identity)
ccc-acme -- bash                     # run something else instead
ccc-acme --memory=8g                 # docker run flags go before --
CCC_MEMORY=8g CCC_CPUS=4 ccc-acme    # defaults: 4g, 2 CPUs
ccc-build                            # rebuild (e.g. for a newer Claude Code) and prune old images
```

- **Env file:** plain `KEY=value` lines (quotes are literal, no `export` or `$VAR`). A bare `KEY` passes the host's value through. For `gh` and HTTPS pushes, set `GH_TOKEN` and `GIT_AUTHOR_*`/`GIT_COMMITTER_*` there.
- **Tools:** `~/.claude/bin` (on `PATH`) and `XDG_CONFIG_HOME` live in the identity volume. `setup/<name>.sh` (gitignored; start from `setup/example.sh.example`) runs at every launch, so keep it idempotent.

## GitHub context without a capsule token

Run `capsule-github` on the host, from the same project directory you launch the capsule from. It uses your host's GitHub CLI login to save JSON files that Claude can read through the ordinary project mount. It needs Python 3.9+ and a current [GitHub CLI](https://cli.github.com/); run `gh auth login` on the host if needed. No GitHub credentials are copied into the capsule.

The command is available after sourcing `bin/ccc-identities.sh` again or opening a new zsh. You can also run `/path/to/claude-code-capsule/bin/capsule-github` directly.

```sh
cd ~/clients/acme
capsule-github list-issues                          # all open issues in gh's current repo
capsule-github list-issues --repo acme/app --state all
capsule-github get-issue --issue 123
capsule-github get-pr --pr https://github.com/acme/app/pull/456
ccc-acme
```

Each command prints the saved file's path. By default, files go under `.capsule/github/HOST/OWNER/REPO/` in the current directory: `issues-open.json` (or `issues-closed.json` / `issues-all.json`), `issue-123.json`, and `pr-456.json`. The helper creates a `.gitignore` inside `.capsule/github/` to keep its contents out of commits. Re-run a command to refresh its file. Tell Claude which snapshot to read, for example: “Read `.capsule/github/github.com/acme/app/pr-456.json` and address the review feedback.”

- `list-issues` saves issue metadata, including bodies, labels, assignees, and comment counts; it excludes PRs and does not fetch comment bodies.
- `get-issue` saves the issue under `issue` and its discussion under `comments`.
- `get-pr` saves PR metadata under `pull_request`, conversation comments under `comments`, review submissions under `reviews`, and inline review comments and replies under `review_comments` (including their file/line references and diff hunks).

The files preserve the returned REST fields and add `schema_version`, `command`, `host`, `repository`, `source_url`, and a UTC `fetched_at` timestamp. Lists and discussions fetch every available page using [`gh api --paginate --slurp`](https://cli.github.com/manual/gh_api). If any request fails, the command exits unsuccessfully and leaves the previous snapshot intact. These are snapshots of what the host account can read; they do not include full PR diffs, checks, timeline events, or review-thread resolution state.

Use `--repo OWNER/REPO`, `--repo HOST/OWNER/REPO`, or a repository URL to override gh's current repository. Item URLs select their own repository; a conflicting `--repo` is an error. Use `--output path.json` for another destination or `--output -` for JSON on stdout. Custom destinations are not automatically ignored by Git.

This helper currently supports ordinary capsules. Auto mode starts from committed files, so it does not include these ignored snapshots.

## Auto mode (experimental)

`ccc-run-auto` runs Claude in [auto mode](https://code.claude.com/docs/en/permission-modes) on a throwaway clone of the current repo and a throwaway copy of the identity, then hands the changes back as a patch for you to review and apply. It can reach only the Anthropic API, through a proxy that holds the API key. Rebuild with `ccc-build` if your image predates it.

```
ccc-acme-auto() { ccc-run-auto acme-auto "$HOME/.config/ccc/acme-auto.env" "$@"; }

ccc-acme-auto                                            # auto mode
ccc-acme-auto -- claude --dangerously-skip-permissions   # no permission checks
```

- Run it from a clean checkout. The env file must set `ANTHROPIC_API_KEY` (ideally one with a spend limit) and can't hold other secrets.
- Nothing is committed for you. `ccc-auto-apply <run-id>` applies a patch you declined.
- Gitignored files like `node_modules` aren't in the clone. To let Claude reinstall them, allow the registry: `CCC_AUTO_ALLOW_HOSTS=registry.npmjs.org` (space-separated, `*.suffix` works). Every allowed host is a way for a prompt-injected run to send your code out.
- Blocked hosts are listed after each run. Details are in `~/.local/share/ccc/auto-runs/<run-id>/proxy.log`.
- After a crash, remove containers, networks and volumes labeled `ccc.auto=1`.
