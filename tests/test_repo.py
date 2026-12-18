import json
import os
import re
import subprocess
import sys
import tempfile
import unittest

from _load import ROOT

# v2, the day-trading pack: 9 agent skills plus shared trader-core
SKILLS = ["trader-core", "trader-scanner", "trader-news", "trader-entry", "trader-exit", "trader-timemachine",
          "trader-risk", "trader-budget", "trader-broker", "trader-autotrade", "trader-alerts", "trader-journal"]
# skills on the way to an order carry the safety block
ORDER_PATH = ["trader-scanner", "trader-entry", "trader-exit", "trader-timemachine", "trader-budget",
              "trader-risk", "trader-broker", "trader-autotrade", "trader-alerts"]
V1_ONLY = ["trader-copycat", "trader-screener", "trader-tax", "trader-rebalance"]


def frontmatter(path):
    with open(path, encoding="utf-8") as fh:
        text = fh.read()
    m = re.match(r"^---\n(.*?)\n---\n", text, re.S)
    return (m.group(1) if m else ""), text


IGNORED_ROOT = {".codegraph", "trader", "data", "__pycache__", ".venv", "AUDIT.md"}


def every_text_file():
    for base, dirs, files in os.walk(ROOT):
        dirs[:] = [d for d in dirs if d not in (".git", "__pycache__", ".codegraph", "trader", "data", ".venv")]
        for f in files:
            if f.endswith((".md", ".py", ".json", ".csv", ".txt", ".xml")) or f == "LICENSE":
                yield os.path.join(base, f)


class Repo(unittest.TestCase):
    def test_nine_skill_folders_under_skills(self):
        skills_dir = os.path.join(ROOT, "skills")
        found = sorted(d for d in os.listdir(skills_dir)
                       if os.path.isfile(os.path.join(skills_dir, d, "SKILL.md")))
        self.assertEqual(found, sorted(SKILLS))

    def test_root_matches_the_reel(self):
        root = sorted(d for d in os.listdir(ROOT) if not d.startswith(".git") and d not in IGNORED_ROOT)
        self.assertEqual(root, sorted([".antigravity-plugin", ".claude-plugin", "AGENTS.md", "CHANGELOG.md", "LICENSE",
                                       "README.en.md", "README.md", "check.bat", "install.py", "skills", "tests"]))

    def test_frontmatter_name_and_description(self):
        for s in SKILLS:
            fm, text = frontmatter(os.path.join(ROOT, "skills", s, "SKILL.md"))
            self.assertIn("name: %s\n" % s, fm + "\n", s)
            self.assertRegex(fm, r"description: ", s)
            self.assertGreater(len(fm), 200, "%s description is too thin" % s)
            self.assertGreater(len(text.splitlines()), 60, s)

    def test_order_path_skills_carry_the_safety_rule(self):
        for s in ORDER_PATH:
            _, text = frontmatter(os.path.join(ROOT, "skills", s, "SKILL.md"))
            low = " ".join(text.lower().split())
            self.assertIn("not financial advice", low, s)
            self.assertIn("yes", low, s)

    def test_antigravity_plugin_manifest(self):
        with open(os.path.join(ROOT, ".antigravity-plugin", "plugin.json"), encoding="utf-8") as fh:
            plugin = json.load(fh)
        self.assertEqual(plugin["$schema"], "https://antigravity.google/schemas/v1/plugin.json")
        self.assertEqual(plugin["name"], "trader-skill-id")
        self.assertEqual(plugin["displayName"], "Trader Skill ID")
        self.assertEqual(plugin["version"], "0.2.1")
        self.assertIsInstance(plugin["description"], str)
        self.assertGreater(len(plugin["description"]), 20)
        self.assertEqual(plugin["author"]["name"], "Dhkysf")
        self.assertEqual(plugin["homepage"], "https://github.com/Dhkysf/Trader-Skill-ID")
        self.assertEqual(len(plugin["suggestedPrompts"]), 3)

    def test_claude_plugin_manifests(self):
        with open(os.path.join(ROOT, ".claude-plugin", "plugin.json"), encoding="utf-8") as fh:
            plugin = json.load(fh)
        with open(os.path.join(ROOT, ".claude-plugin", "marketplace.json"), encoding="utf-8") as fh:
            mkt = json.load(fh)
        self.assertEqual(plugin["name"], "trader-skill-id")
        self.assertEqual(plugin["version"], "0.2.1")
        self.assertEqual(plugin["skills"], "./skills")
        self.assertEqual(mkt["name"], "trader-skill-id")
        self.assertEqual(len(mkt["plugins"]), 1)
        self.assertEqual(mkt["plugins"][0]["name"], "trader-skill-id")
        self.assertEqual(mkt["plugins"][0]["source"], "./")
        self.assertEqual(mkt["plugins"][0]["version"], "0.2.1")

    def test_readme_carries_the_reel_copy(self):
        with open(os.path.join(ROOT, "README.md"), encoding="utf-8") as fh:
            readme_id = " ".join(fh.read().split())
        self.assertTrue(readme_id.startswith("# Trader Skill ID English: [README.en.md](README.en.md)"))
        for line in ("## Instalasi",
                     ".agents\\skills",
                     "agy plugin install https://github.com/Dhkysf/Trader-Skill-ID",
                     "## Data dan keterlambatan",
                     "## Aturan berubah",
                     "## Ketentuan penting",
                     "Bukan saran investasi",
                     "Bappebti",
                     "## Kredit",
                     "3d0f4ef"):
            self.assertIn(line, readme_id)
        for s in SKILLS:
            self.assertIn("/" + s, readme_id, s)

        with open(os.path.join(ROOT, "README.en.md"), encoding="utf-8") as fh:
            readme_en = " ".join(fh.read().split())
        self.assertTrue(readme_en.startswith("# Trader Skill ID Bahasa Indonesia: [README.md](README.md)"))
        for line in ("## Install",
                     ".agents\\skills",
                     "agy plugin install https://github.com/Dhkysf/Trader-Skill-ID",
                     "## Data and delay",
                     "## Changing rules",
                     "## Fine print",
                     "Not financial advice.",
                     "Bappebti",
                     "## Credits",
                     "Based on [Jake" + "schincariol/day-trader-skill](https://github.com/Jake" + "schincariol/day-trader-skill) (MIT), upstream commit 3d0f4ef."):
            self.assertIn(line, readme_en)
        for s in SKILLS:
            self.assertIn("/" + s, readme_en, s)

    def test_readme_intro_is_agent_neutral(self):
        for name in ("README.md", "README.en.md"):
            with open(os.path.join(ROOT, name), encoding="utf-8") as fh:
                head = "\n".join(fh.read().splitlines()[:10]).lower()
            if "antigravity" in head:
                self.assertIn("claude code", head, name)
                self.assertIn("openai codex", head, name)

    def test_no_em_dashes_and_no_personal_email(self):
        for path in every_text_file():
            with open(path, encoding="utf-8", errors="replace") as fh:
                text = fh.read()
            rel = os.path.relpath(path, ROOT)
            if not rel.startswith(os.path.join("tests", "fixtures")):  # fixtures are real data, kept as published
                self.assertNotIn("\u2014", text, rel)
                self.assertNotIn("@" + "gmail.com", text.lower(), rel)

    def test_no_v1_only_skill_is_left_behind(self):
        for path in every_text_file():
            rel = os.path.relpath(path, ROOT)
            if rel.startswith("tests" + os.sep) or rel == "README.md":
                continue  # the README points v1 users to the v1 commit
            with open(path, encoding="utf-8", errors="replace") as fh:
                text = fh.read()
            for old in V1_ONLY:
                self.assertNotIn(old, text, rel)

    def test_every_tool_runs_on_python_3_8(self):
        # no 3.9+ only modules or syntax in the tools (the README promises 3.8)
        py_files = [os.path.join(ROOT, "install.py")]
        for s in SKILLS:
            folder = os.path.join(ROOT, "skills", s)
            for f in os.listdir(folder):
                if f.endswith(".py"):
                    py_files.append(os.path.join(folder, f))
        for path in py_files:
            with open(path, encoding="utf-8") as fh:
                src = fh.read()
            rel = os.path.relpath(path, ROOT)
            for bad in ("import zoneinfo", "from zoneinfo", ".removeprefix(", ".removesuffix(",
                        "match ", "list[", "dict[", "tuple["):
                if bad == "match ":
                    self.assertNotRegex(src, r"(?m)^\s+match \w+.*:$", rel)
                elif bad.endswith("["):
                    self.assertNotRegex(src, r"(?<![\w.])%s" % re.escape(bad), rel)
                else:
                    self.assertNotIn(bad, src, rel)

    def test_day_trading_limits_ship_in_the_example_config(self):
        with open(os.path.join(ROOT, "skills", "trader-budget", "config.example.json")) as fh:
            cfg = json.load(fh)
        for k in ("market", "max_loss_per_trade", "max_daily_loss", "max_order", "min_order",
                  "max_trades_per_day", "min_reward_risk", "require_stop", "no_entries_after", "flat_by"):
            self.assertIn(k, cfg, k)
        self.assertEqual(cfg["market"], "idx")
        self.assertEqual(cfg["budget"], 10000000)
        self.assertEqual(cfg["max_loss_per_trade"], 100000)
        self.assertEqual(cfg["max_daily_loss"], 300000)
        self.assertEqual(cfg["max_order"], 8000000)
        self.assertEqual(cfg["min_order"], 100000)
        self.assertEqual(cfg["no_entries_before"], "09:15")
        self.assertEqual(cfg["no_entries_after"], "15:30")
        self.assertEqual(cfg["flat_by"], "15:45")
        self.assertEqual(cfg["broker"], "manual")
        self.assertGreaterEqual(len(cfg.get("news_feeds", [])), 3)
        for feed in cfg["news_feeds"]:
            self.assertTrue(feed.get("label") and feed.get("url") and feed.get("checked"))
        self.assertIs(cfg["require_stop"], True)
        self.assertIs(cfg.get("allow_short", False), False)
        self.assertIs(cfg.get("allow_margin", False), False)

    def test_paper_trading_is_the_default(self):
        with open(os.path.join(ROOT, "skills", "trader-budget", "config.example.json")) as fh:
            cfg = json.load(fh)
        self.assertIs(cfg["paper"], True)
        self.assertIs(cfg.get("allow_options", False), False)

    def test_install_py_for_each_agent_and_sibling_import(self):
        installer = os.path.join(ROOT, "install.py")
        expected_dirs = {
            "agents": os.path.join(".agents", "skills"),
            "claude": os.path.join(".claude", "skills"),
            "hermes": os.path.join(".agents", "skills"),
            "antigravity": os.path.join(".agents", "skills"),
        }
        with tempfile.TemporaryDirectory() as outer_cwd:
            for agent, rel_dir in expected_dirs.items():
                with tempfile.TemporaryDirectory() as dest:
                    r = subprocess.run(
                        [sys.executable, installer, "--agent", agent, "--dest", dest],
                        cwd=outer_cwd, capture_output=True, text=True
                    )
                    self.assertEqual(r.returncode, 0, r.stderr)
                    target = os.path.join(dest, rel_dir)
                    for s in SKILLS:
                        self.assertTrue(os.path.isfile(os.path.join(target, s, "SKILL.md")), (agent, s))
                    for script in (os.path.join("trader-scanner", "scan.py"),
                                   os.path.join("trader-entry", "entry.py")):
                        hr = subprocess.run(
                            [sys.executable, os.path.join(target, script), "--help"],
                            cwd=outer_cwd, capture_output=True, text=True
                        )
                        self.assertEqual(hr.returncode, 0, (agent, script, hr.stderr))

                    r2 = subprocess.run(
                        [sys.executable, installer, "--agent", agent, "--dest", dest],
                        cwd=outer_cwd, capture_output=True, text=True
                    )
                    self.assertNotEqual(r2.returncode, 0)
                    self.assertIn("--force", r2.stderr)

    def test_install_py_force_cleans_old_trader_and_preserves_user_files(self):
        installer = os.path.join(ROOT, "install.py")
        with tempfile.TemporaryDirectory() as dest:
            skills_dir = os.path.join(dest, ".agents", "skills")
            os.makedirs(os.path.join(skills_dir, "trader-pelosi"), exist_ok=True)
            with open(os.path.join(skills_dir, "trader-pelosi", "SKILL.md"), "w", encoding="utf-8") as fh:
                fh.write("old\n")
            os.makedirs(os.path.join(skills_dir, "other-skill"), exist_ok=True)
            with open(os.path.join(skills_dir, "other-skill", "SKILL.md"), "w", encoding="utf-8") as fh:
                fh.write("keep me\n")
            os.makedirs(os.path.join(dest, "trader"), exist_ok=True)
            cfg_path = os.path.join(dest, "trader", "config.json")
            with open(cfg_path, "w", encoding="utf-8") as fh:
                fh.write('{"budget": 12345678}\n')

            r = subprocess.run(
                [sys.executable, installer, "--agent", "agents", "--dest", dest, "--force"],
                cwd=ROOT, capture_output=True, text=True
            )
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn("trader-pelosi", r.stdout)
            self.assertFalse(os.path.exists(os.path.join(skills_dir, "trader-pelosi")))
            with open(os.path.join(skills_dir, "other-skill", "SKILL.md"), encoding="utf-8") as fh:
                self.assertEqual(fh.read(), "keep me\n")
            with open(cfg_path, encoding="utf-8") as fh:
                self.assertEqual(fh.read(), '{"budget": 12345678}\n')
            for s in SKILLS:
                self.assertTrue(os.path.isfile(os.path.join(skills_dir, s, "SKILL.md")), s)


    def test_agent_skills_spec_and_neutrality(self):
        allowed_keys = {"name", "description", "license", "compatibility", "metadata", "allowed-tools"}
        live_line = "Example dates are examples; use live data (no --now/--offline) unless the user asks for a replay."
        for s in SKILLS:
            fm, text = frontmatter(os.path.join(ROOT, "skills", s, "SKILL.md"))
            self.assertRegex(s, r"^[a-z0-9]+(-[a-z0-9]+)*$", s)
            self.assertLessEqual(len(s), 64, s)
            keys = set(re.findall(r"(?m)^([a-zA-Z0-9_-]+):", fm))
            self.assertTrue(keys.issubset(allowed_keys), "%s unexpected keys: %s" % (s, keys - allowed_keys))
            m_desc = re.search(r"(?ms)^description:\s*>?-?\s*\n(.*?)(?=^[a-zA-Z0-9_-]+:|\Z)", fm)
            self.assertIsNotNone(m_desc, s)
            desc = " ".join(m_desc.group(1).split())
            self.assertGreaterEqual(len(desc), 1, s)
            self.assertLessEqual(len(desc), 1024, "%s description is %d chars (>1024)" % (s, len(desc)))
            self.assertIn(live_line, text, s)
            if s in ORDER_PATH:
                self.assertIn("## Agent notes", text, s)
                self.assertNotIn("set to `ask` in Antigravity", text, s)

    def test_install_py_global_paths(self):
        sys.path.insert(0, ROOT)
        try:
            import install as inst
        finally:
            sys.path.pop(0)
        home = os.path.abspath(os.sep + "fakehome")
        self.assertEqual(inst.resolve_target("agents", global_install=True, home=home),
                         os.path.join(home, ".agents", "skills"))
        self.assertEqual(inst.resolve_target("claude", global_install=True, home=home),
                         os.path.join(home, ".claude", "skills"))
        self.assertEqual(inst.resolve_target("hermes", global_install=True, home=home),
                         os.path.join(home, ".hermes", "skills", "trading"))
        self.assertEqual(inst.resolve_target("antigravity", global_install=True, home=home),
                         os.path.join(home, ".gemini", "config", "skills"))

    def test_install_py_upgrade_config_and_mt5_failure_preserves_earlier_steps(self):
        installer = os.path.join(ROOT, "install.py")
        with tempfile.TemporaryDirectory() as dest, tempfile.TemporaryDirectory() as empty_appdata:
            os.makedirs(os.path.join(dest, "trader"), exist_ok=True)
            cfg_path = os.path.join(dest, "trader", "config.json")
            with open(cfg_path, "w", encoding="utf-8") as fh:
                json.dump({"market": "fx", "autotrade": {"enabled": True, "max_volume": 0.01}}, fh)

            env = dict(os.environ, APPDATA=empty_appdata)
            r = subprocess.run(
                [sys.executable, installer, "--agent", "antigravity", "--dest", dest,
                 "--force", "--upgrade-config", "--mt5"],
                cwd=ROOT, env=env, capture_output=True, text=True,
            )
            self.assertNotEqual(r.returncode, 0)
            self.assertIn("mt5 install-ea failed", r.stderr)
            # Earlier steps (skills + config upgrade) remain intact
            self.assertTrue(os.path.isfile(os.path.join(dest, ".agents", "skills", "trader-autotrade", "SKILL.md")))
            with open(cfg_path, encoding="utf-8") as fh:
                upgraded = json.load(fh)
            self.assertEqual(upgraded["autotrade"]["mode"], "dry_run")
            self.assertEqual(upgraded["autotrade"]["max_volume"], 0.01)

    def test_install_py_end_hint_and_output_order(self):
        installer = os.path.join(ROOT, "install.py")
        with tempfile.TemporaryDirectory() as dest:
            r1 = subprocess.run(
                [sys.executable, installer, "--agent", "agents", "--dest", dest],
                cwd=ROOT, capture_output=True, text=True,
            )
            self.assertEqual(r1.returncode, 0, r1.stderr)
            self.assertIn("Next:", r1.stdout)
            self.assertIn("config.example.json", r1.stdout)
            self.assertIn("config.fx.example.json", r1.stdout)

            os.makedirs(os.path.join(dest, "trader"), exist_ok=True)
            with open(os.path.join(dest, "trader", "config.json"), "w", encoding="utf-8") as fh:
                json.dump({"market": "fx", "autotrade": {"enabled": True}}, fh)

            r2 = subprocess.run(
                [sys.executable, installer, "--agent", "agents", "--dest", dest, "--force", "--upgrade-config"],
                cwd=ROOT, capture_output=True, text=True,
            )
            self.assertEqual(r2.returncode, 0, r2.stderr)
            self.assertNotIn("Next:", r2.stdout)
            self.assertLess(r2.stdout.index("Installed "), r2.stdout.index("Try first:"))


if __name__ == "__main__":
    unittest.main()
