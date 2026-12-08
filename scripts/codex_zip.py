"""Build the ZIP that OpenAI's plugin directory takes: python scripts/codex_zip.py [OUT_DIR]

The directory (platform.openai.com/plugins) takes an upload, not a repository. The ZIP holds only what the Codex
plugin is: its manifest, the skill, the icons the manifest names, and the license. Same input, same bytes.
"""

from __future__ import annotations

import json
import os
import sys
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MANIFEST = os.path.join(".codex-plugin", "plugin.json")


def members() -> list:
    with open(os.path.join(ROOT, MANIFEST), encoding="utf-8") as f:
        manifest = json.load(f)
    icons = {v[2:] for k, v in manifest["interface"].items() if k in ("composerIcon", "composerIconDark", "logo", "logoDark")}
    skills = []
    for folder, dirs, files in os.walk(os.path.join(ROOT, "skills")):
        dirs.sort()
        skills += [os.path.relpath(os.path.join(folder, name), ROOT) for name in sorted(files)]
    return [MANIFEST, "LICENSE", *sorted(icons), *skills]


def main(argv: list) -> int:
    out_dir = argv[0] if argv else os.path.join(ROOT, "dist")
    with open(os.path.join(ROOT, MANIFEST), encoding="utf-8") as f:
        manifest = json.load(f)
    os.makedirs(out_dir, exist_ok=True)
    path = os.path.join(out_dir, f"{manifest['name']}-codex-plugin-{manifest['version']}.zip")
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        for rel in members():
            info = zipfile.ZipInfo(rel.replace(os.sep, "/"), date_time=(2026, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            with open(os.path.join(ROOT, rel), "rb") as f:
                z.writestr(info, f.read())
    print(path)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
