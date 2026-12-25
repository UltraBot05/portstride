# M2 plan: copy several files at once

**Status: approved on 2026-12-25 with its three recommended choices. Disk images, an external drive and publishing each need separate approval.**

**Goal:** make folders with many files copy faster, without weakening any M1 safety rule and without slowing down single large files.

**Approach:** let small files share one drive flush instead of paying for one each. Then copy several files at once through one bounded worker pool, and choose the number of workers from the drive type and measured speed. One worker stays available as the fallback.

**Specification:** [roadmap](../adaptive-transfer-spec/docs/08_ROADMAP.md) (M2), [scheduler policy](../adaptive-transfer-spec/docs/02_ARCHITECTURE.md), [test plan](../adaptive-transfer-spec/docs/07_PERFORMANCE_AND_TESTS.md), [reason codes](../adaptive-transfer-spec/docs/09_ENGINE_CONTRACTS.md).

## What the measurements say

A small C prototype read, hashed, wrote, flushed, re-read and renamed files on the development Mac's internal SSD (M4 Pro, macOS 27.3). It left out Portstride's other safety checks. Figures are medians of three runs in random order.

| 500 files of 4 KiB | 1 worker | 4 workers | 8 workers |
| --- | ---: | ---: | ---: |
| Full flush for every file (M1 today) | 2,133 ms | 2,023 ms | 1,800 ms |
| Ordering barrier for every file | 642 ms | 250 ms | 369 ms |
| One full flush shared by 64 files | 110 ms | 71 ms | 74 ms |

| 300 files, 4 KiB to 1 MiB | 1 worker | 4 workers | 8 workers |
| --- | ---: | ---: | ---: |
| Full flush for every file (M1 today) | 1,422 ms | 1,214 ms | 1,052 ms |
| Ordering barrier for every file | 209 ms | 280 ms | 142 ms |
| One full flush shared by 64 files | 114 ms | 108 ms | 59 ms |

- **More workers alone barely help.** With a full flush per file, eight workers were only 1.2 to 1.4 times as fast as one.
- **Sharing the flush helps most**, even with one worker.
- **These are not predictions.** Portstride's own checks add about 1 ms per small file. The sources were probably cached, some results varied widely between runs, and no external drive was measured. A third workload, 60 files of 4 MiB, was too noisy to rank the choices.

## Decisions for the owner

### 1. How to flush

| Option | Speed | After a crash or power cut |
| --- | --- | --- |
| **A. Shared flush (recommended)** | Fastest in most prototype runs | A file still gets its real name only after a full flush. More temporary files can remain: up to two groups (64 files) plus one per worker, instead of one. |
| B. Ordering barrier | Fast | Relies on hardware support that Apple guarantees only for its own SSDs, and that macOS documents only for APFS and HFS. External drives are the main use case. |
| C. Flush every file | As slow as M1 | No change |

Option A works like this: each file is written, passed to the drive with `fsync`, read back and compared. Portstride then asks the drive once to save everything it has received (`F_FULLFSYNC`), and only then renames the group. Apple documents that this call covers earlier `fsync` data on the same device. Its list of supported filesystems names APFS and FAT but not exFAT, so on exFAT the guarantee stays as uncertain as it is in M1.

### 2. When one file fails

**Recommended:** stop the other files promptly and remove their temporary files. Files that already have their real name stay. The alternative, letting the others finish, could keep writing a huge file for minutes after an error.

### 3. Reading the drive type

**Recommended:** ask macOS (IOKit, read-only, no special permission) whether a drive is solid-state and whether source and destination share it. The project rules require approval for system integrations. Without it, every drive counts as unknown and copies one file at a time unless the user passes `--workers`.

## What M2 does not include

- Pause, resume, retry, conflict choices, metadata or a crash journal (M3).
- APFS cloning. It is instant, but it also copies metadata, so its rules belong with M3.
- Splitting one file between workers, or running several jobs at once.
- Reading back from the drive instead of the memory cache. This stays an open decision.
- JSON progress events, transfer rate and time estimates, which come with the app in M4.
- Comparisons with Finder, ditto, rsync and rclone. These stay with M0, near the Mac beta.

## Rules for every task

- The source is never changed. An existing file is never replaced.
- A file gets its real name only after its bytes are compared and the drive has been fully flushed.
- Every planned item gets exactly one result, in plan order, whatever order the work finished in.
- Unknown drives, network volumes and spinning disks use one worker.
- No new dependencies and no async runtime: `std::thread::scope` and channels are enough.
- Rust 1.88, `Cargo.lock` unchanged. `unsafe` only in small files wrapping macOS calls.
- Each task starts with a failing test, ends with all checks from the [README](../README.md#development) passing, updates the [decision log](decisions.md), and is one local commit.
- Disk images, physical drives and pushes each need the owner's separate approval.

## Situations most likely to go wrong

| Situation | Expected result | Task |
| --- | --- | --- |
| `copy *.jpg` selects 2,000 separate files | They share groups and workers, and open files stay bounded | 3, 4 |
| The drive fills up while several files are being written | One clear failure, no temporary files left, finished files kept | 4 |
| Ctrl-C with several files in progress | Stops promptly, no temporary files left | 2, 4 |
| A terminal with a low open-file limit | Fewer workers and smaller groups, not a failure | 4, 5 |
| One huge file among thousands of tiny ones | Tiny files keep finishing and do not wait for the huge one | 4 |

## Tasks

### Task 1: Split the copy into stage, flush and commit

**Files:** `platform-macos/src/copy_transaction.rs`, `copy_fixture.rs`

**Produces:**

```rust
pub(super) struct Staged { /* owns the source, stage and folder descriptors, digest, progress */ }
pub(super) fn stage_file(request: Request, policy: MetadataPolicy, stop: &Stop, hook: &mut Hook) -> Result<Staged, CopyFailure>;
pub(super) fn flush_group(group: &[Staged]) -> io::Result<()>;
pub(super) fn commit_staged(staged: Staged, stop: &Stop, hook: &mut Hook) -> Result<Completed, CopyFailure>;
pub(super) fn discard(staged: Staged, cause: io::Error) -> CopyFailure;
```

`Hook` is a type alias for the existing test hook, and `Stop` comes from step 1. `Authorization` must own its descriptors, because a staged file outlives the call that created it.

- [ ] Add `Stop { user: &AtomicBool, failed: &AtomicBool }` and `FailureKind::Stopped`. Test `a_stop_is_told_apart_from_a_user_cancel`: with only `failed` set the kind is `Stopped`; with both set it is `Cancelled`.
- [ ] Test `a_staged_file_has_no_final_name_until_commit`: after `stage_file` and `flush_group` the destination name is absent; after `commit_staged` the contents match.
- [ ] Test `a_source_changed_after_staging_is_not_committed`: change the source between the two calls; the result is `NotCommitted` and the stage is `Removed`.
- [ ] Test `discard_removes_the_stage`.
- [ ] Implement. `stage_file` uses `rustix::fs::fsync`, then reads back. `flush_group` calls `sync_all` on one stage, which is `F_FULLFSYNC` on macOS, and first confirms that all stages have the same `st_dev`. `commit_staged` keeps every existing check before the rename.
- [ ] Keep `copy_with_hook` as stage, flush, commit for one file. All existing transaction tests must pass; any that must change because read-back now precedes the full flush is named in the commit message.
- [ ] Commit: `Split the copy transaction into stage, flush and commit`

### Task 2: Report files stopped by another failure

**Files:** `platform-macos/src/copy_orchestrator.rs`, `copy.rs`, `cli/src/copy.rs`

**Consumes:** `Stop`, `FailureKind::Stopped`. **Produces:** `Outcome::Stopped(CopyFailure)` and `Status::Stopped`.

- [ ] Test in `copy.rs`: `describe` turns `Outcome::Stopped` into `Status::Stopped` and keeps any note about leftover files.
- [ ] Print `Stopped because another item failed: "<path>"`. `Report::complete()` is false, and the exit code is 3.
- [ ] Commit: `Tell stopped files apart from failed and cancelled ones`

### Task 3: One queue for all selections

**Files:** `platform-macos/src/copy_orchestrator.rs`, `copy.rs`; create `platform-macos/src/copy_pool.rs`

**Produces:**

```rust
pub(super) struct Limits { pub workers: usize, pub group_files: usize, pub group_bytes: u64 }
pub(super) fn run_jobs(
    selections: Vec<(PathBuf, Plan)>,
    open: &(dyn Fn(PathBuf, Plan) -> io::Result<Job> + Sync),
    limits: Limits,
    cancel: &AtomicBool,
    progress: &mut dyn FnMut(PoolProgress),
) -> Vec<JobResult>;
pub(super) struct PoolProgress { pub files_done: usize, pub bytes_done: u64, pub active: usize }
impl Job {
    fn make_directory(&self, index: usize, chains: &mut Chains) -> Outcome;
    fn stage_item(&self, index: usize, chain: &Chain, stop: &Stop) -> Result<Staged, Outcome>;
    fn commit_item(&self, index: usize, chain: &Chain, staged: Staged, stop: &Stop) -> Outcome;
}
```

A `Chain` holds the expected `Stat` of each parent folder, source and destination, so workers need no shared map. Each selection's folders open when its first item starts and close when its last item finishes. The main thread creates folders in plan order, so a folder always exists before its contents.

This task keeps one worker. It changes structure and grouping only.

- [ ] Test `many_single_file_selections_share_one_flush`: 40 one-file selections with `group_files: 32` cause 2 flushes. Count them with a test-only counter in `flush_group`.
- [ ] Test `results_keep_plan_order`: a tree with nested folders, an unsupported item and files returns one result per item, in plan order.
- [ ] Test `a_large_file_is_flushed_alone`: with `group_bytes: 1 MiB`, a 2 MiB file closes its group.
- [ ] Test `a_failed_flush_commits_nothing_in_the_group`: inject the error; every file in the group is `Failed`, no stage and no final name remains.
- [ ] Extend the existing `ulimit -n 40` test to 200 selected files.
- [ ] Implement with `group_files: 32` and `group_bytes: 64 MiB`. Both are starting values that Task 7 measures.
- [ ] Commit: `Share one flush between files and selections`

### Task 4: Run several workers

**Files:** `platform-macos/src/copy_pool.rs`, `cli/tests/copy.rs`

**Consumes:** everything from Task 3. **Produces:** `run_jobs` honors `limits.workers` from 1 to 16.

The calling thread hands out work and receives events, so progress is still reported from one thread. Workers take `Task::Stage` or `Task::Commit(Vec<Staged>)`. A commit task flushes once and then renames its files, while other workers keep staging. A group closes when it reaches a limit, when its oldest file has waited one second, or when nothing else is being staged. While one group commits, one more can fill; after that, staging waits. At most `2 × group_files` files are therefore staged and not yet renamed.

- [ ] Test `workers_overlap`: with 4 workers, 4 hooks wait on one `std::sync::Barrier`; the job finishes only if all four are staging together. Fail after 10 seconds instead of hanging.
- [ ] Test `never_more_than_the_limit`: 100 files and 4 workers never exceed 4 active, counted with an atomic.
- [ ] Test `staging_waits_when_two_groups_are_pending`: hold a commit in its hook; the number of staged files never exceeds `2 × group_files`.
- [ ] Test `small_files_finish_while_a_large_one_copies`: hold one file in its write hook; 50 others commit before it is released.
- [ ] Test `one_failure_stops_the_rest_cleanly`: the 10th file fails; no `.portstride-` file remains, committed files stay, and each remaining item is `Stopped` or `NotAttempted`.
- [ ] Test `cancel_with_many_in_flight_leaves_nothing`: the same check after a user cancel, through the real command with SIGTERM.
- [ ] Test `a_worker_panic_is_a_failure`: a panicking hook gives a failed item and no reported success.
- [ ] Free space: do not start a file unless its size, plus the unwritten part of files in progress, fits the free space. Otherwise wait until nothing is in progress and let the existing check decide. Test it with simulated free space of 100 bytes and two 60-byte files.
- [ ] Run the suite 20 times to look for timing problems, split across parallel processes.
- [ ] Commit: `Copy several files at once`

### Task 5: Choose and tune the number of workers

**Files:** create `engine/src/schedule.rs`; modify `engine/src/lib.rs`

This is pure logic with no system calls, so Windows can reuse it.

**Produces:**

```rust
pub enum Medium { SolidState, Rotational, Unknown }
pub struct Device { pub medium: Medium, pub local: Option<bool>, pub disk: Option<String> }
pub struct Workload { pub files: usize, pub bytes: u64 }
pub struct Strategy { pub start: usize, pub max: usize, pub group_files: usize, pub reasons: Vec<&'static str> }
pub fn choose(work: &Workload, source: &Device, destination: &Device, open_files: u64, requested: Option<usize>) -> Strategy;
pub struct Tuner;
impl Tuner {
    pub fn new(strategy: &Strategy) -> Self;
    pub fn workers(&self) -> usize;
    pub fn record(&mut self, elapsed: Duration, files: u64, bytes: u64) -> Option<&'static str>;
}
```

| Case | Start | Max | Reason code |
| --- | ---: | ---: | --- |
| One file | 1 | 1 | `ONE_LARGE_FILE_SEQUENTIAL`, or `ONE_FILE_SEQUENTIAL` below 1 GiB |
| Either drive spinning | 1 | 1 | `ROTATIONAL_DEVICE` |
| Either drive unknown, or not local | 1 | 1 | `CAPABILITY_UNCERTAIN_FALLBACK` |
| Both solid-state, several files | 4 | 16 | `MANY_INDEPENDENT_FILES` |
| Same physical disk | unchanged | unchanged | adds `SOURCE_DEST_SHARE_PHYSICAL_DEVICE` |
| `requested` is set | that number | that number | `USER_SELECTED` |

In every case the maximum is also limited to the number of files and to `(open_files - 64) / 16`, and is at least 1. `Strategy` also has `pub group_files: usize`, which is 32 or `(open_files - 64) / 16`, whichever is smaller, and at least 1. This allows for about 8 open files per worker and 4 per staged file.

The tuner looks at windows of at least one second that contain 32 files or 64 MiB. A window's score is `(bytes + files × 256 KiB) / seconds`. It moves along 1, 2, 4, 8, 16. It steps up after a window, keeps the step only if the score rises by 15% or more, and otherwise steps back and waits eight windows. Two windows in a row that are 20% below the best score step it down with `WORKER_COUNT_REDUCED_LATENCY`. All of these numbers are starting values, not measured ones.

- [ ] One test per row of the table, plus `open_files` of 256 giving a maximum of 12 workers and groups of 12, and 40 giving 1 of each.
- [ ] Tuner tests with made-up scores: rising speed reaches 16; flat speed returns to 4; falling speed steps down; scores alternating by 10% cause no change after the first trial; `max: 1` never moves.
- [ ] Commit: `Choose the number of workers from the drives and measured speed`

### Task 6: Read the drive type

**Needs decision 3.** **Files:** create `platform-macos/src/device.rs`; modify `platform-macos/src/lib.rs`

**Produces:** `pub fn device(directory: &OwnedFd) -> portstride_engine::Device`

- [ ] Use `fstatfs` for the device name and `MNT_LOCAL`. Search upward from that disk in the IOKit registry for `Device Characteristics` / `Medium Type`, and use the physical whole disk's name for `disk`. An APFS volume sits on a virtual disk, so the search must continue to the physical one.
- [ ] Any missing or unexpected value is `Unknown`. Release every IOKit object through a wrapper with `Drop`.
- [ ] Test the mapping: `"Solid State"`, `"Rotational"`, missing and unexpected text. Test that a closed or invalid device name gives `Unknown`.
- [ ] By hand: compare with `diskutil info -plist /`, which reports a solid-state internal drive on this Mac.
- [ ] Commit: `Read whether a drive is solid-state`

### Task 7: Connect it to the command

**Files:** `platform-macos/src/copy.rs`, `cli/src/copy.rs`, `cli/tests/copy.rs`, `docs/copy.md`, `README.md`

**Produces:** `--workers <1-16>`, and `Prepared::strategy(&self) -> &Strategy`.

- [ ] Tests: `--workers 1` and `--workers 8` copy a mixed folder correctly; `0`, `17` and `x` exit with 2 and write nothing.
- [ ] Print one line, for example `Copying up to 16 files at a time, starting with 4: both drives are solid-state.` or `Copying one file at a time: the drive type is unknown.` Add the active count to the terminal progress.
- [ ] Read the open-file limit with `getrlimit`. Do not raise it.
- [ ] In `docs/copy.md`, explain that a forced quit can leave up to 64 temporary files plus one per worker, and what `Stopped` means.
- [ ] Commit: `Add worker selection to the copy command`

### Task 8: Measure it

**Files:** create `tools/bench_copy.py`, `tools/test_bench_copy.py`, `docs/m2-benchmark.md`

Compare the M1 program (built from `ed3734c`) with M2 at 1, 2, 4, 8, 16 and automatic workers. Randomize the order, repeat five times, check every copy's hashes, and record medians, ranges, macOS version, drive and cache state. Report results where M2 loses.

| Workload | Files |
| --- | --- |
| Tiny files | 5,000 files, 0 to 8 KiB |
| Source tree | 10,000 files in nested folders |
| Mixed folder | 1,000 files, 64 KiB to 16 MiB, at most 2 GiB in total |
| Large files | 4 files of 1 GiB |
| Single file | 1 file of 2 GiB |

Run each workload as its own short batch, never two at once, because they would compete for the drive. Check free space first. These sizes are smaller than the specification's full matrix, which belongs to M5.

- [ ] Also measure groups of 8, 16, 32 and 64 files, then fix the starting values from Tasks 3 and 5 or explain why they stay.
- [ ] Commit: `Record M2 benchmarks`

### Task 9: Review and accept

- [ ] Break each new guard on purpose and confirm that a test fails: the flush before rename, the stop signal, the worker limit, the group limits and the free-space wait.
- [ ] One independent reviewer checks the finished change, with attention to races, leftover files and false success.
- [ ] With separate approval for each: one disposable image each for exFAT, FAT32 and APFS, using `--workers 8`. exFAT matters most, because empty files there can share an inode number.
- [ ] With separate approval: one real external SSD, in a new folder, with files that exist elsewhere. Nothing on the drive is erased or changed.
- [ ] Write `docs/m2-acceptance-review.md`.

## Proposed acceptance gate

| Requirement | Threshold |
| --- | --- |
| Integrity | Every hash matches in every run, and no temporary files remain after failures or cancellation |
| Many small files | At least 2 times as fast as M1 on tiny files and the source tree |
| Concurrency itself | Automatic is at least 1.2 times as fast as M2 with one worker, on at least two of the three many-file workloads |
| Tuning | Automatic is within 10% of the best fixed number of workers |
| Single file | No more than 10% slower than M1 |
| Fallback | `--workers 1` passes every test |

The roadmap asks for "verified gains" without numbers, so these thresholds are proposals. If concurrency or tuning misses its threshold, the simpler choice (one worker, or a fixed number) becomes the default, and the review says so.

## Risks

- **Power loss cannot be tested here.** A forced kill can. The order of flush and rename relies on Apple's documentation.
- **External drives may behave differently.** All measurements so far are from one internal SSD.
- **More code runs at the same time.** Tasks 1 to 3 therefore change the structure with one worker first, so concurrency arrives as one small, separate step.
