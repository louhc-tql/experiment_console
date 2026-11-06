#!/usr/bin/env python3
"""Install repository skills as symlinked directories."""
import argparse
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--target", type=Path, default=Path.home() / ".agents/skills")
    args = parser.parse_args()
    target = args.target.expanduser().resolve()
    skills = Path(__file__).resolve().parent / "skills"
    sources = sorted(path for path in skills.iterdir() if (path / "SKILL.md").is_file())
    # Check every destination before creating any links.
    for source in sources:
        link = target / source.name
        if link.is_symlink() and link.resolve() == source:
            continue
        if link.exists() or link.is_symlink():
            parser.error(f"{link} already exists. Move it aside before installing.")
    target.mkdir(parents=True, exist_ok=True)
    for source in sources:
        link = target / source.name
        if not link.is_symlink():
            link.symlink_to(source, target_is_directory=True)
        print(f"{link} -> {source}")


if __name__ == "__main__":
    main()
