# Security

Portstride is at an early stage and has no supported release.

## Reporting a problem

Use **Report a vulnerability** under the repository's Security tab if it is available. If it is not, open an issue that says you have a security report, without the details. Do not include private paths or files.

## What the copy command defends against

- File names and folder contents chosen by someone else, including links, special files and control characters.
- Files or folders that are replaced or changed during a copy, as far as the checks can observe.
- Other users of the Mac, as far as permission bits show.

## What it trusts

- You, your other programs, and the administrator.
- macOS, the filesystem driver and the drive.
- The destination folder and the folders above it. Permission bits are checked. An access control list (ACL) that lets others change the destination folder is not.

## What it does not cover

- Programs running as you that change the source or destination during a copy. A source written through memory mapping, such as an open database or virtual machine disk, can produce a mixed copy that is reported as verified.
- Power loss, network drives, and faults that the drive hides.

The details are in the [copy contract](docs/m1-executor-contract.md#threat-model-and-limits) and the [security review](docs/m1-security-review.md).
