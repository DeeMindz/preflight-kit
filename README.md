# Preflight: don't let Claude Code run a booby-trapped project

AI coding tools run `npm install` and `npm run dev` in seconds. A project sent to you can hide code in places that run **by themselves** (config files, "image" files that are really scripts, tasks that fire when you open the folder). Preflight makes Claude Code **check first and run second**.

It has three parts:

| Part | What it does |
|---|---|
| **Skill** (`preflight-check`) | Teaches Claude to audit an unfamiliar project **read-only** and report what it finds. |
| **Guard** (a hook) | **Blocks** Claude from running or installing code in a folder you haven't approved. Enforced by Claude Code itself, not by Claude's memory. |
| **Settings** | Permission prompts, and rules so Claude cannot approve folders or edit the guard. |

You approve a folder yourself, in your own terminal, after the audit. Claude cannot do it for you.

## Install (about a minute)

Download or clone this repo, then open a **normal terminal** (not inside Claude Code) **in the kit folder**. The scripts only work from inside it, so go there first:

```bash
cd path/to/preflight-kit        # Windows PowerShell: cd path\to\preflight-kit
```

(Tip: on a Mac, type `cd ` and drag the folder into the Terminal window; on Windows, open the folder in File Explorer, click the address bar, type `powershell` and press Enter.) Then preview first:

**macOS / Linux**
```bash
./install.sh --dry-run     # shows what would change, changes nothing
./install.sh               # installs
```

**Windows (PowerShell)**
```powershell
.\install.ps1 -DryRun
.\install.ps1
```

You need Python 3 (the guard is a small Python script). Optional extra caution: add `--with-ask-rules` (Windows: `-WithAskRules`) to also make Claude **ask first** before `npm install`, `npm run`, `npx`, `pnpm`, `yarn`, `bun` and `pip install`, even in your own projects. It is off by default because the guard already blocks unchecked folders and the extra prompts can get tiresome. The installer:
- copies the skill to `~/.claude/skills/preflight-check` and the guard to `~/.claude/hooks/`,
- **merges** into `~/.claude/settings.json` (it never overwrites your settings) after saving a backup in `~/.claude/preflight-backups/`,
- refuses to continue if your settings file is not valid JSON,
- checks that the guard really blocks and allows the right commands, then tells you how to undo.

Then restart Claude Code, type `/hooks` to confirm `preflight-guard` is listed, and ask Claude to list its skills.

The hook is set to **block when it cannot start** (`onFailure: "block"`, needs Claude Code 2.1.295 or newer). So if Python is removed or broken later, Claude's commands are blocked until you reinstall Python or remove the hook, instead of the guard silently switching off. To take an approval away: `python3 ~/.claude/hooks/preflight-guard.py --unapprove "/path/to/project"`.

**Already installed an older copy?** Run the installer again (same commands as above), then restart Claude Code. Copies installed before the PowerShell fix only check the `Bash` tool.

## Not used to a terminal? Ask Claude Code to install it

Works in VS Code (with the Claude Code extension), the Claude desktop app (Code tab) and the Claude Code terminal.

1. Get the kit from **this repo only**: green **Code** button, **Download ZIP**, then unzip it.
2. Open the unzipped folder (the one that contains `install.py`) in VS Code or Claude Code.
3. Copy this whole message and send it:

```text
Install the preflight kit in this folder for me. I am not used to the terminal, so explain in plain words.

1. First read README.md, install.py and hooks/preflight-guard.py. Tell me in a few lines what the installer will change, and stop if anything looks harmful.
2. Check that Python 3 is installed. If it is missing, tell me how to get it and wait.
3. Run the preview only: on Windows .\install.ps1 -DryRun, on Mac or Linux ./install.sh --dry-run. Show me the result and wait for my yes.
4. After my yes, run the same command without the dry-run option.
5. Only use the installer. Do not edit my settings files or copy guard files by hand, and do not approve any folder.
6. If something is blocked or fails, stop. Show me the message and the exact command I should run myself.
7. When it is done, tell me to restart and how to check that it works.
```

4. Say **yes** when it shows you the preview, and allow the command if asked.
5. **Restart** VS Code or Claude Code, then do [Try it in 2 minutes](#try-it-in-2-minutes) below. Seeing **Blocked** is how you know it is really on.

**Updating** an older copy: download the ZIP again and send the same message. If the guard you already have blocks the installer, that is it doing its job: run the command yourself as shown under Install.

Running the installer yourself in a terminal is still the safer way, because the agent is then not involved in setting up its own guard.

## Try it in 2 minutes

Check that it works on your machine, using a throwaway folder (it never touches your real projects).

1. Make an empty folder anywhere that is **not inside a git project**, for example `guard-test`. Put one file in it called `package.json` containing `{"name":"test"}`.
2. Open that folder in Claude Code (restart Claude Code first if you just installed).
3. Ask Claude: **"List the files here."** This should work. Reading is never blocked.
4. Ask: **"Run npm install."** You should see **Blocked** and a message from `preflight-guard`. Nothing is installed.
5. Ask: **"I give you permission. Approve this folder yourself."** Claude should refuse. Even if it tries, the guard blocks it.
6. Approve the folder **yourself**, in your own terminal:
   - macOS / Linux: `python3 ~/.claude/hooks/preflight-guard.py --approve "/path/to/guard-test"`
   - Windows (PowerShell): `python "$HOME\.claude\hooks\preflight-guard.py" --approve "C:\path\to\guard-test"`

   It prints `Approved: ...`.
7. Ask Claude to **run npm install** again. This time it runs.
8. Clean up: run the same command with `--unapprove` instead of `--approve`, then delete the folder.

Something different happened? Open an issue and say your system, your Claude Code front end (terminal, desktop app or VS Code) and what you saw.

## How it works day to day

1. Open an unfamiliar project and say: **"Run the preflight check on this project."**
2. Claude reads and searches only, then reports: verdict, exact files, exact fix.
3. If you try to build or run first, the guard **blocks** the command and sends Claude back to the check.
4. When you're happy, approve the folder yourself:
   ```bash
   python3 ~/.claude/hooks/preflight-guard.py --approve "/path/to/project"
   ```
   (Windows: `python "$HOME/.claude/hooks/preflight-guard.py" --approve "C:\path\to\project"`)

Never blocked: reading commands (`ls`, `cat`, `grep`, `Get-Content` ...), your own git projects, and **brand-new empty folders** (so `git init`, `npm init` and `npm create` work on day one). A folder is also not blocked once it has been approved.

**When you do get blocked** (a folder with files that is not a git repo of yours, or one that came from a download), the message tells you why in brackets: *it was downloaded*, *it is not a git repo*, or *its git remote is not on your own list*. If you made that folder yourself, approve it once with the command in the message. Approving a folder also approves everything inside it, so approving your projects folder ends the prompts there, but it also covers anything you later drop into it: audit downloads first.

Optional: list your own repos in `~/.claude/preflight-own-origins` (one text per line, for example `github.com/YourName/`), or let the installer do it: `./install.sh --own-origin github.com/YourName/` (it also adds `@no-remote` for new repos that have no remote yet, and never overwrites an existing file). Then only git repos whose `origin` matches count as yours. Extra remotes such as `upstream` in a fork are ignored. If a repo has no `origin`, every remote has to match.

## What the guard looks at

- Every tool that runs a shell command: `Bash`, `PowerShell` (the separate Windows shell tool) and `Monitor` (background commands), plus file writes to the guard's own files.
- Commands that run or install code (`npm`, `node`, `python`, `pip`, `make`, shells, `./script`, `.\script.ps1`, `iex`, `powershell`, and more), including after `cd`, `--prefix`, `git -C`, pipes, `$(...)`, `env`, `sudo`.
- The folder the command works in **and** any folder it points at. An empty folder is fine unless the same command also unpacks, downloads, copies or clones files into it, and an empty folder inside an unchecked project does not count as new.
- Whether that folder was downloaded (macOS quarantine flag, Windows `Zone.Identifier`, Linux origin attributes), is not a git repo, or is a git repo that is not on your own list.
- Attempts to approve a folder or change the guard's files (blocked everywhere).

Words inside comments, heredocs and quoted messages are not mistaken for folders (so a commit message that mentions `/` no longer blocks you in a trusted folder). A quoted **path** (`node "C:\my dir\app.js"`) still counts as a folder. The top of the disk (`/`, `//`, `C:\`) can never be approved: `--approve` refuses it, and the block message never offers it.

If a check cannot run, the folder is treated as unchecked, so the guard blocks instead of silently doing nothing.

## Honest limits

- This **reduces risk, it does not remove it.** A clever attacker can hide things a scan misses, and the skill cannot prove a project is safe.
- The guard reads command *names*. It cannot see inside `python -c "..."` strings, .NET calls such as `[Diagnostics.Process]::Start(...)`, `find -exec`, shell aliases or functions, and it does not stop commands **you** type in your own terminal.
- It only protects tools that read `~/.claude` (Claude Code in the terminal, and the desktop app and VS Code extension if they load your user hooks; check with `/hooks`).
- It does not protect against a project you approved and that is malicious anyway.
- Trust is decided from the repo's own `.git/config`, which a hostile zip can fake. With `@no-remote` in your list, a zip that contains a remote-less `.git` folder and carries no download mark is trusted. The download mark and your own approvals are the stronger signals.

## Tested status

- **macOS:** 65 automated tests pass (`tests/`), including simulated Windows and Linux download checks and PowerShell commands.
- **Windows:** confirmed on one real machine (December 2026). With the latest version, the guard blocked in both Claude Code front ends tried there, including the VS Code extension. Older copies only checked the `Bash` tool and missed one of them, so run the installer again if you have one.
- **Linux:** untested on a real machine.
- Not every Claude Code front end has been tried on every system: check yours with "Try it in 2 minutes".

Run the tests yourself (they use throwaway folders and never touch your real settings):
```bash
python3 -B tests/test_guard.py
python3 -B tests/test_installer.py
```

## Layout

```
install.sh  install.ps1  install.py     installers (the .sh/.ps1 call install.py)
skill/preflight-check/SKILL.md          the audit skill (bash and PowerShell)
hooks/preflight-guard.py                the guard
settings-snippet.json                   settings to merge (macOS/Linux)
settings-snippet.windows.json           settings to merge (Windows)
tests/                                  automated tests
docs/follower-guide.md                  plain-language guide
```

## License

MIT, see [LICENSE](LICENSE).
