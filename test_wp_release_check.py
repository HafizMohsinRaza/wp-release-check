"""Integration tests using temporary, synthetic plugin releases."""

import contextlib
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

import wp_release_check as wp

PHP = """<?php
/**
 * Plugin Name: Example
 * Version: 1.2.0
 * Requires at least: 6.9
 * Requires PHP: 8.0
 * Text Domain: demo
 */
"""
README = """=== Example ===
Stable tag: 1.2.0
Tested up to: 6.10
Requires at least: 6.9
Requires PHP: 8.0
== Description ==
A sample.
"""


class ReleaseTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.path = self.root / "demo.zip"
        self.folder = self.root / "demo"
        self.folder.mkdir()
        (self.folder / "demo.php").write_text(PHP, encoding="utf8")
        (self.folder / "readme.txt").write_text(README, encoding="utf8")

    def bundle(self, php=PHP, readme=README, extras=None, path=None):
        with zipfile.ZipFile(path or self.path, "w", zipfile.ZIP_DEFLATED) as z:
            if php is not None:
                z.writestr("demo/demo.php", php)
            if readme is not None:
                z.writestr("demo/readme.txt", readme)
            for name, data in (extras or {}).items():
                z.writestr(name, data)

    def invoke(self, *args, code=0, path=None):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = wp.main(["--json", str(path or self.path), *map(str, args)])
        result = json.loads(buf.getvalue())
        self.assertEqual(rc, code, result)
        self.assertEqual(result["ok"], code == 0)
        self.codes = [entry["code"] for entry in result["findings"]]
        return result

    def test_text_report_on_legacy_streams(self):
        name = "Café لاہور"
        for encoding in ("ascii", "cp1252", "utf-8"):
            for version, expected, status in (("1.2.0", "PASS", 0), ("2.0.0", "FAIL", 1)):
                with self.subTest(encoding=encoding, version=version):
                    self.bundle(php=PHP.replace("Example", name))
                    buffer = io.BytesIO()
                    with io.TextIOWrapper(buffer, encoding=encoding) as stream:
                        with contextlib.redirect_stdout(stream):
                            rc = wp.main([str(self.path), "--expect-version", version])
                        stream.flush()
                        output = buffer.getvalue().decode(encoding)
                        self.assertEqual(stream.errors, "strict")
                    self.assertEqual(rc, status)
                    self.assertIn(name.encode(encoding, "backslashreplace").decode(encoding), output)
                    self.assertEqual(output.splitlines()[-1], expected)
                    if status:
                        self.assertIn("ERROR EXPECTED", output)

    def test_clean_release(self):
        self.bundle()
        result = self.invoke("--wordpress-org", "--strict", "--expect-version", "1.2.0")
        self.assertEqual(result["files"], 2)
        self.assertEqual(result["plugin"]["slug"], "demo")
        self.assertEqual(result["findings"], [])

    def test_missing_file(self):
        self.invoke(code=2)
        self.assertEqual(self.codes, ["INPUT"])

    def test_not_zip(self):
        self.path.write_bytes(b"oops")
        self.invoke(code=2)

    def test_packaging_errors(self):
        for bad, code in [("readme.txt", "ROOT"), ("other/a", "ROOT"),
                          ("demo/DEMO.php", "DUPLICATE"), ("demo/../a", "PATH"),
                          ("demo/link\\a", "PATH"), ("/demo/absolute", "PATH")]:
            with self.subTest(path=bad):
                # Windows normalizes backslashes during ZIP creation. Insert
                # the literal byte afterwards in both equal-length file names.
                stored = bad.replace("\\", "!")
                self.bundle(extras={stored: "extra"})
                if stored != bad:
                    raw = self.path.read_bytes()
                    self.assertEqual(raw.count(stored.encode()), 2)
                    self.path.write_bytes(raw.replace(stored.encode(), bad.encode()))
                self.invoke(code=1)
                self.assertIn(code, self.codes)

    def test_file_cannot_also_be_a_directory(self):
        for child in ("demo/assets/icon.png", "demo/Assets/css/site.css", "demo/assets/icons/"):
            for paths in (("demo/assets", child), (child, "demo/assets")):
                with self.subTest(paths=paths):
                    self.bundle(extras=dict.fromkeys(paths, ""))
                    self.invoke(code=1)
                    self.assertEqual(self.codes, ["DUPLICATE"])

    def test_related_paths_can_share_a_directory(self):
        self.bundle(extras={"demo/assets": "", "demo/assets.css": "",
                            "demo/assets-old/": "", "demo/assets-old/icon.png": "",
                            "demo/assets-old/css/site.css": ""})
        self.invoke("--strict")
        self.assertEqual(self.codes, [])

    def test_empty(self):
        self.bundle(None, None)
        self.invoke(code=1)
        self.assertIn("ROOT", self.codes)

    def test_missing_main(self):
        self.bundle(None)
        self.invoke(code=1)
        self.assertIn("MAIN", self.codes)

    def test_two_mains(self):
        self.bundle(extras={"demo/extra.php": PHP})
        self.invoke(code=1)
        self.assertIn("MAIN", self.codes)

    def test_header_limit(self):
        self.bundle(" " * 8192 + PHP)
        self.invoke(code=1)
        self.assertIn("MAIN", self.codes)

    def test_header_formats(self):
        self.bundle("\ufeff<?php /* PLUGIN NAME: My Tool */\r// version: 1.2.0 ?>",
                    "stable tag: 1.2.0")
        result = self.invoke("--strict")
        self.assertEqual(result["plugin"]["name"], "My Tool")

    def test_missing_version(self):
        self.bundle(PHP.replace("Version:", "Old:"))
        self.invoke(code=1)
        self.assertIn("VERSION", self.codes)

    def test_wrong_expected_version(self):
        self.bundle()
        self.invoke("--expect-version", "1.2.1", code=1)
        self.assertIn("EXPECTED", self.codes)

    def test_ignore_nested_helper_php(self):
        self.bundle(extras={"demo/lib/nested.php": PHP})
        self.invoke("--strict")

    def test_readme_optional_or_required(self):
        self.bundle(readme=None)
        self.invoke()
        self.assertEqual(self.codes, ["README"])
        self.invoke("--strict", code=1)
        self.invoke("--wordpress-org", code=1)

    def test_stable_tag_rules(self):
        for value in ("trunk", "", "Trunk"):
            with self.subTest(value=value):
                self.bundle(readme=README.replace("1.2.0", value))
                self.invoke()
                self.assertIn("STABLE", self.codes)
                self.invoke("--wordpress-org", code=1)

    def test_body_is_not_metadata(self):
        self.bundle(readme="=== Title ===\n== FAQ ==\nStable tag: 1.2.0")
        self.invoke("--wordpress-org", code=1)
        self.assertIn("STABLE", self.codes)

    def test_mismatched_readme(self):
        self.bundle(readme=README.replace("1.2.0", "1.1.0"))
        self.invoke(code=1)
        self.assertEqual(self.codes, ["TAG"])

    def test_minimum_requirements(self):
        self.bundle(readme=README.replace("8.0", "7.4").replace("6.10", "6.8"))
        self.invoke(code=1)
        self.assertCountEqual(self.codes, ["TESTED", "REQUIRES"])

    def test_equivalent_minimum(self):
        self.bundle(readme=README.replace("8.0", "8.0.0"))
        self.invoke("--strict")

    def test_extra_files_and_domain(self):
        self.bundle(PHP.replace("demo", "old-name"), extras={"demo/.env": "sample"})
        self.invoke()
        self.assertCountEqual(self.codes, ["DOMAIN", "EXTRA"])

    def test_deterministic_build_and_exclusions(self):
        for local in (".env.local", "old.zip", ".github/workflows/ci.yml", "node_modules/a"):
            path = self.folder / local
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"local")
        self.invoke("--build", self.folder, "--strict")
        duplicate = self.root / "again.zip"
        os.utime(self.folder / "demo.php", (1600000000, 1600000000))
        self.invoke("--build", self.folder, "--strict", path=duplicate)
        self.assertEqual(self.path.read_bytes(), duplicate.read_bytes())
        with zipfile.ZipFile(duplicate) as archive:
            self.assertEqual(archive.namelist(), ["demo/demo.php", "demo/readme.txt"])

    def test_reject_invalid_build(self):
        self.invoke("--build", self.folder, "--expect-version", "2", code=1)
        self.assertFalse(self.path.exists())

    def test_slug_override(self):
        result = self.invoke("--build", self.folder, "--slug", "demo-free")
        self.assertEqual(result["plugin"]["slug"], "demo-free")

    def test_invalid_slug(self):
        self.invoke("--build", self.folder, "--slug", "../invalid", code=2)
        self.assertFalse(self.path.exists())

    def test_refuse_symlinks(self):
        try:
            (self.folder / "link.php").symlink_to(self.folder / "demo.php")
        except OSError:
            self.skipTest("Symlink creation unavailable")
        self.invoke("--build", self.folder, code=2)
        self.assertFalse(self.path.exists())

    def test_preserve_output(self):
        self.path.write_bytes(b"existing")
        self.invoke("--build", self.folder, code=2)
        self.assertEqual(self.path.read_bytes(), b"existing")

    def test_html_report(self):
        self.bundle(PHP.replace("Example", "<b>Example</b>"))
        path = self.root / "report.html"
        self.invoke("--html", path)
        content = path.read_text(encoding="utf8")
        self.assertIn("&lt;b&gt;Example&lt;/b&gt;", content)
        self.assertNotIn("<b>Example", content)
        self.invoke("--html", path, code=2)
        self.assertEqual(path.read_text(encoding="utf8"), content)

    def test_compare(self):
        prior = self.root / "before.zip"
        self.bundle(extras={"demo/old.js": "old"}, path=prior)
        self.bundle(PHP.replace("1.2.0", "1.3.0").replace("8.0", "8.2"),
                    README.replace("1.2.0", "1.3.0").replace("8.0", "8.2"),
                    {"demo/new.js": "new!"})
        result = self.invoke("--previous", prior, "--html", self.root / "diff.html")
        changes = result["changes"]
        self.assertEqual(changes["added"], ["new.js"])
        self.assertEqual(changes["removed"], ["old.js"])
        self.assertEqual(changes["modified"], ["demo.php", "readme.txt"])
        self.assertEqual(changes["size_delta"], 1)
        self.assertEqual(self.codes, ["MINIMUM"])

    def test_version_not_bumped(self):
        prior = self.root / "before.zip"
        self.bundle(path=prior)
        self.bundle(extras={"demo/icon.png": b"example"})
        self.invoke("--previous", prior, code=1)
        self.assertIn("BUMP", self.codes)

    def test_folder_renamed(self):
        prior = self.root / "before.zip"
        self.bundle(path=prior)
        self.invoke("--build", self.folder, "--slug", "moved", "--previous", prior, code=1)
        self.assertIn("SLUG", self.codes)
        self.assertFalse(self.path.exists())

    def test_no_changes(self):
        self.bundle()
        result = self.invoke("--previous", self.path, "--strict")
        self.assertEqual(result["changes"]["modified"], [])

    def test_invalid_previous_release(self):
        prior = self.root / "invalid.zip"
        self.bundle(php=None, path=prior)
        self.bundle()
        self.invoke("--previous", prior, code=1)
        self.assertEqual(self.codes, ["BASE"])

    def test_reject_numeric_downgrades(self):
        prior = self.root / "before.zip"
        for old, new in [("2.10.0", "2.9.0"), ("3.0", "2.99.99"), ("1.2.3.1", "1.2.3")]:
            with self.subTest(old=old, new=new):
                self.bundle(PHP.replace("1.2.0", old), README.replace("1.2.0", old), path=prior)
                self.bundle(PHP.replace("1.2.0", new), README.replace("1.2.0", new))
                self.invoke("--previous", prior, code=1)
                self.assertEqual(self.codes, ["DOWNGRADE"])

    def test_numeric_upgrade_and_custom_labels(self):
        prior = self.root / "before.zip"
        for old, new in [("2.9.0", "2.10.0"), ("1.0-rc1", "1.0"), ("2", "daily")]:
            with self.subTest(old=old, new=new):
                self.bundle(PHP.replace("1.2.0", old), README.replace("1.2.0", old), path=prior)
                self.bundle(PHP.replace("1.2.0", new), README.replace("1.2.0", new))
                self.invoke("--previous", prior, "--strict")

    def test_no_downgrade_output(self):
        prior = self.root / "before.zip"
        self.bundle(PHP.replace("1.2.0", "1.3.0"), README.replace("1.2.0", "1.3.0"), path=prior)
        self.invoke("--build", self.folder, "--previous", prior, code=1)
        self.assertIn("DOWNGRADE", self.codes)
        self.assertFalse(self.path.exists())

    def test_exclusions_are_relative_and_exact(self):
        for name in ("tests/local.php", "docs/old notes.txt", "docs/manual.txt",
                     "vendor/autoload.php", "vendor/tests/runtime.php", "tests-extra/index.php"):
            path = self.folder / name
            path.parent.mkdir(exist_ok=True, parents=True)
            path.write_text("fixture", encoding="utf8")
        self.invoke("--build", self.folder, "--exclude", "tests/", "--exclude",
                    "docs/old notes.txt", "--strict")
        with zipfile.ZipFile(self.path) as archive:
            self.assertEqual(archive.namelist(), [
                "demo/demo.php", "demo/docs/manual.txt", "demo/readme.txt",
                "demo/tests-extra/index.php", "demo/vendor/autoload.php",
                "demo/vendor/tests/runtime.php",
            ])
        self.assertTrue((self.folder / "tests/local.php").exists())

    def test_invalid_or_unmatched_exclusions(self):
        for value in ["", "..", "/docs", "C:/tmp", "build/*", "./file", "docs//x", "typo"]:
            with self.subTest(value=value):
                self.invoke("--build", self.folder, "--exclude", value, code=2)
                self.assertEqual(self.codes, ["INPUT"])
                self.assertFalse(self.path.exists())

    def test_excluding_the_main_file_fails_validation(self):
        self.invoke("--build", self.folder, "--exclude", "demo.php", code=1)
        self.assertEqual(self.codes, ["MAIN"])
        self.assertFalse(self.path.exists())

    def test_exclude_requires_build(self):
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as exc:
            wp.main(["demo.zip", "--exclude", "tests"])
        self.assertEqual(exc.exception.code, 2)

    def test_standalone_version_matches_package(self):
        # Read the project's static version without requiring tomllib on Python 3.10.
        metadata = Path(__file__).with_name("pyproject.toml").read_text(encoding="utf8")
        project = metadata.split("[project]", 1)[1].split("\n[", 1)[0]
        version = re.search(r'^version\s*=\s*"([^"]+)"', project, re.MULTILINE)
        self.assertIsNotNone(version)

        standalone = self.root / "standalone"
        standalone.mkdir()
        script = standalone / "wp_release_check.py"
        script.write_bytes(Path(wp.__file__).read_bytes())
        result = subprocess.run(
            [sys.executable, "-I", "-S", script.name, "--version"],
            cwd=standalone, capture_output=True, text=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, f"wp-release-check {version[1]}\n")
        self.assertEqual(result.stderr, "")

    def test_text_mode(self):
        self.bundle()
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            self.assertEqual(wp.main([str(self.path)]), 0)
        self.assertTrue(buffer.getvalue().endswith("PASS\n"))


if __name__ == "__main__":
    unittest.main()
