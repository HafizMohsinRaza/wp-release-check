"""Check a WordPress plugin release ZIP without installing or extracting it."""

import argparse
import html
import json
import os
import re
import stat
import sys
import tempfile
import zipfile
import zlib
from pathlib import Path

TOOL_VERSION = "0.2.0"
HEADER_BYTES = 8192
README_BYTES = 65536
MAX_ROOT_PHP = 256
MAX_ARCHIVE_BYTES = 128 * 1024 * 1024
HEADERS = re.compile(
    r"^(?:<\?php)?[ \t/*#@]*(plugin name|version|requires at least|"
    r"requires php|text domain|stable tag|tested up to)\s*:\s*(.*)$", re.I
)


def fields(data, *, readme=False):
    """Read the first occurrence of each single-line header."""
    result = {}
    for line in data.decode("utf-8-sig", "replace").splitlines():
        if readme and re.match(r"^\s*==(?!=)", line):
            break
        match = HEADERS.match(line)
        if match:
            key, value = match.groups()
            value = re.split(r"\*/|\?>", value, maxsplit=1)[0].strip()
            result.setdefault(key.lower(), value)
    return result


def wp_version(value):
    """Compare dotted numeric versions without ordering e.g. 6.10 below 6.9."""
    if re.fullmatch(r"[0-9]{1,6}(?:\.[0-9]{1,6}){0,2}", value):
        parts = [int(s) for s in value.split(".")]
        return tuple(parts + [0] * (3 - len(parts)))
    return None


class Report:
    def __init__(self):
        self.plugin = {}
        self.findings = []
        self.inventory = {}
        self.changes = None

    def add(self, level, code, message):
        self.findings.append({"level": level, "code": code, "message": message})

    def error(self, code, message):
        self.add("error", code, message)

    def warn(self, code, message):
        self.add("warning", code, message)


def inspect_layout(archive, report):
    files = {}
    seen = {}
    roots = set()
    for entry in archive.infolist():
        name = entry.filename
        parts = name.rstrip("/").split("/")
        if ("\\" in name or ":" in name or name != entry.orig_filename
                or any(p in {"", ".", ".."} for p in parts)
                or any(ord(c) < 32 or ord(c) == 127 for c in name)
                or stat.S_ISLNK(entry.external_attr >> 16)):
            report.error("PATH", f"Remove non-portable path or link {name!r}.")
            return None
        if entry.flag_bits & 1:
            report.error("ENCRYPTED", "Rebuild the ZIP without password protection.")
            return None
        normalized = name.rstrip("/").casefold()
        if normalized in seen:
            report.error("DUPLICATE", f"Remove duplicate or case-colliding entry {name!r}.")
            return None
        seen[normalized] = entry
        roots.add(parts[0])
        if entry.is_dir():
            continue
        if len(parts) == 1:
            report.error("ROOT", "Put all files inside a single plugin folder.")
            return None
        files[name] = entry
    if len(roots) != 1 or not files:
        report.error("ROOT", "Expected exactly one nonempty plugin folder.")
        return None

    # ZIPs can omit directory entries. Check parents after reading all members
    # so a conflicting file is caught regardless of archive order.
    for path in seen:
        parent = path.rpartition("/")[0]
        while parent:
            if parent in seen and not seen[parent].is_dir():
                report.error("DUPLICATE", f"File {seen[parent].filename!r} is also used as a directory.")
                return None
            parent = parent.rpartition("/")[0]
    return roots.pop(), files


def compare_readme(report, php, readme, directory):
    stable = readme.get("stable tag")
    version = php.get("version")
    if not stable or stable.lower() == "trunk":
        add = report.error if directory else report.warn
        add("STABLE", "Pin Stable tag in readme.txt to the release version.")
    elif version and stable != version:
        report.error("TAG", f"Stable tag {stable!r} differs from Version {version!r}.")

    for key in ("requires at least", "requires php"):
        documented, actual = readme.get(key), php.get(key)
        if documented and actual and documented != actual:
            a, b = wp_version(actual), wp_version(documented)
            if a is None or b is None or a != b:
                report.warn("REQUIRES", f"Align {key!r} in readme.txt and the PHP header.")
        elif documented and not actual:
            report.warn("REQUIRES", f"Also declare {key!r} in the PHP header.")
    tested = wp_version(readme.get("tested up to", ""))
    minimum = wp_version(php.get("requires at least") or readme.get("requires at least", ""))
    if tested and minimum and tested < minimum:
        report.error("TESTED", "Tested up to is below the minimum WordPress version.")


def inspect_plugin(archive, report, expected=None, directory=False):
    layout = inspect_layout(archive, report)
    if layout is None:
        return
    slug, files = layout
    report.inventory = {name.split("/", 1)[1]: (entry.file_size, entry.CRC)
                        for name, entry in files.items()}
    leftovers = [path for path in report.inventory if excluded(path)]
    if leftovers:
        report.warn("EXTRA", f"Review {len(leftovers)} development or local file(s), "
                    f"including {leftovers[0]!r}.")
    root = [name for name in files if name.count("/") == 1]
    candidates = [name for name in root if name.endswith(".php")]
    if len(candidates) > MAX_ROOT_PHP:
        report.error("LIMIT", f"Limit the plugin folder to {MAX_ROOT_PHP} top-level PHP files.")
        return

    mains = {}
    for name in candidates:
        with archive.open(files[name]) as handle:
            php = fields(handle.read(HEADER_BYTES))
        if php.get("plugin name"):
            mains[name] = php
    if len(mains) != 1:
        report.error("MAIN", f"Expected one root PHP file with Plugin Name. Found {len(mains)}.")
        return
    path, php = next(iter(mains.items()))
    version = php.get("version", "")
    report.plugin = {"slug": slug, "file": path, "name": php["plugin name"], "version": version}
    report.plugin["requires_wp"] = php.get("requires at least", "")
    report.plugin["requires_php"] = php.get("requires php", "")
    if not version:
        report.error("VERSION", "Add Version to the plugin PHP header.")
    elif expected and version != expected:
        report.error("EXPECTED", f"Version {version!r} differs from expected {expected!r}.")
    if php.get("text domain") and php["text domain"] != slug:
        report.warn("DOMAIN", f"Check Text Domain against the plugin folder {slug!r}.")

    readme = next((name for name in root if name.lower().endswith("/readme.txt")), None)
    if readme is None:
        add = report.error if directory else report.warn
        add("README", "Include readme.txt in the plugin folder for WordPress.org releases.")
        return
    with archive.open(files[readme]) as handle:
        compare_readme(report, php, fields(handle.read(README_BYTES), readme=True), directory)


def check(path, expected=None, directory=False):
    report = Report()
    try:
        if Path(path).stat().st_size > MAX_ARCHIVE_BYTES:
            raise ValueError("ZIP exceeds the 128 MiB size limit")
        with zipfile.ZipFile(path) as archive:
            inspect_plugin(archive, report, expected, directory)
    except (OSError, ValueError, RuntimeError, zipfile.BadZipFile, EOFError, zlib.error) as exc:
        report.error("INPUT", f"Cannot read plugin ZIP. {exc}")
    return report


LOCAL = {".git", ".github", ".svn", ".idea", ".vscode", "node_modules",
         ".ds_store", "thumbs.db", "__pycache__", ".env", ".gitignore"}


def excluded(path):
    return any(p in LOCAL or p.startswith(".env.") or p.endswith((".zip", ".pyc"))
               for p in path.casefold().split("/"))


def release_number(value):
    """Order simple numeric releases. Leave prereleases and custom tags alone."""
    if not re.fullmatch(r"[0-9]{1,9}(?:\.[0-9]{1,9}){0,3}", value):
        return None
    parts = tuple(int(p) for p in value.split("."))
    return parts + (0,) * (4 - len(parts))


def exclusion_paths(values):
    """Accept literal paths relative to the staging directory."""
    result = set()
    for value in values:
        path = value.removesuffix("/")
        if (any(part in {"", ".", ".."} for part in path.split("/"))
                or any(char in path for char in "\\:*?[]")):
            raise ValueError(f"Use a literal, relative path with forward slashes for --exclude: {value!r}")
        result.add(path)
    return result


def package(source, dest, slug, exclusions=()):
    """Build with fixed timestamps, modes and sort order. Never follow links."""
    if not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", slug):
        raise ValueError("Use a lowercase folder slug with letters, numbers and single hyphens")
    if source.is_symlink() or not source.is_dir():
        raise ValueError("Build source must be a real directory")
    total = 0
    paths = []
    requested = exclusion_paths(exclusions)
    skipped = set()

    def omit(root, name):
        relative = (Path(root) / name).relative_to(source).as_posix()
        if relative in requested:
            skipped.add(relative)
            return True
        return excluded(name)


    def fail(exc):
        raise exc

    for root, dirs, names in os.walk(source, onerror=fail):
        dirs[:] = [d for d in dirs if not omit(root, d)]
        for d in dirs:
            if (Path(root) / d).is_symlink():
                raise ValueError(f"Cannot package linked folder {d!r}")
        for name in names:
            if omit(root, name):
                continue
            path = Path(root) / name
            if path.is_symlink() or not path.is_file():
                raise ValueError(f"Cannot package link or special file {name!r}")
            total += path.stat().st_size
            if total > MAX_ARCHIVE_BYTES:
                raise ValueError("Build sources exceed the 128 MiB size limit")
            paths.append((path.relative_to(source).as_posix(), path))

    if requested != skipped:
        missing = sorted(requested - skipped)
        raise ValueError(f"Unmatched --exclude path(s): {missing!r}")

    with zipfile.ZipFile(dest, "w") as output:
        for relative, path in sorted(paths):
            info = zipfile.ZipInfo(f"{slug}/{relative}")
            info.create_system = 3
            info.external_attr = 0o100644 << 16
            output.writestr(info, path.read_bytes(), compress_type=zipfile.ZIP_DEFLATED,
                            compresslevel=9)


def compare(report, prior):
    if not prior.plugin or any(f["level"] == "error" for f in prior.findings):
        cause = next((f for f in prior.findings if f["level"] == "error"), None)
        code = "INPUT" if cause and cause["code"] == "INPUT" else "BASE"
        report.error(code, "Invalid previous ZIP. " + (cause["message"] if cause else ""))
        return
    if not report.plugin:
        return
    old, new = prior.inventory, report.inventory
    report.changes = {
        "added": sorted(new.keys() - old.keys()),
        "removed": sorted(old.keys() - new.keys()),
        "modified": sorted(k for k in new.keys() & old.keys() if old[k] != new[k]),
        "size_delta": sum(v[0] for v in new.values()) - sum(v[0] for v in old.values()),
        "from_version": prior.plugin["version"],
    }
    if report.plugin["slug"] != prior.plugin["slug"]:
        report.error("SLUG", "The installation folder changed since the previous release.")
    if old != new and report.plugin["version"] == prior.plugin["version"]:
        report.error("BUMP", "Files changed but the plugin version stayed the same.")
    previous_version = release_number(prior.plugin["version"])
    next_version = release_number(report.plugin["version"])
    if previous_version is not None and next_version is not None and next_version < previous_version:
        report.error("DOWNGRADE", f"Version {report.plugin['version']!r} is older than "
                     f"previous release {prior.plugin['version']!r}.")
    for key, label in (("requires_wp", "WordPress"), ("requires_php", "PHP")):
        before = wp_version(prior.plugin[key])
        after = wp_version(report.plugin[key])
        if before and after and after > before:
            report.warn("MINIMUM", f"Minimum {label} increased from {prior.plugin[key]} "
                        f"to {report.plugin[key]}. Document this for users.")
        elif before and not report.plugin[key]:
            report.warn("MINIMUM", f"The minimum {label} header was removed.")


def validate(args, path):
    report = check(path, args.expect_version, args.wordpress_org)
    if args.previous:
        compare(report, check(args.previous))
    return report


def status(report, strict):
    if any(f["code"] == "INPUT" for f in report.findings):
        return 2
    return int(any(f["level"] == "error" or strict for f in report.findings))


def run(args):
    if args.build is None:
        return validate(args, args.zip)
    if args.zip.suffix.lower() != ".zip":
        raise ValueError("Build output must end in .zip")
    if args.zip.exists():
        raise FileExistsError("Output already exists. Choose a new ZIP path")
    slug = args.slug or args.build.resolve().name
    with tempfile.TemporaryDirectory(dir=args.zip.parent) as temp:
        candidate = Path(temp) / "candidate.zip"
        package(args.build, candidate, slug, args.exclude)
        report = validate(args, candidate)
        if status(report, args.strict) == 0:
            # An exclusive open protects an existing release even if the name
            # became occupied while the candidate was being verified.
            data = candidate.read_bytes()
            with args.zip.open("xb") as target:
                target.write(data)
        return report


def summary(report, ok):
    return {"ok": ok, "plugin": report.plugin, "files": len(report.inventory),
            "bytes": sum(size for size, _ in report.inventory.values()),
            "findings": report.findings, "changes": report.changes}


def render_text(result):
    plugin = result["plugin"]
    if plugin:
        yield f"Plugin {plugin['name']!r} version {plugin['version']!r}"
        yield f"{result['files']} files, {result['bytes']} bytes uncompressed"
    changes = result["changes"]
    if changes:
        yield f"From {changes['from_version']!r} ({changes['size_delta']:+} bytes)"
        for kind in ("added", "removed", "modified"):
            for name in changes[kind]:
                yield f"  {kind} {name!r}"
    for item in result["findings"]:
        yield f"{item['level'].upper()} {item['code']} " + " ".join(item["message"].splitlines())
    yield "PASS" if result["ok"] else "FAIL"


def render_html(result):
    escape = html.escape
    name = result["plugin"].get("name", "Plugin release")
    state, color = ("Pass", "#17654a") if result["ok"] else ("Fail", "#a32b24")
    title = f"{escape(name)} {escape(result['plugin'].get('version', ''))}"
    yield f"""<!doctype html><html lang="en"><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{state} | {title}</title>
<style>
body{{font:1rem/1.6 system-ui,sans-serif;background:#f2f5f5;color:#14293b;margin:0}}
main{{max-width:52rem;background:white;margin:4vh auto;padding:4%;overflow-wrap:anywhere}}
header{{color:{color};border-top:5px solid;padding-top:1rem;font-weight:700}}
h1{{line-height:1.2;margin:.7rem 0}}h2{{font-size:1.2rem;margin-top:2rem}}
li{{border-top:1px solid #dae2e6;padding:.6rem 0}}ul{{padding:0;list-style:none}}
code{{color:#254f76;background:#edf4fb;padding:.2rem}}strong{{margin-right:.6rem}}
</style><main><header>WP RELEASE CHECK &nbsp; / &nbsp; {state}</header>
<h1>{title}</h1><p>{result['files']} files &middot; {result['bytes']:,} bytes uncompressed</p>
<h2>Findings ({len(result['findings'])})</h2>"""
    if result["findings"]:
        yield "<ul>"
        for item in result["findings"]:
            label = item["level"].upper() + " " + item["code"]
            yield f"<li><strong>{label}</strong>{escape(item['message'])}</li>"
        yield "</ul>"
    else:
        yield "<p>No issues found in the selected checks.</p>"
    changes = result["changes"]
    if changes:
        yield f"<h2>Changes since {escape(changes['from_version'])}</h2>"
        yield f"<p>{changes['size_delta']:+,} bytes uncompressed</p>"
        for key in ("added", "removed", "modified"):
            yield f"<h3>{key.title()} ({len(changes[key])})</h3>"
            if changes[key]:
                yield "<ul>"
                for path in changes[key]:
                    yield f"<li><code>{escape(path)}</code></li>"
                yield "</ul>"
    yield "</main></html>"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version", action="version", version=f"wp-release-check {TOOL_VERSION}",
                        help="Show the checker version and exit")
    parser.add_argument("zip", type=Path, help="Plugin ZIP to check, or a new ZIP to create")
    parser.add_argument("--build", type=Path, metavar="DIR", help="Build a ZIP from a plugin folder")
    parser.add_argument("--exclude", metavar="PATH", action="append", default=[],
                        help="Skip one literal file or folder relative to --build. Repeat as needed.")
    parser.add_argument("--slug", help="Override the folder name for --build")
    parser.add_argument("--previous", type=Path, metavar="ZIP", help="Compare with a prior release")
    parser.add_argument("--expect-version", help="Exact expected PHP Version, e.g. 1.2.3")
    parser.add_argument("--wordpress-org", action="store_true",
                        help="Require readme.txt and a pinned Stable tag")
    parser.add_argument("--strict", action="store_true", help="Fail on warnings too")
    parser.add_argument("--json", action="store_true", help="Print machine-readable results")
    parser.add_argument("--html", type=Path, metavar="FILE", help="Write a new offline HTML report")
    args = parser.parse_args(argv)
    if args.expect_version is not None and not args.expect_version.strip():
        parser.error("--expect-version cannot be empty")
    if args.exclude and args.build is None:
        parser.error("--exclude needs --build")
    if args.slug is not None and args.build is None:
        parser.error("--slug needs --build")
    if args.html and args.html.suffix.lower() != ".html":
        parser.error("--html output must end in .html")
    try:
        if args.html and args.html.exists():
            raise FileExistsError("Report already exists. Choose a new HTML path")
        report = run(args)
    except (OSError, RuntimeError, ValueError) as exc:
        report = Report()
        report.error("INPUT", str(exc))
    result = summary(report, status(report, args.strict) == 0)
    if args.html and status(report, args.strict) != 2:
        try:
            with args.html.open("x", encoding="utf-8") as target:
                target.write("\n".join(render_html(result)))
        except OSError as exc:
            report.error("INPUT", f"Could not write HTML report. {exc}")
            result["ok"] = False
    if args.json:
        print(json.dumps(result, ensure_ascii=True))
    else:
        text = "\n".join(render_text(result))
        try:
            print(text)
        except UnicodeEncodeError:
            # Escape only characters the output stream cannot display.
            encoding = sys.stdout.encoding
            print(text.encode(encoding, "backslashreplace").decode(encoding))
    return status(report, args.strict)


if __name__ == "__main__":
    sys.exit(main())
