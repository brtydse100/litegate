"""Check the shared release format and GitHub-ready links."""

from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
ALL_NOTES = sorted((ROOT / "docs/releases").glob("v*.md"))
LAST_OLD_FORMAT = (3, 2, 3)


def version(note):
    return tuple(int(part) for part in note.stem[1:].split("."))


NOTES = [note for note in ALL_NOTES if version(note) <= LAST_OLD_FORMAT]
NEW_NOTES = [note for note in ALL_NOTES if version(note) > LAST_OLD_FORMAT]
SECTIONS = ["Breaking changes", "Features", "Bug fixes", "Internal changes"]
REPO = "https://github.com/brtydse100/litegate"
SAMPLE = f"""# [9.1.0]({REPO}/compare/v9.0.0...v9.1.0) (2030-01-02)

### Features

- Something new. ([#1]({REPO}/pull/1))

### Bug fixes

- Something fixed, and
  explained on two lines. ([#2]({REPO}/pull/2), [#3]({REPO}/pull/3))

**Docker image:** `docker pull ghcr.io/brtydse100/litegate:9.1.0`
"""


class ReleaseNotesTests(unittest.TestCase):
    def check_format(self, text, tag):
        number = re.escape(tag[1:])
        self.assertRegex(text, rf"\A# \[{number}\]\({REPO}/compare/v[\d.]+\.\.\.v{number}\) \(\d{{4}}-\d\d-\d\d\)\n")
        headings = re.findall(r"^#{2,} (.*)$", text, re.MULTILINE)
        self.assertTrue(headings)
        self.assertEqual(headings, [name for name in SECTIONS if name in headings])
        image = f"**Docker image:** `docker pull ghcr.io/brtydse100/litegate:{tag[1:]}`"
        self.assertTrue(text.rstrip().endswith(image))
        for section in re.split(r"^### .*$", text.replace(image, ""), flags=re.MULTILINE)[1:]:
            bullets = re.split(r"^- ", section, flags=re.MULTILINE)
            self.assertFalse(bullets[0].strip(), "Sections contain only bullets")
            self.assertGreater(len(bullets), 1, "Leave out empty sections")
            for bullet in bullets[1:]:
                link = rf"\[(?:#\d+|`?[0-9a-f]{{7,}}`?)\]\({REPO}/(?:pull|commit)/\w+\)"
                self.assertRegex(" ".join(bullet.split()), rf"\({link}(?:, {link})*\)$")

    def test_new_releases_use_the_sectioned_format(self):
        self.check_format(SAMPLE, "v9.1.0")
        for broken in (SAMPLE.replace("Features", "Highlights"), SAMPLE.replace(" ([#1]", " (#1 ["), SAMPLE.replace("litegate:9.1.0", "litegate:9.0.0")):
            with self.assertRaises(AssertionError):
                self.check_format(broken, "v9.1.0")
        for note in NEW_NOTES:
            with self.subTest(tag=note.stem):
                self.check_format(note.read_text(encoding="utf-8"), note.stem)

    def test_new_release_bodies_keep_their_heading(self):
        with tempfile.TemporaryDirectory() as directory:
            source, output = Path(directory) / "v9.1.0.md", Path(directory) / "body.md"
            source.write_text(SAMPLE, encoding="utf-8")
            subprocess.run([sys.executable, str(ROOT / "scripts/release_body.py"), str(source), str(output)], check=True)
            self.assertEqual(output.read_text(encoding="utf-8"), SAMPLE)

    def test_older_releases_use_the_shared_structure_and_versioned_image(self):
        for note in NOTES:
            with self.subTest(tag=note.stem):
                text = note.read_text(encoding="utf-8")
                self.assertTrue(text.startswith(f"# LiteGate {note.stem}\n"))
                headings = re.findall(r"^## (.*)$", text, re.MULTILINE)
                self.assertEqual(headings[:2], ["Highlights", "Release Artifacts"])
                self.assertEqual(headings[-1], "Contributors")
                self.assertTrue(set(headings) <= {"Highlights", "Release Artifacts", "Upgrade Notes", "Contributors"})
                prose = "\n".join(line for line in text.splitlines() if not line.startswith("|"))
                self.assertLessEqual(len(prose.split()), 300, "Keep detail in focused guides, not release summaries")
                self.assertIn("| Artifact | Get it |", text)
                self.assertIn(f"docker pull ghcr.io/brtydse100/litegate:{note.stem[1:]}", text)
                self.assertIn(f"/blob/{note.stem}/docs/README.md", text)
                self.assertIn("**Full Changelog**:", text)
                self.assertLess(text.index("**Full Changelog**:"), text.index("## Contributors"))
                self.assertIn("Thanks to @", text)

    def test_github_release_bodies_keep_content_and_use_absolute_links(self):
        with tempfile.TemporaryDirectory() as directory:
            for note in NOTES:
                with self.subTest(tag=note.stem):
                    output = Path(directory) / note.name
                    subprocess.run([sys.executable, str(ROOT / "scripts/release_body.py"), str(note), str(output)], check=True)
                    body = output.read_text(encoding="utf-8")
                    self.assertTrue(body.startswith("## Highlights\n"))
                    self.assertIn("## Release Artifacts\n", body)
                    self.assertIn("## Contributors\n", body)
                    self.assertNotIn(f"# LiteGate {note.stem}", body)
                    for target in re.findall(r"(?<!!)\[[^\]]*\]\(([^)]+)\)", body):
                        self.assertTrue("://" in target or target.startswith(("#", "mailto:")), target)
                    source = note.read_text(encoding="utf-8")
                    for label, target in re.findall(r"(?<!!)\[([^\]]*)\]\(([^)]+)\)", source):
                        if "://" not in target and not target.startswith(("#", "mailto:")):
                            path, _, fragment = target.partition("#")
                            relative = (note.parent / path).resolve().relative_to(ROOT).as_posix()
                            expected = f"https://github.com/brtydse100/litegate/blob/{note.stem}/{relative}"
                            if fragment:
                                expected += f"#{fragment}"
                            self.assertIn(f"[{label}]({expected})", body)

    def test_pr_notes_are_explicitly_unreleased_and_link_real_artifacts(self):
        text = (ROOT / "docs/releases/unreleased-pr-49.md").read_text(encoding="utf-8")
        self.assertIn("Unreleased", text)
        self.assertIn("## Highlights", text)
        self.assertIn("https://github.com/brtydse100/litegate/pull/49", text)
        self.assertNotRegex(text, r"docker pull ghcr.io/brtydse100/litegate:\d")
        self.assertNotIn("/blob/v2.19.0/", text)


if __name__ == "__main__":
    unittest.main()
