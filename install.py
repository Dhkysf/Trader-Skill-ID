#!/usr/bin/env python3
"""Install Trader-Skill-ID skills into an Agent Skills folder (stdlib only, Python 3.8+)."""

import argparse
import json
import os
import shutil
import subprocess
import sys

AGENTS = ("agents", "claude", "hermes", "antigravity")
VERSION_FILE = ".trader-skill-id-version"


def resolve_target(agent, dest=None, global_install=False, home=None):
    """Return the target skills directory for `agent`."""
    if agent not in AGENTS:
        raise ValueError("unknown agent %r; expected one of %s" % (agent, ", ".join(AGENTS)))
    if global_install:
        h = os.path.expanduser("~") if home is None else os.path.abspath(home)
        if agent == "agents":
            return os.path.join(h, ".agents", "skills")
        if agent == "claude":
            return os.path.join(h, ".claude", "skills")
        if agent == "hermes":
            return os.path.join(h, ".hermes", "skills", "trading")
        return os.path.join(h, ".gemini", "config", "skills")
    base = os.path.abspath(dest or ".")
    if agent == "claude":
        return os.path.join(base, ".claude", "skills")
    return os.path.join(base, ".agents", "skills")


def pack_version(repo_root):
    """Read pack version from .antigravity-plugin/plugin.json."""
    manifest = os.path.join(repo_root, ".antigravity-plugin", "plugin.json")
    try:
        with open(manifest, encoding="utf-8") as fh:
            return str(json.load(fh).get("version") or "unknown")
    except (OSError, ValueError):
        return "unknown"


def discover_skills(skills_src):
    """Return sorted list of trader-* skill folder names containing SKILL.md."""
    if not os.path.isdir(skills_src):
        return []
    return sorted(
        d for d in os.listdir(skills_src)
        if d.startswith("trader-") and os.path.isfile(os.path.join(skills_src, d, "SKILL.md"))
    )


def installed_version(target):
    """Return installed version string if recorded, else 'unknown'."""
    marker = os.path.join(target, "trader-core", VERSION_FILE)
    if os.path.isfile(marker):
        try:
            with open(marker, encoding="utf-8") as fh:
                v = fh.read().strip()
                if v:
                    return v
        except OSError:
            pass
    return "unknown"


def install_skills(agent, dest=None, global_install=False, force=False, home=None, repo_root=None):
    """Copy all trader-* skills as siblings into the resolved target folder."""
    root = os.path.dirname(os.path.abspath(__file__)) if repo_root is None else os.path.abspath(repo_root)
    skills_src = os.path.join(root, "skills")
    skills = discover_skills(skills_src)
    if not skills:
        raise RuntimeError("no trader-* skills found under %s" % skills_src)

    target = resolve_target(agent, dest=dest, global_install=global_install, home=home)
    if os.path.realpath(target) == os.path.realpath(skills_src):
        raise RuntimeError("refusing to install onto the repository's own skills/ folder: %s" % target)

    version = pack_version(root)
    existing = []
    if os.path.isdir(target):
        existing = sorted(e for e in os.listdir(target) if e.startswith("trader-"))

    if existing and not force:
        old_ver = installed_version(target)
        raise RuntimeError(
            "Refusing to overwrite existing skills in %s (installed: %s, new: %s): %s. "
            "Re-run with --force to replace." % (target, old_ver, version, ", ".join(existing))
        )

    removed = []
    if force and existing:
        pack_set = set(skills)
        for name in existing:
            path = os.path.join(target, name)
            if name not in pack_set:
                if os.path.isdir(path) and not os.path.islink(path):
                    shutil.rmtree(path)
                else:
                    os.remove(path)
                removed.append(name)
            else:
                if os.path.isdir(path) and not os.path.islink(path):
                    shutil.rmtree(path)
                elif os.path.exists(path):
                    os.remove(path)

    os.makedirs(target, exist_ok=True)
    ignore = shutil.ignore_patterns("__pycache__", "*.pyc", "*.pyo")
    for name in skills:
        shutil.copytree(os.path.join(skills_src, name), os.path.join(target, name), ignore=ignore)

    marker = os.path.join(target, "trader-core", VERSION_FILE)
    with open(marker, "w", encoding="utf-8") as fh:
        fh.write(version + "\n")

    return {"target": target, "version": version, "skills": skills, "removed": removed}


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Install Trader-Skill-ID skills (including trader-core) into an agent skills folder."
    )
    parser.add_argument("--agent", required=True, choices=AGENTS,
                        help="Target agent layout: agents, claude, hermes, or antigravity.")
    loc = parser.add_mutually_exclusive_group()
    loc.add_argument("--dest", help="Workspace folder (defaults to current directory).")
    loc.add_argument("--global", dest="global_install", action="store_true",
                     help="Install into the user's global skills folder for --agent.")
    parser.add_argument("--force", action="store_true",
                        help="Replace existing trader-* folders and remove obsolete trader-* folders.")
    parser.add_argument("--workspace", default=None,
                        help="Trading folder holding trader/config.json (default: --dest when it contains trader/).")
    parser.add_argument("--upgrade-config", action="store_true",
                        help="Run autotrade.py config --upgrade on <workspace>/trader/config.json.")
    parser.add_argument("--mt5", action="store_true",
                        help="Run bridge.py install-ea to copy and compile TraderSkillBridge.mq5.")
    args = parser.parse_args(argv)

    try:
        res = install_skills(args.agent, dest=args.dest, global_install=args.global_install, force=args.force)
    except (RuntimeError, ValueError, OSError) as e:
        print("install-skills failed: %s" % e, file=sys.stderr)
        return 1

    for name in res["removed"]:
        print("Removed old skill: %s" % name, flush=True)
    print("Installed %d skills (v%s, including trader-core) into %s"
          % (len(res["skills"]), res["version"], res["target"]), flush=True)

    if args.upgrade_config:
        ws = args.workspace
        if ws is None and args.dest and os.path.isdir(os.path.join(os.path.abspath(args.dest), "trader")):
            ws = args.dest
        if not ws:
            print("upgrade-config failed: pass --workspace FOLDER (or --dest containing trader/)", file=sys.stderr)
            return 1
        cfg_path = os.path.join(os.path.abspath(ws), "trader", "config.json")
        at_script = os.path.join(res["target"], "trader-autotrade", "autotrade.py")
        r_cfg = subprocess.run([sys.executable, at_script, "config", "--upgrade", "--config", cfg_path])
        if r_cfg.returncode != 0:
            print("upgrade-config failed (exit %d)" % r_cfg.returncode, file=sys.stderr)
            return r_cfg.returncode

    if args.mt5:
        br_script = os.path.join(res["target"], "trader-autotrade", "bridge.py")
        r_mt5 = subprocess.run([sys.executable, br_script, "install-ea"])
        if r_mt5.returncode != 0:
            print("mt5 install-ea failed (exit %d)" % r_mt5.returncode, file=sys.stderr)
            return r_mt5.returncode

    if args.agent == "agents":
        print("Try first: /trader-news BBCA  (or $trader-news BBCA in Codex, /skill:trader-news BBCA in Pi)")
    else:
        print("Try first: /trader-news BBCA")
    cfg_folder = os.path.abspath(args.workspace or args.dest or ".")
    if not os.path.isfile(os.path.join(cfg_folder, "trader", "config.json")):
        print("Next: copy skills\\trader-budget\\config.example.json (IDX) or "
              "skills\\trader-budget\\config.fx.example.json (forex) to trader\\config.json in your trading folder.")

    return 0


if __name__ == "__main__":
    sys.exit(main())
