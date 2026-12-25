//! Chooses how many files to copy at once, and adjusts that to measured speed.
//!
//! This is pure policy without system calls. The thresholds are starting values
//! to be measured, not established facts.
use std::time::Duration;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Medium {
    SolidState,
    Rotational,
    Unknown,
}
/// What is known about the drive behind a folder.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Device {
    pub medium: Medium,
    /// False for a network volume.
    pub local: Option<bool>,
    /// The physical disk, for telling whether two folders share it.
    pub disk: Option<String>,
}
impl Device {
    pub fn unknown() -> Self {
        Self {
            medium: Medium::Unknown,
            local: None,
            disk: None,
        }
    }
}
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Workload {
    pub files: usize,
    pub bytes: u64,
}
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Strategy {
    /// Files to copy at once in the beginning.
    pub start: usize,
    pub max: usize,
    /// Files that share one flush of the drive.
    pub group_files: usize,
    /// Stable codes that explain the choice.
    pub reasons: Vec<&'static str>,
}

pub const MOST_WORKERS: usize = 16;
const START_WORKERS: usize = 4;
/// Files of this average size or more are limited by reading and hashing, which
/// more workers speed up. Smaller ones are limited by creating and renaming, where
/// more than a few get in each other's way. Measured in docs/m2-benchmark.md.
const LARGER_FILES: u64 = 256 * 1024;
const LARGEST_GROUP: usize = 32;
const LARGE_FILE: u64 = 1024 * 1024 * 1024;
/// Open files kept for everything besides workers and waiting files.
const OPEN_FILES_RESERVED: u64 = 16;
/// A worker needs about 15 open files, and a group about 8 for each of its files,
/// because a second group can fill while the first is saved. Each side may use
/// half of the limit.
const OPEN_FILES_PER_WORKER: u64 = 30;
const OPEN_FILES_PER_GROUP_FILE: u64 = 16;

/// `requested` is the user's own choice. It is still limited by `open_files`, the
/// number of files that this process may have open.
pub fn choose(
    work: &Workload,
    source: &Device,
    destination: &Device,
    open_files: u64,
    requested: Option<usize>,
) -> Strategy {
    let share = |cost: u64, most: usize| {
        let fitting = open_files.saturating_sub(OPEN_FILES_RESERVED) / cost;
        usize::try_from(fitting).unwrap_or(most).clamp(1, most)
    };
    let either = |medium| source.medium == medium || destination.medium == medium;
    let local = source.local == Some(true) && destination.local == Some(true);
    let (start, max, reason) = if let Some(workers) = requested {
        (workers, workers, "USER_SELECTED")
    } else if work.files <= 1 {
        let reason = if work.bytes >= LARGE_FILE {
            "ONE_LARGE_FILE_SEQUENTIAL"
        } else {
            "ONE_FILE_SEQUENTIAL"
        };
        (1, 1, reason)
    } else if either(Medium::Rotational) {
        (1, 1, "ROTATIONAL_DEVICE")
    } else if either(Medium::Unknown) || !local {
        (1, 1, "CAPABILITY_UNCERTAIN_FALLBACK")
    } else {
        let start = if work.bytes / work.files as u64 >= LARGER_FILES {
            MOST_WORKERS
        } else {
            START_WORKERS
        };
        (start, MOST_WORKERS, "MANY_INDEPENDENT_FILES")
    };
    let mut reasons = vec![reason];
    if source.disk.is_some() && source.disk == destination.disk {
        reasons.push("SOURCE_DEST_SHARE_PHYSICAL_DEVICE");
    }
    let max = max
        .min(work.files)
        .clamp(1, share(OPEN_FILES_PER_WORKER, MOST_WORKERS));
    Strategy {
        start: start.clamp(1, max),
        max,
        // A server may not save every file when asked through one of them.
        group_files: if destination.local == Some(true) {
            share(OPEN_FILES_PER_GROUP_FILE, LARGEST_GROUP)
        } else {
            1
        },
        reasons,
    }
}

const WINDOW: Duration = Duration::from_secs(1);
const WINDOW_FILES: u64 = 32;
const WINDOW_BYTES: u64 = 64 * 1024 * 1024;
/// What one file costs besides its bytes, so that small and large files compare.
const FILE_COST: u64 = 256 * 1024;
const WORTHWHILE_GAIN: f64 = 1.15;
const SERIOUS_LOSS: f64 = 0.8;
const PAUSE_WINDOWS: u32 = 8;

/// Tries more workers and keeps them only if the copy becomes clearly faster.
#[derive(Debug)]
pub struct Tuner {
    steps: Vec<usize>,
    step: usize,
    elapsed: Duration,
    files: u64,
    bytes: u64,
    /// The score before the step being tried.
    trying_from: Option<f64>,
    best: f64,
    low_windows: u32,
    pause: u32,
}
impl Tuner {
    pub fn new(strategy: &Strategy) -> Self {
        let mut steps: Vec<usize> = [1, 2, 4, 8, 16]
            .into_iter()
            .filter(|&workers| workers < strategy.max)
            .chain([strategy.start, strategy.max])
            .collect();
        steps.sort_unstable();
        steps.dedup();
        if strategy.start == strategy.max {
            steps = vec![strategy.max];
        }
        Self {
            step: steps
                .iter()
                .position(|&workers| workers == strategy.start)
                .unwrap_or(0),
            steps,
            elapsed: Duration::ZERO,
            files: 0,
            bytes: 0,
            trying_from: None,
            best: 0.0,
            low_windows: 0,
            pause: 0,
        }
    }
    pub fn workers(&self) -> usize {
        self.steps[self.step]
    }
    /// Add what was copied since the last call. Returns a reason code when the
    /// number of workers is reduced because the copy slowed down.
    pub fn record(&mut self, elapsed: Duration, files: u64, bytes: u64) -> Option<&'static str> {
        self.elapsed += elapsed;
        self.files += files;
        self.bytes += bytes;
        if self.elapsed < WINDOW || (self.files < WINDOW_FILES && self.bytes < WINDOW_BYTES) {
            return None;
        }
        let work = self.bytes.saturating_add(self.files * FILE_COST);
        let score = work as f64 / self.elapsed.as_secs_f64();
        (self.elapsed, self.files, self.bytes) = (Duration::ZERO, 0, 0);
        if let Some(before) = self.trying_from.take() {
            if score < before * WORTHWHILE_GAIN {
                self.step -= 1;
                self.pause = PAUSE_WINDOWS;
                self.best = before;
                return None;
            }
            self.best = score;
        } else if score < self.best * SERIOUS_LOSS {
            self.low_windows += 1;
            if self.low_windows >= 2 && self.step > 0 {
                self.step -= 1;
                self.low_windows = 0;
                self.pause = PAUSE_WINDOWS;
                self.best = score;
                return Some("WORKER_COUNT_REDUCED_LATENCY");
            }
            return None;
        }
        self.low_windows = 0;
        self.best = self.best.max(score);
        if self.pause > 0 {
            self.pause -= 1;
        } else if self.step + 1 < self.steps.len() {
            self.trying_from = Some(score);
            self.step += 1;
        }
        None
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn drive(medium: Medium, disk: &str) -> Device {
        Device {
            medium,
            local: Some(true),
            disk: Some(disk.into()),
        }
    }
    const MANY: Workload = Workload {
        files: 1000,
        bytes: 1000,
    };
    fn chosen(work: Workload, from: &Device, to: &Device) -> (usize, usize, Vec<&'static str>) {
        let strategy = choose(&work, from, to, 10_000, None);
        (strategy.start, strategy.max, strategy.reasons)
    }

    #[test]
    fn strategy_follows_the_workload_and_drives() {
        let (a, b) = (
            drive(Medium::SolidState, "disk0"),
            drive(Medium::SolidState, "disk4"),
        );
        let one = |bytes| Workload { files: 1, bytes };
        assert_eq!(
            chosen(one(LARGE_FILE), &a, &b),
            (1, 1, vec!["ONE_LARGE_FILE_SEQUENTIAL"])
        );
        assert_eq!(
            chosen(one(LARGE_FILE - 1), &a, &b),
            (1, 1, vec!["ONE_FILE_SEQUENTIAL"])
        );
        assert_eq!(
            chosen(MANY, &a, &b),
            (4, 16, vec!["MANY_INDEPENDENT_FILES"])
        );
        assert_eq!(
            chosen(MANY, &a, &a),
            (
                4,
                16,
                vec![
                    "MANY_INDEPENDENT_FILES",
                    "SOURCE_DEST_SHARE_PHYSICAL_DEVICE"
                ]
            )
        );
        let spinning = drive(Medium::Rotational, "disk5");
        for (from, to) in [(&a, &spinning), (&spinning, &a)] {
            assert_eq!(chosen(MANY, from, to), (1, 1, vec!["ROTATIONAL_DEVICE"]));
        }
        let mut network = b.clone();
        network.local = Some(false);
        let mut unsure = b.clone();
        unsure.local = None;
        for other in [Device::unknown(), network, unsure] {
            for (from, to) in [(&a, &other), (&other, &a)] {
                assert_eq!(
                    chosen(MANY, from, to),
                    (1, 1, vec!["CAPABILITY_UNCERTAIN_FALLBACK"])
                );
            }
        }
        let three = Workload { files: 3, bytes: 3 };
        assert_eq!(chosen(three, &a, &b).1, 3);
    }

    #[test]
    fn a_requested_number_overrides_the_drives_but_not_the_open_file_limit() {
        let mut unknown = Device::unknown();
        unknown.local = Some(true);
        let with = |open_files, requested| {
            let strategy = choose(&MANY, &unknown, &unknown, open_files, requested);
            (strategy.start, strategy.max, strategy.group_files)
        };
        assert_eq!(with(10_000, Some(9)), (9, 9, 32));
        assert_eq!(with(256, Some(16)), (8, 8, 15));
        assert_eq!(with(40, Some(16)), (1, 1, 1));
        assert_eq!(with(0, None), (1, 1, 1));
        assert_eq!(with(u64::MAX, Some(16)), (16, 16, 32));
    }

    #[test]
    fn a_flush_is_shared_only_on_a_drive_known_to_be_local() {
        let local = drive(Medium::Rotational, "disk1");
        for (known, group) in [(Some(true), 32), (Some(false), 1), (None, 1)] {
            let destination = Device {
                local: known,
                ..local.clone()
            };
            let strategy = choose(&MANY, &local, &destination, 10_000, Some(4));
            assert_eq!((strategy.group_files, strategy.max), (group, 4));
        }
    }

    #[test]
    fn larger_files_start_with_more_workers() {
        let a = drive(Medium::SolidState, "disk0");
        let start = |average: u64| {
            let bytes = 100 * average;
            chosen(Workload { files: 100, bytes }, &a, &a).0
        };
        assert_eq!(start(LARGER_FILES - 1), 4);
        assert_eq!(start(LARGER_FILES), 16);
        assert_eq!(start(u64::MAX / 100), 16);
        let few = Workload {
            files: 6,
            bytes: 6 * LARGER_FILES,
        };
        assert_eq!(chosen(few, &a, &a).0, 6);
    }

    fn tuner(start: usize, max: usize) -> Tuner {
        Tuner::new(&Strategy {
            start,
            max,
            group_files: 32,
            reasons: Vec::new(),
        })
    }
    /// Feed one window whose speed depends on the current number of workers.
    fn windows(tuner: &mut Tuner, count: usize, speed: impl Fn(usize) -> u64) -> Vec<usize> {
        (0..count)
            .map(|_| {
                let files = speed(tuner.workers());
                tuner.record(WINDOW, files, 0);
                tuner.workers()
            })
            .collect()
    }

    #[test]
    fn more_workers_are_kept_only_when_clearly_faster() {
        assert_eq!(
            windows(&mut tuner(4, 16), 5, |workers| 100 * workers as u64),
            [8, 16, 16, 16, 16]
        );
        let mut flat = tuner(4, 16);
        assert_eq!(windows(&mut flat, 9, |_| 100), [8, 4, 4, 4, 4, 4, 4, 4, 4]);
        let mut worse = tuner(4, 16);
        assert_eq!(
            windows(&mut worse, 4, |workers| 1000 / workers as u64),
            [8, 4, 4, 4]
        );
        let mut fixed = tuner(8, 8);
        assert_eq!(windows(&mut fixed, 3, |_| 100), [8, 8, 8]);
        let mut odd = tuner(4, 12);
        assert_eq!(
            windows(&mut odd, 3, |workers| 100 * workers as u64),
            [8, 12, 12]
        );
    }

    #[test]
    fn only_a_lasting_slowdown_reduces_the_workers() {
        let mut tuner = tuner(4, 16);
        windows(&mut tuner, 2, |_| 1000);
        assert_eq!(tuner.workers(), 4);
        assert_eq!(tuner.record(WINDOW, 500, 0), None);
        assert_eq!(tuner.record(WINDOW, 950, 0), None);
        assert_eq!(tuner.record(WINDOW, 500, 0), None);
        assert_eq!(tuner.workers(), 4);
        assert_eq!(
            tuner.record(WINDOW, 500, 0),
            Some("WORKER_COUNT_REDUCED_LATENCY")
        );
        assert_eq!(tuner.workers(), 2);
        // The new speed is the new normal, so it does not keep falling.
        assert_eq!(tuner.record(WINDOW, 500, 0), None);
        assert_eq!(tuner.record(WINDOW, 500, 0), None);
        assert_eq!(tuner.workers(), 2);
    }

    #[test]
    fn short_or_nearly_empty_windows_decide_nothing() {
        let mut tuner = tuner(4, 16);
        tuner.record(Duration::from_millis(900), 1000, 0);
        assert_eq!(tuner.workers(), 4);
        tuner.record(Duration::from_millis(100), 0, 0);
        assert_eq!(tuner.workers(), 8, "the pieces add up to one window");
        let mut slow = self::tuner(4, 16);
        slow.record(Duration::from_secs(5), 31, 1);
        assert_eq!(slow.workers(), 4);
        slow.record(Duration::from_secs(1), 0, WINDOW_BYTES);
        assert_eq!(slow.workers(), 8);
    }
}
