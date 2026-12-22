"""Build a self-contained WorkBuddy skill from an explicit public source allowlist."""
from pathlib import Path
import argparse
import zipfile


def build(output):
    root = Path(__file__).resolve().parents[1]
    skill = root / "agent/workbuddy/wechat-watch"
    files = {name: skill/name for name in ("SKILL.md", "scripts/run.sh")}
    files["scripts/runtime/LICENSE"] = root/"LICENSE"
    for pattern in ("wsa/*.py", "wsa/native/*.swift", "wsa/fixtures/perception/*.json"):
        for path in root.glob(pattern):
            files["scripts/runtime/"+path.relative_to(root).as_posix()] = path
    if any(path.is_symlink() or not path.is_file() for path in files.values()):
        raise ValueError("Unexpected or missing source file")
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name, path in sorted(files.items()):
            archive.write(path, "wechat-watch/"+name)


if __name__ == "__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("output",type=Path)
    build(parser.parse_args().output)
