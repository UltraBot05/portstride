# Portstride

Portstride copies files and folders on macOS. It looks for problems before it writes anything, checks every file after copying it, and never replaces a file that already exists. If it could not copy something, it tells you what.

The project is at an early stage. Today it is a command-line tool written in Rust. A native Mac app is planned, followed by one for Windows.

> [!WARNING]
> Portstride has only been tested on disk images, not on physical external drives. It copies file contents but not dates, permissions, Finder tags or other metadata. Keep your originals.

## What a copy looks like

```console
$ portstride copy Photos --destination Backup --accept-metadata-loss
Copying 3 files, 4200003 bytes, to "/Users/you/Backup". Do not change the source or destination until it finishes.
Not copied (symbolic link): "Photos/link"
3 files copied and verified.
Items already copied remain in the destination.
The copy is incomplete. Portstride did not change the source.
```

Portstride does not copy symbolic links yet, so it names the link and exits with code 3 instead of reporting success. Running the same command again changes nothing:

```console
$ portstride copy Photos --destination Backup --accept-metadata-loss
"Photos": this name already exists in the destination; rename one or choose another folder
Nothing was copied.
```

## Get started

You need macOS and [Rust](https://rustup.rs) 1.88 or later. There are no downloads yet, so build it from source:

```sh
git clone https://github.com/UltraBot05/portstride.git
cd portstride
cargo build --release --locked
```

The program is then at `target/release/portstride`.

### Check before copying

```sh
target/release/portstride inspect /path/to/source --destination /path/to/folder
```

`inspect` only reads. It counts what you selected and reports known problems, such as a file too large for a FAT32 drive or a name that is already taken. Add `--json` for a machine-readable report. A clean report does not guarantee that a later copy will succeed. The [inspect reference](docs/inspect.md) covers the exit codes and report format.

### Copy

```sh
target/release/portstride copy /path/to/folder --destination /path/to/folder --accept-metadata-loss
```

You must pass `--accept-metadata-loss`, because Portstride does not preserve metadata yet. That includes the mark macOS uses to warn you about downloaded files. Press Ctrl-C to stop a copy. Read the [copy reference](docs/copy.md) before you use it on files you care about.

## How it copies a file

1. It checks the whole selection for name conflicts, size limits, free space and unsafe destination folders. Any problem stops the copy before the first write.
2. It writes the file under a temporary name and computes a SHA-256 hash of the source as it reads.
3. It reads the copy back through macOS and compares the hashes, then asks the drive to save the data permanently. Several small files can share that last step.
4. It renames the copy to its real name, using a system call that fails if the name is already taken.

exFAT and FAT32 do not support that last call, so Portstride uses a [slightly weaker method](docs/m1-executor-contract.md#reserved-commit) there. A crash at that moment can leave an empty file under the real name. The read-back can come from memory, so it catches copying errors but may miss a fault in the drive itself.

These checks take time. To make up for it, small files share one flush, and several files are copied at once between local solid-state drives. On the development Mac's internal drive, 5,000 tiny files take about 2.4 seconds, down from 26. On one external exFAT drive, a mixed folder copies about 3 times as fast as before, but tiny files only 1.6 times. A single file is no faster than before. The [benchmark](docs/m2-benchmark.md) has the details.

## What has been tested

| Filesystem | Copy engine | `copy` command |
| --- | --- | --- |
| APFS, case-insensitive | Passed | Passed |
| APFS, case-sensitive | Passed | Not run |
| exFAT | Passed | Passed |
| FAT32 | Passed, including refusal of a file over 4 GiB | Passed, including refusal of a file over 4 GiB |

All of these ran on disposable disk images. One external solid-state drive, a Samsung T7 with exFAT, also passed. Other drives, unplugging a drive during a copy, power loss, network drives and NTFS are untested. The [validation record](docs/m1-3-validation-plan.md) has the details.

## Roadmap

| Milestone | State |
| --- | --- |
| M0: read-only checks and test tools | [Open](docs/m0-acceptance-review.md). The checks work. Speed comparisons with Finder, ditto, rsync and rclone wait until the Mac app is near its beta. |
| M1: safe copying, one file at a time | [Accepted](docs/m1-acceptance-review.md) on 2026-12-23 |
| M2: several files at once, tuned to the drive | Built and measured. [Disk tests remain](docs/m2-acceptance-review.md). |
| M3: pause, resume, retry, conflict choices and metadata | Planned |
| M4 to M6: native Mac app, from alpha to stable | Planned |
| M7 and M8: native Windows app | Planned |

The [full roadmap](adaptive-transfer-spec/docs/08_ROADMAP.md) lists what each milestone must prove before it counts as done.

## Development

| Path | Contents |
| --- | --- |
| `engine/` | Portable inspection rules and report format |
| `platform-macos/` | macOS filesystem checks and the copy engine |
| `cli/` | The `portstride` command and a tool for timing scans |
| `tools/` | Python scripts that test copies on disposable disk images |
| `docs/` | References, design contracts and test evidence |
| `adaptive-transfer-spec/` | The original product specification |

Run these checks before you propose a change:

```sh
cargo fmt --all -- --check
cargo clippy --workspace --all-targets --locked -- -D warnings
cargo test --workspace --locked
python3 -m unittest discover -s tools -p 'test_m13*.py'
```

The Python tests simulate the disk utilities and never create a disk image. [AGENTS.md](AGENTS.md) has the engineering and safety rules. The [decision log](docs/decisions.md) explains why the project works the way it does, including the ideas it rejected and the bugs found along the way.

To report a security problem, follow [SECURITY.md](SECURITY.md).

## License

Copyright (C) 2026 UltraBot05

Portstride is free software under the [GNU General Public License, version 3 only](LICENSE). You may use, study, share and change it. If you distribute it or a modified version, you must keep the copyright notices, mark your changes, and offer the complete source under the same license.

It comes with no warranty, to the extent the law allows.
