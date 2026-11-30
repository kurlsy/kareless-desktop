"""Fail if the public repository contains backend paths or broad signing rules."""
from pathlib import Path
import subprocess
from xml.etree import ElementTree

from release_safety import scan_paths


ROOT = Path(__file__).resolve().parents[1]
SIGNPATH = "{http://signpath.io/artifact-configuration/v1}"
PRIVATE_ROOTS = {"cloud", "webapp", "prisma", "deploy", "data", "auth"}
SIGNED_BINARIES = {
    "Kareless.exe",
    "KarelessUpdater.exe",
    "KarelessDeviceCLI/KarelessDeviceCLI.exe",
}


def check_template(name, root_type, paths):
    path = ROOT / "installer" / "windows" / "signpath" / name
    document = ElementTree.parse(path).getroot()
    if document.tag != SIGNPATH + "artifact-configuration" or len(document) != 1:
        raise ValueError(f"Unexpected SignPath artifact structure in {name}")
    artifact = document[0]
    if artifact.tag != SIGNPATH + root_type:
        raise ValueError(f"Unexpected SignPath artifact type in {name}")
    items = list(artifact) if paths else [artifact]
    if paths and (len(items) != len(paths) or {node.get("path") for node in items} != paths):
        raise ValueError(f"Unexpected signing paths in {name}")
    for item in items:
        if item.tag != SIGNPATH + "pe-file" or [child.tag for child in item] != [SIGNPATH + "authenticode-sign"]:
            raise ValueError(f"Unexpected signing directive in {name}")


def main():
    raw = subprocess.check_output(["git", "ls-files", "-z"], cwd=ROOT)
    names = [name for name in raw.decode("utf-8").split("\0") if name]
    private = sorted(name for name in names if name.split("/", 1)[0] in PRIVATE_ROOTS)
    if private:
        raise SystemExit("Hosted backend paths in public tree: " + ", ".join(private))
    issues = scan_paths(ROOT, names)
    if issues:
        raise SystemExit("\n".join(issues))
    check_template("installer.xml", "pe-file", set())
    check_template("desktop-binaries.xml", "zip-file", SIGNED_BINARIES)
    print(f"Checked {len(names)} public files and both constrained SignPath templates.")


if __name__ == "__main__":
    main()
