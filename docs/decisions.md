# Decision log

Why Portstride is built the way it is: what was chosen, what was rejected, and what each rule, number, function and command is for. It covers M0 and M1 up to 2026-12-23.

**Keeping it current:** every change that makes or reverses a decision updates this file in the same commit. Add new entries, and mark old ones as replaced instead of deleting them. Record the reason and the evidence. If a number was chosen and not measured, say so.

**Contents:** [Summary](#summary) · [Numbers](#numbers) · [Product](#product-and-architecture) · [M0](#m0-looking-without-touching) · [M1 copy](#m1-copying-one-file-safely) · [exFAT and FAT32](#exfat-and-fat32) · [Folders](#m1-copying-folders) · [Command](#the-copy-command) · [Testing](#testing-and-evidence) · [Rejected](#things-we-said-no-to) · [Mistakes](#bugs-and-wrong-assumptions) · [Open](#open-decisions) · [Interview](#interview-questions) · [History](#history)

## Summary

Portstride is a macOS file copier with a Rust engine. It checks a copy before starting, copies each file to a temporary name, reads it back to compare the bytes, and only then gives the file its real name.

The central rule: **a file under its real name must be complete and verified, and an existing file is never replaced.** exFAT and FAT32 have one narrow, documented exception ([D-050](#exfat-and-fat32)). Speed comes later, in M2, and must be measured without weakening that rule.

| Milestone | What it adds | State |
| --- | --- | --- |
| M0 | `inspect`: read-only checks, plus test-data and scan-timing tools | Open: read-only checks accepted; copy timings wait until M4 ends or M5 starts |
| M1 | `copy`: safe, sequential, verified copying | [Accepted](m1-acceptance-review.md) on 2026-12-23 |
| M2 | Copying several files at once within one job, tuned to the drive | [Planned](m2-plan.md); awaiting approval |
| M3 | Journal, pause and resume, retry, conflict choices, metadata | Not started |
| M4–M6 | Native macOS app: alpha, beta, stable | Not started |
| M7–M8 | Native Windows app: alpha, stable | Not started |

## Numbers

| Value | Where | Why |
| --- | --- | --- |
| 4,294,967,295 bytes | Largest file on FAT32 | FAT32 stores file size in 32 bits, so the limit is 2³² − 1. macOS reports FAT12, FAT16 and FAT32 all as `msdos`, so this is treated as an upper bound. |
| 1 MiB | Copy buffer | Keeps memory use fixed whatever the file size. Chosen, not tuned. |
| SHA-256 (32 bytes) | Verification | Well studied, and an accidental match is not a practical concern. A faster non-cryptographic hash has not been evaluated. |
| 32 hex characters | Temporary name, `.portstride-<random>` | 128 random bits, so names do not collide or get guessed. |
| 0600 and 0700 | Modes of new files and folders | Private to the user. Copying can never make a private file public. |
| `mode & 0o022 == 0` | Destination rule | Refuses folders that a group or others can write to, because they could swap files during a copy. |
| 255 | Longest name, in UTF-16 units | Measured in UTF-16 units because a 300-byte Japanese name was accepted by APFS but wrongly refused by a byte limit. |
| 100,000 items, 64 levels, 2,000,000 path parts | One selection in `copy` | Bounds memory and open folders. Every item keeps its whole path, so the item limit alone was too loose. Chosen, not tuned. |
| 256 MiB | Memory budget for names in `inspect` | A hostile folder used over 4 GB before. The replayed attack stopped at 149 MB. |
| 10,000 items | Earlier test-only planner | The first, stricter bound. Still used by the engine tests. |
| 256 levels | `inspect` folder depth | Stops runaway or cyclic trees. |
| 100 ms | Progress refresh | Avoids spending time redrawing the terminal. |
| 6 GiB | Test disk image | Larger than 4 GiB, so a file over the FAT32 limit is refused for its size and not for lack of space. |
| 8 GiB + 64 MiB | Free space kept on the Mac during disk tests | Prevents a test from filling the owner's drive. |
| 64 MiB | Ordinary test data per disk image | Keeps tests short and bounded. |
| 0, 1, 2, 3 | `copy` exit codes | Done; refused before writing; bad command; incomplete. |

## Product and architecture

D-001 to D-009 come from the [specification](../adaptive-transfer-spec/docs/11_SOURCES_AND_OPEN_DECISIONS.md).

| ID | Decision | Why | Not chosen |
| --- | --- | --- | --- |
| D-001 | macOS first, Windows second | The owner uses an Apple silicon Mac | Both at once |
| D-002 | One shared Rust engine | The goal is to write copying, checking and scheduling rules once. Today only inspection is shared; planning and copying live in `platform-macos`. Rust prevents most memory errors without a garbage collector | Separate Swift and C# engines |
| D-003 | Native interfaces: SwiftUI/AppKit, later WinUI 3 | Finder and Explorer integration needs native code | A cross-platform web interface |
| D-004 | Test APFS, NTFS, exFAT and FAT32 | These are what people's drives use | Rejecting other filesystems outright; they get cautious fallbacks |
| D-005 | Parallel files inside one job come before job queues | One large folder is the real use case | Running several jobs at once and calling it parallel |
| D-006 | Explain problems and suggest fixes | "Operation failed" does not help | Raw system errors only |
| D-007 | Never format a drive automatically | It destroys data | A "convert drive" button |
| D-008 | Use supported Finder and Explorer actions | Replacing paste is fragile and surprising | Taking over Cmd+V |
| D-009 | Tests must pass before any source file is deleted | A bad move loses the only copy | Shipping move early |
| D-010 | Three crates: `engine`, `platform-macos`, `cli` | Portable rules stay apart from system calls, so Windows can add its own adapter | One crate |
| D-011 | Few dependencies: `rustix`, `libc`, `sha2`, `getrandom`, `serde`, `serde_json` | Less to audit. Argument parsing and signal handling are small enough to write by hand | An argument parser, a signal library, an async runtime |
| D-012 | No async runtime | One file at a time needs none. M2 may only need a small thread pool | Tokio from the start |
| D-013 | Unknown is a value, not a guess | `Option` and `uncertainty` fields say "could not tell". A guess of "supported" could lose data | Assuming abilities from the filesystem's name |
| D-014 | The name is Portstride | Chosen by the owner; replaces provisional names in the specification | — |
| D-092 | License: GPL-3.0, version 3 only | The owner does not plan to sell it and does not want closed-source forks. Anyone who distributes a changed version must share its source and keep the copyright notices. It does not ban selling or reuse in a portfolio | Apache-2.0 and MIT allow closed forks. PolyForm Noncommercial bans commercial use but does not require shared source. No license would stop people from using the app |

## M0: looking without touching

`portstride inspect <sources> --destination <folder> [--json]`

M0 proves the program can understand a copy before it is allowed to write anything.

| ID | Decision | Why |
| --- | --- | --- |
| D-020 | `inspect` is strictly read-only and always reports `transfer_readiness: not_assessed` | A report describes a moment that has passed. It must never act as permission to copy, so `copy` checks everything again. |
| D-021 | JSON output has a version, now v3 | Programs reading it can detect a change in meaning. |
| D-022 | Paths are hidden unless `--show-paths` is given | Reports get pasted into bug trackers, and paths reveal private information. |
| D-023 | Problems are blockers, warnings or information | Only certain problems block. A name that Windows dislikes is a warning because macOS may accept it. |
| D-024 | Every remedy carries a risk label | Reformatting is marked as destructive and is never offered as a "conversion". |
| D-025 | An incomplete scan is not success; it exits 3 | A folder that could not be read might hold the problem. |
| D-026 | Measure scan speed, but postpone copy timings | There was no copier to compare. Scanning about 1,000 entries took about 3 ms on the test Mac. |
| D-027 | Keep M0 open until the end of M4 or start of M5 | The owner prefers to compare against Finder, `ditto`, `rsync` and `rclone` once the Mac app is near release, then improve. Closing now by waiving Finder and `rclone` was proposed and rejected. M2 is still measured against Portstride's own sequential baseline. |

### Main functions

| Function | Job |
| --- | --- |
| `probe` (`platform-macos/src/lib.rs`) | Asks the mounted volume for its type, free space, read-only state, case sensitivity and known file-size limit. It works on an opened folder and records the folder's identity, so facts cannot be attached to the wrong one. |
| `inspect_with_paths` (`engine/src/lib.rs`) | Walks the sources and builds the report. |
| `walk` (`engine/src/lib.rs`) | Opens each child relative to its already opened parent, without following links. A swapped folder cannot redirect the scan. |
| `file_size_issue_with_kind` (`engine/src/lib.rs`) | Compares a file's size with the limit and states whether the limit is exact or an upper bound. |

## M1: copying one file safely

`copy_with_hook` in `platform-macos/src/copy_transaction.rs` performs one file as a transaction.

| Step | What happens | Protects against |
| ---: | --- | --- |
| 1 | Check the metadata agreement, cancellation, and that the destination is still the same trusted folder | Copying without consent or into a swapped folder |
| 2 | Look at the source without following links; open it; compare it with the plan | Links, devices, and files replaced since planning |
| 3 | Probe the destination again; check free space and the size limit | Running out of space halfway; the FAT32 limit |
| 4 | Create `.portstride-<random>` exclusively, private to the user | Partial files under the real name |
| 5 | Copy in 1 MiB pieces, hashing the bytes as they are read | Unbounded memory |
| 6 | Flush the temporary file with `sync_all`, which is `F_FULLFSYNC` on macOS | Errors that only appear when data is flushed |
| 7 | Read the temporary file back and hash it again | Bytes damaged or lost before they reach the system's file cache; faults on the drive may be missed |
| 8 | Check that the source, destination and temporary file have not changed | Edits and swaps during the copy |
| 9 | Rename to the real name, only if that name is free | Overwriting |
| 10 | On failure, remove the temporary file only if it is provably ours | Deleting someone else's file |

| ID | Decision | Why | Not chosen, and why |
| --- | --- | --- | --- |
| D-030 | Write to a temporary name, then rename | A crash never leaves a half-written file under the real name | Writing directly to the final name |
| D-031 | Keep the temporary file in the destination folder | A rename works only within one volume | `/tmp`, which would need a second copy |
| D-032 | Commit with `renameatx_np` and `RENAME_EXCL` | The system checks "is it free?" and renames in one step | Checking first, then renaming. Another program can create the file in between. |
| D-033 | Refuse if the name exists | Replacing needs a policy, planned for M3 | Overwriting or renaming automatically |
| D-034 | Read back and compare SHA-256 | Catches errors in copying. macOS may answer the read from memory, so it does not prove what the drive holds | Comparing only size and date |
| D-035 | Flush with Rust's `sync_all`, and promise nothing about power loss | On macOS it calls `F_FULLFSYNC`, which asks the drive to empty its own cache. Plain `fsync` does not. The folder entry is not flushed separately, and no power-loss test exists | Claiming power-loss safety; plain `fsync`, which is much faster but weaker |
| D-036 | Copy file contents only, with explicit consent | Metadata support differs by filesystem. Dropping it silently would be dishonest; doing it properly is M3 | Preserving some metadata and staying quiet about the rest |
| D-037 | Compare device, inode, size, link count, `mtime` and `ctime` before and after | Detects most changes to the source during a copy | Claiming a snapshot. A careful same-size edit can still escape. |
| D-038 | Refuse files with several hard links | Copying each one separately would lose the link and use more space | Copying them quietly as separate files |
| D-039 | Open files relative to held folder descriptors | Paths can be redirected between two calls; an open folder cannot | Rebuilding full paths each time |
| D-040 | Report an uncertain rename as `Unknown`; do not retry or delete | After an unclear error, the file may already be in place | Assuming failure and cleaning up |
| D-041 | Test failures through hooks at named steps | Failures at exact moments can be repeated | Hoping that timing exposes them |

## exFAT and FAT32

M1's hardest problem. A probe on real disk images found behavior that APFS does not have.

| Finding | Effect | Response |
| --- | --- | --- |
| Exclusive rename returns `ENOTSUP` | Every copy would fail | D-050 |
| A file's inode number changes when its first data is flushed | "Is this still our file?" checks would fail | D-051 |
| macOS writes `._name` beside files to hold metadata | Folder copies met unexpected files | D-052 |
| Modes always show 0700 | Permissions cannot be preserved | Covered by D-036 |
| Accents are listed in decomposed form | Exact text comparison sees two names | D-053 |

**D-050: reserved commit** (`commit_reserved`). When the volume itself reports `ENOTSUP`:

1. Stop if `._<name>` exists, because a rename could destroy it.
2. Create the real name as an empty file, exclusively. If it already exists, stop.
3. Check that the temporary file and the empty file are still ours.
4. Rename the temporary file over the empty one and confirm the result.

This is weaker in two ways. Another program writing to that empty file at the last moment could lose its data, and a crash at that point leaves an empty file. The owner accepted this so that USB-style drives work.

- **Not chosen:** refusing exFAT, which is too common; checking then renaming, which has a wider gap; selecting the method by filesystem name, which would be a guess.

**D-051:** compare the open file and its name at the same moment, instead of comparing with an inode number remembered earlier.

**D-052:** a `._` file is counted as accepted metadata loss only if its main file is beside it *and* its AppleDouble header is valid and accounts for the whole file. At first only the 4-byte marker `00 05 16 07` was checked, which could have hidden real data. Any other `._` file is listed and makes the copy incomplete, because it might be real data. This replaced an earlier rule under which every exFAT folder copy was reported as incomplete. It passed on exFAT with files that macOS created.

**D-053:** the filesystem decides whether two names are the same, through exclusive creation. Portstride does not rewrite names.

## M1: copying folders

| ID | Decision | Why |
| --- | --- | --- |
| D-060 | Plan the whole selection before writing | Name clashes, size limits and space problems appear before anything changes. |
| D-061 | Copy one file at a time | A correct baseline is needed before measuring parallel copying. |
| D-062 | Stop at the first failure; list the rest as not attempted | A failing drive should not be pushed further, and nothing may be skipped silently. |
| D-063 | Keep files that were already copied | They are verified. Deleting them would be a second risk. |
| D-064 | List links, special files and folder icons as not copied | Following a link could copy files the user never selected. |
| D-065 | Refuse a destination inside the source | It would copy into itself. Folder identities are compared, not path text. |
| D-066 | Refuse folders on another volume inside a selection | A mounted drive inside a folder may not be what the user meant to copy. |
| D-067 | Every item gets exactly one outcome | The report can be checked against the plan. |

Main pieces: `plan_selection` (`job_plan.rs`) builds the plan. `Job::run` (`copy_orchestrator.rs`) rechecks both folders and performs each item. `prepare` and `Prepared::run` (`copy.rs`) are the only public way in.

## The copy command

`portstride copy <sources> --destination <folder> --accept-metadata-loss`

| ID | Decision | Why |
| --- | --- | --- |
| D-070 | Require `--accept-metadata-loss` | Losing dates and permissions must be a choice. |
| D-071 | Refuse shared destination folders | Other users could swap files during the copy. Some USB drives may be refused because of this; not yet checked. |
| D-072 | Exit 3 for incomplete copies | Scripts can tell "refused, nothing changed" from "partly done". |
| D-073 | Turn Ctrl-C, termination and hang-up into a flag | The copy stops at a safe point and removes its temporary file. The handler only sets an atomic value, because little else is safe in a signal handler. |
| D-074 | Respect signals that were already ignored | Otherwise `nohup` would not work. |
| D-075 | Ignore errors when printing | A closed terminal used to crash the copy and leave a temporary file. |
| D-076 | Reopen folders for each selection | Keeping them all open failed at about 85 selections with a 256-file limit. |
| D-077 | Escape names when printing | A file name can contain control characters that alter the terminal. |
| D-078 | On non-APFS drives, refuse names Windows cannot use | Those drives usually move between systems. |
| D-088 | Remove inherited access rules (ACLs) from new files and folders | They add access on top of the mode, so mode 0600 alone did not keep a copy private. |
| D-089 | Stop reading at the planned size | A growing file could otherwise fill the drive. |
| D-090 | State that the downloaded-file mark is lost | It is a safety feature, so "extended attributes" was too vague. Preserving it is still open. |
| D-091 | Print the real destination, unknown free space and use of the weaker commit | The user should know what was checked and what was not. |
| D-079 | No JSON output yet | Its format should follow the needs of the app and of M2. |

## Testing and evidence

| ID | Decision | Why |
| --- | --- | --- |
| D-080 | Use disposable disk images, never real drives | A bug cannot reach personal data. |
| D-081 | One owner approval per disk run | Replaced separate approvals for each step. It is quicker and still limits each run to one image. |
| D-082 | Stop and keep everything on failure; no automatic retry | A retry could destroy the evidence. |
| D-083 | Pin the program's SHA-256 and the Git revision | Results belong to exactly the code that was reviewed. |
| D-084 | A separate script checks the copies | The copier should not be the only judge of its own work. |
| D-085 | Probe a filesystem before running full tests | The exFAT problems were found cheaply this way. |
| D-086 | Break guards on purpose | If removing a safety check fails no test, the check is untested. This also exposed a duplicate check. |
| D-087 | Write a failing test before a fix | It shows that the test can detect the problem. |

**Results:** separate hashing matched 643 file pairs on each of case-sensitive APFS, exFAT and FAT32, and 206 on case-insensitive APFS. See the [validation plan](m1-3-validation-plan.md) and the [M1 review](m1-acceptance-review.md).

**Speed today** (release build, Apple M4 Pro, internal drive):

| Work | Portstride | `cp -XR` |
| --- | ---: | ---: |
| 1,000 files of 4 KiB | 5.019 s | 0.112 s |
| 200 mixed files, 151 MB | 1.501 s | 0.055 s |
| One 1 GiB file | 3.536 s | 0.209 s |

`cp` neither flushes nor verifies here, so this is context and not a fair race. Small files cost about 5 ms each. In a separate test of 4 KiB files, `F_FULLFSYNC` took about 3.5 ms and plain `fsync` 0.02 to 0.04 ms (medians of 200 files, on 2026-12-23; the script was not kept). A reviewer measured 4.0 to 4.4 ms and 0.15 ms including creation and deletion. So the flush is probably most of that cost. The copier itself has not been profiled. That is the first task of M2.

## Things we said no to

| Rejected | Reason |
| --- | --- |
| Overwriting by default | Loses data without asking |
| Deleting sources, or "move" | Needs its own verification rule, tests and approval |
| Formatting or converting drives | Destroys data |
| Splitting files over 4 GiB automatically | The parts are useless until rejoined |
| Copying several files at once in M1 | Correctness first, then measured speed |
| Several writers on one large file | No evidence that it helps |
| Claiming to be faster than Finder | Never measured |
| Claiming power-loss safety | Never tested, and depends on the drive |
| Administrator rights or Full Disk Access | Not needed to copy files the user can already read |
| Uploading any usage data | Privacy |
| A custom filesystem driver | Outside the product's purpose |

## Bugs and wrong assumptions

| What went wrong | How it was found | Lesson |
| --- | --- | --- |
| Inode numbers were assumed to be stable | exFAT probe | Test assumptions on the real filesystem. |
| Closing the terminal crashed the copy | Independent review | Printing can fail too. |
| Many selections ran out of open files | Independent review | Test with low limits. |
| One custom folder icon refused a whole folder | Independent review | Real folders are messier than test folders. |
| The Ctrl-C test failed in the background | A test run in a different shell setup | The test was wrong: background jobs ignore Ctrl-C. |
| The command was committed while that test was failing | Checking the output afterwards | Commit only after reading the results. |
| The first exFAT command run stopped on `Résumé.txt` | The checking script | The script compared accents exactly. The copy was correct. |
| Copies inherited access for other users | Security review | A file's mode is not its only permission. |
| "100,000 items" did not bound memory | Security review | Limit what grows, not a stand-in for it. |
| The design notes said `fsync`; the program uses `F_FULLFSYNC` | Checking this log against the compiled program | Know what a library call does on each platform. This one also explains most of the small-file cost. |
| Normal disk detach always failed after one test batch | Simulating the whole sequence | Tests that replace every connection hide faults in the connections. |

## Open decisions

- How strict verification must be before a move may delete the source.
- Rust-to-Swift connection: C interface or separate process.
- Oldest supported macOS version, signing, and App Store or direct download.
- Default number of parallel files in M2. The specification suggests starting at 4 within a range of 1 to 16; this must be measured.
- **Before M2: the flush policy.** Whether every file needs `F_FULLFSYNC`, or several could share one. A reviewer measured, per 4 KiB file on the internal drive:

  | Workers | `F_FULLFSYNC` | `fsync` |
  | ---: | ---: | ---: |
  | 1 | 4.04–4.40 ms | 0.15 ms |
  | 4 | 3.64 ms | 0.05–0.06 ms |
  | 8 | 3.44–3.48 ms | 0.06 ms |
  | 16 | 2.84–3.07 ms | 0.07 ms |

  Full flushes barely run in parallel, so more workers alone would help small files little. A [prototype](m2-plan.md#what-the-measurements-say) on 2026-12-24 confirmed this. Sharing one full flush between files was fastest in most runs. **Proposed:** a shared flush. An ordering barrier (`F_BARRIERFSYNC`) was considered and not recommended, because it needs hardware support that Apple guarantees only for its own SSDs. Awaiting the owner's decision.
- Whether the read-back should bypass the system's file cache. The M2 plan proposes to leave this open.
- **Before M2:** what other workers do when one fails. Proposed: stop promptly and remove their temporary files. The [M2 plan](m2-plan.md) also proposes putting worker choice in `engine` and running the workers in `platform-macos`.
- Whether to preserve the downloaded-file mark before M3.
- Whether M0's "CLI job manifest" from the roadmap is met by the `inspect` JSON report or needs its own format.
- Whether to offer a faster, less strict verification level.
- Whether shared USB drive folders should be allowed with a warning.

## Interview questions

**What does it do that `cp` does not?**
It checks for problems first, avoids leaving a partial file under the real name, compares hashes after copying, refuses to overwrite, and reports every item it did not copy. It is currently much slower.

**Why not check whether the file exists and then rename?**
Another program can create the file between the two calls. This is a time-of-check to time-of-use race. An exclusive rename makes the check and the rename one operation.

**What if the filesystem has no exclusive rename?**
Reserve the name with an exclusively created empty file, confirm it is still ours, then rename over it. The remaining gap is small, documented and used only when the volume reports that it lacks the better method.

**Why hash the source while copying instead of in a separate pass?**
It saves one full read. The result describes the bytes that were actually copied, and later checks detect most changes to the source.

**Does the read-back prove the data is on the disk?**
Not by itself. The system may answer the read from its memory cache. Before that, `F_FULLFSYNC` asks the drive to write its cache to permanent storage. Together they are strong evidence, but surviving a power cut has not been tested.

**What happens if the process is killed?**
On APFS, only a `.portstride-…` file remains, and the copy can be repeated. A test does this. On exFAT and FAT32, a kill during the final step can also leave an empty file under the real name.

**Why is it slow with small files, and what is next?**
Each file has its own flush, read-back, checks and rename, and the flush alone takes about 3.5 ms on the test Mac. M2 will profile this and then copy several files at once with a fixed limit. A single large file will probably stay sequential.

**What was the hardest bug?**
On exFAT a file's inode number changed after its first data was flushed, so "is this still our file?" gave the wrong answer. The fix was to compare the open file with its name at the same moment.

**What is not proven?**
Physical drives, unplugging, power loss, a disk that fills up during a copy, network volumes and NTFS.

## History

| Date | Decision or change |
| --- | --- |
| 2026-11-20 | Read-only `inspect` and test-data tools |
| 2026-11-21 | M0 accepted with limits; copy timings deferred; single-file copy transaction |
| 2026-11-22 | Sequential folder copying, for test folders only |
| 2026-12-23 | One approval per test disk; exFAT and FAT32 supported through the reserved commit |
| 2026-12-23 | `copy` command, independent review, release speed baseline |
| 2026-12-23 | Command tested on exFAT and APFS images; M1 reviewed |
| 2026-12-23 | This log started |
| 2026-12-23 | M0 kept open until near the macOS beta; three security reviews requested before pushing M1 |
| 2026-12-23 | [Security reviews](m1-security-review.md) done: nothing critical or high; medium findings fixed or stated |
| 2026-12-23 | Fixed command passed on an exFAT image before publishing |
| 2026-12-23 | M1 accepted; GPL-3.0 chosen; README rewritten; first publication of M1 |
| 2026-12-24 | M2 plan proposed, based on a flush prototype |
