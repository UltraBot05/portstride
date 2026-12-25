# M2 acceptance review

**Not accepted yet.** The code, tests, benchmark and independent review are done. Tests on disk images and an external drive need the owner's approval.

Reviewed on 2026-12-25 against the [plan](m2-plan.md).

## Gate

| Requirement | State | Evidence |
| --- | --- | --- |
| Every hash matches; no temporary files after failure or cancellation | VERIFIED on the internal drive | Every benchmark copy matched. Tests stop 8 workers with a signal, fail one file among many and crash a worker, then check every file |
| Tiny files and source tree at least 2 times as fast as M1 | VERIFIED | 11.1 and 12.4 times |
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
| A disk image might report itself as solid-state | Open. It affects speed only |

The fixes have tests that failed first. They were not independently reviewed again.

## Guards broken on purpose

Seventeen guards were removed one at a time, among them the flushes, the stop signal, the worker and group limits and the free-space wait. Tests caught sixteen. The other is a second look for an existing name just before the rename. The rename refuses to overwrite by itself, so that check only gives a clearer message.

## Not tested

- M2 on exFAT, FAT32 or a separate APFS volume. exFAT matters most, because empty files there can share an inode number.
- Any physical external drive, hard disk or network volume. Whether several workers help an external solid-state drive is unknown.
- Whether a volume on several drives is recognized as such.
- Power loss, and unplugging during a copy.
- Apple's documentation does not name exFAT among the formats that support a full flush. The owner accepted this with the plan.
