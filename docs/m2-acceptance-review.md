# M2 acceptance review

**Not accepted yet.** The code, tests, benchmark, independent review runs on exFAT and FAT32 images and one external drive are done. The owner has not accepted it yet.

Reviewed on 2026-12-25 against the [plan](m2-plan.md).

## Gate

| Requirement | State | Evidence |
| --- | --- | --- |
| Every hash matches; no temporary files after failure or cancellation | VERIFIED on the internal drive | Every benchmark copy matched. Tests stop 8 workers with a signal, fail one file among many and crash a worker, then check every file |
| Tiny files and source tree at least 2 times as fast as M1 | VERIFIED on the internal drive only | 11.1 and 12.4 times. On the external exFAT drive, tiny files were only 1.6 times as fast; the source tree was not run there |
| Automatic at least 1.2 times as fast as one worker, on two of three | VERIFIED | 1.6, 1.5 and 7.3 times |
| Automatic within 10% of the best fixed number | VERIFIED after a change | 5%, 0.3% and 0%. The first version failed on the mixed folder; see the [benchmark](m2-benchmark.md#where-m2-did-badly) |
| Single file at most 10% slower | VERIFIED | 0.4% slower, within noise |
| `--workers 1` passes every test | VERIFIED | All tests of the command also passed in a separate build with one worker as the default |

## Independent review

One reviewer read the change without running it. It found no path to data loss, overwriting or false success.

| Finding | Result |
| --- | --- |
| One flush was shared on network volumes, where nothing promises that it covers every file | Fixed. Each file has its own flush unless the drive is known to be local |
| Finished small files waited without a real name while a large file was copied | Fixed. After one second they are saved even if every worker is busy |
| A missing later selection stopped earlier files | Fixed |
| Progress still counted files that could not be saved | Fixed |
| No test noticed if a flush was removed | Fixed |
| Some tests depended on timing; one planned interruption test was missing | Fixed |
| A disk image might report itself as solid-state | Not on the exFAT test image, whose type was unknown, so it got one worker |

The fixes have tests that failed first. They were not independently reviewed again.

## Guards broken on purpose

Seventeen guards were removed one at a time, among them the flushes, the stop signal, the worker and group limits and the free-space wait. Tests caught sixteen. The other is a second look for an existing name just before the rename. The rename refuses to overwrite by itself, so that check only gives a clearer message.

## exFAT image

On 2026-12-26, with the owner's approval, `tools/m13_disk_run.py --command` ran once on a new disposable exFAT image. It used macOS 27.3, revision `32ecf89fe7413dbb57eb47c9962234d1e3649b12` and the program with SHA-256 `cb774b522db2b8d27c341e35224f080ef557300e9986428ed749088dff5954c2`.

| Check with 8 workers | Result |
| --- | --- |
| 210 files, 100 of them empty | All matched. Empty files can share an inode number on exFAT, and this caused no confusion |
| One unreadable file among 40 | 13 files were saved and matched. The rest were listed. No temporary or partial file remained |
| Interrupted with 24 files selected | Nothing was saved and nothing remained |

The five earlier command checks passed too, with automatic workers. The interruption came before any file was saved, so stopping during the final renames was not tested on exFAT. The later FAT32 run did test it, and exFAT uses the same final step. The image was detached and deleted, and all 42 archived records matched their digests.

## FAT32 image

On the same day, with separate approval, the checks ran once on a new disposable FAT32 image, at revision `0e26d6b38cb9683d26a0610c142c09f1e6cef9a9` with the same program. This was the first run of the `copy` command on FAT32.

- The three checks above gave the same results.
- A file of 4,294,967,296 bytes, one more than FAT32 can hold, was refused before anything was written. The volume had room for it.
- Interrupted just after the first of 64 files got its real name, the copy kept that file and removed the rest. No empty file stayed under a real name.
- The other five command checks passed.

The image was detached and deleted, and all 43 archived records matched their digests.

## External drive

On 2026-12-26 the owner allowed the use of one folder on a Samsung T7 formatted as exFAT. Only generated files were copied, and the test removed only what it had created. All 60 timed copies matched. The [results](m2-benchmark.md#external-drive) show gains for mixed and large files and a small one for tiny files.

The drive type was recognized as solid-state at 10 Gb/s. The connection did not drop during the test. The drive had dropped out on other ports of this Mac before, so unplugging and lost connections remain untested on purpose.

The rounds wrote about 20 GB. The owner had been told at most 15.

## Not tested

- M2 on a separate APFS volume.
- Other external drives, hard disks and network volumes.
- Whether a volume on several drives is recognized as such.
- Power loss, and unplugging during a copy.
- Apple's documentation does not name exFAT among the formats that support a full flush. The owner accepted this with the plan.
