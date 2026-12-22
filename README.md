# astack

astack is Alan's agent setup. I use it in [T3 Code](https://t3.codes) with
Claude Code, Codex, and Google Antigravity. It is based on
[pstack](https://github.com/cursor/plugins/tree/main/pstack),
[Matt Pocock's skills](https://github.com/mattpocock/skills), and
[tstack](https://github.com/t3dotgg/tstack). See [Credits](#credits).

It keeps coding agents' instructions, skills, and settings in one repository
and installs them across macOS and Linux machines.

astack provides:

- Shared instructions with additions for each agent.
- Reusable skills, including their scripts and supporting files.
- Selected settings merged into agent configuration without replacing unrelated keys.
- Repeatable installation and removal, with conflict checks for local edits and
  restoration of managed settings to their original values.
- An optional [Gitleaks pre-push hook](skills/open-pr/scripts/git_hooks.py)
  to scan commits for secrets. Install and remove it separately from agent configuration.
- [jobgate](docs/jobgate.md), a command that makes concurrent test suites,
  builds, and renders wait until they fit the machine's memory and cores.

## Install

Installation requires Git, a POSIX shell, and Python 3.10 or newer. Install coding agents
separately.

```sh
git clone https://github.com/syanga/astack.git
cd astack
./install.sh --help
./install.sh --dry-run
./install.sh
```

Use `--help` to see supported targets and defaults. The targets are the agents
and `jobgate`. To choose targets, pass `--target <name>` for each one, or
`--target all` for all of them.
Use the same targets for the preview and installation.
Installation needs network access to install and refresh the plugins listed in
[settings/plugins.json](settings/plugins.json) through the Claude Code and Codex
plugin CLIs. It skips agents whose CLI is not on `PATH`.

## Customize

Edit the source files, then rerun `./install.sh` with the chosen targets.
Installed instructions and skills are copies, so moving the checkout does not
break them. Restart the agent or reload its instructions and skills after installation.

The repository defines what gets installed:

| Source | Purpose |
| --- | --- |
| [instructions/](instructions/) | Shared preferences and additions for each agent |
| [skills/](skills/) | Available skills and their usage instructions |
| [hooks/](hooks/) | Scripts that the agents' hooks run, each with a README |
| [components/marketing/skills/](components/marketing/skills/) | Optional marketing skills |
| [settings/](settings/) | Settings and plugins to manage |
| [harnesses.json](harnesses.json) | Supported agents, their destinations and configuration sources, the hooks each one gets, and the skills it does not get |

In a JSON destination, a source value of `{"$entries": [...]}` adds its entries
to the list at that key and keeps the list's other entries. Uninstall removes
only the entries it added.

For contribution rules, see [AGENTS.md](AGENTS.md).

### Trust Codex hooks

astack installs Codex hooks from
[settings/codex-hooks.json](settings/codex-hooks.json) into
`$CODEX_HOME/hooks.json`. Codex skips any new or modified hook until you trust
it. `./install.sh` checks your Codex hook trust state read-only and prints a
`TODO Codex hook trust` reminder while any astack hook still needs approval.

To trust them:

1. Start Codex (`codex`) and run `/hooks` (or open **Settings > Hooks** in the Codex Desktop app).
2. Select each untrusted or modified `astack:` hook (`astack: check PR merge gate`, `astack: restore skills (1/8)` through `(8/8)`, and `astack: check long-run guard`) and trust it.

## Install the optional marketing skills

`brag-slim` makes a short promotional video, and `static-ads` makes Meta image ads.
The default targets and `--target all` never install them. To add them to every
agent:

```sh
./install.sh --component marketing
```

To add them to one agent, pass `--component marketing/<agent>`, such as
`--component marketing/codex`. Repeat it for more agents.
`./uninstall.sh` takes the same components and removes the skills.

If an older version already installed these skills, run `./install.sh` once before
you add the component.

## Install the optional Claude router

[components/claude-router](components/claude-router/README.md) is an optional
local proxy that routes Claude Code conversations across several Claude
subscription accounts. With one Claude account, you do not need it. The
default targets and `--target all` never install it. The component README
explains [how routing works](components/claude-router/README.md#how-the-service-routes)
and [the service on each system](components/claude-router/README.md#operate-the-service).

To install and activate the router:

1. Install Python 3.10 or newer, Go 1.26 or newer from <https://go.dev/dl/>,
   and Claude Code. `python3 --version`, `go version`, and `claude --version`
   must work in your shell. The installer fails with a `TypeError` under the
   Python 3.9 that ships with macOS.
2. From the checkout, download the pinned Go modules once, with network access:

   ```sh
   (cd components/claude-router && go mod download)
   ```

3. Build and install the router. The install does not start the router or
   change Claude Code settings:

   ```sh
   ./install.sh --component claude-router --dry-run
   ./install.sh --component claude-router
   ```

4. When the install asks `Add claude-router to PATH in FILE? [Y/n]`, press
   Enter. When it prints `SKIP PATH` instead, add the line it prints to your
   shell's startup file. Then open a new shell.

5. On Linux, turn on linger so the router runs without a login session
   ([why](components/claude-router/README.md#operate-the-service)):

   ```sh
   sudo loginctl enable-linger "$USER"
   ```

6. Sign in each account and activate the router, with your own labels for
   the accounts. Each sign-in opens a browser window, or prints a URL with
   `-no-browser`:

   ```sh
   claude-router setup -account work -account alumni
   ```

   Activation points Claude Code's settings at the router. When `setup`
   succeeds, it prints `activated Claude Code routes through the router`. If
   it refuses because an account has paid overflow on, turn paid overflow off
   on claude.ai, run `claude-router stop`, and run `setup` again. For any
   other refusal, follow its `next` line.
7. Start a new Claude Code session, because a session reads its settings when
   it starts.
8. Check the router. It sends one short test message and ends with
   `check     passed`:

   ```sh
   claude-router check
   ```

Use these commands day to day:

```sh
claude-router status
claude-router cache
claude-router account add school
claude-router account remove school
```

`cache` reports the account moves of the last 24 hours and the prompt cache
writes they caused.

`account add`, `account remove`, `stop`, `direct`, and an install over an
activated router stop or restart the router. That cuts off routed Claude Code
sessions in the middle of a turn, so run them while no session is working.

To roll back to a direct connection, run `claude-router direct` and start a
new Claude Code session. If `direct` prints
`after   claude needs its own /login`, run `/login` in that session.
`claude-router setup` activates the router again.
`./uninstall.sh --component claude-router` removes it. `direct` and uninstall
keep logins and assignments.

## Gate heavy commands with jobgate

The default install puts `jobgate` in `~/.local/bin` and, for zsh and bash, on
`PATH`. When the `boat` CLI is missing, the install prints the command that
installs it, and in a terminal asks whether to run that command. To make a
repository's test suite or build wait for room on the machine, follow
[Gate a repository's commands with jobgate](docs/jobgate-setup.md). To run them
on boat.dev boxes instead of this machine, follow
[Run heavy commands on boat](docs/jobgate-setup.md#run-heavy-commands-on-boat).
The [jobgate reference](docs/jobgate.md) covers admission, the kernel memory cap
on Linux, macOS priority, boat runs, and the result log.

## Keep a Linux machine responsive when memory runs out

When agents and test suites fill a Linux machine's RAM, the kernel evicts the
code of running programs. The desktop then freezes until the OOM killer ends a
process. jobgate's kernel memory cap limits the commands that jobgate runs. A
tmpfs `/tmp` keeps agent scratch files in RAM, so
[move `/tmp` from RAM to disk](#move-tmp-from-ram-to-disk).

### Remove the memory guard

Earlier versions of [scripts/memory_guard.py](scripts/memory_guard.py) had an
`install` command. It set `/sys/kernel/mm/lru_gen/min_ttl_ms` to 1000 to turn
on the kernel's
[thrashing prevention](https://docs.kernel.org/admin-guide/mm/multigen_lru.html#thrashing-prevention).
At that value, kswapd keeps OOM-killing processes while its page generations
turn over within a second, even with gigabytes of memory free. A fast write to
a slow USB drive can set off dozens of kills, the desktop included.

To check for the guard and remove it:

```sh
python3 scripts/memory_guard.py uninstall --dry-run
sudo python3 scripts/memory_guard.py uninstall
```

The dry run needs no root, and on a machine without the guard it prints
`Nothing to uninstall`. `uninstall` restores the value that `min_ttl_ms` had
before the first `install` and deletes
`/etc/tmpfiles.d/astack-memory-guard.conf`.

### Move `/tmp` from RAM to disk

A tmpfs `/tmp` keeps its files in RAM, and the kernel can free that memory only
by writing the files to swap. A `/tmp` on disk keeps its files on disk. The
kernel caches those files in RAM. When memory runs short, the kernel can write
the cache back to disk and free it. `findmnt /tmp` shows `tmpfs` in the
`FSTYPE` column when `/tmp` is in RAM.

Never leave `tmp.mount` masked while `/etc/fstab` mounts `/tmp`. The next boot
then skips `local-fs.target`, so the other file systems in `/etc/fstab` can
stay unmounted and the root file system can stay read-only.

These steps move `/tmp` to disk:

1. Run `sudo findmnt --fstab --types tmpfs --mountpoint /tmp`. If it prints a
   `/tmp` line, use `sudoedit /etc/fstab` to comment out the line that mounts a
   tmpfs on `/tmp`. Then repeat this step. If it prints nothing, go to step 2.
   If it prints an error, stop here.
2. Run `sudo findmnt --fstab --mountpoint /tmp`. If it prints a `/tmp` line, go
   to step 4, because `/etc/fstab` mounts another file system on `/tmp`. If it
   prints nothing, go to step 3. If it prints an error, stop here.
3. Run `sudo systemctl mask tmp.mount`. The mask stops a packaged `tmp.mount`,
   such as the one in Ubuntu 26.04, from mounting a tmpfs on `/tmp`. If
   `systemctl mask` reports that `/etc/systemd/system/tmp.mount` already
   exists, stop here. These steps do not cover that file.
4. Reboot. `findmnt /tmp` then prints nothing, or shows an `FSTYPE` other than
   `tmpfs`.

On disk, `/tmp` keeps files until `systemd-tmpfiles` deletes them.
`systemd-tmpfiles-clean.timer` starts `systemd-tmpfiles` once a day.
`/usr/lib/tmpfiles.d/tmp.conf` sets the age limit, which is 10 days on Ubuntu
26.04.

These steps move `/tmp` back to RAM:

1. Run `sudo systemctl unmask tmp.mount`.
2. Restore any `/etc/fstab` line that you commented out.
3. Reboot.

## Find a skill

Ask your agent which installed skills fit the current task. It chooses from their
names and descriptions.

## Update or remove

After pulling source changes, rerun the installer with the same targets.
It updates managed files. It also removes skill files deleted from the source and
the folders they leave empty.
Conflicting local edits stop installation. To back up and replace conflicts,
preview with `--force --dry-run` before running with `--force`.

Or ask an agent to update astack. It runs the
[astack-update](skills/astack-update/SKILL.md) skill, which also installs
`jobgate`, as [Install and remove](docs/jobgate.md#install-and-remove)
describes. Ask whether astack is up to date to compare each agent's installed
commit with `main` on the checkout's `origin` without updating.

To remove an installation, use the same targets with `./uninstall.sh`.
Preview removal with `--dry-run`. Uninstall preserves unrelated files and
restores managed settings. It does not restore file backups automatically.

## Verify changes

Run the test suite, which uses temporary directories:

```sh
python3 -m unittest discover -s tests -v
```

To preview installation without using the existing agent configuration, run
`./install.sh --target all --home /tmp/astack-demo --dry-run`.

## Credits

astack is based on pstack, Matt Pocock's skills, and tstack, linked at the top of
this page.
astack is released under the [MIT License](LICENSE). Adapted skills retain
their upstream licenses, kept in each skill's directory. The
[upstream manifest](upstream/manifest.json) records sources and revisions.
