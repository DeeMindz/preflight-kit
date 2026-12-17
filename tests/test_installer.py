#!/usr/bin/env python3
"""
Tests for install.py. Run from the kit folder:  python3 -B tests/test_installer.py

Every test installs into a throwaway folder (--claude-dir), never into your
real ~/.claude.
"""
import json, os, shutil, subprocess, sys, tempfile, unittest, warnings
warnings.simplefilter('ignore', ResourceWarning)

HERE = os.path.dirname(os.path.abspath(__file__))
KIT = os.path.realpath(os.path.join(HERE, ".."))
INSTALL = os.path.join(KIT, "install.py")


class InstallerTest(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix="preflight-inst-"))
        self.claude = os.path.join(self.tmp, "dotclaude")
        self.settings = os.path.join(self.claude, "settings.json")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def run_inst(self, *extra):
        r = subprocess.run([sys.executable, "-B", INSTALL, "--claude-dir", self.claude, *extra],
                           capture_output=True, text=True, timeout=120,
                           env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"))
        return r.returncode, r.stdout + r.stderr

    def put_settings(self, text):
        os.makedirs(self.claude, exist_ok=True)
        with open(self.settings, "w") as f:
            f.write(text)

    def tree(self):
        out = []
        for base, _, names in os.walk(self.tmp):
            out += [os.path.join(base, n) for n in names]
        return sorted(out)

    def preflight_entries(self, data):
        return [e for e in data["hooks"]["PreToolUse"]
                if any("preflight-guard.py" in json.dumps(h) for h in e["hooks"])]

    # ---------------------------------------------------------------
    def test_own_origin_creates_list_once_and_never_overwrites(self):
        own = os.path.join(self.claude, "preflight-own-origins")
        code, out = self.run_inst("--dry-run", "--own-origin", "github.com/Me/")
        self.assertEqual(code, 0, out)
        self.assertFalse(os.path.exists(own))            # dry run writes nothing
        code, out = self.run_inst("--own-origin", "github.com/Me/")
        self.assertEqual(code, 0, out)
        lines = open(own).read().splitlines()
        self.assertIn("github.com/Me/", lines)
        self.assertIn("@no-remote", lines)
        with open(own, "w") as f:
            f.write("github.com/Other/\n")
        code, out = self.run_inst("--own-origin", "github.com/Me/")
        self.assertEqual(code, 0, out)
        self.assertEqual(open(own).read(), "github.com/Other/\n")   # left as it was
        self.assertIn("already exists", out)

    def test_no_own_origin_flag_creates_no_list(self):
        code, out = self.run_inst()
        self.assertEqual(code, 0, out)
        self.assertFalse(os.path.exists(os.path.join(self.claude, "preflight-own-origins")))

    def test_dry_run_changes_nothing(self):
        self.put_settings('{"theme": "dark"}\n')
        before = self.tree(), open(self.settings).read()
        code, out = self.run_inst("--dry-run")
        self.assertEqual(code, 0, out)
        self.assertIn("Nothing was changed", out)
        self.assertEqual((self.tree(), open(self.settings).read()), before)

    def test_fresh_install(self):
        code, out = self.run_inst()
        self.assertEqual(code, 0, out)
        self.assertIn("All checks passed", out)
        data = json.load(open(self.settings))
        self.assertEqual(len(self.preflight_entries(data)), 1)
        self.assertIn("Bash(*preflight-guard.py --approve*)", data["permissions"]["deny"])
        self.assertTrue(os.path.exists(os.path.join(self.claude, "skills", "preflight-check", "SKILL.md")))
        guard = os.path.join(self.claude, "hooks", "preflight-guard.py")
        self.assertTrue(os.path.exists(guard))
        self.assertTrue(os.access(guard, os.X_OK) or os.name == "nt")
        self.assertIn("To undo", out)

    def test_hook_entry_is_exec_form_with_full_path_and_onfailure_block(self):
        self.assertEqual(self.run_inst()[0], 0)
        h = self.preflight_entries(json.load(open(self.settings)))[0]["hooks"][0]
        self.assertEqual(h["type"], "command")
        self.assertIn(h["command"], ("python3", "python"))
        self.assertEqual(h["args"], [os.path.join(self.claude, "hooks", "preflight-guard.py")])
        self.assertEqual(h["onFailure"], "block")
        self.assertNotIn("$HOME", json.dumps(h))   # no shell expansion needed

    def test_snippets_have_onfailure_block(self):
        for name in ("settings-snippet.json", "settings-snippet.windows.json"):
            data = json.load(open(os.path.join(KIT, name)))
            h = data["hooks"]["PreToolUse"][0]["hooks"][0]
            self.assertEqual(h.get("onFailure"), "block", name)

    def test_matcher_covers_every_shell_tool(self):
        for name in ("settings-snippet.json", "settings-snippet.windows.json"):
            data = json.load(open(os.path.join(KIT, name)))
            matcher = data["hooks"]["PreToolUse"][0]["matcher"].split("|")
            for tool in ("Bash", "PowerShell", "Monitor", "Write", "Edit"):
                self.assertIn(tool, matcher, name)

    def test_old_style_entry_is_upgraded_in_place(self):
        old = {"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [
            {"type": "command", "command": "python3 \"$HOME/.claude/hooks/preflight-guard.py\""}]}]}}
        self.put_settings(json.dumps(old))
        self.assertEqual(self.run_inst()[0], 0)
        data = json.load(open(self.settings))
        entries = self.preflight_entries(data)
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["hooks"][0]["onFailure"], "block")

    def test_ask_rules_are_off_by_default_and_opt_in(self):
        self.assertEqual(self.run_inst()[0], 0)
        data = json.load(open(self.settings))
        self.assertNotIn("ask", data["permissions"])             # none added by default
        self.assertIn("Bash(*preflight-guard.py --approve*)", data["permissions"]["deny"])
        code, out = self.run_inst("--with-ask-rules")            # opt in later: merged in
        self.assertEqual(code, 0, out)
        data = json.load(open(self.settings))
        self.assertIn("Bash(npm install *)", data["permissions"]["ask"])
        self.assertEqual(len(self.preflight_entries(data)), 1)

    def test_dry_run_mentions_ask_rules_choice(self):
        code, out = self.run_inst("--dry-run")
        self.assertIn("NOT added", out)
        self.assertNotIn("permissions.ask", out)
        code, out = self.run_inst("--dry-run", "--with-ask-rules")
        self.assertIn("permissions.ask", out)

    def test_existing_settings_are_merged_not_overwritten(self):
        original = {
            "theme": "dark",
            "permissions": {"allow": ["Bash(ls)"], "deny": ["Read(~/.secret)"], "ask": ["Bash(npx *)"]},
            "hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "echo mine"}]}],
                      "Stop": [{"hooks": [{"type": "command", "command": "echo done"}]}]},
        }
        text = json.dumps(original, indent=4)
        self.put_settings(text)
        code, out = self.run_inst()
        self.assertEqual(code, 0, out)
        data = json.load(open(self.settings))
        self.assertEqual(data["theme"], "dark")
        self.assertEqual(data["permissions"]["allow"], ["Bash(ls)"])
        self.assertIn("Read(~/.secret)", data["permissions"]["deny"])
        self.assertEqual(data["permissions"]["ask"].count("Bash(npx *)"), 1)   # no duplicate
        self.assertEqual(data["hooks"]["Stop"], original["hooks"]["Stop"])
        self.assertEqual(data["hooks"]["PreToolUse"][0], original["hooks"]["PreToolUse"][0])
        self.assertEqual(len(self.preflight_entries(data)), 1)
        # a byte-identical backup of the old settings exists
        backups = [p for p in self.tree() if p.endswith(os.path.join("preflight-backups"))
                   or (os.sep + "preflight-backups" + os.sep) in p and p.endswith("settings.json")]
        self.assertEqual(len(backups), 1)
        self.assertEqual(open(backups[0]).read(), text)

    def test_second_run_is_idempotent(self):
        self.assertEqual(self.run_inst()[0], 0)
        first = open(self.settings).read()
        code, out = self.run_inst()
        self.assertEqual(code, 0, out)
        self.assertEqual(open(self.settings).read(), first)
        self.assertIn("already contains the preflight entries", out)
        self.assertEqual(len(self.preflight_entries(json.loads(first))), 1)

    def test_invalid_json_is_refused_and_nothing_changes(self):
        self.put_settings('{"theme": "dark",}\n')
        before = self.tree(), open(self.settings).read()
        code, out = self.run_inst()
        self.assertEqual(code, 1, out)
        self.assertIn("not valid JSON", out)
        self.assertEqual((self.tree(), open(self.settings).read()), before)

    def test_odd_shapes_are_refused(self):
        for bad in ('[1,2]', '{"hooks": {"PreToolUse": "x"}}', '{"permissions": {"deny": "x"}}'):
            with self.subTest(bad=bad):
                self.put_settings(bad)
                before = self.tree()
                code, out = self.run_inst()
                self.assertEqual(code, 1, out)
                self.assertEqual(self.tree(), before)
                shutil.rmtree(self.claude, ignore_errors=True)

    def test_old_guard_and_skill_are_backed_up_then_replaced(self):
        guard = os.path.join(self.claude, "hooks", "preflight-guard.py")
        skill = os.path.join(self.claude, "skills", "preflight-check", "SKILL.md")
        os.makedirs(os.path.dirname(guard))
        os.makedirs(os.path.dirname(skill))
        open(guard, "w").write("# old guard\n")
        open(skill, "w").write("old skill\n")
        code, out = self.run_inst()
        self.assertEqual(code, 0, out)
        self.assertNotEqual(open(guard).read(), "# old guard\n")
        self.assertNotEqual(open(skill).read(), "old skill\n")
        found = {os.path.basename(p): open(p).read() for p in self.tree()
                 if (os.sep + "preflight-backups" + os.sep) in p}
        self.assertEqual(found.get("preflight-guard.py"), "# old guard\n")
        self.assertEqual(found.get("SKILL.md"), "old skill\n")
        # backups must not sit under skills/ (they would load as a second skill)
        skills_dir = os.path.join(self.claude, "skills")
        self.assertEqual(sorted(os.listdir(skills_dir)), ["preflight-check"])

    def test_installed_guard_really_works(self):
        self.assertEqual(self.run_inst()[0], 0)
        guard = os.path.join(self.claude, "hooks", "preflight-guard.py")
        plain = os.path.join(self.tmp, "plain")
        os.makedirs(plain)
        with open(os.path.join(plain, "app.js"), "w") as f:   # not empty, so it counts as unchecked
            f.write("placeholder\n")
        env = {"HOME": self.tmp, "USERPROFILE": self.tmp, "PATH": os.environ.get("PATH", "")}
        def code(cmd):
            payload = json.dumps({"tool_name": "Bash", "cwd": plain, "tool_input": {"command": cmd}})
            return subprocess.run([sys.executable, "-I", guard], input=payload, text=True,
                                  capture_output=True, env=env).returncode
        self.assertEqual(code("npm install"), 2)
        self.assertEqual(code("ls"), 0)

    def test_no_stray_junk_installed(self):
        self.assertEqual(self.run_inst()[0], 0)
        junk = [p for p in self.tree() if "__pycache__" in p or p.endswith(".DS_Store") or p.endswith(".tmp")]
        self.assertEqual(junk, [])

    def test_wrapper_scripts_exist_and_sh_works(self):
        for name in ("install.sh", "install.ps1"):
            self.assertTrue(os.path.exists(os.path.join(KIT, name)), name)
        if os.name != "nt":
            r = subprocess.run(["sh", os.path.join(KIT, "install.sh"), "--dry-run", "--claude-dir", self.claude],
                               capture_output=True, text=True, timeout=60)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertIn("Nothing was changed", r.stdout)
            self.assertFalse(os.path.exists(self.claude))


if __name__ == "__main__":
    unittest.main(verbosity=2)
