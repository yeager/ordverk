# Ordverk 0.7.1

Ordverk is a Linux desktop editor for translating software into Swedish.
It supports gettext PO, Qt TS, XLIFF 1.2 and 2.x, and JSON. The interface
is in Swedish. See the [Swedish user guide](docs/guide-sv.md) for detailed
instructions and keyboard shortcuts.

![Ordverk editor](docs/ordverk-screenshot.png)

## What's new in 0.7.1

Ordverk can now run quality checks when the standalone Linux package installs
l10n-lint in `/usr/share/l10n-lint/`. A normally installed Python module
still takes priority. This fixes the “No module named 'l10n_lint'” error
during import and manual review.

## Install

Enable the [Debian repository](https://github.com/yeager/debian-repo)
or the [Fedora RPM repository](https://github.com/yeager/rpm-repo).
The package manager installs the required Python dependencies.

On Debian or Ubuntu, run

```sh
sudo apt update
sudo apt install ordverk hunspell-sv
```

On Fedora 44, run

```sh
sudo dnf install --refresh ordverk hunspell-sv
```

You can also download the [release files](https://github.com/yeager/ordverk/releases/tag/v0.7.1).
Restart Ordverk after upgrading.

## Review a translation

1. Open a file with `ordverk sv.po`. The import window shows translation
   coverage and quality check progress separately.
2. Select **Granska fil** to check the current working copy. Filter strings
   by errors or warnings and inspect each suggestion in context.
3. Import [Swedish translation memories](https://github.com/yeager/swedish-tm)
   and [project glossaries](https://github.com/yeager/swedish-foss-terminology)
   to compare terminology and previous translations.

## Run from source

Install Python 3.11 or later with virtual environment support, PyGObject,
GTK 4.10 or later, libadwaita 1.4 or later, Git and GNU gettext.
Hunspell and Aspell provide optional spelling checks.

```sh
git clone https://github.com/yeager/ordverk.git
cd ordverk
./scripts/install.sh
./run.sh
```

The installer creates a local virtual environment and installs pinned
revisions of l10n-lint and svlang. Use `./scripts/install.sh --desktop`
to add an application menu entry.

See the [changelog](docs/ANDRINGAR.md), [API documentation](docs/API.md),
[license](LICENSE) and [third-party notices](THIRD_PARTY.md).
