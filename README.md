# WP Release Check

[![Release checks](https://github.com/HafizMohsinRaza/wp-release-check/actions/workflows/tests.yml/badge.svg)](https://github.com/HafizMohsinRaza/wp-release-check/actions/workflows/tests.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-17654a)](LICENSE)

Check the ZIP that will reach your WordPress users. Catch a stale **Stable tag**, a missing plugin header, or a changed installation folder before you publish. Compare two releases to see which files changed and whether the PHP or WordPress minimum increased.

One Python file, no installed dependencies. The checker reads ZIP metadata and bounded file headers locally. It never executes plugin PHP, extracts the archive, or contacts a WordPress site.

[Check your own ZIP](#try-it) · [Share a test result](#help-test-a-real-plugin) · [Check the tool version](#check-the-tool-version)

## Try a known failure first

[See the Windows and Linux comparison](https://github.com/HafizMohsinRaza/wp-release-lab/actions/runs/53059648439) or reproduce it locally with Git and Python 3.10+. From an empty directory, run these commands. The example uses a fictional plugin from [WP Release Lab](https://github.com/HafizMohsinRaza/wp-release-lab).

```sh
git clone --depth 1 --branch v0.2.0 https://github.com/HafizMohsinRaza/wp-release-check.git
git clone --depth 1 https://github.com/HafizMohsinRaza/wp-release-lab.git
python wp-release-lab/lab.py --case downgrade --export example
python wp-release-check/wp_release_check.py example/downgrade/candidate.zip --previous example/downgrade/previous.zip
```

The last command **should fail** with `DOWNGRADE` and exit 1. It would replace 2.10.0 with 2.9.0. Reverse the files to simulate a valid upgrade.

```sh
python wp-release-check/wp_release_check.py example/downgrade/previous.zip --previous example/downgrade/candidate.zip
```

Expect `PASS` and exit 0. For the commands below, change into the `wp-release-check` directory or put the checker beside your ZIPs.

## Help test a real plugin

Do you maintain a WordPress plugin? Try this on a local copy of your last release. If you have two ZIPs, check the newer one against its predecessor.

```sh
python wp_release_check.py current.zip --previous older.zip --html review.html
```

[Share a test result](https://github.com/HafizMohsinRaza/wp-release-check/issues/1) or [report a bug](https://github.com/HafizMohsinRaza/wp-release-check/issues/new). Which plugin layout did you try, what did you expect, and which finding helped or looked wrong? Include your operating system, Python version and the finding code. A short summary is enough. Keep private code, customer data, raw reports and commercial ZIPs off public issues.

## Try it

Download [wp_release_check.py](wp_release_check.py) and use Python 3.10 or newer. On Windows you can substitute `py` for `python`.

```sh
python wp_release_check.py my-plugin.zip
python wp_release_check.py my-plugin.zip --expect-version 1.4.0 --wordpress-org --strict
```

Suppose the release script bumped the plugin version but missed the readme. The checker reports the two values and exits with status 1.

```text
Plugin 'Example' version '1.4.0'
2 files, 246 bytes uncompressed
ERROR TAG Stable tag '1.3.0' differs from Version '1.4.0'.
FAIL
```

Fix the source, rebuild the ZIP, then check the actual artifact again.

### Install the command instead

Run these commands in a Python virtual environment. This also gives you the shorter `wp-release-check` command. No installation is needed for the single-file method above.

```sh
git clone https://github.com/HafizMohsinRaza/wp-release-check.git
cd wp-release-check
python -m pip install .
wp-release-check --help
```

### Check the tool version

Run `python wp_release_check.py --version` with the standalone script or `wp-release-check --version` after installation. Both print the checker name and version and exit with status 0 without reading a ZIP. Include that line when reporting a problem. To check the plugin's version in a ZIP, use `--expect-version`.

## Build a release

```sh
python wp_release_check.py my-plugin-1.4.0.zip --build ./my-plugin --expect-version 1.4.0
```

The source directory should contain the main PHP file, any dependencies you ship, and optionally a `readme.txt`. The directory name becomes the installation folder. For a checkout named `src`, pass `--slug my-plugin`. Use lowercase letters, digits and single hyphens.

The builder sorts paths, fixes timestamps and file permissions, and uses level 9 DEFLATE. Builds with identical inputs and the same Python and zlib versions produce matching bytes. A failing check prevents the candidate ZIP from being published. Existing ZIPs and reports are never overwritten.

Build from a **staging directory** containing only files you plan to ship. The builder skips Git and SVN metadata, `.github`, `.gitignore`, IDE folders, `node_modules`, Python caches, nested ZIPs, `.env` and `.env.*`. It keeps `vendor`, tests, source maps, and other files unless you remove them first. Inspect the contents before distributing an archive.

### Exclude development files

For a project that ships its Composer dependencies but keeps tests and build notes alongside them, exclude only the paths you intend to omit.

```sh
python wp_release_check.py dist.zip --build ./my-plugin --exclude tests/ --exclude "docs/build notes.txt"
```

Each `--exclude` selects one exact, case-sensitive file or directory relative to the source root. Use forward slashes. Excluding `tests/` keeps `vendor/tests/` and `tests-extra/`. The original files stay in place. Absolute paths, patterns, parent paths and unmatched entries fail the build, so a typo cannot silently change the release. A path inside an already skipped folder will also be unmatched.

## Compare with the installed version

```sh
python wp_release_check.py my-plugin-1.4.0.zip --previous my-plugin-1.3.0.zip --html review.html
```

Open `review.html` in any browser. The self-contained report lists additions, removals, modifications and the uncompressed size delta. Review removed files for missing assets and increased minimum versions for compatibility changes. A changed installation folder or changed files without a version bump fail the check. Numeric downgrades also fail. For example, the checker rejects release `2.9.0` when the previous ZIP contains `2.10.0`.

Use `--json` to send the same findings to another tool. The result has `ok`, `plugin`, `files`, `bytes`, `findings` and `changes`. Each finding includes `level`, `code` and `message`. The comparison uses ZIP CRC and uncompressed file size for change detection. The comparison cannot confirm authenticity or byte-for-byte equality. Version ordering covers one to four numeric components of up to nine digits each. Missing components compare as zero. For labels such as `2.0-rc1`, use `--expect-version` to match a specific string.

## Use in GitHub Actions

Place this step after your workflow builds the plugin ZIP. The runner needs Bash and Python 3.10+. Use a reviewed commit SHA to pin the action in a production workflow.

```yaml
- name: Check the WordPress release
  uses: HafizMohsinRaza/wp-release-check@v0.2.0
  with:
    archive: dist/my-plugin.zip
    version: '1.4.0'
    wordpress-org: 'true'
    strict: 'true'
    report: review.html
```

Only `archive` is required. Set `previous` to a prior ZIP path to enable comparisons. Both Boolean inputs default to `false`. The runner writes the optional report locally. Add your own artifact upload step if you want to keep it after the job.

## Check reference

| Checks | What to fix |
| --- | --- |
| `ROOT`, `PATH`, `DUPLICATE`, `ENCRYPTED` | Use a single plugin folder, portable paths, distinct filenames and an unencrypted ZIP without symbolic links. A file cannot also be a directory. For example, rename `assets` if the ZIP also contains `assets/icon.png`. |
| `MAIN`, `VERSION`, `EXPECTED` | Keep exactly one plugin entry point under the plugin folder. Include Plugin Name and Version in the first 8 KiB. Match the version to your release job. |
| `README`, `STABLE`, `TAG` | Include a readme and pin its Stable tag to the plugin version. A missing readme or unpinned tag is a warning unless `--wordpress-org` is set. A mismatched version is an error. |
| `TESTED`, `REQUIRES`, `DOMAIN` | Check compatibility declarations and the text domain. A tested version below the WordPress minimum fails the check. |
| `EXTRA`, `LIMIT` | Remove development files or reduce the number of PHP files directly inside the plugin folder. |
| `BASE`, `SLUG`, `BUMP`, `DOWNGRADE`, `MINIMUM` | Verify the prior ZIP, keep the install path stable, bump changed releases and explain compatibility changes. |
| `INPUT` | Check file paths, readability, size, existing output files and ZIP format. |

On a terminal that cannot display every character in a plugin name or path, the text report escapes those characters. For example, an ASCII log shows `Caf\xe9` for `Café`. Use UTF-8 output to see the original text. The validation result stays the same.

Exit status **0** passes, **1** indicates failed checks, and **2** indicates invalid arguments or an input/output error. With `--strict` a warning also produces status 1. A validation failure can still produce an HTML report. Input failures do not produce one.

## Scope and limits

This is a release policy for conventional single-folder plugins. WordPress itself requires fewer headers. The checker does not install or exercise the plugin, validate every ZIP member, run PHP compatibility scans, or guarantee acceptance by WordPress.org. Use it on trusted build artifacts and test upgrades on a staging site.

- ZIPs and uncompressed build sources are each limited to 128 MiB. The checker considers up to 256 top-level PHP files and the first 64 KiB of the readme.
- The parser expects one header per line. Readme metadata ends at the first section. Numeric minimums are compared as dotted versions. Release versions are matched literally.
- A report may contain filenames and header values. Review it before sharing.

See the WordPress [plugin header reference](https://developer.wordpress.org/plugins/plugin-basics/header-requirements/), [metadata reader](https://developer.wordpress.org/reference/functions/get_file_data/) and [readme guide](https://developer.wordpress.org/plugins/wordpress-org/how-your-readme-txt-works/).

## Development

Run `python -m unittest -v` from the repository root. Tests generate disposable plugins in temporary directories. No WordPress install or network connection is required. See [contributing and the first-year roadmap](CONTRIBUTING.md) for project priorities.

Maintained by [Hafiz Mohsin Raza](https://github.com/HafizMohsinRaza). Initial development and tests were assisted by OpenAI Codex. Released under the [MIT license](LICENSE).
