//! Tests for how the pool orders, groups, limits and stops work.
use super::{
    tests::{CONVENTIONAL, create_fixture_dir, create_fixture_file, setup},
    *,
};
use crate::{
    copy_pool::PoolProgress,
    job_plan::{NameBehavior, plan_selection},
};
use std::{
    collections::BTreeSet,
    sync::{Condvar, Mutex, atomic::AtomicUsize},
    time::Duration,
};

const NO_FREE_SPACE_LIMIT: &dyn Fn() -> Option<u64> = &|| None;
fn limits(workers: usize, group_files: usize) -> Limits {
    Limits {
        workers,
        start: workers,
        group_files,
        group_bytes: u64::MAX,
        // Tests must not depend on the speed of the machine.
        longest_wait: Duration::MAX,
    }
}
/// A job copying files `f000`, `f001` and so on, each holding its own number.
fn numbered_files(count: usize) -> (PathBuf, FixtureJob) {
    let (root, source, destination) = setup();
    for number in 0..count {
        let path = root.join("source").join(format!("f{number:03}"));
        create_fixture_file(&root, &path, number.to_string());
    }
    let plan = crate::job_plan::plan_tree(&source, &destination, CONVENTIONAL).unwrap();
    let fixture = open_dir(&root).unwrap();
    let job = FixtureJob {
        root: root.clone(),
        manifest: fixture_manifest(&fixture).unwrap(),
        fixture,
        source,
        destination,
        plan,
        metadata: MetadataPolicy::BytesOnlyAcknowledged,
    };
    (root, job)
}
fn copied_names(root: &Path) -> BTreeSet<String> {
    std::fs::read_dir(root.join("destination"))
        .unwrap()
        .map(|entry| entry.unwrap().file_name().into_string().unwrap())
        .collect()
}
/// Exactly the files reported as copied exist, complete, and nothing else does.
fn assert_consistent(root: &Path, result: &JobResult) {
    let reported: BTreeSet<String> = result
        .outcomes
        .iter()
        .filter(|item| item.outcome.is_committed())
        .map(|item| item.path[0].clone().into_string().unwrap())
        .collect();
    assert_eq!(copied_names(root), reported);
    for name in reported {
        assert_eq!(
            std::fs::read(root.join("destination").join(&name)).unwrap(),
            std::fs::read(root.join("source").join(&name)).unwrap()
        );
    }
}
/// Waits for a condition, but fails instead of hanging.
#[derive(Default)]
struct Gate(Mutex<usize>, Condvar);
impl Gate {
    fn arrive(&self) {
        *self.0.lock().unwrap() += 1;
        self.1.notify_all();
    }
    fn wait_for(&self, count: usize) -> io::Result<()> {
        let (_guard, waited) = self
            .1
            .wait_timeout_while(self.0.lock().unwrap(), Duration::from_secs(90), |arrived| {
                *arrived < count
            })
            .unwrap();
        if waited.timed_out() {
            return Err(io::Error::other("nothing else happened meanwhile"));
        }
        Ok(())
    }
}

#[test]
fn many_single_file_selections_share_one_flush() {
    let (root, source, destination) = setup();
    let selections = (0..40)
        .map(|number| {
            let name = format!("f{number}");
            create_fixture_file(&root, &root.join("source").join(&name), &name);
            let plan = plan_selection(
                &source,
                OsStr::new(&name),
                &destination,
                NameBehavior::Portable,
                1000,
                &AtomicBool::new(false),
            )
            .unwrap();
            (root.join("source"), plan)
        })
        .collect();
    let flushes = AtomicUsize::new(0);
    let target = Destination::open(root.join("destination")).unwrap();
    let results = run_jobs(
        selections,
        &mut |parent, plan| {
            let source = Arc::new(open_dir(&parent).unwrap());
            Ok(Job::selected(parent, source, &target, plan))
        },
        &Context {
            limits: limits(1, 32),
            cancel: &AtomicBool::new(false),
            hook: &|_, phase| {
                flushes.fetch_add(usize::from(phase == "before_flush"), Ordering::Relaxed);
                Ok(())
            },
            free_space: NO_FREE_SPACE_LIMIT,
        },
        &mut |_| {},
    );
    assert_eq!(flushes.into_inner(), 2);
    assert_eq!(results.len(), 40);
    for (number, result) in results.iter().enumerate() {
        assert!(result.success(), "{result:?}");
        assert_eq!(
            result.outcomes[0].path,
            [OsString::from(format!("f{number}"))]
        );
    }
    assert_eq!(copied_names(&root).len(), 40);
}

#[test]
fn results_keep_plan_order() {
    let (root, source, destination) = setup();
    for directory in ["a", "a/b", "c"] {
        create_fixture_dir(&root, &root.join("source").join(directory));
        for number in 0..4 {
            let path = root.join("source").join(directory).join(number.to_string());
            create_fixture_file(&root, &path, directory);
        }
    }
    std::os::unix::fs::symlink("missing", root.join("source/a/link")).unwrap();
    let plan = crate::job_plan::plan_tree(&source, &destination, CONVENTIONAL).unwrap();
    let expected: Vec<_> = plan
        .items()
        .iter()
        .map(|item| item.path().to_vec())
        .collect();
    let fixture = open_dir(&root).unwrap();
    let job = FixtureJob {
        root: root.clone(),
        manifest: fixture_manifest(&fixture).unwrap(),
        fixture,
        source,
        destination,
        plan,
        metadata: MetadataPolicy::BytesOnlyAcknowledged,
    };
    let result = job.run_within(
        limits(4, 3),
        &AtomicBool::new(false),
        NO_FREE_SPACE_LIMIT,
        |_, _| Ok(()),
    );
    let paths: Vec<_> = result
        .outcomes
        .iter()
        .map(|item| item.path.clone())
        .collect();
    assert_eq!(paths, expected);
    let summary = result.summary();
    assert_eq!(
        (
            summary.committed,
            summary.directories_created,
            summary.unsupported
        ),
        (12, 3, 1),
        "{result:?}"
    );
}

#[test]
fn a_group_closes_when_it_holds_enough_bytes() {
    let (root, mut job) = numbered_files(0);
    for (name, size) in [("a", 1), ("b", 2 * 1024 * 1024), ("c", 1)] {
        create_fixture_file(&root, &root.join("source").join(name), vec![7; size]);
    }
    job.source = open_dir(&root.join("source")).unwrap();
    job.plan = crate::job_plan::plan_tree(&job.source, &job.destination, CONVENTIONAL).unwrap();
    let flushes = AtomicUsize::new(0);
    let mut limits = limits(1, 32);
    limits.group_bytes = 1024 * 1024;
    let result = job.run_within(
        limits,
        &AtomicBool::new(false),
        NO_FREE_SPACE_LIMIT,
        |_, phase| {
            flushes.fetch_add(usize::from(phase == "before_flush"), Ordering::Relaxed);
            Ok(())
        },
    );
    assert_eq!(result.committed(), 3, "{result:?}");
    assert_eq!(flushes.into_inner(), 2);
}

#[test]
fn a_failed_flush_commits_nothing_in_the_group() {
    let (root, job) = numbered_files(6);
    let result = job.run_within(
        limits(2, 6),
        &AtomicBool::new(false),
        NO_FREE_SPACE_LIMIT,
        |_, phase| {
            if phase == "before_flush" {
                return Err(io::Error::other("simulated drive error"));
            }
            Ok(())
        },
    );
    assert_eq!(result.summary().failed, 6, "{result:?}");
    assert!(copied_names(&root).is_empty());
}

#[test]
fn workers_overlap() {
    let (_, job) = numbered_files(4);
    let together = Gate::default();
    let result = job.run_within(
        limits(4, 4),
        &AtomicBool::new(false),
        NO_FREE_SPACE_LIMIT,
        |_, phase| {
            if phase == "before_write" {
                together.arrive();
                return together.wait_for(4);
            }
            Ok(())
        },
    );
    assert!(result.success(), "{result:?}");
}

#[test]
fn never_more_than_the_limit() {
    let (_, job) = numbered_files(60);
    let (now, most) = (AtomicUsize::new(0), AtomicUsize::new(0));
    let result = job.run_within(
        limits(4, 8),
        &AtomicBool::new(false),
        NO_FREE_SPACE_LIMIT,
        |_, phase| {
            match phase {
                "stage_created" => {
                    most.fetch_max(now.fetch_add(1, Ordering::SeqCst) + 1, Ordering::SeqCst);
                    std::thread::sleep(Duration::from_millis(1));
                }
                "before_verify" => {
                    now.fetch_sub(1, Ordering::SeqCst);
                }
                _ => {}
            }
            Ok(())
        },
    );
    assert!(result.success(), "{result:?}");
    assert!(most.into_inner() <= 4);
}

#[test]
fn staging_waits_when_two_groups_are_pending() {
    let (_, job) = numbered_files(40);
    let (staged, most) = (AtomicUsize::new(0), AtomicUsize::new(0));
    let started = Gate::default();
    let held = AtomicBool::new(false);
    let result = job.run_within(
        limits(4, 4),
        &AtomicBool::new(false),
        NO_FREE_SPACE_LIMIT,
        |_, phase| {
            if phase == "before_verify" {
                staged.fetch_add(1, Ordering::SeqCst);
                started.arrive();
            }
            if phase == "before_flush" && !held.swap(true, Ordering::SeqCst) {
                started.wait_for(5)?;
                // Time for too many to start, if nothing prevented it.
                std::thread::sleep(Duration::from_millis(300));
                most.store(staged.load(Ordering::SeqCst), Ordering::SeqCst);
            }
            Ok(())
        },
    );
    assert!(result.success(), "{result:?}");
    // One group being saved, one that filled meanwhile, and one file per worker.
    assert!((5..=12).contains(&most.into_inner()));
}

#[test]
fn small_files_finish_while_a_large_one_copies() {
    let (_, job) = numbered_files(41);
    let mut limits = limits(2, 32);
    limits.longest_wait = Duration::from_millis(50);
    let finished = Gate::default();
    let result = job.run_within(
        limits,
        &AtomicBool::new(false),
        NO_FREE_SPACE_LIMIT,
        |index, phase| {
            match phase {
                "before_write" if index == 0 => finished.wait_for(40)?,
                "committed" => finished.arrive(),
                _ => {}
            }
            Ok(())
        },
    );
    assert!(result.success(), "{result:?}");
}

#[test]
fn one_failure_stops_the_rest_cleanly() {
    let (root, job) = numbered_files(40);
    let result = job.run_within(
        limits(4, 4),
        &AtomicBool::new(false),
        NO_FREE_SPACE_LIMIT,
        |index, phase| {
            if index == 9 && phase == "before_write" {
                return Err(io::Error::other("simulated"));
            }
            Ok(())
        },
    );
    let summary = result.summary();
    assert_eq!(summary.failed, 1, "{result:?}");
    assert!(summary.not_attempted > 0);
    assert_eq!(
        summary.committed + summary.stopped + summary.not_attempted + 1,
        40
    );
    assert_consistent(&root, &result);
}

#[test]
fn a_file_in_progress_is_stopped_by_another_failure() {
    let (root, job) = numbered_files(2);
    let started = Gate::default();
    let result = job.run_within(
        limits(2, 2),
        &AtomicBool::new(false),
        NO_FREE_SPACE_LIMIT,
        |index, phase| {
            if phase == "before_write" {
                started.arrive();
                started.wait_for(2)?;
                if index == 0 {
                    return Err(io::Error::other("simulated"));
                }
                // Time for the failure to be reported before this file continues.
                std::thread::sleep(Duration::from_secs(1));
            }
            Ok(())
        },
    );
    assert!(matches!(
        result.outcomes[0].outcome,
        Outcome::TransactionFailed(_)
    ));
    assert!(
        matches!(result.outcomes[1].outcome, Outcome::Stopped(_)),
        "{result:?}"
    );
    assert_consistent(&root, &result);
}

#[test]
fn files_already_compared_are_saved_when_a_later_one_fails() {
    let (root, job) = numbered_files(10);
    let result = job.run_within(
        limits(1, 32),
        &AtomicBool::new(false),
        NO_FREE_SPACE_LIMIT,
        |index, phase| {
            if index == 5 && phase == "before_write" {
                return Err(io::Error::other("simulated"));
            }
            Ok(())
        },
    );
    assert_eq!(result.summary().committed, 5, "{result:?}");
    assert_eq!(result.summary().not_attempted, 4);
    assert_consistent(&root, &result);
}

#[test]
fn cancelling_with_many_in_flight_leaves_nothing_unfinished() {
    for phase_to_cancel in ["before_write", "before_flush", "before_commit"] {
        let (root, job) = numbered_files(30);
        let cancel = AtomicBool::new(false);
        let result = job.run_within(
            limits(4, 6),
            &cancel,
            NO_FREE_SPACE_LIMIT,
            |index, phase| {
                if phase == phase_to_cancel && index >= 6 {
                    cancel.store(true, Ordering::Relaxed);
                }
                Ok(())
            },
        );
        let summary = result.summary();
        assert!(summary.cancelled > 0, "{phase_to_cancel}: {result:?}");
        assert_eq!(summary.failed, 0, "{phase_to_cancel}: {result:?}");
        assert_consistent(&root, &result);
    }
}

#[test]
fn a_crash_in_a_worker_is_a_failure() {
    for phase_to_crash in ["before_write", "commit_call", "before_flush"] {
        let (root, job) = numbered_files(6);
        let result = job.run_within(
            limits(2, 3),
            &AtomicBool::new(false),
            NO_FREE_SPACE_LIMIT,
            |index, phase| {
                assert!(
                    phase != phase_to_crash || (index != 2 && phase != "before_flush"),
                    "simulated crash"
                );
                Ok(())
            },
        );
        assert!(result.summary().failed >= 1, "{result:?}");
        assert!(!result.success());
        for item in &result.outcomes {
            let name = item.path[0].to_str().unwrap();
            assert_eq!(
                item.outcome.is_committed(),
                root.join("destination").join(name).exists(),
                "{phase_to_crash}: {name}"
            );
        }
    }
}

#[test]
fn files_that_fit_only_one_at_a_time_do_not_overlap() {
    let (root, mut job) = numbered_files(0);
    for name in ["a", "b", "c"] {
        create_fixture_file(&root, &root.join("source").join(name), [7; 60]);
    }
    job.source = open_dir(&root.join("source")).unwrap();
    job.plan = crate::job_plan::plan_tree(&job.source, &job.destination, CONVENTIONAL).unwrap();
    let (now, most) = (AtomicUsize::new(0), AtomicUsize::new(0));
    let result = job.run_within(
        limits(3, 3),
        &AtomicBool::new(false),
        &|| Some(100),
        |_, phase| {
            if phase == "stage_created" {
                most.fetch_max(now.fetch_add(1, Ordering::SeqCst) + 1, Ordering::SeqCst);
                std::thread::sleep(Duration::from_millis(30));
            } else if phase == "before_sync" {
                now.fetch_sub(1, Ordering::SeqCst);
            }
            Ok(())
        },
    );
    assert!(result.success(), "{result:?}");
    assert_eq!(most.into_inner(), 1);
}

#[test]
fn progress_never_counts_a_failed_file() {
    let (root, job) = numbered_files(12);
    let FixtureJob {
        root: _,
        fixture,
        manifest,
        source,
        destination,
        plan,
        metadata,
    } = job;
    let mut parts = Some((fixture, manifest, source, destination));
    let mut last = PoolProgress::default();
    let results = run_jobs(
        vec![(root.clone(), plan)],
        &mut |root, plan| {
            let (fixture, manifest, source, destination) = parts.take().unwrap();
            Ok(Job {
                roots: Roots::Fixture {
                    root,
                    fixture,
                    manifest,
                },
                source: Arc::new(source),
                destination: Arc::new(destination),
                plan,
                metadata,
            })
        },
        &Context {
            limits: limits(3, 4),
            cancel: &AtomicBool::new(false),
            hook: &|index, phase| {
                if index == 11 && phase == "before_sync" {
                    return Err(io::Error::other("simulated"));
                }
                Ok(())
            },
            free_space: NO_FREE_SPACE_LIMIT,
        },
        &mut |progress| last = progress,
    );
    let summary = results[0].summary();
    assert_eq!(last.files_done, summary.committed);
    // Files 0 to 9 hold one digit each, and 10 and 11 hold two.
    assert_eq!(last.active, 0);
    let copied: u64 = results[0]
        .outcomes
        .iter()
        .filter(|item| item.outcome.is_committed())
        .map(|item| item.path[0].to_str().unwrap()[1..].parse::<u64>().unwrap())
        .map(|number| if number < 10 { 1 } else { 2 })
        .sum();
    assert_eq!(last.bytes_done, copied, "{results:?}");
}

#[test]
fn every_file_reaches_the_drive_before_the_one_full_flush() {
    use std::os::unix::fs::MetadataExt;
    let (root, job) = numbered_files(5);
    let result = job.run_within(
        limits(2, 5),
        &AtomicBool::new(false),
        NO_FREE_SPACE_LIMIT,
        |_, _| Ok(()),
    );
    assert!(result.success(), "{result:?}");
    let inodes: BTreeSet<u64> = std::fs::read_dir(root.join("destination"))
        .unwrap()
        .map(|entry| entry.unwrap().metadata().unwrap().ino())
        .collect();
    let flushes: Vec<_> = crate::copy_transaction::FLUSHES
        .lock()
        .unwrap()
        .iter()
        .copied()
        .filter(|(inode, _)| inodes.contains(inode))
        .collect();
    let (last, first) = flushes.split_last().unwrap();
    assert!(last.1, "{flushes:?}");
    assert!(first.iter().all(|(_, full)| !full), "{flushes:?}");
    assert_eq!(
        first
            .iter()
            .map(|(inode, _)| *inode)
            .collect::<BTreeSet<_>>(),
        inodes
    );
    assert_eq!(first.len(), 5);
}

#[test]
fn one_worker_saves_waiting_files_while_a_large_one_copies() {
    let (_, job) = numbered_files(4);
    let saved = Gate::default();
    let mut limits = limits(1, 32);
    limits.longest_wait = Duration::from_millis(50);
    let result = job.run_within(
        limits,
        &AtomicBool::new(false),
        NO_FREE_SPACE_LIMIT,
        |index, phase| {
            match phase {
                "before_write" if index == 3 => saved.wait_for(3)?,
                "committed" => saved.arrive(),
                _ => {}
            }
            Ok(())
        },
    );
    assert!(result.success(), "{result:?}");
}

/// Copies one file per selection, `f0` and so on. Opening `missing` fails.
fn copy_selections(
    count: usize,
    missing: usize,
    limits: Limits,
    hook: Hook<'_>,
    progress: &mut dyn FnMut(PoolProgress),
) -> Vec<JobResult> {
    let (root, source, destination) = setup();
    let selections = (0..count)
        .map(|number| {
            let name = format!("f{number}");
            create_fixture_file(&root, &root.join("source").join(&name), &name);
            let cancel = AtomicBool::new(false);
            let name = OsStr::new(&name);
            let behavior = NameBehavior::Portable;
            let plan = plan_selection(&source, name, &destination, behavior, 1000, &cancel);
            (root.join("source"), plan.unwrap())
        })
        .collect();
    let target = Destination::open(root.join("destination")).unwrap();
    let mut opened = 0;
    run_jobs(
        selections,
        &mut |parent, plan| {
            opened += 1;
            if opened == missing + 1 {
                return Err(Box::new((io::Error::other("unplugged"), plan)));
            }
            let source = Arc::new(open_dir(&parent).unwrap());
            Ok(Job::selected(parent, source, &target, plan))
        },
        &Context {
            limits,
            cancel: &AtomicBool::new(false),
            hook,
            free_space: NO_FREE_SPACE_LIMIT,
        },
        progress,
    )
}

#[test]
fn a_missing_later_selection_does_not_affect_earlier_ones() {
    let results = copy_selections(4, 2, limits(1, 32), &|_, _| Ok(()), &mut |_| {});
    assert!(results[0].success() && results[1].success(), "{results:?}");
    assert!(matches!(
        results[2].outcomes[0].outcome,
        Outcome::Failed { .. }
    ));
    assert!(matches!(
        results[3].outcomes[0].outcome,
        Outcome::NotAttempted
    ));
}

#[test]
fn progress_drops_files_that_could_not_be_saved() {
    let mut last = PoolProgress::default();
    let fail = |_: usize, phase: &str| match phase {
        "before_flush" => Err(io::Error::other("simulated drive error")),
        _ => Ok(()),
    };
    let results = copy_selections(3, 9, limits(1, 3), &fail, &mut |now| last = now);
    assert!(results.iter().all(|result| !result.success()));
    assert_eq!(last, PoolProgress::default());
}
