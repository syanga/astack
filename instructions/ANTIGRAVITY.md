## Antigravity preferences

* Run any checks before a PR merge as separate commands. Then run the merge as the entire `run_command` command line: `gh pr merge <number> [--repo <owner>/<repo>] --match-head-commit <sha> [flags]`. Keep it on one line, with literal values, separate flags, and no quotes or shell syntax. The merge gate hook denies every other command that contains the merge words, such as `pr merge`. Write prose that contains the merge words to a file, and pass the file with `-F` or `--body-file`.
