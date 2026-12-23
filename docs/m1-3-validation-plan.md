# M1.3 real-volume validation plan

Status: the first case-insensitive APFS image was detached and its backing file removed after separate approvals. Its temporary raw manifest and removal records are no longer available. Six approved tests passed in two batches, and an independent read-only check compared 206 source and destination pairs by bytes and SHA-256. A bounded benchmark test also passed on the image. M0's volume observations are not copy evidence. The case-sensitive APFS run also passed on 2026-12-23; see [its results](#case-sensitive-apfs-results). exFAT passed the same day, after the copy engine gained a commit method for it; see [its results](#exfat-copy-results). FAT32 passed too; see [its results](#fat32-copy-results). All four planned filesystems have now passed on disposable images. A [release-build baseline](#release-build-baseline) and a [copy command](copy.md) followed on the same day. The command itself then passed on exFAT and APFS images; see [its results](#copy-command-results). The [M1 acceptance review](m1-acceptance-review.md) followed.

## Prerequisites and lifecycle

**Superseded for remaining filesystems:** on 2026-12-23 the owner chose one approval per disk; see [Single approval per disk](#single-approval-per-disk). The per-action approvals below describe the first image's run and still apply to anything outside that procedure.

Each lifecycle action requires separate explicit approval: image creation, filesystem formatting, attachment, fixture writes, detachment and removal. Image creation with a filesystem option performs creation and formatting together, so both approvals are required before that command. This plan is not permission to execute any action. Never target a physical disk, personal directory, unrelated image or historical incident fixture.

Use one fresh manifest-owned fixed-size image at a time. The existing M0 plan limits it to 6 GiB logical size, 64 MiB of ordinary fixture payload, and at least 8 GiB plus the fixture budget of host free space before creation. Monitor host usage and stop if it grows unexpectedly. Separate approval and limits are needed for any sparse source experiment. Do not create a dense multi-gigabyte file.

1. Establish a new private run directory under a trusted internal-volume parent. Check owner, permissions, ancestors and ACLs, and exclude concurrent modification. Create an exclusive private manifest recording the random run identifier and descriptor-derived directory and image identities. Do not publish the manifest or absolute paths.
2. After creation and formatting approvals, create a new image at an exclusive, previously absent path. Do not pass a device node to a formatter. Record the image's file identity and creation result. Stop on ambiguity.
3. After attachment approval, attach only the verified image with a mountpoint inside the run directory. Parse the attachment output and correlate the live attachment and device tree independently to the manifest-owned backing file and its current identity. Check the mounted filesystem, mount flags, expected case behavior or FAT subtype, and mountpoint. A device number or volume label alone is not identity. Stop if correlation is ambiguous.
4. After fixture-write approval, repeat the backing-file, attachment, mountpoint and filesystem checks immediately before writing. Hold and verify source and destination descriptors and their identities. Confirm the trusted-directory, ancestor, ACL and no-concurrent-writer assumptions. Record the test's actual destination and source identities and bounded allocation. Do not bypass a failed privacy or ownership check on FAT-family volumes.
5. Record results and inspect staging disposition without altering unknown artifacts. Repeat live identity checks before a separately approved detach. If the image is busy, its identity changed, or its device tree is ambiguous, stop and retain it. After normal detachment, independently confirm no live attachment references the image.
6. After separate removal approval, remove only the verified manifest-owned image and known run artifacts using an independently reviewed identity-checked procedure. Do not recursively remove unknown entries. If ownership or identity cannot be established, retain the artifacts for manual review.

The existing job fixture records attempts but has no complete identity-checked cleanup gate. Its retained contents are not eligible for automatic cleanup. A test's private TMPDIR does not prove image identity. The two batches below used a reviewed bridge connecting the live image lifecycle to the test fixture. Do not redirect the existing suite to a mount without an appropriate reviewed bridge. Separate invocations cannot make identity checks atomic.

## Evidence to collect

Use production-compiled authorization, transaction, planner and orchestrator code. Record each result as pass, fail, unsupported or skipped, with real-volume or simulated provenance, OS build, architecture, filesystem, case behavior, image and mount properties, expected and observed outcome, and redacted error details. Preserve full identity evidence privately. Record dependent cases as skipped when a prerequisite fails.

| Case | Required observation |
| --- | --- |
| Empty, binary and greater-than-1-MiB files | Compare source and destination bytes and independently calculate SHA-256. Record written, read-back and verified bytes, commit and staging disposition. |
| Nested and empty directories; multiple files | Compare the complete expected and actual trees. Record each job outcome and partial counts. |
| Existing destination | Confirm its original bytes and identity remain intact and no overwrite is reported. |
| Cancellation and partial job | Record committed, failed, cancelled and unattempted items. Check sources and pre-existing outputs remain unchanged. |
| Commit support | Record the actual no-replace syscall outcome. If unsupported, preserve the OS error and report unsupported commit; do not fall back to an overwriting rename. |
| Source and destination identity changes | Use safe deterministic fault injection where real replacement cannot be conducted under the trusted-directory model. Label simulated evidence and do not infer disconnect or power-loss behavior. |
| Names and case | Compare accepted ASCII subset and actual volume behavior. Report rejected names and collisions; never rename or normalize them silently. |
| FAT32 size guard | Exercise a limit with synthetic evidence or a separately approved bounded sparse source. Record whether capacity or file-size validation triggers first. A synthetic limit is not evidence of an actual FAT32 copy. |
| Metadata | Observe source and destination permissions, timestamps, extended attributes, ACLs, sparse allocation and directory metadata where the filesystem exposes them. Record unsupported and unknown observations. Bytes-only is the approved profile; no metadata preservation is promised. |

Repeat the matrix for case-insensitive APFS, case-sensitive APFS, FAT32 and exFAT. Verify actual filesystem properties rather than relying on labels. The current transaction exposes an OS error for unsupported rename rather than a structured `COMMIT_UNSUPPORTED` issue code; document the observed error accurately and do not claim that the proposed external issue schema exists.

## Benchmark protocol

Use bounded many-small-file, nested, mixed-size and sequential-file workloads, including empty entries. Keep the total fixture payload within the approved limit, including simultaneous source, destination and staging allocation. Use fresh destination names for each run and account for accumulated outputs. Record exact counts and logical bytes, OS and hardware, image format and backing storage, mount properties, warm-up, all raw elapsed times and median, minimum, maximum and variability. State whether timing includes planning, staging sync, readback verification and commit. Independently verify every destination and source after measurement. Record uncontrolled cache state and do not describe results as cold-cache measurements.

Compare a system copy tool only with equivalent workload, conflict, metadata and integrity semantics. Otherwise label the result contextual and explain the differences. Do not report concurrency gains from this sequential implementation.

A host-only benchmark test passed once. Reproducible raw measurements were not retained. It is not an M1.3 image timing result and does not satisfy this benchmark protocol.

## Acceptance

Keep M1.3 open until the real-volume matrix, integrity and source-preservation checks, benchmark records, independent review, and required workspace verification are complete. Report failures, skips, retained artifacts and cleanup status. Recommend a separate M1 acceptance review after M1.3 passes; do not start M2 automatically.

## Creation-only preparation

At creation preparation time, the draft helper in `tools/m13_image_create.py` had not yet been independently reviewed. Before use, it must create an unpredictable mode-0700 run directory exclusively beneath a verified trusted parent, hold its directory descriptor and create a mode-0600 manifest exclusively. The manifest must record the parent, root and manifest device and inode identities before starting the image command. The helper must reject an existing image path, check available host space, invoke the image utility with an argument array and no overwrite or attach option, and record exit status and the image's no-follow identity and allocation after the command. A failed command or an unverifiable result leaves the entire run untouched for manual review. The helper must never detach or remove an image.

The local `hdiutil create -help` lists `UDIF` and `APFS` and an explicit `-attach` option. It does not establish whether APFS initialization uses a transient internal attachment. That question needs resolution against the scope of the owner's approval before invoking the utility. An image creation result alone does not prove the case behavior or the identity of any later mounted volume. Revalidate those after separately approved attachment.

## First image creation evidence

The approved creation command returned exit status 0 for a new image initialized with the APFS option. The private manifest records 6,442,450,944 bytes of file length and the same number of allocated bytes, with descriptor-derived identities for the parent, run directory, manifest and image. These records are private and are not published. Creation does not establish the actual filesystem case behavior, live attachment identity, copy support or cleanup eligibility. The image remains retained.

At this creation-only stage, the draft plist correlation helper in `tools/m13_attachment_evidence.py` had only been used with synthetic attachment records. It is not an attachment procedure and does not itself establish backing-file identity, mounted filesystem properties, source or destination trust, or permission to write or detach. The actual APFS plist schema and device-tree correlation still required validation. The attach-only helper in `tools/m13_attach.py` had not yet been executed and required independent review and separate attachment approval. Attachment followed later as recorded below; it did not grant permission to write or detach.

## First mounted image observations and fixture bridge

After separate attachment approval, the image was attached. A read-only `hdiutil info` observation found one attachment whose backing path matched the manifest-owned image. Its live entity list included the mounted APFS volume. A fresh no-follow image stat matched the manifest's file identity and recorded size. The mount listing identified APFS with local, nodev, nosuid, journaled, noowners and nobrowse flags. A descriptor-based `_PC_CASE_SENSITIVE` query returned 0. These observations are point-in-time evidence under the trusted-directory and no-concurrent-writer assumptions. `diskutil info` could not contact the DiskManagement framework, so volume UUID and its independent properties remain unverified. At that observation, no transfer or fixture write had yet been performed on the image.

The existing Rust tests select their temporary parent through `TMPDIR`; they do not validate the image backing or attachment. A safe bridge must first revalidate the private manifest, the backing file identity, live attachment and mount identity, filesystem and trust assumptions. It must then, after separate fixture-write approval, exclusively create and hold a mode-0700 temporary parent on the verified mount and revalidate its identity. The bridge must run only individually reviewed exact test names from an already built test binary, with `TMPDIR` set to that parent and one test thread. Building with `TMPDIR` on the image could create unrelated build temporaries and is outside this bounded test plan. The bridge must capture each test's output, exit status and fixture ledger, and check source and destination evidence independently. A test that cleans a fixture is excluded until its removal is separately authorized. Unexpected mount, image, directory or manifest identities stop the run; no automatic retry, detach or cleanup follows.

At this preparation stage the draft bridge in `tools/m13_fixture_bridge.py` had not been independently reviewed or run. Do not run existing tests against the mount merely by setting `TMPDIR`. Its selected tests do not invoke fixture cleanup, but a failed transaction can remove its own identified staging file; the approval must cover that behavior. In particular, a test's own hash comparison is evidence of its selected file, not a complete independent source-tree or metadata audit. Whole-matrix coverage and benchmark results remain open.

## Initial copy results and proposed next batch

Two separately approved tests completed successfully on the first mounted APFS image. The single-file test copied an empty file and a binary file larger than the 1 MiB buffer, checked the transaction's verified counts and digest, and compared source and output bytes. The tree test copied a nested binary file and created an empty directory; it compared bytes and used the system SHA-256 tool on the source and destination. The test process reported one pass for each exact test. These are narrow results on one image, not a completed filesystem matrix, a source-tree metadata audit, or benchmark evidence. The fixture parents and image remain retained.

The next batch was proposed for the existing destination conflict, partial job after a conflict, cancellation during a transaction, and 200 small files with one file slightly larger than 1 MiB. The existing tests exercise the production provider, transaction and orchestrator and retain their fixtures. The cancellation test can remove the transaction's own identified staging entry. Those fixture writes and stage removal received separate explicit approval. The small-file test checks expected destination bytes and the transaction's verified-byte accounting; it does not independently hash every file. The later independent check is recorded below; a complete source-tree audit remains open.

The draft bridge's `next` batch requires the prior batch to have recorded both exact successes under the same reviewed binary digest, revision and mount identity. It creates a fresh fixture parent rather than reusing the old one. At proposal time the expanded allowlist and manifest transition required independent review before execution. An interrupted or unexpected manifest state stops the bridge without automatic cleanup.

## Approved next batch results

The four approved exact tests ran on the retained case-insensitive APFS image using the pinned test binary and revision. The private manifest records a start and pass for each test; each process reported one test passed. These are real-volume observations under the bridge's trusted-directory and no-concurrent-writer assumptions. Identity, attachment, filesystem and resource checks are point-in-time observations. The ACL assumption was not independently established.

| Test | Observed assertions |
| --- | --- |
| Existing final entry | Authorization rejected the conflict; the test read the original destination and source bytes back unchanged. It did not independently verify the destination's identity. |
| Conflict after a prior commit | The job reported one committed, one failed and one unattempted item, with one byte written and verified. The test checked the conflicting output and all three sources, and confirmed the unattempted output was absent. |
| Cancellation inside a transaction | A deterministic test hook set cancellation before a write in the second transaction. The test reported one committed, one cancelled transaction and one unattempted item, checked the cancelled output was absent and read back that source. This is simulated cancellation on a real filesystem, not a disconnect or crash test. |
| 200 small files and one larger file | The test reported 201 commits and 1,048,793 verified bytes and compared each output to its expected bytes. It did not independently hash every source and destination or audit the complete source tree. |

The manifest retains test output and fixture identities. The image remains attached, and the fixture parents remain retained. These passes do not establish metadata preservation, durable storage after power loss, full independent integrity and source-preservation evidence, or compatibility with the remaining filesystem variants. No cleanup or detach is implied by these results.

An independent read-only checker subsequently compared bytes and SHA-256 digests for 206 source and destination file pairs, including the 200 small files and the larger file. It used no-follow descriptor identities and checked identities before and after reading. It also observed the nested and empty directories. The intentionally conflicting destination was excluded from equality comparisons because its contents were expected to differ. These checks describe the retained files at the time of inspection; they do not independently establish the original source contents or durability after power loss. They do not complete the metadata audit or remaining filesystem matrix.

## Bounded image benchmark

The approved benchmark test passed on the same case-insensitive APFS image. The private manifest records one test passed, zero failed, and a 39.12 second test duration. The test used a debug build and sequential execution. The host reported macOS 27.2.1 build 26B131 on arm64. The image is a fixed-size 6 GiB image on the host filesystem. The backing storage's physical topology was not verified. Mount flags and the limits of attachment verification are recorded above.

Each workload used a fresh fixture root for one warm-up and three measured runs. Source hashing before each timed run and the warm-up affected cache state; cache state was uncontrolled. The elapsed time includes planning, staging sync, readback verification and commit, but excludes fixture creation and the test's subsequent comparisons. No system-copy comparison was made. These debug, warm-cache-affected results are not a cold-cache measurement or a release-performance claim.

Times below are nanoseconds in run order. Minimum, median, maximum and range exclude the warm-up. Throughput divides the test's verified logical bytes by median elapsed time, in bytes per second. It is an end-to-end rate for this workload, not a device bandwidth measurement.

| Workload | Files | Verified bytes per run | Warm-up | Measured runs | Min / median / max | Range | Median verified bytes/s |
| --- | ---: | ---: | ---: | --- | --- | ---: | ---: |
| Small | 100 | 3,200 | 4,216,731,625 | 4,231,343,500; 4,220,419,250; 4,254,591,208 | 4,220,419,250 / 4,231,343,500 / 4,254,591,208 | 34,171,958 | 756.26 |
| Nested | 3 | 4,224 | 151,718,334 | 156,289,458; 142,619,541; 145,114,708 | 142,619,541 / 145,114,708 / 156,289,458 | 13,669,917 | 29,108.01 |
| Mixed | 5 | 1,118,242 | 268,126,167 | 272,809,666; 269,906,917; 266,685,750 | 266,685,750 / 269,906,917 / 272,809,666 | 6,123,916 | 4,143,065.37 |
| Sequential | 1 | 4,194,304 | 347,201,958 | 350,306,583; 348,543,083; 349,981,125 | 348,543,083 / 349,981,125 / 350,306,583 | 1,763,500 | 11,984,372.01 |

The nested workload included two directories, one empty, and an empty file. The mixed workload also included an empty file. After timing, the test compared each source and destination to its generated bytes and to the source's pre-run SHA-256 digest, and compared both trees with the expected tree. These checks used the test process and system `shasum`; the separate 206-pair audit above did not cover these benchmark fixtures. A separate post-run audit, full metadata observations, remaining filesystem variants and acceptance review remain open. The image and fixtures remain retained.

An independent provenance review read the private manifest's ordered setup, start, pending result with exit code zero, and postcheck pass records. It reviewed the recorded source revision and binary digest and counted 16 benchmark runs and 436 metadata records. This was a review of recorded evidence, not an independent benchmark repetition or inspection of the mounted artifacts. It does not replace the pending post-run audit.

## Host-only metadata observation

A separate host-only fixture observed source mode 0640 and destination mode 0600. The source retained its timestamp, while the destination timestamp differed. The source had an extended attribute value and an ACL entry granting `readattr`; neither the observed extended attribute nor the ACL entry appeared on the destination. Source and destination allocation observations were 16 and 2,048 blocks respectively. Those block counts do not establish sparse-file semantics. This observation does not establish behavior on the APFS image or a metadata preservation guarantee. The bytes-only profile remains the approved copy profile.

The ACL observation corrected an earlier parser result that had labelled the entry absent. The system listing displayed the principal as a UUID. The corrected parser observes the action and right without inferring principal identity, and treats an unrecognized format as unknown.

## Image metadata observation

The private manifest records the `bounded_metadata_observation` test on the retained case-insensitive APFS image. It records fixture setup, test start, exit code 0 and a postcheck pass. The test reported one pass in 0.25 seconds. The recorded source revision is `705acee005b426a38c47a8dc29ad109491419586`, and the test binary SHA-256 is `a33e2e90191e3c4ca1610d21289c77b52208e114a5eaced5588cb632d10453d5`. This is a review of recorded output, not an independent inspection or repetition.

The test reported that source extended attribute and ACL setup succeeded. Its redacted observations were:

| Object | Mode | Modification time | Logical bytes | Reported blocks | Extended attribute | ACL observation |
| --- | --- | --- | ---: | ---: | --- | --- |
| Source file, before and after | 0640 | 946684800.0 | 1,048,576 | 16 | Fixture value present | Matches source; allow `readattr` present |
| Destination file | 0600 | 1795346759.185968366 | 1,048,576 | 2,048 | Absent | Empty; allow `readattr` absent |
| Source directory, before and after | 0750 | 946684800.0 | 96 | 0 | Absent | Matches source; allow `readattr` absent |
| Destination directory | 0700 | 1795346759.231508160 | 96 | 0 | Absent | Matches source; allow `readattr` absent |

Successful setup does not mean the attribute or ACL was preserved. The recorded destination file lacked both the fixture attribute and the observed source ACL entry. The directory ACL comparison does not demonstrate preservation of a nonempty directory ACL. Source and destination modes and modification times differed. Matching logical lengths and differing block counts do not establish sparse-file preservation or physical allocation semantics. These observations cover this fixture and point in time only. They do not establish durability after power loss or complete the metadata audit and filesystem matrix. The approved copy profile remains bytes-only.

## Detach blocker

An independent review found that the live attachment cannot yet be correlated through a complete independent APFS device hierarchy and mount mapping. `diskutil` could not contact the DiskManagement framework. The available `ioreg` output was unstructured and did not provide sufficient independent evidence of the complete hierarchy and mount mapping. The earlier backing-file and mount observations remain point-in-time evidence under the trusted-directory and no-concurrent-writer assumptions; they do not resolve this blocker.

The detach stub refuses to proceed without the required correlation. No detach approval was requested, and the image remains attached and retained. Re-establish the required identity evidence before considering a separately approved detach.

### Read-only hierarchy investigation

A later read-only investigation observed an IOService chain from an image-backed device through a partition and APFS container to a mounted volume. The image device exposed an image-path property; a no-follow stat of that path matched the backing file observed by `hdiutil`. This comparison is indirect and point-in-time. It does not establish the identity of the kernel's open backing file or prove that all APFS relationships, sibling volumes, or mount aliases were enumerated. Both `diskutil list -plist` and `diskutil apfs list -plist` failed because DiskManagement was unavailable. Structured `ioreg -a` output also failed on this host. No detach, unmount, eject, or deletion was performed.

Typed IOKit parent and child iterators and registry-entry IDs provide a possible direction for further investigation. The [IOKit API](https://developer.apple.com/documentation/iokit/iokitlib_h?language=objc) supplies parent and child iterators; the [single-parent function](https://developer.apple.com/documentation/iokit/1514454-ioregistryentrygetparententry?language=objc) returns only the first parent. A typed traversal must validate iterator consistency and demonstrate that the relevant registry graph and a complete mount enumeration cover the APFS relationships needed for this operation. Registry properties and mount records are separate observations, not an atomic snapshot. Mocked graphs alone cannot establish the actual platform semantics. Until independent completeness and post-detach confirmation are demonstrated, the detach stub remains disabled and the image remains attached.

### Supported lifecycle and environment diagnosis

A read-only check found that `diskutil list -plist` and `diskutil apfs list -plist` each exited with a DiskManagement framework error. Disk Arbitration was reported running; this does not prove that the process can use DiskManagement. The execution environment denied a process-list request, but that observation does not establish the cause of the DiskManagement failure. `hdiutil info -plist` and the mounted-filesystem listing succeeded and identified the expected attachment and one mounted APFS entity. These observations do not independently establish the complete set of associated volumes or mounts.

The installed macOS documentation describes `hdiutil detach` with a device or mountpoint argument and deprecates it in favor of `diskutil eject`. It does not document detachment by backing-image pathname. Detach can unmount associated filesystems and terminate an associated process; a single visible mountpoint does not prove the full impact. The backing-file identity, attachment record, APFS physical-store/container/volume hierarchy and mount table must be freshly correlated before a separately approved operation. `diskutil image info` and `hdiutil attach` are not read-only substitutes: they can attach, eject or remount an image.

Independent review did not clear a detach using the currently available evidence. As a diagnostic comparison, the same user can run `diskutil list -plist`, `diskutil apfs list -plist`, `hdiutil info -plist`, and `/sbin/mount` in normal macOS Terminal without `sudo`; their output can contain private paths and device details and should remain private. If DiskManagement works there, independently correlate the attachment, physical store, container, all volumes and mount entries before proposing an operation. If it also fails, the cause remains undetermined. The image remains attached; no force, service manipulation, or automatic retry is authorized.

### First image detach evidence

After separate explicit approval, the user ran the reviewed procedure in ordinary macOS Terminal. The private evidence records two complete successful live preflights, one non-force detach addressed by the verified mountpoint with exit code 0, and successful `hdiutil`, mount, `diskutil list`, and `diskutil apfs list` postchecks followed by `detach_verified`. The utility also printed a deprecation warning recommending `diskutil eject`. An independent read-only review replayed the topology and absence validations and found no affected attachment, device descendants, or mount in the postcheck records. A subsequent live attachment and mount observation also found no match, and the backing image remained present with its recorded file identity. These are separate point-in-time observations, not an atomic guarantee or evidence of durability. At that detach stage the image and fixtures remained retained; subsequent image-only removal is recorded below.

### First image removal evidence

After separate explicit approval, the user ran the reviewed image-only removal procedure in ordinary macOS Terminal. The private evidence records two complete successful live absence-check sequences, `removal_started`, and `removal_verified_name_absent_open_inode_unlinked`. An independent read-only review replayed the structured attachment, disk, APFS, and mount absence checks; a subsequent descriptor-relative observation found the image entry absent and the manifest still present. Current attachment and mount observations also found no matching image or expected mount. The held inode's post-unlink state is recorded by the procedure rather than independently observable after its exit. These observations do not establish physical space reclamation or crash durability. Manifests, fixtures, benchmark results, and detach/removal evidence remain retained; no recursive cleanup was performed.

## Case-sensitive APFS preparation

The case-sensitive APFS creation path selects the installed utility's `Case-sensitive APFS` format and records the requested filesystem in the private creation manifest. The fixture bridge requires its explicitly selected filesystem to agree with that record and rechecks the actual descriptor-based case-sensitivity observation before fixture setup and each test. An unknown, unavailable, or mismatched observation stops the run. Earlier manifests without the new field retain the original case-insensitive APFS interpretation; they cannot be selected as case-sensitive. New batches can supply explicitly reviewed prior fixture binary and revision pins, while the original pins remain defaults for the earlier case-insensitive run. These are preparation and mocked checks, not evidence that a case-sensitive image was created, mounted, or tested.

The first image was detached and its image file removed under separate approvals; its private manifests and fixture evidence remain retained. Before the next image, obtain separate approval for creation and for case-sensitive APFS initialization, including any internal transient attach/detach the utility may require. Use a new exclusive private run and manifest, one fixed 6 GiB image at a time, at least 8 GiB plus 64 MiB free on the host before creation, and no more than 64 MiB ordinary cumulative fixture payload. The reviewed creation helper records the new backing-file identity but creation alone cannot establish its mounted filesystem or case behavior. Persistent attachment, fixture writes, detachment, and image removal each require separate authorization and fresh identity checks. No case-sensitive image operation is authorized by this document.

## Evidence recovery decision and retention

The owner accepted the previously verified and independently reviewed first-image removal as historical evidence after the original temporary manifest and raw removal record became unavailable. The recorded detach and removal reviews, benchmark measurements, and observations remain in this document and the conversation. A later bounded check found the former run and evidence paths absent, zero images in the live `hdiutil info` inventory, and no mount at the former mountpoint. These are separate point-in-time observations; they cannot recreate or independently replay the lost records, prove no detached image exists elsewhere, or establish physical space reclamation. This decision is limited to the first image and does not waive identity or evidence requirements for later runs.

For each remaining M1.3 filesystem, use a new mode-0700 per-run directory under the root-ignored `ignore/m13-evidence/`, separate from the temporary image and fixture directories. `tools/m13_evidence.py` creates an exclusive run directory and copies a regular owned source evidence file into an exclusive mode-0600 snapshot after checking a supplied SHA-256, then checks the copied digest and source stability. Use unique numbered names for manifests, operation output, benchmark records, and independent reviews. Capture the private raw command records in newly created mode-0600 host files, then snapshot them and the current manifest after each lifecycle step, before any later authorized cleanup or transition. Verify and retain each snapshot and digest; a failed or partial snapshot remains for manual review and is not valid evidence. A `.complete` marker is only a candidate: marker sync can fail after writing it. Require a successful snapshot command exit and independently recheck the snapshot and marker before treating it as evidence. The original run manifest remains in place for existing identity checks. Do not use a snapshot or its name as authority to remove an image. Git exclusion is not a backup, an ACL audit, or a guarantee against concurrent same-user writers; trusted ancestors and no concurrent modification remain assumptions. Confirm the directory remains ignored and untracked before any publication.

The evidence tool does not perform image operations, automatically recover missing history, or prove evidence longevity. The owner must arrange an appropriate private backup and verify it separately. If a required snapshot cannot be retained and verified, stop the lifecycle rather than continue with incomplete evidence.

**Preparation remains incomplete:** the existing creation, attachment, and fixture bridge paths do not yet retain every raw utility result in the durable evidence directory or automatically block the next lifecycle step when a required archive is missing. Do not start the next image until that gap is implemented and independently reviewed.

### Creation evidence checkpoint integration

The case-sensitive APFS creation caller now creates a matching private per-run archive under `ignore/m13-evidence/`. It archives both raw `hdiutil info -plist` inventory responses and the raw `hdiutil create` stdout, stderr and exit status, including nonzero results and launch errors. It snapshots the temporary manifest after preparation, command completion or launch error, and verified image identity. Each archive must finish its exclusive write, sync and readback, and pass a fresh digest/marker check before the caller advances. A marker alone is never treated as evidence of success; the current operation must return successfully. An archive failure stops before creation if it occurs in preflight. Failure after the utility has run leaves the image and available private records for manual review, without automatic retry. No image operation has been performed using this integration.

Attachment, fixture bridge, Terminal detach and Terminal removal still require comparable retention integration and prerequisite checkpoints. Until those callers are updated and independently reviewed, the next image lifecycle must not be started. The historical exception for the completed first APFS image does not waive these requirements for future runs.

### Attachment evidence checkpoint integration

The attachment caller now refuses to proceed without the archived creation manifest checkpoints and all three raw creation operation records bound to its run. It checks archive digests and marker contents, compares the final archived creation manifest with the current temporary manifest, and validates the recorded successful creation command and empty attachment inventories. It then archives raw stdout, stderr and exit status for the pre-attach inventory, attach command, post-attach inventory and mount listing. Before reporting a preliminary attachment it records the mount's descriptor identity, observed filesystem and APFS case behavior, and archives the updated manifest. Archive failure before attach stops the operation. A failure after the attach command leaves the available records and image state for manual review, without automatic retry. Creation and attachment archive operations are explicit prerequisites; a completion marker by itself is not sufficient. These are mocked integration results, not a new image operation.

Fixture bridge, Terminal detach and removal retention checkpoints remain outside this change and must be integrated before a later lifecycle advances under the new evidence policy. The completed first APFS lifecycle retains its narrowly scoped historical evidence exception only.

### Fixture bridge evidence checkpoint integration

The fixture bridge now requires creation and attachment archives for the exact private run before fixture mutation. It checks the archived creation manifest prefix, the archived attachment manifest, and successful archived raw attachment command records against the temporary manifest and selected run. Later batches also require the preceding batch's final archived manifest to match its current manifest prefix, in addition to the existing ordered test, binary digest, revision and mount-identity checks. The completed first-image evidence exception does not authorize another fixture batch. Each batch uses separate exclusive numbered operation and manifest records in the private evidence run; missing or conflicting records stop the batch rather than overwrite earlier evidence.

The bridge archives raw `hdiutil` and mount output, source-revision and test-list results, filesystem case and available-space observations, every exact test's stdout, stderr and exit status, and each manifest update. A failed test or command result is retained before the caller stops. A manifest archive must finish its sync, readback and checkpoint verification before the next fixture action or a completed batch is reported. A marker by itself never authorizes progression. The archive records the selected binary digest and revision in the temporary manifest as before. Archive failure after a test may leave a changed fixture and incomplete manifest; preserve it for manual review and never retry automatically. These behaviors were exercised with mocks only; no new image or fixture operation occurred during this integration.

Terminal detach and image removal still require durable archive integration and prerequisite checkpoint gates. The later lifecycle remains blocked until those callers are completed and independently reviewed.

### Terminal detach evidence checkpoint integration

The Terminal detach caller now has separate normal and recovery modes. Normal mode verifies the archived creation, attachment and most recent completed fixture batch against the exact temporary manifest before live checks. Recovery mode requires its own authorization flag and permits incomplete attachment or fixture records, records which partial records are available, and still requires the manifest-owned backing file plus fresh full device, APFS and mount topology validation. Recovery does not complete an interrupted validation stage or authorize image removal. The completed first APFS run retains only its documented historical evidence exception; these gates apply to future images.

Both modes archive every raw live command result and exit status, preflight and detach events, and post-detach absence checks in separate exclusive private operation records. Archival sync, readback and digest/marker verification must finish before the caller emits a completion result or proceeds to detach. A failed archive or check stops the operation; a failure after the detach syscall preserves available records and remains uncertain without automatic retry. The normal image and fixture approval boundaries, trusted-directory assumption and non-atomic live observations remain in force. This integration has mocked evidence only and has not detached another image.

## Single approval per disk

On 2026-12-23 the owner replaced the per-action approvals with one approval per filesystem. One approval covers one new disposable 6 GiB image and its whole lifecycle: creation and formatting, attachment, the four fixture batches, the byte audit, normal detach, and removal of that image file. It does not cover a second image, a retry, recovery detach, or cleanup of anything else. Case-sensitive APFS, exFAT and FAT32 each need their own approval.

`tools/m13_disk_run.py` runs that lifecycle through the existing helpers, so their identity, topology, archive, free-space and payload checks still apply. The approval argument must repeat the exact filesystem. Any failure stops the run without retry, detach or removal, and leaves the image and evidence for review. Detach and removal output is written directly to the private evidence run.

Removal destroys the fixtures, so the runner first hashes every source and destination pair itself. It requires 643 equal pairs and exactly the two deliberate conflicts with their original destination bytes. AppleDouble `._` files are compared and counted separately. The audit reads files after the tests finish, so it cannot establish the original source contents or durability after power loss.

exFAT and FAT32 use the volume name `PSM13` because of the 11-character label limit. Their topology check requires one mounted partition on the image disk and no APFS store on it. FAT32 also requires `diskutil info` to report the FAT32 subtype. These paths have only been tested with simulated utilities, so a real mount may be reported differently and stop the run.

### Defects found in the evidence integration

The earlier mocked tests replaced the connections between helpers and missed three defects, now fixed. The first two could block a detach, and the third could block removal; none could cause an unsafe one:

- Normal detach always failed after the metadata batch because it passed a shortened manifest to a check that requires the full one.
- An approved detach failed after a separate preflight because both used the same archive record names.
- Removal rejected every new detach record because it did not expect the added prerequisite entry. It now requires that entry to show a normal detach, so a recovery detach cannot lead to removal.

`tools/test_m13_disk_run.py` runs the real helpers through the full lifecycle for all four filesystems against simulated system utilities.

### Independent review of the disk runner

One independent read-only review on 2026-12-23 found no path that detaches, unlinks or writes outside the run's own image under the trusted-directory assumptions, and no failure path that continues to detach or removal. Its findings about the audit reading system folders, late free-space failure and a misleading stop message were fixed. The simulated lifecycle does not cover the real child-process launch, the evidence-on-image check, real case-behavior probes or real image size.

exFAT and FAT32 runs are on hold. The review identified four likely incompatibilities with the current Rust tests, none yet observed on a real disk: AppleDouble `._` names that the planner rejects, synthesized file permissions, missing no-replace rename support, and file identity changing on first write. Probe these on a real volume and decide the expected outcome before running the full batches there.

## Case-sensitive APFS results

On 2026-12-23, under one owner approval, `tools/m13_disk_run.py` completed the whole lifecycle once on macOS 27.3 (26C62), arm64. It used revision `9efe103ea715c0456ff455cdfb568ee8382a087d` and the test binary with SHA-256 `a33e2e90191e3c4ca1610d21289c77b52208e114a5eaced5588cb632d10453d5`. The Rust source was unchanged since that binary was built.

All eight fixture tests passed. The mount reported APFS and the descriptor probe returned case-sensitive in every check. Before detach, the runner's own hashing found 643 equal source and destination pairs and exactly the two deliberate conflicts, whose destinations kept their original bytes. Detach and image removal were verified. A separate check afterwards found all 180 archived records matching their digests, no nonzero command exit, no attached image, and the image file absent. The raw records are retained in the private evidence run; the run directory keeps its manifest and an empty mount folder.

Benchmark times are nanoseconds from a debug build with uncontrolled cache state, and exclude the warm-up. They include planning, staging sync, readback and commit. They are not release-performance or cold-cache results.

| Workload | Files | Bytes per run | Min / median / max |
| --- | ---: | ---: | --- |
| Small | 100 | 3,200 | 4,255,439,083 / 4,264,968,875 / 4,348,434,708 |
| Nested | 3 | 4,224 | 146,227,000 / 147,430,041 / 152,454,250 |
| Mixed | 5 | 1,118,242 | 269,162,000 / 270,525,167 / 271,111,875 |
| Sequential | 1 | 4,194,304 | 310,314,500 / 311,142,917 / 312,349,416 |

The metadata observation matched the first image: file bytes were copied, while mode, modification time, extended attribute, ACL entry and sparse allocation were not preserved. The bytes-only profile is unchanged. This run does not establish behavior after power loss or disconnect, and it does not test case-variant filenames in one directory.

## FAT-family compatibility probe

`tools/m13_disk_run.py <filesystem> --probe` runs the same single-image lifecycle but replaces the copy tests and audit with `tools/m13_probe.py`. It needs its own approval, named `<filesystem>-probe`; approval for a full run does not cover it, or the reverse.

The probe writes a few small files in one new folder on the image and records: file and folder permissions, whether a file's identity changes on first write or on rename, whether exclusive rename works and refuses to overwrite, and whether macOS adds `._` files for plain files or after setting an extended attribute. Unsupported behavior is a recorded result, so the run still detaches and removes the image. An unexpected error stops it as before.

It also performs the copier's [reserved commit](m1-executor-contract.md#reserved-commit) with both files still open, for a file with data and an empty one, and records whether `chmod` works and whether a file's identity or times change when it is flushed. These checks were added after the first exFAT run below, so that run does not cover them.

The probe uses its own system calls, not the copy engine, so a compatible result does not prove that copies work. Its first real run is recorded below.

Normal detach now accepts the mount identity recorded at attachment when no copy batch ran, and requires every recorded identity to agree. A missing or different identity still blocks detach.

## exFAT probe results

On 2026-12-23, under its own owner approval, the probe completed once on a disposable 6 GiB exFAT image on macOS 27.3 (26C62), arm64, at revision `45990b6f4c66f627c6778aa02293947ee6408165`. The mount reported `exfat` through FSKit. Detach and image removal were verified, and all 42 archived records matched their digests.

| Behavior | Observed | Effect on the current copy engine |
| --- | --- | --- |
| Private modes | Files and folders reported 0700 and owned by the user | Compatible |
| Identity on first write | An empty file reported inode 18446744073709551612, then 8 after its first write | The staging check compares identity from before the write, so it would stop with "stage changed" and leave the staging file |
| Exclusive rename to a free name | `ENOTSUP` | The no-replace commit cannot succeed |
| Exclusive rename onto an existing name | `EEXIST`, destination unchanged | Safe, but the row above still blocks every commit |
| `._` files | Created beside every probe file, before any extended attribute was set by the probe | The planner rejects these names in a source tree |
| Identity on rename | Not observed, because the rename was unsupported | Unknown |

The effects are read from the source, not observed: no copy test ran on exFAT. They mean copying a nonempty file to such a volume would fail without replacing anything. FAT32 has not been probed.

**Decision:** the owner chose to support exFAT with a [reserved commit](m1-executor-contract.md#reserved-commit). The engine changes made for this are:

- An `ENOTSUP` from exclusive rename selects the reserved commit.
- Staging checks compare the open file and its name at the same moment, so an inode number that changes on first write is accepted.
- When copying a folder, a regular `._` file is reported as not copied and the remaining files continue. The job is then not a full success. Previously the whole folder was refused. Selecting a `._` file directly is still refused.

An independent review found no overwrite or false success beyond the documented limits. It found that the benchmark and metadata tests would have failed on exFAT because they treated `._` files as errors; both now accept only that omission.

Before the disk run, these were tested only on the host's APFS storage by simulating the unsupported rename.

## exFAT copy results

On 2026-12-23, under one owner approval for two images, the extended probe and then the full copy tests each completed once on disposable exFAT images. Both used macOS 27.3 (26C62), arm64, and revision `57c77ca4226e543c4da8c07b60c9499cd715d7aa`. The test binary had SHA-256 `34aa59d2d0739202c4387096c3274e57fe5852d52ce55605ecf8e629ae4d53fe`.

The probe found that:

- Renaming a finished file over the empty reservation worked with both files open, for a file with data and an empty one. The stage's `._` file did not remain under its old name.
- A file's inode number and modification time changed when its first data was flushed, not when it was written. A source that is still being flushed can therefore be reported as changed, which stops the copy safely.
- An empty file's inode number changed when it was renamed. The open file and its new name still agreed. The empty files observed had different numbers.
- `chmod` returned success, but the metadata test below shows that modes stay 0700.

All eight copy tests then passed. The runner's own hashing found 643 equal source and destination pairs and exactly the two deliberate conflicts, whose destinations kept their original bytes. It ignored 653 `._` files that macOS created. Detach and image removal were verified for both images. A separate check found every archived record (42 and 180) matching its digest, no nonzero command exit and no attached image.

Times are nanoseconds from a debug build with uncontrolled cache state, and exclude the warm-up. They are not a fair comparison with APFS.

| Workload | Files | Bytes per run | Min / median / max |
| --- | ---: | ---: | --- |
| Small | 100 | 3,200 | 3,538,299,250 / 3,566,295,917 / 3,611,924,792 |
| Nested | 3 | 4,224 | 117,786,083 / 118,815,292 / 121,240,834 |
| Mixed | 5 | 1,118,242 | 250,253,375 / 251,250,625 / 260,809,667 |
| Sequential | 1 | 4,194,304 | 305,771,584 / 306,621,583 / 308,087,500 |

File bytes were copied. The modification time and extended attribute were not preserved. Files and folders always reported mode 0700, no ACL entry was present, and the sparse source was fully allocated, so those properties could not be compared.

These runs used a disk image, not a physical drive. They do not cover power loss, disconnects, or another program changing the reservation during a commit.

## FAT32 copy results

On 2026-12-23, under one owner approval for two images, the probe and then the full copy tests each completed once on disposable FAT32 images. Both used macOS 27.3 (26C62), arm64, and revision `d04b2357130e40ba452c2dc7ce929c53deb68cb6`. The test binary had SHA-256 `3e533031db113f805ecc02432cf987edff19047e079e0a301d407474b53035fb`.

The probe gave the same answers as exFAT for every compatibility check: exclusive rename to a free name is unsupported, the reserved commit works for a file with data and an empty one, and a file's inode number changes when its first data is flushed.

All eight copy tests passed. The runner's own hashing found 643 equal source and destination pairs and exactly the two deliberate conflicts, whose destinations kept their original bytes. It ignored 653 `._` files that macOS created.

The file-size test offered a sparse source of 4,294,967,296 bytes, one byte over the limit, from the host volume. The volume had more free space than that, and the copy was refused as too large before a staging file was created. A file of exactly 4,294,967,295 bytes was checked only against the limit rule, not copied.

Detach and image removal were verified for both images. A separate check found every archived record (43 and 183) matching its digest, no nonzero command exit and no attached image.

Times are nanoseconds from a debug build with uncontrolled cache state, and exclude the warm-up. They are not a fair comparison with other filesystems.

| Workload | Files | Bytes per run | Min / median / max |
| --- | ---: | ---: | --- |
| Small | 100 | 3,200 | 4,642,055,125 / 4,701,803,791 / 4,730,169,292 |
| Nested | 3 | 4,224 | 151,745,459 / 154,929,208 / 157,936,291 |
| Mixed | 5 | 1,118,242 | 303,665,250 / 309,484,208 / 310,086,542 |
| Sequential | 1 | 4,194,304 | 319,328,584 / 322,315,708 / 323,658,083 |

The metadata results and the limits of these runs are the same as for [exFAT](#exfat-copy-results).

## Release-build baseline

Measured on 2026-12-23 with the release build of `portstride copy`, on an Apple M4 Pro with macOS 27.3, copying within the internal APFS volume. Each figure is the median of three runs after one warm-up, for the whole process. Cache state was uncontrolled, and the source was probably cached.

| Workload | Bytes | Portstride | `cp -XR` |
| --- | ---: | ---: | ---: |
| 1,000 files of 4 KiB | 4,096,000 | 5.019 s (5.02 ms per file) | 0.112 s |
| 200 files, 4 KiB to 4 MiB | 150,933,504 | 1.501 s | 0.055 s |
| 1 file of 1 GiB | 1,073,741,824 | 3.536 s (304 MB/s) | 0.209 s |

The two columns are not equivalent. Portstride flushes, reads back and hashes every file; this `cp` command requests none of that, so its times are context rather than a target. M2 changes should be compared with the Portstride column, using the same verification. No equivalent external tool has been measured, and neither has an external drive.

## Copy command results

On 2026-12-23, `tools/m13_disk_run.py --command` ran the release build of `portstride copy` once on a disposable exFAT image and once on a disposable case-insensitive APFS image. Both runs used macOS 27.3, arm64, revision `5c53d766a217a0f2cb7cc51a01b333f715859353` and the program with SHA-256 `f14b2c117d104c002b9331033f7f21211876e2b650a2fb086aaccdd24e509e5a`.

| Check | exFAT | APFS |
| --- | --- | --- |
| Copy a folder and a file to the top folder | Contents matched | Contents matched |
| Repeat the same copy | Refused, nothing changed | Refused, nothing changed |
| Copy a folder holding `what?.txt` | Refused, nothing written | Copied |
| Copy the folder back to the host | Contents matched; exit 3 | Contents matched; exit 0 |
| Send SIGTERM during a 40 MiB file | Stopped, nothing left | Stopped, nothing left |

**Copying back from exFAT is reported as incomplete.** macOS had created seven `._` files beside the copied items. The command listed each as not copied, so it exited 3 although every ordinary file arrived. The M1 review later changed this: recognized `._` files are counted and the copy exits 0. That change passed on exFAT later the same day; see [the rerun](#exfat-rerun-after-the-security-fixes).

The top folder had mode 0700 on exFAT and 0755 on APFS, and belonged to the user. These images were mounted inside a private folder, so a drive mounted normally may differ.

An earlier exFAT run on the same day, at revision `f94845e`, stopped at the first comparison. exFAT lists accented names in decomposed Unicode form, and the checking script compared them exactly. A read-only inspection found every expected entry, and the three files with known contents matched. The script now compares composed forms. The owner approved removing that image and running again.

Detach and removal were verified for all three images, every archived record matched its digest, and no image remained attached. FAT32 was not run with the command. Neither was a physical drive, an unplugged drive or a power loss.

## exFAT rerun after the security fixes

On 2026-12-23, under its own owner approval, the same command check ran once on a new disposable exFAT image, at revision `f2ecd02fb28b18e69a30f74ac1dc62804ac60d1e` with the program whose SHA-256 is `e5dfee1c7fbdc532296a070dab20cafdb873f9935816785512d61250d35ef81d`. macOS was 27.3, arm64.

All five checks passed. Copies still work with the new step that removes inherited access rules, although this volume had no such rules to remove. Copying the folder back exited 0: the seven `._` files macOS had created were recognized and counted. The command also reported that it used the reserved commit. Detach and removal were verified, all archived records matched their digests, and no image remained attached.

FAT32 was not rerun, and no physical drive has been tested.

## Commit hashes

Commit messages were edited before publication, which changed the hashes of 16 commits. The files in every commit stayed identical. This document uses the published hashes. The archived test records contain the original ones:

| Published | In the test records | Commit |
| --- | --- | --- |
| `9efe103` | `ba8b82a` | Add single-approval M1.3 disk runner and evidence retention |
| `45990b6` | `caf14d7` | Add filesystem compatibility probe and record case-sensitive APFS results |
| `57c77ca` | `b6cc5e0` | Add reserved commit for volumes without exclusive rename |
| `d04b235` | `740443a` | Test the FAT32 file-size limit on a real volume |
| `f94845e` | `ad61a89` | Check the copy command on disposable volumes |
| `5c53d76` | `6b28f1c` | Compare equivalent Unicode names in the copy command check |
| `6397af3` | `85ed4a4` | Keep M0 open and add the decision log |
| `f2ecd02` | `2dbebfc` | Fix the findings of three security reviews |
