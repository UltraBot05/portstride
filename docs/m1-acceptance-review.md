# M1 acceptance review

Recommendation: **accept M1 with the limits below**. The [roadmap](../adaptive-transfer-spec/docs/08_ROADMAP.md) gate is met on disposable volumes. This is not a claim of readiness for general use, and no physical drive has been tested. Acceptance is the owner's decision, and does not start M2.

Reviewed on 2026-12-23 against the specifications, the [executor contract](m1-executor-contract.md) and the [M1.3 plan](m1-3-validation-plan.md).

## Roadmap gate

| Requirement | State | Evidence |
| --- | --- | --- |
| End-to-end hash-valid copies | VERIFIED | Every file is read back and compared by SHA-256 before it gets its name. Separate hashing matched 643 pairs per volume on case-sensitive APFS, exFAT and FAT32, and 206 on case-insensitive APFS. The [command](copy.md) also passed on exFAT and APFS images. |
| FAT32 4 GiB guard | VERIFIED for the engine, LIMITED for the command | The engine refused a file one byte over the limit on a real FAT32 volume before writing. The command uses the same detected limit and checks it earlier, but has only been tested with simulated limits. |
| No overwrite without policy | VERIFIED | The only policy is to refuse. Existing names stop the command before the first write. Exclusive rename or [reserved commit](m1-executor-contract.md#reserved-commit) guards against names that appear later. The reserved commit has a documented gap. |

## Scope

| Requirement | State | Evidence and limits |
| --- | --- | --- |
| Sequential copy | VERIFIED | Files are copied one at a time, and the first failure stops the rest. |
| Local scanner and preflight blockers | LIMITED | `inspect` gives structured findings and remedies. `copy` runs its own checks and prints plain text, not the structured issues or JSON. |
| Temporary staging | VERIFIED | A failed write, cancellation and forced kill each left no file under the final name. |
| Plain progress | VERIFIED | Files, bytes and percentage, shown in a terminal only. |
| Crash behavior | LIMITED | A process killed while writing left only a `.portstride-…` file, and repeating the copy worked. This was tested on APFS. On exFAT and FAT32, a kill during the last step can leave an empty file with the final name. |
| Full disk | LIMITED | Known shortage is refused first. A write refused by a system file-size limit was handled safely. A volume that really fills up mid-copy was not tested. |
| Metadata | LIMITED | None is preserved, and the user must accept that. Preservation is M3. |
| Release-build speed | LIMITED | A [baseline](m1-3-validation-plan.md#release-build-baseline) exists for the internal drive. No equivalent verified tool was compared. |

## Found and fixed in this review

- Refusals for size and space now suggest what to do, and warn that reformatting erases the drive.
- An existing name and two names differing only by case now have separate messages.
- A recognized `._` metadata file beside its main file no longer makes a copy incomplete. The number is printed. This is covered by the accepted metadata loss. An unrecognized `._` file is still listed and still makes the copy incomplete.
- Tests now cover a forced kill and a failed write through the real command. Both already behaved safely.

The change to `._` files was made after the exFAT command run and has been tested only on APFS, with a file made for the test. If macOS writes a different format on exFAT, such files are listed as before.

An independent reviewer examined the copy command before the disk runs. Three [security reviews](m1-security-review.md) followed on the same day. Their findings were fixed or recorded; the fixes were tested but not independently reviewed, and have not run on exFAT or FAT32.

## Known limits

- Physical drives, unplugging, power loss, network volumes and NTFS are untested. The command has not run on FAT32.
- A destination whose top folder is writable by a group or others is refused. Some physical drives may be set up this way.
- An ACL that lets others change the destination folder is not detected, and ownership means little on volumes that ignore it.
- Names that differ only in accent encoding are found during the copy, not before it.
- Resume, retry, conflict choices, journaling and moves belong to M3 or later.

## Before relying on it

Try one physical external drive with files that have another copy elsewhere. That is the largest gap between this evidence and real use.
