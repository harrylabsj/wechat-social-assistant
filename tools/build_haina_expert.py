"""Assemble the WorkBuddy expert without local settings, caches or database files."""
import json
from pathlib import Path
import zipfile

ROOT = Path(__file__).resolve().parents[1]
EXPERT = ROOT / "agent/workbuddy/haina-wechat-social-expert"


def build(output):
    manifest = ".codebuddy-plugin/plugin.json"
    meta = json.loads((EXPERT / manifest).read_text())
    files = {manifest, meta["avatar"], "README.md", *meta["agents"]}
    files.update(skill + "/SKILL.md" for skill in meta["skills"])
    base = "skills/wsa-runtime/"
    files.add(base + "references/commands.md")
    files.update(base + "scripts/" + x for x in ("setup.sh", "run.sh", "run.ps1", "bridge.py", "desk.py", "desk.html"))
    sources = {Path(name).as_posix(): EXPERT / name for name in files}
    runtime = base + "scripts/runtime/"
    sources[runtime + "LICENSE"] = ROOT / "LICENSE"
    for pattern in ("wsa/*.py", "wsa/*.json", "wsa/native/*.swift", "wsa/fixtures/perception/*.json"):
        for path in ROOT.glob(pattern):
            sources[runtime + path.relative_to(ROOT).as_posix()] = path
    with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, path in sorted(sources.items()):
            if not path.is_file() or path.is_symlink() or not path.resolve().is_relative_to(ROOT):
                raise ValueError(name)
            archive.writestr(zipfile.ZipInfo(name), path.read_bytes(), compress_type=zipfile.ZIP_DEFLATED)


if __name__ == "__main__":
    import sys
    build(sys.argv[1])
