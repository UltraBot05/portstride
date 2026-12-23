# The copy command

```sh
portstride copy <file or folder>... --destination <folder> --accept-metadata-loss
```

`copy` puts each selected file or folder into the destination folder under its own name. It is new. It has been tested on [disposable APFS and exFAT disk images](m1-3-validation-plan.md#copy-command-results), but not on a physical external drive. On FAT32, only the copy engine beneath it has been tested. Keep your originals.

## What it does

1. **Checks first.** It lists everything selected and refuses, before writing anything, if a name already exists, a file or the total is too large, a name is unsuitable, or the destination is unsafe.
2. **Copies one file at a time.** Each file goes to a temporary `.portstride-…` file, is flushed, read back and compared using SHA-256, and only then given its final name.
3. **Stops at the first failure.** Files already copied stay. The rest are listed as not attempted.

It never overwrites, moves or deletes your files. Ctrl-C stops it and removes the unfinished temporary file. On volumes without exclusive rename, such as exFAT and FAT32, the final step is [slightly weaker](m1-executor-contract.md#reserved-commit).

## What is not copied

- **Metadata.** Dates, permissions, ACLs, extended attributes, Finder tags and resource forks are lost. New files are readable only by you. `--accept-metadata-loss` confirms that you accept this.
- **Some items inside a folder.** Symbolic links, files with several hard links, special files, `._` metadata files and custom folder icons are listed as not copied. The rest of the folder is copied, and the result is reported as incomplete.

## Exit codes

| Code | Meaning |
| ---: | --- |
| 0 | Everything selected was copied and verified |
| 1 | Refused; nothing was copied |
| 2 | Invalid command, or metadata loss not accepted |
| 3 | Incomplete; the output lists what was not copied |

## Limits

- The destination must belong to you and not be writable by other users, and neither may its parent folders. Permission bits are checked, ACLs are not. Volumes that ignore ownership report every file as yours, so the check means little there.
- Copying a folder from exFAT or FAT32 is usually reported as incomplete, because macOS keeps `._` metadata files there and they are not copied. Check the list: if it holds only `._` files, every ordinary file was copied.
- Some external drives may give their top folder group-write permission. Those would be refused. This has not been checked on real drives.
- Do not change the source or destination during a copy. Many changes are detected and stop it, but not all. Files added to a source folder after it was checked may go unnoticed.
- Names must be valid Unicode without control or text-direction characters. Destinations other than APFS also refuse names that Windows cannot use, such as `what?.txt`. One such name refuses the whole selection.
- Two selected names that differ only in how an accent is encoded are found at the second file, not in the first check. Nothing is overwritten.
- One selection can hold 100,000 items and 64 nested folders. Folders on another volume must be selected separately.
- A flush does not guarantee that data survives a power cut. An interrupted copy cannot be resumed.
- After an incomplete folder copy, a repeat is refused because the folder now exists. Remove the partial copy yourself or choose another destination.
- iCloud files that are not downloaded are untested.
