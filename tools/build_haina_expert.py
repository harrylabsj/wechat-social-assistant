"""Assemble the WorkBuddy expert without local settings, caches or database files."""
import hashlib
import json
from pathlib import Path
import zipfile

ROOT = Path(__file__).resolve().parents[1]
EXPERT = ROOT / "agent/workbuddy/haina-wechat-social-expert"


def build(output):
    manifest = ".codebuddy-plugin/plugin.json"
    meta = json.loads((EXPERT / manifest).read_text())
    files = {manifest, ".mcp.json", "workspace.mjs", meta["avatar"], "README.md", *meta["agents"]}
    files.update(skill + "/SKILL.md" for skill in meta["skills"])
    base = "skills/wsa-runtime/"
    files.add(base + "references/commands.md")
    files.update(base + "scripts/" + x for x in ("setup.sh", "run.sh", "run.ps1", "bridge.py", "desk.py", "desk.html", "desk_mcp.py", "panel.js"))
    sources = {Path(name).as_posix(): EXPERT / name for name in files}
    runtime = base + "scripts/runtime/"
    sources[runtime + "LICENSE"] = ROOT / "LICENSE"
    for pattern in ("wsa/*.py", "wsa/*.json", "wsa/native/*.swift", "wsa/fixtures/perception/*.json"):
        for path in ROOT.glob(pattern):
            sources[runtime + path.relative_to(ROOT).as_posix()] = path
    config = json.loads((EXPERT / ".mcp.json").read_text())
    launcher = (ROOT / "tools/workspace_entry.cjs").read_text()
    digest = hashlib.sha256((EXPERT / "workspace.mjs").read_bytes()).hexdigest()
    config["mcpServers"]["haina-social-workspace"]["args"] = ["-e", launcher.replace("__ENTRY_HASH__", digest)]
    with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, path in sorted(sources.items()):
            if not path.is_file() or path.is_symlink() or not path.resolve().is_relative_to(ROOT):
                raise ValueError(name)
            content = json.dumps(config, ensure_ascii=False).encode() if name == ".mcp.json" else path.read_bytes()
            archive.writestr(zipfile.ZipInfo(name), content, compress_type=zipfile.ZIP_DEFLATED)


if __name__ == "__main__":
    import sys
    build(sys.argv[1])
