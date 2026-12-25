# The copy command

```sh
portstride copy <file or folder>... --destination <folder> [--workers <1-16>] --accept-metadata-loss
```

`copy` puts each selected file or folder into the destination folder under its own name. It is new. It has been tested on disposable [APFS and exFAT](m1-3-validation-plan.md#copy-command-results) and [FAT32](m2-acceptance-review.md#fat32-image) disk images and on [one external drive](m2-acceptance-review.md#external-drive). Keep your originals.

## What it does

1. **Checks first.** It lists everything selected and refuses, before writing anything, if a name already exists, a file or the total is too large, a name is unsuitable, or the destination is unsafe.
2. **Copies several files at once, if both drives are local and solid-state.** Otherwise it copies one at a time. `--workers` sets the number yourself. Each file goes to a temporary `.portstride-…` file, is flushed, read back and compared using SHA-256. Up to 32 such files then share one full flush of the drive, and only after it do they get their final names. The read-back goes through macOS, which may answer from memory, so it does not prove what the drive itself holds.
3. **Stops at the first failure.** Files already copied stay. Files that were in progress are removed and listed as `Stopped`; nothing was wrong with them. The rest are listed as not attempted.

It never overwrites, moves or deletes your files. Ctrl-C stops it and removes the unfinished temporary files. On volumes without exclusive rename, such as exFAT and FAT32, the final step is [slightly weaker](m1-executor-contract.md#reserved-commit).

## What is not copied

- **Metadata.** Dates, permissions, ACLs, extended attributes, Finder tags and resource forks are lost. New files are readable only by you; access rules inherited from the destination folder are removed. `--accept-metadata-loss` confirms that you accept this.
- **The downloaded-file mark.** macOS marks downloads and warns you when you first open them. Copies lose this mark, so check downloads before you copy them.
- **Sparse files.** Empty regions are written out in full. A virtual machine disk can take far more space in the destination.
- **Some items inside a folder.** Symbolic links, files with several hard links, special files and custom folder icons are listed as not copied. The rest of the folder is copied, and the result is reported as incomplete.

- **Hidden `._` files.** macOS keeps metadata in these on volumes such as exFAT. One that sits beside its main file and is entirely valid metadata is counted, not listed, and does not make the copy incomplete, because you accepted metadata loss. Any other `._` file is listed as not copied.

## Exit codes

| Code | Meaning |
| ---: | --- |
| 0 | Everything selected was copied and verified, apart from accepted metadata |
| 1 | Refused; nothing was copied |
| 2 | Invalid command, or metadata loss not accepted |
| 3 | Incomplete; the output lists what was not copied |

## Limits

- The destination must belong to you and not be writable by other users, and neither may its parent folders. Permission bits are checked. An ACL that lets others change the destination folder is not detected. Volumes that ignore ownership report every file as yours, so the check means little there.
- Some external drives may give their top folder group-write permission. Those would be refused. This has not been checked on real drives.
- Do not change the source or destination during a copy. Many changes are detected and stop it, but not all. Do not copy open databases or running virtual machines. Files added to a source folder after it was checked may go unnoticed.
- Names must be valid Unicode without control or text-direction characters. Destinations other than APFS also refuse names that Windows cannot use, such as `what?.txt`. One such name refuses the whole selection.
- Two selected names that differ only in how an accent is encoded are found at the second file, not in the first check. Nothing is overwritten.
- One selection can hold 100,000 items and 64 nested folders. Very deep trees reach a lower limit, to keep memory use bounded. Folders on another volume must be selected separately.
- Each file is flushed to the drive, but a flush does not guarantee that data survives a power cut. An interrupted copy cannot be resumed. If Portstride is force-quit, `.portstride-…` temporary files stay in the destination folders, up to 64 plus one per worker. You can delete them. On exFAT and FAT32, a crash or unplugging at the last step can also leave an **empty file under the real name**. A repeat copy is then refused because the name exists, so check the size before assuming the file was copied.
- After an incomplete folder copy, a repeat is refused because the folder now exists. Remove the partial copy yourself or choose another destination.
- iCloud files that are not downloaded are untested.
