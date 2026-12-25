# M2 benchmark

Measured on 2026-12-25 with [`tools/bench_copy.py`](../tools/bench_copy.py), on one MacBook with an M4 Pro and 24 GB of memory, macOS 27.3. Source and destination were on the same internal solid-state drive, except in [External drive](#external-drive).

M1 is commit `ed3734c`. M2 is `b7d1dfc` for tiny files, the source tree and large files, and `988ae9e` for the mixed folder and the single file. The change between them affects only files averaging 256 KiB or more, and does not change how four files are copied.

Each figure is the median of five runs in random order, or nine for the single file. The source was read before each batch, so it was mostly in memory. That favors the copier and hides the speed of reading from a drive. Every copy was compared with its source by SHA-256, and all matched.

## Results

Seconds; lower is better. "Auto" is the default.

| Workload | M1 | 1 | 2 | 4 | 8 | 16 | Auto | M1 / auto |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 5,000 files, 0 to 8 KiB | 26.39 | 3.87 | 2.43 | 2.25 | 2.52 | 2.58 | 2.37 | 11.1 |
| 10,000 files in nested folders, 64 MiB | 54.98 | 6.50 | 4.43 | 4.46 | 4.73 | 5.08 | 4.44 | 12.4 |
| 872 mixed files, 1 GiB | 7.86 | 4.27 | 2.26 | 1.21 | 0.69 | 0.59 | 0.58 | 13.5 |
| 4 files of 512 MiB | 7.35 | 7.36 | | 1.97 | | | 1.97 | 3.7 |
| 1 file of 512 MiB | 1.83 | | | | | | 1.84 | 1.0 |

The planned large files were 1 GiB. They were halved to write less to the drive.

- **Most of the gain with small files comes from sharing flushes**, not from more workers. One worker is already 7 to 8 times as fast as M1.
- **More workers help larger files most**, because each one hashes on its own processor core.
- **A single file gains nothing**, as intended.

With the usual limit of 256 open files, automatic uses up to 8 workers and groups of 15. Tiny files took 2.43 s and the mixed folder 0.75 s.

## External drive

On 2026-12-26, with the owner's approval, from the internal drive to one Samsung T7, a portable solid-state drive formatted as exFAT and connected at 10 Gb/s. The program was built from `0e26d6b`. Seconds, medians of three runs. Every copy matched.

| Workload | M1 | 1 | 2 | 4 | 8 | 16 | Auto | M1 / auto |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 2,000 files, 0 to 8 KiB | 8.49 | 7.05 | 5.04 | 5.17 | 5.25 | 5.27 | 5.17 | 1.6 |
| 439 mixed files, 511 MiB | 5.22 | 4.21 | 2.28 | 1.54 | 1.53 | 1.56 | 1.57 | 3.3 |
| 4 files of 128 MiB | 2.56 | 2.53 | | 1.13 | | | 1.11 | 2.3 |
| 1 file of 512 MiB | 2.59 | | | | | | 2.59 | 1.0 |

**Tiny files gain far less here: 1.6 times, against 11 on the internal drive.** Even with one worker and shared flushes, each tiny file costs about 3.5 ms. [The cause](#why-tiny-files-gain-little-on-exfat) is exFAT itself.

Automatic was within 3% of the best fixed number each time. These runs are smaller than the internal ones, so compare ratios, not seconds.

### Why tiny files gain little on exFAT

Measured on 2026-12-26 on the same T7, with timers in a temporary copy of the program. 1,000 files of 0 to 8 KiB, 4 workers.

| Step, per file | exFAT on the T7 | APFS, internal |
| --- | ---: | ---: |
| Final step: checks and rename, one file at a time | 2.3 ms | 0.2 ms |
| Whole job | 2.4 ms | 0.4 ms |

- One thread does the final step, and on exFAT that step takes almost the whole job. Adding workers therefore changes little.
- Creating an empty file takes 0.66 ms on this drive, against 0.04 ms on the internal one. macOS marks each new file with the program that made it (`com.apple.provenance`). exFAT cannot store that mark, so macOS writes a second, `._` file for each one.
- The final step creates a file to reserve the name (0.7 to 0.8 ms), then renames over it (0.5 to 0.6 ms). Asking for the stronger rename first, which exFAT refuses, costs 0.1 to 0.2 ms.
- Doing the final step for 2, 4 or 8 files at once shortened the job by 12 to 22%, and more than 2 at once added almost nothing. The filesystem appears to handle these changes one after another.
- For scale, `cp -R` took 3.3 ms per file and `ditto` 2.7 ms on the same files and drive, two runs each. Neither checks its copies. This was a diagnostic, not the controlled comparison planned for M0.

The code was left as it is ([D-106](decisions.md)).

## Where M2 did badly

**The first automatic setting failed its target.** It always started with 4 workers and needed about a second to try more. The mixed folder took 1.44 s, against 0.75 s with 16 workers. No fixed number was good everywhere, so the best start was measured by file size:

| Average file | 2 | 4 | 8 | 16 |
| --- | ---: | ---: | ---: | ---: |
| 16 KiB | 1.27 | 1.18 | 1.31 | 1.37 |
| 64 KiB | 1.51 | 1.23 | 1.32 | 1.34 |
| 128 KiB | 1.87 | 1.27 | 1.32 | 1.35 |
| 256 KiB | 1.77 | 1.09 | 0.91 | 0.94 |
| 1 MiB | 1.17 | 0.64 | 0.35 | 0.31 |

Automatic now starts with 16 from an average of 256 KiB and with 4 below it. Since that rule was chosen after seeing results, it was checked on five sets of files it was not based on. It was between 15% faster and 7.5% slower than the best fixed number, in medians of three runs.

**A 2 GiB file gave unusable times.** Both versions took between 7 and 12 s. The cause is unknown. Nine runs with 512 MiB were steady, so those are reported.

**Batches differ.** M1 took 10.2 s for the mixed folder in one batch and 7.9 s in another. Compare figures only within a row.

## Files per flush

5,000 tiny files, automatic workers:

| Group | Median | Range |
| ---: | ---: | --- |
| 8 | 3.82 | 3.75–4.26 |
| 16 | 2.37 | 2.31–3.09 |
| 32 | 1.83 | 1.83–1.86 |
| 64 | 1.68 | 1.61–2.44 |

The limit stays at 32. Groups of 64 were 9% faster but varied more, and would leave twice as many finished files without a real name after a forced quit.
