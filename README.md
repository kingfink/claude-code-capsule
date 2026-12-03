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

## GitHub context

Run on the host from your project directory. Requires Python 3.9+ and an authenticated `gh` 2.48+.

```sh
ccc-gh issue list --label bug --limit 100
ccc-gh issue view 123
ccc-gh pr list --state all
ccc-gh pr view 456                       # number or URL; omit for current branch
```

Supports `issue list`, `issue view`, `pr list`, and `pr view` with normal `gh` arguments. Lists keep gh's default limit of 30. JSON formatting is automatic; `pr view` also fetches inline comments and replies through `gh api`. For leading-dash searches, use `--search=-draft:true`.

JSON goes to Git-ignored `.capsule/github/OWNER/REPO/`. Give Claude the printed project-relative path; rerun to refresh. The `data` field contains gh's JSON, with `reviewComments` added for PR views. Each list command overwrites its previous snapshot, even with different filters; use `--output PATH` to keep several (`-` for stdout). Ordinary capsules only; auto mode excludes these snapshots.

### Publish replies and descriptions

Ask your agent to address the exported feedback and prepare a JSON batch. Stop the capsule before reviewing the file, read the full bodies, and keep the capsule stopped until publishing finishes. Run this command on the host:

```sh
ccc-gh apply .capsule/github/replies.json --target https://github.com/OWNER/REPO/pull/456
```

Choose `--target` independently: copy the main PR or issue URL from your browser after opening the item you intend to answer. Do not copy that argument from the batch file or the agent's message. It pins the hostname, repository, resource type, and number; it does not approve the text. Stopping the capsule prevents the agent from changing that text between your review and publication.

One file targets one PR or issue. The agent can use the snapshot's `source_url` for the batch's `target`; include the Markdown text directly in each `body`:

```json
{
  "target": "https://github.com/OWNER/REPO/pull/456",
  "actions": [
    {"action": "comment", "body": "Addressed the review and added regression coverage."},
    {"action": "reply", "comment_id": 789, "body": "Fixed this case in the latest commit."},
    {"action": "description", "body": "Updated PR description.\n\nValidation: tests pass."}
  ]
}
```

- `comment` adds a top-level PR or issue comment. To respond to a review summary or conversation comment, quote or link to it in the body.
- `reply` posts in an existing inline PR thread. Use the root comment's numeric `id` from `reviewComments`; when responding to a reply, use its `in_reply_to_id` instead.
- `description` replaces the entire PR description. Issues support only `comment`.

`apply` compares the batch target with `--target` locally before any `gh` call. Comparison ignores case and a trailing slash; mismatches and malformed targets fail without contacting GitHub. It validates the whole batch, rejects unknown fields and empty bodies, then publishes in order using the host's `gh` credentials for the independently chosen hostname. It prints each successful URL. Running the command publishes immediately without a confirmation prompt; it does not commit or push code, refresh snapshots, or track progress.

On failure it stops without retrying or undoing earlier writes. Check GitHub and prepare a new batch containing only unpublished actions before trying again; even the failed action may have reached GitHub. Rerunning the original file can duplicate comments.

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
