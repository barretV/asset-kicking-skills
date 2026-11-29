#!/usr/bin/env python3
"""Copy the skills in skills/ to where coding agents look for them.

    python install_skills.py --global                    # ~/.claude/skills and ~/.agents/skills (every project)
    python install_skills.py --global --link              # one real copy in ~/.agents/skills, ~/.claude/skills links to it
    python install_skills.py --project ../my-game        # <repo>/.claude/skills and <repo>/.agents/skills
    python install_skills.py --project ../my-game --only pixel-art,blender-anim
    python install_skills.py --global --claude-only      # just ~/.claude/skills
    python install_skills.py --list

Claude Code reads `.claude/skills/<name>/SKILL.md` (project) and `~/.claude/skills/` (global). Cursor, Codex and
other agents read `.agents/skills/`. A copy in any other folder is never loaded. Existing installs are kept
unless --force is given. Only copies files: installs no software and downloads nothing.

With --link the skills live once, in `.agents/skills`, and `.claude/skills/<name>` becomes a junction (Windows)
or symlink pointing at it, so the two never drift apart. Re-run it after `git pull` to move files, not copies.
"""
import argparse
import os
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
SKILLS = os.path.join(HERE, "skills")
IGNORE = shutil.ignore_patterns("__pycache__", "*.pyc", "renders", "_tiles")


def available():
    return sorted(d for d in os.listdir(SKILLS) if os.path.isfile(os.path.join(SKILLS, d, "SKILL.md")))


def link_target(path):
    """The real path a junction/symlink points at, or None if path is a plain directory."""
    try:
        st = os.lstat(path)
    except OSError:
        return None
    if not getattr(st, "st_reparse_tag", 0) and not os.path.islink(path):
        return None
    return os.path.normcase(os.path.realpath(path))


def remove(path):
    """Delete a directory or a link. Never follows a junction: rmtree would empty its target."""
    if link_target(path) is not None:
        os.rmdir(path)  # removes the junction itself
    elif os.path.isdir(path):
        shutil.rmtree(path)
    else:
        os.remove(path)


def make_link(src, dest):
    if os.name == "nt":
        subprocess.run(
            ["cmd", "/c", "mklink", "/J", dest, src],
            check=True,
            stdout=subprocess.DEVNULL,
        )
    else:
        os.symlink(src, dest, target_is_directory=True)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    where = ap.add_mutually_exclusive_group()
    where.add_argument("--global", dest="glob", action="store_true", help="install for every project")
    where.add_argument("--project", help="install into this repository")
    where.add_argument("--list", action="store_true")
    ap.add_argument("--only", help="comma list of skill names")
    ap.add_argument("--claude-only", action="store_true", help="skip the .agents copy")
    ap.add_argument("--agents-only", action="store_true", help="skip the .claude copy")
    ap.add_argument("--link", action="store_true", help="one real copy in .agents, link the other agent's dir to it")
    ap.add_argument("--force", action="store_true", help="replace existing installs")
    a = ap.parse_args()

    names = available()
    if a.list or not (a.glob or a.project):
        print("skills:", ", ".join(names))
        if not a.list:
            print("pass --global or --project <repo> to install")
        return
    if a.only:
        want = [n.strip() for n in a.only.split(",") if n.strip()]
        bad = [n for n in want if n not in names]
        if bad:
            sys.exit("unknown skill(s): %s" % ", ".join(bad))
        names = want

    base = os.path.expanduser("~") if a.glob else os.path.abspath(a.project)
    if not os.path.isdir(base):
        sys.exit("not a directory: %s" % base)
    roots = []
    if not a.agents_only:
        roots.append(os.path.join(base, ".claude", "skills"))
    if not a.claude_only:
        roots.append(os.path.join(base, ".agents", "skills"))
    if a.link:
        # The agent-neutral .agents copy is the real one; vendor dirs point at it.
        roots.sort(key=lambda r: 0 if os.sep + ".agents" + os.sep in r else 1)

    for root in roots:
        linked = a.link and root != roots[0]
        for name in names:
            dest = os.path.join(root, name)
            src = os.path.join(roots[0], name)
            if linked:
                if link_target(dest) == os.path.normcase(os.path.realpath(src)):
                    print("link   %s (already)" % dest)
                    continue
                if os.path.exists(dest) or link_target(dest) is not None:
                    if not a.force:
                        print("keep   %s (exists; --force to replace)" % dest)
                        continue
                    remove(dest)
                os.makedirs(root, exist_ok=True)
                make_link(src, dest)
                print("linked %s -> %s" % (dest, src))
                continue
            if os.path.exists(dest):
                if not a.force:
                    print("keep   %s (exists; --force to replace)" % dest)
                    continue
                remove(dest)
            os.makedirs(root, exist_ok=True)
            shutil.copytree(os.path.join(SKILLS, name), dest, ignore=IGNORE)
            print("copied %s" % dest)
    print("Restart the agent (or open a new session) so it picks the skills up.")


if __name__ == "__main__":
    main()
