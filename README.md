# Portstride

Portstride is a file-transfer app in development for macOS, with Windows planned later. The goal is to check a copy before it starts, pick a suitable strategy for the files and drives involved, and verify the result without ever silently overwriting or skipping anything.

**It is at an early stage.** It has two commands: `inspect`, which is read-only, and `copy`, which is new, copies file contents only, and has not been tested on physical external drives. Keep your originals.

## Status

| Milestone | State |
| --- | --- |
| M0 Research and harness | [Open](docs/m0-acceptance-review.md): read-only checks accepted; timings against Finder, ditto, rsync and rclone wait until near the macOS beta |
| M1 Safe copy MVP | [Reviewed](docs/m1-acceptance-review.md); awaiting the owner's acceptance |
| M2 Adaptive file-level concurrency | Not started |
| M3 Reliability, journaling and metadata | Not started |
| M4 to M6 Native macOS app | Not started |
| M7 to M8 Native Windows app | Not started |

In M1, files and folders are copied one at a time. Each copy goes to a temporary file, is flushed, read back through macOS and checked with SHA-256, and is then renamed into place without replacing an existing file. Volumes such as exFAT need a [slightly weaker method](docs/m1-executor-contract.md#reserved-commit). Only file contents are copied; permissions, dates, extended attributes and ACLs are not preserved yet.

Results for the copy engine on real volumes, using disposable disk images:

| Filesystem | Copy tests |
| --- | --- |
| APFS, case-insensitive | Passed |
| APFS, case-sensitive | Passed |
| exFAT | [Passed](docs/m1-3-validation-plan.md#exfat-copy-results) |
| FAT32 | [Passed](docs/m1-3-validation-plan.md#fat32-copy-results), including refusal of a file over the 4 GiB limit |

No physical or removable drives have been tested.

## Try the inspector

You need macOS and a Rust toolchain with edition 2024 support (1.88 or later).

```sh
cargo run --locked -p portstride -- inspect /path/to/source --destination /path/to/directory
```

It reports what it found and any known problems, such as a file too large for a FAT32 drive or a name that already exists. Add `--json` for a machine-readable report. A clean result does not guarantee that a later copy will succeed. See [the inspect reference](docs/inspect.md) for exit codes, the report format and known limitations.

## Copy files

```sh
cargo run --release --locked -p portstride -- copy /path/to/folder --destination /path/to/directory --accept-metadata-loss
```

It checks for problems before writing, never overwrites an existing file, and lists anything it did not copy, except recognized macOS `._` metadata files, which it counts. It is much slower than `cp`, because it flushes and verifies every file. Read [the copy reference](docs/copy.md) before using it.

## Repository layout

| Path | Contents |
| --- | --- |
| `engine/` | Portable Rust inspection engine |
| `platform-macos/` | macOS filesystem probe and the copy engine |
| `cli/` | The `portstride` command and the scanner harness |
| `tools/` | Python scripts that run the real-volume tests on disposable images |
| `docs/` | Test evidence, design contracts and validation plans |
| `adaptive-transfer-spec/` | Original product and architecture specification |

## Development

```sh
cargo fmt --all -- --check
cargo clippy --workspace --all-targets --locked -- -D warnings
cargo test --workspace --locked
python3 -m unittest discover -s tools -p 'test_m13*.py'
```

The Python tests simulate the disk utilities and never create a disk image. Read [AGENTS.md](AGENTS.md) for the engineering and safety rules, and [the roadmap](adaptive-transfer-spec/docs/08_ROADMAP.md) for what comes next.

## License

No license has been selected yet, so publication does not grant permission to use, copy or modify this code.
