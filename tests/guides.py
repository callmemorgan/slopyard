"""Run the documented local workflows in fresh directories with synthetic data."""

import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import tempfile
import unittest
from urllib.parse import unquote, urlsplit

ROOT = Path(__file__).resolve().parents[1]
DOCS = ROOT / "docs"


def commands(path, *, start=None, stop=None):
    doc = path.read_text(encoding="utf-8")
    if start:
        doc = doc.split("\n## " + start + "\n", 1)[1]
    if stop:
        remaining = doc.split("\n## " + stop + "\n", 1)
        if len(remaining) != 2:
            raise ValueError(f"missing end of example in {path}")
        doc = remaining[0]
    blocks = re.findall(r"^```sh\n(.*?)^```$", doc, re.MULTILINE | re.DOTALL)
    if not blocks:
        raise ValueError(f"no commands in {path}")
    return blocks


def exercise(blocks, cwd=ROOT):
    with tempfile.TemporaryDirectory(prefix="yard-guide-") as temp:
        home = Path(temp) / "home"
        home.mkdir()
        env = {"HOME": str(home), "TMPDIR": temp, "PATH": os.environ.get("PATH", os.defpath),
               "LANG": "C.UTF-8", "PYTHONDONTWRITEBYTECODE": "1", "GIT_CONFIG_NOSYSTEM": "1"}
        script = "umask 077\n" + "\n".join(blocks)
        result = subprocess.run(["bash", "--noprofile", "--norc", "-euo", "pipefail", "-c", script],
                                cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                                capture_output=True, timeout=90)
        if result.returncode:
            reason = result.stderr.decode(errors="replace")[-2048:]
            raise ValueError(f"guide exited {result.returncode}\n{reason}")
        return result.stdout


def handoff(source, compiler, runtime=None):
    """Play both operators, copying media and reading IDs from separate receipts."""
    receiver, sender, prepare, recover, confirm = commands(source / "docs/machine-recovery.md")
    sender = sender.replace("./dev compiler restore", "cp -a " + shlex.quote(str(compiler.resolve())))
    steps = [
        receiver, sender,
        'cp "$receiver/recipients" "$sender/recipients"',
        prepare,
        'cp -a "$sender/media" "$receiver/media"',
        """INPUT_ID=$(python3 -c 'import json,sys; print(json.load(sys.stdin)["input"])' < "$sender/receipt.json")""",
        recover,
        'cp -a "$receiver/delivery" "$sender/delivery"',
        """RESULT_ID=$(python3 -c 'import json,sys; print(json.load(sys.stdin)["result"])' < "$receiver/receipt.json")""",
        'rm "$receiver/device.key"',
        confirm,
    ]
    if runtime:
        tools = shlex.quote(str((runtime / "bin").resolve()))
        trial = "python3 tests/host_recovery.py"
        steps = [step.replace("./dev ", tools + "/yard-project ")
                     .replace(trial, trial + " --tools " + tools) for step in steps]
    output = exercise(steps, cwd=source).splitlines()
    receipt, accepted = map(json.loads, output[-2:])
    if accepted["confirmed"] != receipt["generation"] or accepted["decisions"] != 4:
        raise ValueError("guide did not verify the returned history")


def installed_guides(source, runtime):
    """Run the same trusted examples with the tools in the extracted package."""
    names = ["yard-first", "preview", "combination", "reconciliation", "extraction", "offers"]
    if shutil.which("ssh-keygen"):
        names.append("signatures")
    if shutil.which("age") and shutil.which("age-keygen"):
        names.extend(["private", "rotation"])
    for name in names:
        blocks = commands(source / "docs" / (name + ".md"))
        installed = [block.replace("./dev ", "./bin/yard-project ").replace("./yard", "./bin/yard")
                     for block in blocks]
        try:
            exercise(installed, cwd=runtime)
        except ValueError as error:
            raise ValueError(f"installed {name} trial failed. {error}") from error
    if "signatures" in names and "private" in names and (source / "docs/machine-recovery.md").exists():
        handoff(source, source.parent / "slop", runtime)
        names.append("machine-recovery")
    return names


def anchors(path):
    # All internal anchors used by these guides are simple headings.
    text = re.sub(r"^```.*?^```$", "", path.read_text(encoding="utf-8"), flags=re.MULTILINE | re.DOTALL)
    return {re.sub(r"[^\w -]", "", title.lower()).replace(" ", "-")
            for title in re.findall(r"^#+ (.+)$", text, re.MULTILINE)}


class Guides(unittest.TestCase):
    def test_relative_links_and_headings(self):
        pages = [ROOT / "AGENTS.md", ROOT / "README.md", *DOCS.glob("*.md"),
                 *ROOT.glob("examples/*/README.md")]
        for page in pages:
            for reference in re.findall(r"\[[^\]\n]*\]\(([^)\s]+)\)", page.read_text(encoding="utf-8")):
                url = urlsplit(reference)
                if url.scheme:
                    continue
                target = (page.parent / unquote(url.path)).resolve() if url.path else page
                with self.subTest(page=page.name, reference=reference):
                    self.assertTrue(target.is_relative_to(ROOT) and target.exists(), target)
                    if url.fragment:
                        self.assertIn(unquote(url.fragment), anchors(target))

    def test_readme(self):
        demo = commands(ROOT / "README.md", start="Try an agent workspace", stop="Rebuild the pair")
        out = exercise(demo)
        self.assertIn(b'"status":"passed"', out)
        self.assertIn(b'"copied_bytes":0', out)

    def test_local_projects(self):
        for guide in ("yard-first", "preview", "combination", "reconciliation", "extraction", "offers"):
            with self.subTest(guide=guide):
                exercise(commands(DOCS / (guide + ".md")))

    def test_direct_signatures(self):
        self.assertTrue(shutil.which("ssh-keygen"), "check-guides requires ssh-keygen")
        exercise(commands(DOCS / "signatures.md"))

    @unittest.skipUnless(os.environ.get("SLOP_SOURCE"), "provide a clean SLOP_SOURCE for the handoff")
    def test_machine_recovery(self):
        handoff(ROOT, Path(os.environ["SLOP_SOURCE"]))

    def test_private_history(self):
        for tool in ("age", "age-keygen"):
            self.assertTrue(shutil.which(tool), f"check-guides requires {tool}")
        for guide in ("private", "rotation"):
            with self.subTest(guide=guide):
                exercise(commands(DOCS / (guide + ".md")))


if __name__ == "__main__":
    unittest.main()
