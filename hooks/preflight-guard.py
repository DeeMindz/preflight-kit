#!/usr/bin/env python3
"""
preflight-guard.py: blocks Claude Code from RUNNING code in a project you
haven't checked yet.

How it works
  * Claude Code runs this before every shell command (the Bash, PowerShell and
    Monitor tools) and every file write (a "PreToolUse" hook).
  * If a command would run or install code (npm, node, python, ./script,
    ...) AND the folder it works in is "unchecked", it is blocked (exit code 2)
    and Claude is told to run the preflight check first.
  * "The folder it works in" means the session folder AND any folder the
    command points at: `cd X && ...`, `npm --prefix X`, `git -C X`, `node X/a.js`.
  * A folder is "unchecked" if you have not approved it AND (it was downloaded
    (macOS quarantine flag), is not a git repo, or is a git repo whose remote is
    not in your own-origins list).
  * YOU approve a folder, in a normal Terminal (never through Claude):
        python3 ~/.claude/hooks/preflight-guard.py --approve /path/to/project
    and take the approval away again with --unapprove /path/to/project
  * Claude cannot approve: commands or file writes that touch the approvals
    folder, the hooks folder, your Claude settings or the own-origins list are
    blocked everywhere, not only in unchecked folders.

Optional own-origins list: ~/.claude/preflight-own-origins
  One text per line (lines starting with # are ignored). A git repo counts as
  yours only if EVERY remote url contains one of these texts, e.g.
      github.com/YourName/
  Add the line  @no-remote  to also trust local repos that have no remote.
  If the file does not exist, any git repo counts as yours (older behaviour).

Reading files (ls, cat, grep, find, git status ...) is never blocked.
Known limits are listed in the kit README / agent brief section 9.
"""
import hashlib, json, os, re, subprocess, sys

HOME = os.path.expanduser("~")
CLAUDE_DIR = os.path.join(HOME, ".claude")
APPROVED_DIR = os.path.join(CLAUDE_DIR, "preflight-approved")
OWN_ORIGINS_FILE = os.path.join(CLAUDE_DIR, "preflight-own-origins")

# ---------------------------------------------------------------- command lists
# Commands that run or install code (names are normalised: python3.12 -> python).
RISKY = {
    "npm", "npx", "pnpm", "pnpx", "yarn", "bun", "bunx", "corepack", "deno",
    "node", "nodejs", "python", "pypy", "pip", "pipx", "uv", "uvx", "poetry", "conda",
    "vite", "next", "webpack", "tsc", "tsx", "ts-node",
    "make", "cmake", "cargo", "rustc", "go", "ruby", "irb", "bundle", "gem",
    "php", "composer", "perl", "lua", "rscript", "java", "javac", "gradle", "mvn",
    "dotnet", "swift", "gcc", "cc", "clang", "g++", "c++",
    "bash", "sh", "zsh", "dash", "ksh", "fish", "source", ".", "eval", "expect",
    "docker", "docker-compose", "brew",
    "osascript", "open", "code", "cursor",
    # Windows / PowerShell
    "py", "pyw", "pythonw", "powershell", "pwsh", "cmd", "iex", "invoke-expression",
    "invoke-command", "start-process", "start", "wsl", "wscript", "cscript", "mshta",
    "rundll32", "regsvr32", "msbuild", "msiexec", "invoke-item", "ii", "saps",
}
# A bare file name with one of these endings is a script/program being run.
RUNNABLE_EXT = (".bat", ".cmd", ".ps1", ".vbs", ".wsf", ".exe", ".com", ".msi",
                ".sh", ".py", ".pl", ".rb")
# Words that only wrap another command; the real command comes after them.
WRAPPERS = {"sudo", "doas", "env", "time", "nohup", "exec", "command", "builtin",
            "nice", "ionice", "caffeinate", "xargs", "timeout", "stdbuf", "watch",
            "arch", "unbuffer"}
SUDO_ARG_OPTS = {"-u", "-g", "-C", "-D", "-h", "-p", "-r", "-t", "-U"}
KEYWORDS = {"if", "then", "do", "else", "elif", "while", "until", "!", "{", "}"}
CD_WORDS = {"cd", "pushd", "chdir", "set-location", "sl", "push-location"}
# Options whose value is a folder the command works in (compared in lower case).
DIR_FLAGS = {"--prefix", "-c", "--cwd", "--directory", "--dir", "--project",
             "--workdir", "--chdir", "--root", "--manifest-path", "--work-tree",
             "-workingdirectory", "-path", "-literalpath", "-file"}
# Tools that run a shell command (tool_input["command"]). On Windows Claude Code has a
# separate PowerShell tool; Monitor runs a command in the background.
SHELL_TOOLS = ("Bash", "PowerShell", "Monitor")
# Commands that only read; fine to mention protected paths with.
READONLY = {"ls", "cat", "head", "tail", "grep", "egrep", "fgrep", "rg", "find",
            "stat", "wc", "diff", "file", "less", "more", "realpath", "shasum",
            "sha1sum", "sha256sum", "md5", "test", "[", "pwd", "cd", "echo", "printf",
            # Windows / PowerShell read-only
            "dir", "type", "findstr", "get-content", "get-childitem", "select-string",
            "get-item", "get-itemproperty", "get-filehash", "gci", "gc", "sls", "gi",
            "write-output", "write-host", "set-location", "sl", "push-location",
            "get-location", "test-path", "resolve-path", "select-object", "measure-object",
            "format-list", "format-table", "out-string"}
SYSTEM_PREFIXES = ["/usr/", "/bin/", "/sbin/", "/opt/homebrew/", "/Library/",
                   "/System/", "/etc/", "/private/etc/", "/dev/", "/Applications/"]
for _var in ("SystemRoot", "ProgramFiles", "ProgramFiles(x86)"):
    if os.environ.get(_var):
        SYSTEM_PREFIXES.append(os.path.normcase(os.environ[_var]).rstrip("\\/") + os.sep)
SYSTEM_PREFIXES = tuple(SYSTEM_PREFIXES)
# A command that mentions one of these (and is not read-only) is treated as an
# attempt to change the guard. "preflight-guard" alone is only counted when the
# command also mentions ".claude", so ordinary `git add hooks/preflight-guard.py`
# inside the kit's own repo is not blocked.
PROTECTED_WORDS = ("preflight-approved", ".claude/hooks", ".claude/settings",
                   "preflight-own-origins")
WEAK_PROTECTED_WORDS = ("preflight-guard",)
# A brand-new EMPTY folder is safe to start a project in, unless the same command
# also brings files into it (unpack, download, copy, clone ...).
FETCHERS = {"unzip", "tar", "bsdtar", "curl", "wget", "cp", "mv", "rsync", "ditto",
            "7z", "7za", "7zr", "unrar", "gunzip", "bunzip2", "unxz", "xz", "gzip",
            "tee", "install", "ln", "scp", "sftp", "ftp", "aria2c", "gh", "hg", "svn",
            "pbpaste", "dd", "cpio", "pax", "hdiutil", "degit",
            # Windows / PowerShell
            "expand-archive", "invoke-webrequest", "iwr", "invoke-restmethod", "irm",
            "copy", "move", "xcopy", "robocopy", "copy-item", "move-item",
            "start-bitstransfer", "certutil", "bitsadmin"}
GIT_FETCH = {"clone", "pull", "fetch", "submodule", "archive", "apply", "am", "lfs",
             "subtree", "read-tree"}
# Files that make a folder look like a project. An empty folder INSIDE an unchecked
# project is not "fresh" (npm looks upward for the nearest package.json).
PROJECT_MARKERS = ("package.json", "pyproject.toml", "setup.py", "Makefile", "Cargo.toml",
                   "go.mod", "requirements.txt", "Gemfile", "composer.json", "pom.xml",
                   "build.gradle", "pnpm-workspace.yaml", "deno.json")


# ---------------------------------------------------------------- parsing
class Word(str):
    """A word of a command. quoted: it held quoted text. skip: it is heredoc or
    here-string text. Neither is searched for folders unless it looks like a path."""
    def __new__(cls, text, quoted=False, skip=False):
        obj = str.__new__(cls, text)
        obj.quoted, obj.skip = quoted, skip
        return obj


HEREDOC = re.compile(r"<<(?!<)(-?)[ \t]*(?:'([^']*)'|\"([^\"]*)\"|\\?([A-Za-z0-9_.-]+))")


def looks_like_path(t):
    """True if a word is written like a path (so a quoted one still counts as a folder)."""
    return t.startswith(("/", "./", "../", ".\\", "..\\", "~", "$")) or \
        re.match(r"^[A-Za-z]:[\\/]", t) is not None or t.startswith("\\\\")


def is_root(path):
    """The top of a drive (/, //, C:\\): a command cannot be 'working in' it, and approving
    it would approve every folder on the disk."""
    try:
        p = os.path.realpath(path)
    except Exception:
        return False
    return os.path.dirname(p) == p


def parse(cmd, ps=False):
    """Split a shell command into segments of words (quote-aware).
    Segments are separated by ; & | newline ( ) backtick and $( ). Returns
    (segments, has_redirect).

    ps=True reads the command as PowerShell: the backtick is the escape
    character (a backslash is an ordinary letter, so "C:\\dir\\" ends where it
    should), { } start a new command, and `$x = npm ...` runs npm."""
    if ps:
        cmd = re.sub(r"\$\{([\w:]+)\}", r"$\1", cmd)
    segs, word, quote, redirect = [[]], None, None, False
    ret = []  # inside "...$(...)..." or "...`...`...": how to get back to the quote
    wq = ws = False   # the word held quoted text / is a here-string (see Word)
    pending = []      # heredocs opened on this line: (strip tabs?, delimiter)

    def flush():
        nonlocal word, wq, ws
        if word is not None:
            segs[-1].append(Word(word, quoted=wq, skip=ws))
            word = None
        wq = ws = False

    def newseg():
        flush()
        if segs[-1]:
            segs.append([])

    i, n = 0, len(cmd)
    while i < n:
        c = cmd[i]
        if ps and c == "`" and quote != "'":
            nxt = cmd[i + 1] if i + 1 < n else ""
            if nxt in ("\n", "\r"):          # line continuation
                if quote is None:
                    flush()
            else:
                word = (word or "") + nxt
            i += 2
            continue
        if quote == "'":
            if c == "'":
                quote = None
            else:
                word = (word or "") + c
        elif quote == '"':
            if c == '"':
                quote = None
                word = word or ""
            elif not ps and c == "\\" and i + 1 < n and cmd[i + 1] in '\\"$`\n':
                word = (word or "") + cmd[i + 1]
                i += 1
            elif c == "`":
                newseg()
                ret.append("`")
                quote = None
            elif c == "$" and i + 1 < n and cmd[i + 1] == "(":
                newseg()
                ret.append(0)
                quote = None
                i += 1
            else:
                word = (word or "") + c
        else:
            if ret and c == "`" and ret[-1] == "`":
                ret.pop()
                newseg()
                quote = '"'
                wq = True
            elif ret and c == "(" and ret[-1] != "`":
                ret[-1] += 1
                newseg()
            elif ret and c == ")" and ret[-1] != "`":
                if ret[-1] == 0:
                    ret.pop()
                    quote = '"'
                    wq = True
                else:
                    ret[-1] -= 1
                newseg()
            elif c == "#" and word is None:
                # a comment runs to the end of the line; it is not part of the command
                e = cmd.find("\n", i)
                i = n if e < 0 else e
                continue
            elif ps and c == "<" and cmd.startswith("<#", i):
                e = cmd.find("#>", i + 2)
                i = n if e < 0 else e + 2
                continue
            elif ps and c == "@" and re.match(r"@(['\"])[ \t]*\r?\n", cmd[i:]):
                # PowerShell here-string: text, not commands
                q = cmd[i + 1]
                e = cmd.find("\n" + q + "@", i)
                word = (word or "") + "here-string"
                wq = ws = True
                i = n if e < 0 else e + 3
                continue
            elif not ps and c == "<" and HEREDOC.match(cmd, i):
                m = HEREDOC.match(cmd, i)
                flush()
                pending.append((m.group(1) == "-", next(g for g in m.groups()[1:] if g is not None)))
                i = m.end()
                continue
            elif c == "\n" and pending:
                # the heredoc body: text for a program to read, kept as words that the
                # folder search ignores (the first word still counts as a command)
                newseg()
                j, body = i + 1, []
                for strip, delim in pending:
                    while j < n:
                        e = cmd.find("\n", j)
                        e = n if e < 0 else e
                        line = cmd[j:e]
                        j = e + 1
                        if (line.lstrip("\t") if strip else line).rstrip("\r") == delim:
                            break
                        body.append(line)
                pending.clear()
                segs[-1:-1] = [[Word(w, skip=True) for w in ln.split()] for ln in body if ln.split()]
                i = j
                continue
            elif c in "'\"":
                quote = c
                word = word or ""
                wq = True
            elif not ps and c == "\\" and i + 1 < n and cmd[i + 1] in ' \t\\"\'$`;&|()<>\n':
                # a backslash escapes only special characters, so Windows paths
                # like C:\Users\me\app stay intact
                word = (word or "") + cmd[i + 1]
                i += 1
            elif c.isspace() and c != "\n":
                flush()
            elif c in ";&|\n()`" or (ps and c in "{}"):
                newseg()
            else:
                # `2>&1`, `>&2` and `> /dev/null` write no file, so they are not
                # redirects: skip them whole (they must not split the command either)
                # ($null is only "nowhere" in PowerShell; in bash it is an ordinary variable)
                nowhere = r"&\d+|&-|/dev/null" + (r"|\$null" if ps else "")
                hm = re.match(r">{1,2}\s*(%s)(?![\w/.])" % nowhere, cmd[i:]) if c == ">" else None
                if hm:
                    if word is not None and (word.isdigit() or (ps and word == "*")):
                        word = None      # the "2" of 2>&1
                    i += hm.end()
                    continue
                if c == ">":
                    redirect = True
                word = (word or "") + c
        i += 1
    flush()
    if ps:
        segs = [strip_assignment(s) for s in segs]
    return [s for s in segs if s], redirect


def strip_assignment(seg):
    """PowerShell `$x = cmd ...` / `$x=cmd ...` -> the words of cmd."""
    while seg and seg[0].startswith("$"):
        if len(seg) > 1 and seg[1] in ("=", "+="):
            seg = seg[2:]
            continue
        m = re.match(r"^\$[\w:.]+\+?=(.*)$", seg[0])
        if not m:
            break
        seg = ([m.group(1)] if m.group(1) else []) + seg[1:]
    return seg


def norm(tok):
    """python3.12 -> python, /usr/bin/node -> node, npm.cmd -> npm"""
    base = os.path.basename(tok.replace("\\", "/").rstrip("/"))
    base = re.sub(r"\.(exe|cmd|bat|ps1)$", "", base, flags=re.I)
    base = re.sub(r"[-_.]?\d[\d.]*$", "", base)
    return base.lower()


def is_assign(t):
    return re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", t) is not None


def command_index(seg):
    """Index of the real command word, skipping VAR=x, keywords and wrappers."""
    i = 0
    while i < len(seg):
        t = seg[i]
        if t in KEYWORDS or is_assign(t):
            i += 1
            continue
        name = norm(t)
        if name in WRAPPERS:
            i += 1
            while i < len(seg):
                s = seg[i]
                if name == "sudo" and s in SUDO_ARG_OPTS:
                    i += 2
                elif s.startswith("-") or is_assign(s) or re.fullmatch(r"[\d.]+[smhd]?", s):
                    i += 1
                else:
                    break
            continue
        return i
    return None


def expand(path, base):
    # PowerShell spellings: $env:NAME, $HOME and $PWD
    path = re.sub(r"\$env:(\w+)", lambda m: os.environ.get(m.group(1), m.group(0)), path, flags=re.I)
    path = re.sub(r"\$home\b", lambda m: HOME, path, flags=re.I)
    path = re.sub(r"\$pwd\b", lambda m: base, path, flags=re.I)
    p = os.path.expanduser(os.path.expandvars(path))
    return os.path.abspath(p if os.path.isabs(p) else os.path.join(base, p))


def under_system(path):
    try:
        p = os.path.normcase(os.path.realpath(path))
    except Exception:
        return False
    return p.startswith(SYSTEM_PREFIXES)


def risky_segment(seg, i, eff):
    t = seg[i]
    name = norm(t)
    rest = seg[i + 1:]
    if name in RISKY:
        return True
    if name == "git" and "init" in rest[:3]:        # makes a folder look like your own repo
        return True
    if name == "xattr":                              # can strip the download flag
        for r in rest:
            if r.startswith("-") and not r.startswith("--") and set(r[1:]) & set("dcw"):
                return True
    if "/" in t or "\\" in t:                        # running a file by path
        if t.startswith(("./", "../", ".\\", "..\\")):
            return True
        if not under_system(expand(t, eff)):
            return True
    if t.lower().endswith(RUNNABLE_EXT):             # run.bat, setup.ps1, x.exe ...
        return True
    return False


def candidate_dirs(seg, eff):
    """Folders a risky command works in: the current folder plus any folder or
    file path it points at (flag values and arguments that exist on disk)."""
    cands = [eff]
    for k, t in enumerate(seg):
        if getattr(t, "skip", False):          # heredoc / here-string text
            continue
        vals = []                              # (text, from a folder option)
        if t.lower() in DIR_FLAGS and k + 1 < len(seg):
            vals.append((seg[k + 1], True))
        elif t.startswith("--") and "=" in t and t.split("=", 1)[0].lower() in DIR_FLAGS:
            vals.append((t.split("=", 1)[1], True))
        # Quoted text is only searched when it is written like a path ("/x/a.js",
        # "C:\my dir\a.js"), so a message or code string is ignored but a quoted path
        # cannot be used to point at an unchecked folder.
        if not t.startswith("-") and not (getattr(t, "quoted", False) and not looks_like_path(t)):
            vals.append((t, False))
        for v, from_option in vals:
            try:
                p = expand(v, eff)
                if not os.path.exists(p):
                    continue
                if is_root(p) and not from_option:   # a stray "/" in the text is not a place
                    continue
                d = p if os.path.isdir(p) else os.path.dirname(p)
                if d and not under_system(d):
                    cands.append(d)
            except Exception:
                continue
    seen, out = set(), []
    for d in cands:
        if d not in seen:
            seen.add(d)
            out.append(d)
    return out


# ---------------------------------------------------------------- folder checks
def root_key(path):
    """Name of the approval marker for a folder. macOS and Windows ignore letter case in
    paths (/Users/Me and /Users/me are the same folder), so the key ignores it too."""
    p = os.path.realpath(path)
    if sys.platform == "darwin" or sys.platform.startswith("win"):
        p = p.lower()
    return hashlib.sha1(p.encode()).hexdigest()


def legacy_key(path):
    """The older, case-sensitive marker name. Still honoured so old approvals keep working."""
    return hashlib.sha1(os.path.realpath(path).encode()).hexdigest()


def approved(path):
    # A folder is approved if it, or any parent folder, was approved.
    p = os.path.realpath(path)
    while True:
        parent = os.path.dirname(p)
        if parent == p:          # the top of the disk is never an approval, even an old one
            return False
        if (os.path.exists(os.path.join(APPROVED_DIR, root_key(p)))
                or os.path.exists(os.path.join(APPROVED_DIR, legacy_key(p)))):
            return True
        p = parent


def _marked_mac(p):
    r = subprocess.run(["xattr", "-p", "com.apple.quarantine", p],
                       capture_output=True, timeout=10)
    if r.returncode == 0:
        return True
    if b"No such xattr" in r.stderr:
        return False
    raise OSError("xattr could not read " + p)  # unknown failure: caller fails closed


def _marked_linux(p):
    # Some browsers record where a file came from in these attributes.
    import errno
    for attr in ("user.xdg.origin.url", "user.xdg.referrer.url"):
        try:
            os.getxattr(p, attr)
            return True
        except OSError as e:
            if e.errno in (errno.ENODATA, getattr(errno, "ENOATTR", errno.ENODATA),
                           errno.ENOTSUP, errno.EOPNOTSUPP):
                continue  # not marked, or this filesystem has no attributes
            raise
    return False


def _marked_windows(p):
    """Windows marks downloaded FILES with a hidden stream called Zone.Identifier
    (the folder itself is usually not marked), so look at the folder and at the
    files directly inside it and one level down."""
    def stream(path):
        try:
            with open(path + ":Zone.Identifier", "rb") as f:
                f.read(1)
            return True
        except FileNotFoundError:
            return False  # no stream: not marked
        # any other error (permissions, odd filesystem) propagates: fail closed

    if stream(p):
        return True
    checked = 0
    stack = [(p, 0)]
    while stack and checked < 300:
        d, depth = stack.pop()
        with os.scandir(d) as it:
            for e in it:
                if e.name.lower() in (".git", "node_modules"):
                    continue
                if e.is_file(follow_symlinks=False):
                    checked += 1
                    if stream(e.path):
                        return True
                    if checked >= 300:
                        break
                elif e.is_dir(follow_symlinks=False) and depth < 1:
                    stack.append((e.path, depth + 1))
    return False


def downloaded(path):
    """True if the folder (or a parent below your home) was marked as downloaded
    by the operating system. If a check cannot run, treat the folder as
    downloaded (fail closed). On a system with no such mark, the "not a git
    repo" rule is the only signal."""
    if sys.platform == "darwin":
        check, walk_up = _marked_mac, True
    elif sys.platform.startswith("win"):
        check, walk_up = _marked_windows, True
    elif sys.platform.startswith("linux"):
        if not hasattr(os, "getxattr"):
            return True
        check, walk_up = _marked_linux, True
    else:
        return False
    p = os.path.realpath(path)
    home = os.path.normcase(os.path.realpath(HOME))
    while True:
        try:
            if check(p):
                return True
        except Exception:
            return True
        parent = os.path.dirname(p)
        if parent == p or os.path.normcase(p) == home:
            return False
        if not walk_up:
            return False
        # Windows: only the folder itself and its parents are checked by stream;
        # parents are not scanned for files (too slow, too noisy).
        if sys.platform.startswith("win"):
            check = _marked_windows_light
        p = parent


def _marked_windows_light(p):
    try:
        with open(p + ":Zone.Identifier", "rb") as f:
            f.read(1)
        return True
    except FileNotFoundError:
        return False


def git_root(path):
    p = os.path.realpath(path)
    while True:
        if os.path.exists(os.path.join(p, ".git")):
            return p
        parent = os.path.dirname(p)
        if parent == p:
            return None
        p = parent


def git_config_path(root):
    dot = os.path.join(root, ".git")
    if os.path.isdir(dot):
        return os.path.join(dot, "config")
    try:  # worktree / submodule: ".git" is a file saying "gitdir: <path>"
        line = open(dot).read().strip()
        gitdir = line.split(":", 1)[1].strip()
        if not os.path.isabs(gitdir):
            gitdir = os.path.join(root, gitdir)
        common = os.path.join(gitdir, "commondir")
        if os.path.exists(common):
            gitdir = os.path.normpath(os.path.join(gitdir, open(common).read().strip()))
        return os.path.join(gitdir, "config")
    except Exception:
        return None


def remote_urls(cfg_text):
    """{remote name: [urls]} read straight from the config text (git is never run
    inside a folder that may be hostile)."""
    remotes, cur = {}, None
    for line in cfg_text.splitlines():
        m = re.match(r'^\s*\[\s*remote\s+"([^"]*)"\s*\]', line)
        if m:
            cur = m.group(1)
            remotes.setdefault(cur, [])
        elif re.match(r"^\s*\[", line):
            cur = None
        elif cur is not None:
            u = re.match(r"^\s*url\s*=\s*(.+?)\s*$", line, flags=re.I)
            if u:
                remotes[cur].append(u.group(1))
    return remotes


def own_repo(path):
    root = git_root(path)
    if root is None:
        return False
    if not os.path.exists(OWN_ORIGINS_FILE):
        return True  # no list: any git repo counts as yours
    try:
        pats = [l.strip() for l in open(OWN_ORIGINS_FILE).read().splitlines()
                if l.strip() and not l.strip().startswith("#")]
        cfg = git_config_path(root)
        remotes = remote_urls(open(cfg).read()) if cfg else {}
    except Exception:
        return False
    # "origin" decides. Extra remotes (for example "upstream" in a fork) are ignored.
    # With no origin, every remote has to match.
    urls = remotes.get("origin") or [u for us in remotes.values() for u in us]
    if not urls:
        return "@no-remote" in pats
    texts = [p.lower() for p in pats if p != "@no-remote"]
    return all(any(t in u.lower() for t in texts) for u in urls)


def is_empty(path):
    try:
        names = [n for n in os.listdir(os.path.realpath(path)) if n != ".DS_Store"]
        return not names
    except Exception:
        return False


def fresh(path):
    """A brand-new empty folder that is not a download and not inside an unchecked project."""
    if not is_empty(path) or downloaded(path):
        return False
    home = os.path.normcase(os.path.realpath(HOME))
    p = os.path.dirname(os.path.realpath(path))
    while True:
        if os.path.normcase(p) == home:
            break
        if any(os.path.exists(os.path.join(p, m)) for m in PROJECT_MARKERS) and unchecked(p):
            return False
        parent = os.path.dirname(p)
        if parent == p:
            break
        p = parent
    return True


def content_bringing(segs):
    """True if the command unpacks, downloads, copies or clones files (so an empty
    folder may not stay empty by the time the next step runs)."""
    for seg in segs:
        i = command_index(seg)
        if i is None:
            continue
        name = norm(seg[i])
        if name in FETCHERS:
            return True
        if name == "git" and any(t.lower() in GIT_FETCH for t in seg[i + 1:]):
            return True
    return False


def unchecked(path, fresh_ok=False):
    try:
        if approved(path):
            return False
        if fresh_ok and fresh(path):
            return False
        return downloaded(path) or not own_repo(path)
    except Exception:
        return True  # if anything fails, treat as unchecked


def why(path):
    """A plain-words reason, for the block message."""
    try:
        if downloaded(path):
            return "it was downloaded"
        if git_root(path) is None:
            return "it is not a git repo"
        return "its git remote is not on your own list"
    except Exception:
        return "the check could not run"


# ---------------------------------------------------------------- protected files
def protected_path(path):
    try:
        p = os.path.normcase(os.path.realpath(os.path.expanduser(path)))
    except Exception:
        return True  # cannot tell: treat as protected
    claude = os.path.normcase(os.path.realpath(CLAUDE_DIR))
    return (p.startswith(os.path.join(claude, "preflight-approved"))
            or p.startswith(os.path.join(claude, "hooks"))
            or p == os.path.join(claude, "preflight-own-origins")
            or (os.path.dirname(p) == claude and os.path.basename(p).startswith("settings")))


def touches_protected(cmd, segs, redirect):
    """True if a command mentions the guard's own files in a way that could change them."""
    flat = cmd.replace("\\", "/").lower()
    weak = any(w in flat for w in WEAK_PROTECTED_WORDS) and ".claude" in flat
    if not weak and not any(w in flat for w in PROTECTED_WORDS):
        return False
    if ("--approve" in cmd or "--unapprove" in cmd) and "preflight-guard" in cmd:
        return True
    if redirect:
        return True
    for seg in segs:
        i = command_index(seg)
        if i is None:
            continue
        name = norm(seg[i])
        if name not in READONLY:
            return True
        if name == "find" and any(t in ("-delete", "-exec", "-execdir", "-ok") for t in seg):
            return True
    return False


def in_protected_dir(path):
    """True if a command would run INSIDE the guard's own folders (a `cd` into them
    must not be a way around the word check)."""
    try:
        p = os.path.normcase(os.path.realpath(path))
    except Exception:
        return True
    claude = os.path.normcase(os.path.realpath(CLAUDE_DIR))
    return (p == claude or p.startswith(os.path.join(claude, "hooks"))
            or p.startswith(os.path.join(claude, "preflight-approved")))


# ---------------------------------------------------------------- main
def approve(path):
    if is_root(path):
        sys.stderr.write(f"Not approved: {os.path.realpath(path)} is the top of the disk. Approving it would "
                         "approve every folder on it. Approve one project folder instead.\n")
        return 1
    os.makedirs(APPROVED_DIR, exist_ok=True)
    with open(os.path.join(APPROVED_DIR, root_key(path)), "w") as f:
        f.write(os.path.realpath(path) + "\n")
    print(f"Approved: {os.path.realpath(path)}")
    return 0


def unapprove(path):
    """Remove the approval for exactly this folder (parents are not touched)."""
    removed = False
    for key in {root_key(path), legacy_key(path)}:
        marker = os.path.join(APPROVED_DIR, key)
        if os.path.exists(marker):
            os.remove(marker)
            removed = True
    if removed:
        print(f"Approval removed: {os.path.realpath(path)}")
    else:
        print(f"No approval found for: {os.path.realpath(path)}")


def block(msg):
    sys.stderr.write(msg)
    return 2


def main():
    if len(sys.argv) >= 3 and sys.argv[1] == "--approve":
        return approve(sys.argv[2])
    if len(sys.argv) >= 3 and sys.argv[1] == "--unapprove":
        unapprove(sys.argv[2])
        return 0

    try:
        # Claude Code sends UTF-8; Windows would otherwise decode with its local code page
        data = json.loads(sys.stdin.buffer.read().decode("utf-8", "replace"))
        tool = data.get("tool_name")
        tool_input = data.get("tool_input") or {}
        cwd = data.get("cwd") or os.getcwd()
        if not isinstance(tool_input, dict) or not isinstance(cwd, str):
            return 0
    except Exception:
        return 0  # never break Claude Code because of a parsing problem

    self_msg = ("BLOCKED by preflight-guard: Claude may not approve folders or change the "
                "guard's files (approvals, hooks, settings, own-origins list).\n"
                "Ask the user to do it themselves in a normal Terminal.\n")

    if tool in ("Write", "Edit", "MultiEdit", "NotebookEdit"):
        path = tool_input.get("file_path") or tool_input.get("notebook_path") or ""
        if isinstance(path, str) and path and protected_path(path):
            return block(self_msg)
        return 0

    if tool not in SHELL_TOOLS:
        return 0
    cmd = tool_input.get("command", "")
    if not isinstance(cmd, str):
        return 0

    try:
        segs, redirect = parse(cmd, ps=tool == "PowerShell")
        if touches_protected(cmd, segs, redirect):
            return block(self_msg)

        eff, flagged = cwd, []
        fresh_ok = not content_bringing(segs)
        for seg in segs:
            i = command_index(seg)
            if i is None:
                continue
            if norm(seg[i]) not in READONLY and norm(seg[i]) not in CD_WORDS and in_protected_dir(eff):
                return block(self_msg)
            if norm(seg[i]) in CD_WORDS:
                args = [t for t in seg[i + 1:]
                        if not t.startswith("-") and t.lower() != "/d"]
                target = expand(args[0], eff) if args else HOME
                if os.path.isdir(target):
                    eff = target
                continue
            if risky_segment(seg, i, eff):
                for d in candidate_dirs(seg, eff):
                    if d not in flagged and unchecked(d, fresh_ok):
                        flagged.append(d)
    except Exception:
        return block("BLOCKED by preflight-guard: could not analyse this command safely.\n"
                     "Ask the user to check the folder first.\n")

    if not flagged:
        return 0

    folders = "".join(f"  {d}  ({why(d)})\n" for d in flagged)
    target = next((d for d in flagged if not is_root(d)), None)
    if target is None:     # the top of the disk can never be approved
        return block(
            "BLOCKED by preflight-guard: this command would run code from the top of the disk, which is not a project folder.\n"
            f"Folder(s):\n{folders}"
            "Do NOT try to approve it (that is never offered). Run the command from inside a project folder instead.\n")
    if tool == "PowerShell" or sys.platform.startswith("win"):
        approve_cmd = f"python \"$HOME\\.claude\\hooks\\preflight-guard.py\" --approve \"{target}\""
    else:
        approve_cmd = f"python3 ~/.claude/hooks/preflight-guard.py --approve \"{target}\""

    return block(
        "BLOCKED by preflight-guard: this command would run code in a folder that has not been security-checked.\n"
        f"Folder(s):\n{folders}"
        "Do NOT run, install or build anything there yet. Instead:\n"
        "  1. Run the 'preflight-check' skill (read-only audit) and report the findings to the user.\n"
        "  2. If it is clean, ask the user to approve the folder themselves in a normal Terminal:\n"
        f"       {approve_cmd}\n"
        "  3. Never approve it yourself.\n"
        "Show the user that approve command exactly as printed, on its own line in a code block they can copy.\n"
        "Do not shorten the path or swap it for ~.\n"
        "Tell the user in plain words: if they made this folder themselves, the approve command above\n"
        "is a one-time step. A brand-new EMPTY folder, and a git repo whose origin is theirs, are never blocked.\n"
    )


if __name__ == "__main__":
    sys.exit(main())
