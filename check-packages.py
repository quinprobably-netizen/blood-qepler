"""`blood check` for every package that is complete in the sources, each in a workspace of its own with what it depends on.

    python3 -IB check-packages.py

The packages in COMPLETED get files from other folders first. The script named there puts them together and checks them.
"""

import os, re, shutil, subprocess, sys, tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
COMPLETED = {
    "driver/seam": "driver/check.sh",
    "experiments/compiler": "experiments/compiler/check.sh",
    "experiments/controlflow/forge/app": "experiments/controlflow/check.sh",
    "experiments/controlflow/use/app": "experiments/controlflow/check.sh",
    "experiments/dispatch": "experiments/dispatch/check.sh",
    "experiments/pairq8/pair": "experiments/pairq8/build.sh",
    "experiments/pairrun/blood/plan": "experiments/pairrun/build.sh",
    "experiments/pairrun/blood/worker": "experiments/pairrun/build.sh",
    "experiments/q8bind/bind": "experiments/q8bind/test.sh",
    "experiments/q8bind/link": "experiments/q8bind/test.sh",
    "experiments/q8bind/worker": "experiments/q8bind/test.sh",
    "experiments/q8compile": "experiments/compiler/check.sh",
    "experiments/submission": "experiments/submission/check.sh",
    "experiments/swap/launch/abi": "experiments/swap/launch/abi/check.sh",
    "experiments/swapbind/bind": "experiments/swapbind/test.sh",
    "experiments/swapbind/probe": "experiments/swapbind/test.sh",
    "experiments/swapbind/worker": "experiments/swapbind/test.sh",
    "runtime/abi": "runtime/abi/check.sh",
    "runtime/kill": "runtime/kill/check.sh",
}


def needs(package, seen):
    if package in seen:
        return
    seen.append(package)
    text = (ROOT / package / "package.blood").read_text()
    for dep in re.findall(r'Dep \{ name: "(\w+)"([^}]*\}?)', text):
        path = re.search(r'path: "([^"]+)"', dep[1])
        needs(os.path.relpath((ROOT / package / path[1]).resolve(), ROOT), seen)


blood_dir = subprocess.run(["bash", str(ROOT / "find-blood.sh")], capture_output=True, text=True)
if blood_dir.returncode:
    sys.exit(blood_dir.stderr.strip() or f"find-blood.sh failed with status {blood_dir.returncode}")
BLOOD = str(Path(blood_dir.stdout.strip()) / "blood")

bad = checked = 0
packages = sorted(str(f.parent.relative_to(ROOT)) for f in ROOT.rglob("package.blood"))
for gone in set(COMPLETED) - set(packages):
    sys.exit(f"{gone} is not in the tree")
for package in packages:
    if package in COMPLETED:
        assert (ROOT / COMPLETED[package]).is_file(), COMPLETED[package]
        continue
    members = []
    needs(package, members)
    with tempfile.TemporaryDirectory() as work:
        for member in members:
            shutil.copytree(ROOT / member, Path(work, member), dirs_exist_ok=True)
        if len(members) > 1:
            Path(work, "workspace.blood").write_text("Workspace { members: [%s] }\n" % ", ".join(f'"{m}"' for m in members))
        ran = subprocess.run([BLOOD, "check"], cwd=Path(work, package), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    checked += 1
    if ran.returncode:
        bad += 1
        print(f"FAILED {package}\n{ran.stdout[-3000:]}")
    else:
        print(f"ok {package}")
print(f"{checked} packages checked, {bad} failed, {len(COMPLETED)} left to the scripts that put them together")
sys.exit(bad > 0)
