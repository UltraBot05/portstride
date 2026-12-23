# M1 security review

On 2026-12-23 the owner asked for three independent reviews before publishing M1. Each reviewer worked read-only on commit `85ed4a4` with its own area: scope and feasibility, code vulnerabilities, and attack prevention with every other exposed surface. None found a critical or high problem, a way to overwrite a file, or a false success outside the documented limits.

Severity is the reviewers' own. "Fixed" means changed and tested after the review; the fixes were not independently reviewed.

## Fixed

| Finding | Severity | Change |
| --- | --- | --- |
| Copies inherited access rules (ACLs) from the destination, so others could read or change them despite mode 0600 | Medium | Rules are removed from each new file and folder before any data is written. If that fails, so does the copy. |
| A source that kept growing was copied without limit | Medium | Copying stops at the planned size. |
| Long, deeply nested names used gigabytes of memory | Medium | `copy` refuses paths that cannot fit before storing them, and limits stored path parts. `inspect` has a memory budget and reports an incomplete scan. |
| Loss of the downloaded-file mark was not stated | Medium | Stated in the command's consent message and guide. The mark is still lost. |
| The read-back was described as proof of what the drive holds | Medium | Documents corrected; see [the decision log](decisions.md). |
| The guide omitted the empty file that a crash can leave on exFAT and FAT32 | Medium | Added. |
| Ctrl-C had no effect during the first check | Low | The check now stops. |
| Four matching bytes made a `._` file count as metadata | Low | The whole layout must be valid and account for the file's size. |
| A linked destination was followed without notice | Low | The real destination is printed before copying. |
| Some text-direction and line-separator characters were allowed in names | Low | Refused. |
| Free space on very large volumes was read through a 32-bit field | Low | Uses the 64-bit value. |
| `inspect` crashed when its output was closed | Low | Handled. |
| Unknown free space and the weaker exFAT commit were not reported | Low | Both are printed. |
| Release builds did not check arithmetic overflow | Low | Enabled. |
| The README named the wrong Rust version | Low | 1.88, declared in each crate. Not yet built with 1.88 itself. |
| Python cache files, disk images and some keys were not ignored by Git | Low | Ignored. |
| The disk runner did not notice unreviewed new source files | Low | It refuses to start. |

## Replayed after the fixes

- The deep folder with 20,000 long names: `copy` refused it at once using about 1 MB, down from about 1 GB. `inspect` stopped at 149 MB, down from more than 4 GB.
- A folder of 90,000 ordinary files was still inspected completely, in 0.26 s.
- A `._` file created by macOS itself was recognized.
- Seven guards were removed one at a time in a separate copy. A test failed each time.

## Not fixed

| Item | Why |
| --- | --- |
| The downloaded-file mark is not preserved | Belongs with metadata in M3. The owner may want it sooner. |
| An ACL that lets others change the destination folder is not detected | Documented. Needs careful rules, because macOS adds harmless ACLs of its own. |
| Between creating a file and removing its inherited rules there is a very short gap | The file is empty and has a random name, but a program that opened it then could keep reading it. |
| The read-back may be served from memory | To be decided with the flush policy before M2. |
| Release files contain local paths and are not signed | No release files are published. |
| The test harness is built beside the main program | It cannot change existing files. |
| The disk runner cannot prove which commit a program was built from | The digest and commit are both recorded, but separately. |
| No automated checks on GitHub, and no online check of dependencies for known problems | Both need the owner's approval. |
| No license | The owner's decision. |

## Limits

The reviews ran on APFS. **The fixed command has not run on exFAT or FAT32.** Removing inherited rules uses system calls that are new to this project, so that run should come before relying on it there.
