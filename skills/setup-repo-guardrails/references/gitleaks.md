# Scan outgoing commits for secrets

Run the [open-pr installer](../../open-pr/scripts/git_hooks.py) from the
target repository. Set `SKILLS_DIR` to the absolute path of the directory
containing both skills.

```sh
python3 "$SKILLS_DIR/open-pr/scripts/git_hooks.py" install --repo .
```

Run it again to verify the installation. The installer shares the hook across
linked worktrees and chains an existing executable pre-push hook. If it refuses
the installation, resolve the conflict before pushing. Keep CI scanning in
place because a local hook only protects clones where it runs.

Test in a disposable repository with a local bare remote. Install the hook,
push a clean commit, then try a commit with a synthetic token from the
[hook tests](https://github.com/syanga/astack/blob/main/tests/test_git_hooks.py).
Confirm the hook blocks the push and the remote tip stays unchanged. Drop
the test commit in the disposable clone and push a clean replacement.
