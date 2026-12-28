"""Build two independent local archives from explicitly trusted Yard snapshots."""

import gzip
import hashlib
import json
import os
import platform
from pathlib import Path
import re
import shutil
import stat
import subprocess
import tarfile
import tempfile


TOOLS = ("yard", "yard-io", "yard-recover", "yard-run")
DRIVER = ("dev", "yard_project.py", "yard_git.py", "yard_private.py", "yard_offer.py", "yard_doctor.py")


def digest(path):
    result = hashlib.sha256()
    with path.open("rb") as data:
        for part in iter(lambda: data.read(1 << 20), b""):
            result.update(part)
    return result.hexdigest()


def metadata(path, value):
    path.write_bytes((json.dumps(value, sort_keys=True, indent=2) + "\n").encode())


def archive(root, output):
    """Stable member order, modes and timestamps. Preserve links without following them."""
    with output.open("xb") as target, gzip.GzipFile(
            fileobj=target, mode="wb", filename="", compresslevel=6, mtime=0) as compressed:
        with tarfile.open(mode="w|", fileobj=compressed, format=tarfile.PAX_FORMAT) as tar:
            for path in [root, *sorted(root.rglob("*"), key=lambda p: os.fsencode(p.relative_to(root)))]:
                entry = tarfile.TarInfo(path.relative_to(root.parent).as_posix())
                info = path.lstat()
                if stat.S_ISDIR(info.st_mode):
                    entry.type = tarfile.DIRTYPE
                    entry.mode = 0o755
                    tar.addfile(entry)
                elif stat.S_ISLNK(info.st_mode):
                    entry.type = tarfile.SYMTYPE
                    entry.linkname = os.readlink(path)
                    entry.mode = 0o777
                    tar.addfile(entry)
                elif stat.S_ISREG(info.st_mode):
                    entry.mode = 0o755 if info.st_mode & 0o111 else 0o644
                    entry.size = info.st_size
                    with path.open("rb") as file:
                        tar.addfile(entry, file)
                else:
                    raise ValueError(f"unsupported archive entry {entry.name!r}")
    return {"file": output.name, "bytes": output.stat().st_size, "sha256": digest(output)}


def build(root, work):
    """Run the recovered compiler and Yard build, without fetching anything."""
    home = work / "home"
    home.mkdir()
    env = {"HOME": str(home), "PATH": os.environ.get("PATH", os.defpath),
           "LC_ALL": "C", "TZ": "UTC", "SOURCE_DATE_EPOCH": "0",
           "TMPDIR": str(work), "PYTHONDONTWRITEBYTECODE": "1"}
    for name in ("CC", "PKG_CONFIG", "PKG_CONFIG_PATH", "PKG_CONFIG_LIBDIR"):
        if name in os.environ:
            env[name] = os.environ[name]
    slop = root / "slop"
    project = root / "yard"
    for cwd, targets in [(slop, ["check", "verify-seed"]), (project, [f"SLOP_DIR={slop}", "all"])]:
        result = subprocess.run(["make", "--no-print-directory", *targets], cwd=cwd, env=env,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        if result.returncode:
            log = result.stdout[-4096:].decode("utf-8", errors="replace")
            raise ValueError(f"offline {cwd.name} build failed\n{log}")
    binaries = (project / "yard").resolve(strict=True).parent
    if binaries.parent != project / "build/runners":
        raise ValueError("expected a published set of runner executables")
    sums = "".join(f"{digest(binaries / name)}  {name}\n" for name in TOOLS)
    if hashlib.sha256(sums.encode()).hexdigest() != binaries.name:
        raise ValueError("runner executable set changed")
    return binaries, env


def runtime_files(source, runtime):
    """Collect the driver and recovery material before running any build."""
    project = source / "yard"
    tools = runtime / "bin"
    tools.mkdir(parents=True)
    for name in DRIVER:
        target = tools / ("yard-project" if name == "dev" else name)
        shutil.copyfile(project / name, target)
        target.chmod(0o755 if name == "dev" else 0o644)
    shutil.copyfile(project / "native/recover.c", runtime / "recover.c")
    shutil.copyfile(source / "slop/LICENSE", runtime / "LICENSE.slop")
    shutil.copyfile(project / "docs/installation.md", runtime / "README.md")


def dependencies(tools, env):
    reader = shutil.which("readelf", path=env["PATH"])
    if not reader:
        return None
    needed = set()
    for name in TOOLS:
        info = subprocess.check_output([reader, "-d", tools / name], env=env)
        for entry in re.findall(rb"\(NEEDED\)[^\n]*\[([a-zA-Z0-9_.+-]+)\]", info):
            needed.add(entry.decode("ascii"))
    return sorted(needed)


def package(yard, store, snapshot, compiler, dest):
    """Package the selected source alone. Never walk the live checkout or runner."""
    if os.path.lexists(dest):
        raise ValueError("choose a new release directory")
    if not dest.parent.is_dir():
        raise ValueError("create the parent directory for the release first")
    if platform.system() != "Linux" or not re.fullmatch(r"[A-Za-z0-9_-]+", platform.machine()):
        raise ValueError("expected a native Linux build host")
    machine = "linux-" + platform.machine()
    identity = snapshot[:12]
    with tempfile.TemporaryDirectory(prefix="yard-release-") as temp:
        work = Path(temp).resolve()
        products = work / "products"
        products.mkdir()
        source = work / f"yard-{identity}-source"
        source.mkdir()
        runtime = work / f"yard-{identity}-{machine}"
        for name, version in (("yard", snapshot), ("slop", compiler)):
            if yard("restore", store, version, source / name).strip() != version.encode():
                raise ValueError(f"unexpected {name} source")
        revision = (source / "yard/slop.version").read_bytes()
        if not re.fullmatch(rb"[0-9a-f]{40}\n", revision):
            raise ValueError("invalid Slop revision")
        pins = {"snapshot": snapshot, "compiler_snapshot": compiler, "compiler_revision": revision.decode().strip()}
        metadata(source / "source.json", {"type": "source.v1", **pins})
        shutil.copyfile(source / "yard/docs/installation.md", source / "README.md")
        runtime_files(source, runtime)
        # Capture both verified source trees before make adds build products.
        clean = archive(source, products / (source.name + ".tar.gz"))
        binaries, env = build(source, work)
        tools = runtime / "bin"
        for name in TOOLS:
            shutil.copyfile(binaries / name, tools / name)
            (tools / name).chmod(0o755)
        info = {**pins, "platform": machine, "runner": binaries.name,
                "libraries": dependencies(tools, env)}
        metadata(runtime / "runtime.json", {"type": "runtime.v1", **info})
        ready = archive(runtime, products / (runtime.name + ".tar.gz"))
        report = {"type": "release.v1", **info, "source": clean, "runtime": ready}
        metadata(products / "release.json", report)
        listed = "".join(f"{digest(path)}  {path.name}\n" for path in sorted(products.iterdir()))
        (products / "SHA256SUMS").write_bytes(listed.encode("ascii"))
        # The ordinary writer and reader give the release a reproducible
        # tree ID and publish it atomically to a never-overwritten directory.
        scratch = work / "packages"
        package_id = yard("save", scratch, products).decode().strip()
        if yard("restore", scratch, package_id, dest).decode().strip() != package_id:
            raise ValueError("unexpected release copy")
        return {**report, "directory": str(dest), "package": package_id}
