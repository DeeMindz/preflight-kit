#!/usr/bin/env python3
"""
Preflight kit installer (used by install.sh and install.ps1).

What it does
  1. Copies the skill   -> <claude dir>/skills/preflight-check/
  2. Copies the guard   -> <claude dir>/hooks/preflight-guard.py
  3. MERGES (never overwrites) the permissions and hook entries into
     <claude dir>/settings.json, after saving a backup copy.
  4. Checks the result: the settings file is valid JSON and the guard really
     blocks / allows the right commands.

Safety
  * Nothing is changed if your existing settings.json is not valid JSON.
  * Every file it replaces is first copied to <claude dir>/preflight-backups/<time>/
  * --dry-run shows what would happen and changes nothing.
  * Safest run by yourself in a normal terminal (the README also has an
    ask-Claude-Code option for people who do not use one).

Usage
  ./install.sh [--dry-run]            (macOS / Linux)
  .\\install.ps1 [-DryRun]             (Windows PowerShell)
  python3 install.py [--dry-run] [--claude-dir DIR]
"""
import argparse, copy, datetime, json, os, shutil, subprocess, sys, tempfile

KIT = os.path.dirname(os.path.abspath(__file__))
MARK = "preflight-guard.py"
IS_WIN = sys.platform.startswith("win")


class Refuse(Exception):
    """A reason to stop before changing anything."""


def say(msg=""):
    print(msg)


# ------------------------------------------------------------------ settings
def load_settings(path):
    if not os.path.exists(path):
        return {}
    with open(path, encoding="utf-8") as f:
        raw = f.read()
    if not raw.strip():
        return {}
    try:
        data = json.loads(raw)
    except ValueError as e:
        raise Refuse(f"Your existing settings file is not valid JSON, so I did not touch anything.\n"
                     f"  File: {path}\n  Problem: {e}\n"
                     f"  Fix or move that file, then run the installer again.")
    if not isinstance(data, dict):
        raise Refuse(f"Your settings file does not hold a JSON object, so I did not touch anything: {path}")
    return data


def _expect(container, key, kind, where):
    value = container.setdefault(key, kind())
    if not isinstance(value, kind):
        raise Refuse(f"Your settings file has an unexpected shape at {where}.{key} "
                     f"(expected {kind.__name__}); I did not touch anything.")
    return value


def hook_handler(claude_dir):
    """The hook entry written to settings.json: the program and its argument as
    separate items (no shell quoting problems on Windows), the full path to the
    guard, and onFailure=block so that a guard that cannot start blocks the
    action instead of silently doing nothing."""
    py = "python" if IS_WIN else "python3"
    guard = os.path.join(os.path.abspath(claude_dir), "hooks", MARK)
    return {"type": "command", "command": py, "args": [guard], "onFailure": "block"}


def merge(data, snippet, handler, with_ask=False):
    """Return (new settings, list of human-readable changes). Never removes anything
    the user already has."""
    data = copy.deepcopy(data)
    changes = []
    perms = _expect(data, "permissions", dict, "settings")
    for key in (("ask", "deny") if with_ask else ("deny",)):
        cur = _expect(perms, key, list, "permissions")
        for rule in snippet["permissions"].get(key, []):
            if rule not in cur:
                cur.append(rule)
                changes.append(f"permissions.{key}: added {rule}")
    hooks = _expect(data, "hooks", dict, "settings")
    pre = _expect(hooks, "PreToolUse", list, "hooks")
    entry = copy.deepcopy(snippet["hooks"]["PreToolUse"][0])
    entry["hooks"][0] = copy.deepcopy(handler)
    mine = [i for i, e in enumerate(pre) if isinstance(e, dict) and any(
        isinstance(h, dict) and MARK in json.dumps(h) for h in e.get("hooks", []) or [])]
    if not mine:
        pre.append(entry)
        changes.append(f"hooks.PreToolUse: added the preflight guard (matcher {entry['matcher']})")
    else:
        if pre[mine[0]] != entry:
            pre[mine[0]] = entry
            changes.append("hooks.PreToolUse: updated the existing preflight guard entry")
        for i in reversed(mine[1:]):
            del pre[i]
            changes.append("hooks.PreToolUse: removed a duplicate preflight guard entry")
    return data, changes


def write_json_atomic(path, data):
    d = os.path.dirname(path)
    fd, tmp = tempfile.mkstemp(dir=d, prefix=".settings-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
            f.write("\n")
        os.replace(tmp, path)
    except Exception:
        if os.path.exists(tmp):
            os.remove(tmp)
        raise


# ------------------------------------------------------------------ files
def same_file(a, b):
    try:
        with open(a, "rb") as fa, open(b, "rb") as fb:
            return fa.read() == fb.read()
    except OSError:
        return False


def same_tree(a, b):
    def files(root):
        out = {}
        for base, _, names in os.walk(root):
            for n in names:
                p = os.path.join(base, n)
                out[os.path.relpath(p, root)] = p
        return out
    fa, fb = files(a), files(b)
    return fa.keys() == fb.keys() and all(same_file(fa[k], fb[k]) for k in fa)


# ------------------------------------------------------------------ self-test
def selftest(guard_path):
    """Feed the installed guard a few commands in a throwaway folder (nothing is run)."""
    problems = []
    with tempfile.TemporaryDirectory(prefix="preflight-selftest-") as tmp:
        home = os.path.realpath(tmp)
        plain = os.path.join(home, "plain")
        os.makedirs(plain)
        with open(os.path.join(plain, "app.js"), "w") as f:   # not empty, so it counts as unchecked
            f.write("placeholder\n")
        env = {"HOME": home, "USERPROFILE": home, "PATH": os.environ.get("PATH", ""),
               "PYTHONDONTWRITEBYTECODE": "1"}
        if os.environ.get("SystemRoot"):
            env["SystemRoot"] = os.environ["SystemRoot"]

        def run(stdin_text):
            return subprocess.run([sys.executable, "-I", guard_path], input=stdin_text,
                                  capture_output=True, text=True, env=env, timeout=30).returncode

        def bash(cmd, tool="Bash"):
            return run(json.dumps({"tool_name": tool,"cwd": plain, "tool_input": {"command": cmd}}))

        for cmd, want in (("npm install", 2), ("cd . && node app.js", 2), ("ls -la", 0)):
            got = bash(cmd)
            if got != want:
                problems.append(f"guard gave exit {got} for {cmd!r} in an unchecked folder (wanted {want})")
        if bash("npm install", "PowerShell") != 2:
            problems.append("guard did not block a PowerShell install in an unchecked folder")
        if run("not json") != 0:
            problems.append("guard did not ignore garbage input")
    return problems


def verify_hook_command(handler):
    """Run the exact hook entry (program + arguments) as Claude Code would (macOS/Linux only)."""
    if IS_WIN:
        return None
    with tempfile.TemporaryDirectory(prefix="preflight-hookcheck-") as tmp:
        plain = os.path.realpath(tmp)
        with open(os.path.join(plain, "app.js"), "w") as f:   # not empty, so it counts as unchecked
            f.write("placeholder\n")
        env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
        def run(cmd):
            payload = json.dumps({"tool_name": "Bash", "cwd": plain, "tool_input": {"command": cmd}})
            return subprocess.run([handler["command"], *handler["args"]], input=payload,
                                  capture_output=True, text=True, env=env, timeout=30).returncode
        if run("npm install") != 2 or run("ls") != 0:
            return ["the hook entry from settings.json did not behave as expected when run as Claude Code runs it"]
    return []


# ------------------------------------------------------------------ main
def main(argv=None):
    ap = argparse.ArgumentParser(description="Install the preflight kit into Claude Code's folder.")
    ap.add_argument("--dry-run", action="store_true", help="show what would change, change nothing")
    ap.add_argument("--with-ask-rules", action="store_true",
                    help="also add the optional 'ask first' rules for npm/npx/pnpm/yarn/bun/pip install "
                         "(default: not added; the guard already blocks unchecked folders)")
    ap.add_argument("--own-origin", action="append", default=[], metavar="TEXT",
                    help="tell the guard which git repos are yours, for example github.com/YourName/ "
                         "(can be repeated). Creates ~/.claude/preflight-own-origins with these lines plus "
                         "@no-remote (repos with no remote yet). Never overwrites an existing file.")
    ap.add_argument("--claude-dir", default=os.path.join(os.path.expanduser("~"), ".claude"),
                    help="Claude Code folder (default: ~/.claude). Only change this for testing.")
    args = ap.parse_args(argv)
    claude = os.path.abspath(os.path.expanduser(args.claude_dir))
    dry = args.dry_run
    verb = "WOULD " if dry else ""

    try:
        if sys.version_info < (3, 8):
            raise Refuse("Python 3.8 or newer is needed.")
        src_skill = os.path.join(KIT, "skill", "preflight-check")
        src_guard = os.path.join(KIT, "hooks", MARK)
        snippet_path = os.path.join(KIT, "settings-snippet.windows.json" if IS_WIN else "settings-snippet.json")
        for p in (os.path.join(src_skill, "SKILL.md"), src_guard, snippet_path):
            if not os.path.exists(p):
                raise Refuse(f"Kit file missing: {p}")
        with open(snippet_path, encoding="utf-8") as f:
            snippet = json.load(f)

        settings_path = os.path.join(claude, "settings.json")
        current = load_settings(settings_path)           # refuses on invalid JSON
        handler = hook_handler(claude)
        merged, changes = merge(current, snippet, handler, args.with_ask_rules)  # refuses on odd shapes

        dst_skill = os.path.join(claude, "skills", "preflight-check")
        dst_guard = os.path.join(claude, "hooks", MARK)
        stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
        backup_dir = os.path.join(claude, "preflight-backups", stamp)
        backed_up = []

        say(f"Preflight kit installer {'(DRY RUN: nothing will be changed)' if dry else ''}")
        say(f"Claude folder: {claude}")
        if os.path.normcase(os.path.realpath(claude)) != os.path.normcase(
                os.path.realpath(os.path.join(os.path.expanduser('~'), '.claude'))):
            say("NOTE: this is not ~/.claude. The deny rules in the settings name ~/.claude, "
                "so use a custom folder for testing only.")
        say()

        # 1) skill
        if os.path.isdir(dst_skill) and same_tree(src_skill, dst_skill):
            say("skill  : already up to date")
        else:
            if os.path.isdir(dst_skill):
                say(f"skill  : {verb}back up the old skill, then replace it")
                backed_up.append(("skills/preflight-check", dst_skill))
            say(f"skill  : {verb}copy to {dst_skill}")
        # 2) guard
        if os.path.exists(dst_guard) and same_file(src_guard, dst_guard):
            say("guard  : already up to date")
        else:
            if os.path.exists(dst_guard):
                say(f"guard  : {verb}back up the old guard, then replace it")
                backed_up.append(("hooks/" + MARK, dst_guard))
            say(f"guard  : {verb}copy to {dst_guard}")
        # 3) settings
        if os.path.exists(settings_path):
            backed_up.append(("settings.json", settings_path))
            say(f"settings: {verb}back up {settings_path}")
        if changes:
            say(f"settings: {verb}make these changes (your other settings stay as they are):")
            for c in changes:
                say(f"   - {c}")
            if any(c.startswith("permissions.ask") for c in changes):
                say("   (An 'ask' rule makes Claude ask you first, even for commands you allowed elsewhere.)")
        else:
            say("settings: already contains the preflight entries, no change")
        if not args.with_ask_rules:
            say("settings: the optional 'ask before npm/npx/pip install' rules are NOT added "
                "(add them later with --with-ask-rules)")

        own_path = os.path.join(claude, "preflight-own-origins")
        own_lines = [t.strip() for t in args.own_origin if t.strip()]
        if own_lines:
            if os.path.exists(own_path):
                say(f"own repos: {own_path} already exists, left as it is")
                own_lines = []
            else:
                say(f"own repos: {verb}create {own_path} with: " + ", ".join(own_lines + ["@no-remote"]))

        if dry:
            say("\nDry run finished. Nothing was changed.")
            return 0

        # ---- do it
        for label, path in backed_up:
            dest = os.path.join(backup_dir, label)
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            if os.path.isdir(path):
                shutil.copytree(path, dest)
            else:
                shutil.copy2(path, dest)
        os.makedirs(claude, exist_ok=True)
        if not (os.path.isdir(dst_skill) and same_tree(src_skill, dst_skill)):
            if os.path.isdir(dst_skill):
                shutil.rmtree(dst_skill)
            os.makedirs(os.path.dirname(dst_skill), exist_ok=True)
            shutil.copytree(src_skill, dst_skill, ignore=shutil.ignore_patterns("__pycache__", ".DS_Store"))
        if not (os.path.exists(dst_guard) and same_file(src_guard, dst_guard)):
            os.makedirs(os.path.dirname(dst_guard), exist_ok=True)
            shutil.copy2(src_guard, dst_guard)
            os.chmod(dst_guard, 0o755)
        if changes:
            write_json_atomic(settings_path, merged)
        if own_lines:
            with open(own_path, "w", encoding="utf-8") as f:
                f.write("# Git repos that count as yours (one text per line, matched against the remote url).\n")
                f.write("\n".join(own_lines + ["@no-remote"]) + "\n")

        # ---- verify
        say("\nChecking the install ...")
        problems = []
        try:
            check = load_settings(settings_path)
            _, left = merge(check, snippet, handler, args.with_ask_rules)
            if left:
                problems.append("settings.json does not contain every preflight entry after the merge")
        except Refuse as e:
            problems.append(str(e))
        if not os.path.exists(os.path.join(dst_skill, "SKILL.md")):
            problems.append("the skill file is missing after the copy")
        problems += selftest(dst_guard)
        shell_problems = verify_hook_command(handler)
        if shell_problems:
            problems += shell_problems
        elif shell_problems is None:
            say("(Windows: I could not test the hook command through Claude Code's own shell. "
                "After restarting Claude Code, type /hooks and check that preflight-guard is listed.)")

        if problems:
            say("\nINSTALLED, BUT THE CHECK FOUND PROBLEMS:")
            for p in problems:
                say(f"  ! {p}")
            say("Do not rely on the guard until this is fixed. See the undo steps below.")
        else:
            say("All checks passed: settings.json is valid JSON and the guard blocks and allows the right commands.")

        say("\nNote: the guard is set to block when it cannot start (onFailure=block, needs Claude Code 2.1.295 or newer).")
        say("If you later remove or break Python, Claude's commands will be blocked until you reinstall Python or remove the hook.")
        say("\nWhat changed")
        say(f"  {dst_skill}")
        say(f"  {dst_guard}")
        say(f"  {settings_path}")
        if backed_up:
            say(f"\nBackups of everything replaced: {backup_dir}")
        say("\nTo undo")
        if IS_WIN:
            say(f'  Copy-Item "{backup_dir}\\settings.json" "{settings_path}"   # restore your old settings (if one was backed up)')
            say(f'  Remove-Item -Recurse "{dst_skill}", "{dst_guard}"')
        else:
            say(f'  cp "{backup_dir}/settings.json" "{settings_path}"   # restore your old settings (if one was backed up)')
            say(f'  rm -r "{dst_skill}" "{dst_guard}"')
        say("\nNext")
        say("  1. Restart Claude Code (or start a new session) so it loads the guard.")
        say("  2. Type /hooks and confirm preflight-guard is listed; ask Claude to list its skills and look for preflight-check.")
        say("  3. When the preflight check says a folder is clean, approve it YOURSELF in a normal terminal:")
        say(f'       {"python" if IS_WIN else "python3"} "{dst_guard}" --approve "<folder>"')
        say("  4. Brand-new EMPTY folders and your own git repos are never blocked. Anything else that is not a")
        say("     git repo of yours is blocked until you approve it (step 3).")
        say("  5. Optional: run the installer again with --own-origin github.com/YourName/ so that only")
        say("     git repos with your remote (or no remote yet) count as yours.")
        return 2 if problems else 0

    except Refuse as e:
        say(f"\nSTOPPED: {e}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
