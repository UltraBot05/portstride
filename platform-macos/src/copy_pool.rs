//! Runs planned jobs with a bounded number of workers.
//!
//! The calling thread hands out work, creates folders, collects results and
//! reports progress. Workers stage files. Staged files wait until a group shares
//! one full flush, after which a worker gives them their final names. Folders are
//! created in plan order, so one always exists before its contents are staged.
use crate::{
    copy_orchestrator::{Chain, Chains, ItemResult, Job, JobResult, JobState, Outcome},
    copy_transaction::{Staged, Stop, flush_group},
    job_plan::{ItemKind, Plan},
};
use portstride_engine::schedule::{Strategy, Tuner};
use std::{
    collections::HashMap,
    io,
    panic::{AssertUnwindSafe, catch_unwind},
    path::PathBuf,
    sync::{
        Arc, Mutex,
        atomic::{AtomicBool, Ordering},
        mpsc,
    },
    time::{Duration, Instant},
};

#[derive(Clone, Copy)]
pub(super) struct Limits {
    /// Files being staged, plus the group being committed, at one time. A group
    /// that waited too long is committed even if every worker is busy.
    pub(super) workers: usize,
    /// Workers to use before speed is known, at most `workers`.
    pub(super) start: usize,
    /// Files that share one flush.
    pub(super) group_files: usize,
    /// A group also closes once it holds this many bytes.
    pub(super) group_bytes: u64,
    /// A staged file waits at most this long for others to share its flush.
    pub(super) longest_wait: Duration,
}
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub(super) struct PoolProgress {
    pub(super) files_done: usize,
    pub(super) bytes_done: u64,
    pub(super) active: usize,
}
/// Called with an item's index in its job and the step it reached. An error there
/// is treated as a failure of that step.
pub(super) type Hook<'a> = &'a (dyn Fn(usize, &str) -> io::Result<()> + Sync);
/// Everything a job needs from its surroundings.
pub(super) struct Context<'a> {
    pub(super) limits: Limits,
    pub(super) cancel: &'a AtomicBool,
    pub(super) hook: Hook<'a>,
    /// Free space in the destination, if known.
    pub(super) free_space: &'a dyn Fn() -> Option<u64>,
}
/// Opens a selection's folders when its turn comes, so few stay open. On failure
/// the plan is returned to report its items.
pub(super) type Open<'a> = &'a mut dyn FnMut(PathBuf, Plan) -> Result<Job, Box<(io::Error, Plan)>>;

/// Which job, and which item in it.
type Slot = (usize, usize);
struct Waiting {
    slot: Slot,
    job: Arc<Job>,
    chain: Chain,
    staged: Staged,
}
enum Task {
    Stage {
        slot: Slot,
        job: Arc<Job>,
        chain: Chain,
    },
    Commit(Vec<Waiting>),
}
enum Event {
    Written(Slot, u64),
    Staged(Slot, Result<Box<Waiting>, Outcome>),
    /// The file's size, and what became of it.
    Finished(Slot, u64, Outcome),
    GroupDone,
}

fn stage(slot: Slot, job: Arc<Job>, chain: Chain, stop: Stop, hook: Hook, send: &dyn Fn(Event)) {
    let result = catch_unwind(AssertUnwindSafe(|| {
        job.stage_item(slot.1, &chain, stop, hook, &|bytes| {
            send(Event::Written(slot, bytes))
        })
    }))
    .unwrap_or_else(|_| Err(Outcome::crashed(false)));
    send(Event::Staged(
        slot,
        result.map(|staged| {
            Box::new(Waiting {
                slot,
                job,
                chain,
                staged,
            })
        }),
    ));
}
fn commit(group: Vec<Waiting>, cancel: &AtomicBool, hook: Hook, send: &dyn Fn(Event)) {
    // Files that are already compared are still saved when another item fails, so
    // only the user's own request stops them.
    let stop = Stop::user(cancel);
    let (mut places, mut group): (Vec<_>, Vec<_>) = group
        .into_iter()
        .map(|waiting| ((waiting.slot, waiting.job, waiting.chain), waiting.staged))
        .unzip();
    let flushed = stop.check().and_then(|()| {
        catch_unwind(AssertUnwindSafe(|| {
            if let Some((slot, ..)) = places.first() {
                hook(slot.1, "before_flush")?;
            }
            flush_group(&mut group)
        }))
        .unwrap_or_else(|_| Err(io::Error::other("internal error")))
    });
    for ((slot, job, chain), staged) in places.drain(..).zip(group) {
        let bytes = staged.bytes();
        let outcome = catch_unwind(AssertUnwindSafe(|| match &flushed {
            Ok(()) => job.commit_item(slot.1, &chain, staged, stop, hook),
            Err(error) => job.discard_item(staged, stop, error),
        }))
        .unwrap_or_else(|_| Outcome::crashed(true));
        // Close this job's folders before the result says that it is finished.
        drop(job);
        send(Event::Finished(slot, bytes, outcome));
    }
    send(Event::GroupDone);
}

/// One job's items and results. The job is dropped, closing its folders, once
/// every item has a result.
struct Run {
    job: Arc<Job>,
    chains: Chains,
    outcomes: Vec<Option<Outcome>>,
    missing: usize,
}
impl Run {
    fn new(job: Job) -> Self {
        let items = job.plan().items().len();
        Self {
            chains: Chains::new(job.plan()),
            job: Arc::new(job),
            outcomes: std::iter::repeat_with(|| None).take(items).collect(),
            missing: items,
        }
    }
}
fn results(plan: &Plan, outcomes: impl IntoIterator<Item = Outcome>) -> Vec<ItemResult> {
    plan.items()
        .iter()
        .zip(outcomes)
        .map(|(item, outcome)| ItemResult {
            source_path: item.source_path().to_vec(),
            path: item.path().to_vec(),
            outcome,
        })
        .collect()
}
/// Results for a job that never started: the first item says why.
fn unstarted(plan: &Plan, state: JobState, first: Outcome) -> JobResult {
    let rest = std::iter::repeat_with(|| Outcome::NotAttempted);
    JobResult {
        outcomes: results(plan, std::iter::once(first).chain(rest)),
        state,
    }
}

struct Coordinator<'a, 'b> {
    context: &'a Context<'b>,
    failed: &'a AtomicBool,
    tasks: mpsc::Sender<Task>,
    selections: std::iter::Enumerate<std::vec::IntoIter<(PathBuf, Plan)>>,
    open: Open<'a>,
    progress: &'a mut dyn FnMut(PoolProgress),
    done: PoolProgress,
    tuner: Tuner,
    measured: Instant,
    runs: HashMap<usize, Run>,
    results: Vec<Option<JobResult>>,
    /// The next item to start.
    next: Option<Slot>,
    stopped: bool,
    /// Planned and written bytes of files being staged.
    staging: HashMap<Slot, (u64, u64)>,
    waiting: Vec<Waiting>,
    waiting_since: Option<Instant>,
    committing: usize,
}
impl Coordinator<'_, '_> {
    /// Tell the tuner what was copied since the last call.
    fn measure(&mut self, files: usize, bytes: u64) {
        let elapsed = self.measured.elapsed();
        self.measured = Instant::now();
        self.tuner.record(elapsed, files as u64, bytes);
    }
    fn has_free_worker(&self) -> bool {
        self.active() < self.tuner.workers()
    }
    fn active(&self) -> usize {
        self.staging.len() + usize::from(self.committing > 0)
    }
    /// Move on to the next job that has items, opening its folders.
    fn next_job(&mut self) {
        self.next = None;
        while !self.stopped {
            let Some((number, (parent, plan))) = self.selections.next() else {
                return;
            };
            let job = match (self.open)(parent, plan) {
                Ok(job) => job,
                Err(failure) => {
                    let (error, plan) = *failure;
                    let state = JobState::Rejected {
                        phase: "open folders",
                        error: error.to_string(),
                    };
                    let first = Outcome::Failed {
                        phase: "open folders",
                        error: error.to_string(),
                    };
                    self.results[number] = Some(unstarted(&plan, state, first));
                    self.stop();
                    return;
                }
            };
            let first = match job.begin(self.context.cancel) {
                JobState::Ready => None,
                JobState::Cancelled => Some((JobState::Cancelled, Outcome::Cancelled)),
                JobState::Rejected { phase, error } => {
                    let first = Outcome::Failed {
                        phase,
                        error: error.clone(),
                    };
                    Some((JobState::Rejected { phase, error }, first))
                }
            };
            if let Some((state, first)) = first {
                self.results[number] = Some(unstarted(job.plan(), state, first));
                self.stop();
                return;
            }
            let run = Run::new(job);
            if run.missing == 0 {
                self.results[number] = Some(JobResult {
                    state: JobState::Ready,
                    outcomes: Vec::new(),
                });
                continue;
            }
            self.runs.insert(number, run);
            self.next = Some((number, 0));
            return;
        }
    }
    fn stop(&mut self) {
        self.failed.store(true, Ordering::Relaxed);
        self.stopped = true;
    }
    fn finish(&mut self, slot: Slot, outcome: Outcome) {
        if let Some((_, written)) = self.staging.remove(&slot) {
            self.done.bytes_done = self.done.bytes_done.saturating_sub(written);
        }
        if outcome.stops_the_job() {
            self.stop();
        }
        let Some(run) = self.runs.get_mut(&slot.0) else {
            return;
        };
        if run.outcomes[slot.1].replace(outcome).is_none() {
            run.missing -= 1;
        }
        if run.missing == 0 {
            self.close(slot.0);
        }
    }
    fn close(&mut self, number: usize) {
        if let Some(run) = self.runs.remove(&number) {
            let outcomes = run
                .outcomes
                .into_iter()
                .map(|outcome| outcome.unwrap_or(Outcome::NotAttempted));
            self.results[number] = Some(JobResult {
                state: JobState::Ready,
                outcomes: results(run.job.plan(), outcomes),
            });
        }
    }
    /// Whether the next file fits beside what files in progress still have to
    /// write. When nothing is in progress the copy's own check decides.
    fn fits(&self, bytes: u64) -> bool {
        if self.staging.is_empty() && self.waiting.is_empty() && self.committing == 0 {
            return true;
        }
        let unwritten: u64 = self
            .staging
            .values()
            .map(|(planned, written)| planned.saturating_sub(*written))
            .fold(0, u64::saturating_add);
        (self.context.free_space)().is_none_or(|free| bytes.saturating_add(unwritten) <= free)
    }
    /// Start one item. False if none can start now.
    fn start_next(&mut self) -> bool {
        let limits = self.context.limits;
        if !self.has_free_worker()
            || self.waiting.len() + self.staging.len() >= limits.group_files + limits.workers
        {
            return false;
        }
        // Opened only now, so that a missing folder cannot stop earlier files.
        if self.next.is_none() {
            self.next_job();
        }
        let Some(slot) = self.next.filter(|_| !self.stopped) else {
            return false;
        };
        if self.context.cancel.load(Ordering::Relaxed) {
            self.finish(slot, Outcome::Cancelled);
            return true;
        }
        let run = self.runs.get_mut(&slot.0).expect("the next job is open");
        let item = &run.job.plan().items()[slot.1];
        let is_file = item.kind() == ItemKind::File;
        let bytes = u64::try_from(item.stat().st_size).unwrap_or(u64::MAX);
        if !is_file {
            let job = Arc::clone(&run.job);
            let outcome = job.finish_without_copying(slot.1, &mut run.chains, self.context.hook);
            self.advance(slot);
            self.finish(slot, outcome);
            return true;
        }
        let task = run.chains.of(item).map(|chain| Task::Stage {
            slot,
            job: Arc::clone(&run.job),
            chain,
        });
        if !self.fits(bytes) {
            return false;
        }
        self.advance(slot);
        match task {
            Ok(task) => {
                self.staging.insert(slot, (bytes, 0));
                self.tasks.send(task).expect("workers outlive the job");
            }
            Err(error) => self.finish(
                slot,
                Outcome::Failed {
                    phase: "revalidate",
                    error: error.to_string(),
                },
            ),
        }
        true
    }
    fn advance(&mut self, slot: Slot) {
        let items = self.runs[&slot.0].outcomes.len();
        self.next = (slot.1 + 1 < items).then_some((slot.0, slot.1 + 1));
    }
    fn group_is_overdue(&self) -> bool {
        self.committing == 0
            && self
                .waiting_since
                .is_some_and(|since| since.elapsed() >= self.context.limits.longest_wait)
    }
    fn group_is_ready(&self, can_start: bool) -> bool {
        let limits = self.context.limits;
        self.committing == 0
            && !self.waiting.is_empty()
            && (self.waiting.len() >= limits.group_files
                || self.waiting.iter().map(|w| w.staged.bytes()).sum::<u64>() >= limits.group_bytes
                || self.group_is_overdue()
                || (self.staging.is_empty() && !can_start))
    }
    fn commit_group(&mut self) {
        let count = self
            .waiting
            .len()
            .min(self.context.limits.group_files.max(1));
        let group: Vec<_> = self.waiting.drain(..count).collect();
        self.waiting_since = (!self.waiting.is_empty()).then(Instant::now);
        self.committing = group.len();
        self.tasks
            .send(Task::Commit(group))
            .expect("workers outlive the job");
    }
    fn handle(&mut self, event: Event) {
        let before = self.done;
        match event {
            Event::Written(slot, bytes) => {
                if let Some((_, written)) = self.staging.get_mut(&slot) {
                    self.done.bytes_done += bytes.saturating_sub(*written);
                    *written = bytes.max(*written);
                }
            }
            Event::Staged(slot, Ok(waiting)) => {
                if let Some((_, written)) = self.staging.remove(&slot) {
                    self.done.bytes_done += waiting.staged.bytes().saturating_sub(written);
                }
                self.waiting_since.get_or_insert_with(Instant::now);
                self.waiting.push(*waiting);
            }
            Event::Staged(slot, Err(outcome)) => self.finish(slot, outcome),
            Event::Finished(slot, bytes, outcome) => {
                if outcome.is_committed() {
                    self.done.files_done += 1;
                } else {
                    self.done.bytes_done = self.done.bytes_done.saturating_sub(bytes);
                }
                self.finish(slot, outcome);
            }
            Event::GroupDone => self.committing = 0,
        }
        self.measure(
            self.done.files_done - before.files_done,
            self.done.bytes_done.saturating_sub(before.bytes_done),
        );
        self.done.active = self.active();
        (self.progress)(self.done);
    }
    fn run(&mut self, events: &mpsc::Receiver<Event>) {
        loop {
            // A full group goes first, so that finished files are saved promptly.
            if self.group_is_overdue() || (self.group_is_ready(true) && self.has_free_worker()) {
                self.commit_group();
            }
            if self.start_next() {
                continue;
            }
            if self.group_is_ready(false) && self.has_free_worker() {
                self.commit_group();
            }
            if self.active() == 0 {
                break;
            }
            let wait = match self.waiting_since {
                Some(since) if self.committing == 0 => self
                    .context
                    .limits
                    .longest_wait
                    .saturating_sub(since.elapsed()),
                // Nothing to do until a worker reports.
                _ => Duration::from_secs(60),
            };
            match events.recv_timeout(wait.max(Duration::from_millis(1))) {
                Ok(event) => self.handle(event),
                Err(mpsc::RecvTimeoutError::Timeout) => {}
                Err(mpsc::RecvTimeoutError::Disconnected) => break,
            }
        }
        // Every item gets a result, whatever stopped the job.
        let open: Vec<usize> = self.runs.keys().copied().collect();
        for number in open {
            self.close(number);
        }
        for (number, (_, plan)) in self.selections.by_ref() {
            self.results[number] = Some(unstarted(&plan, JobState::Ready, Outcome::NotAttempted));
        }
    }
}

/// Copy every selection. Results follow the order of the selections and plans,
/// whatever order the work finished in.
pub(super) fn run_jobs(
    selections: Vec<(PathBuf, Plan)>,
    open: Open<'_>,
    context: &Context<'_>,
    progress: &mut dyn FnMut(PoolProgress),
) -> Vec<JobResult> {
    let failed = AtomicBool::new(false);
    let (tasks, queue) = mpsc::channel::<Task>();
    let queue = Mutex::new(queue);
    let (events, received) = mpsc::channel::<Event>();
    let results = std::iter::repeat_with(|| None)
        .take(selections.len())
        .collect();
    std::thread::scope(|scope| {
        // One more than the workers, for a group that waited too long.
        for _ in 0..=context.limits.workers.max(1) {
            let events = events.clone();
            let (queue, failed) = (&queue, &failed);
            let (cancel, hook) = (context.cancel, context.hook);
            scope.spawn(move || {
                // The receiver only goes away once the job is over.
                let send = |event| drop(events.send(event));
                loop {
                    let task = match queue.lock() {
                        Ok(queue) => queue.recv(),
                        Err(_) => return,
                    };
                    match task {
                        Ok(Task::Stage { slot, job, chain }) => {
                            stage(slot, job, chain, Stop::new(cancel, failed), hook, &send);
                        }
                        Ok(Task::Commit(group)) => commit(group, cancel, hook, &send),
                        Err(_) => return,
                    }
                }
            });
        }
        drop(events);
        let mut coordinator = Coordinator {
            context,
            failed: &failed,
            tasks,
            selections: selections.into_iter().enumerate(),
            open,
            progress,
            done: PoolProgress::default(),
            tuner: Tuner::new(&Strategy {
                start: context.limits.start,
                max: context.limits.workers,
                group_files: context.limits.group_files,
                reasons: Vec::new(),
            }),
            measured: Instant::now(),
            runs: HashMap::new(),
            results,
            next: None,
            stopped: false,
            staging: HashMap::new(),
            waiting: Vec::new(),
            waiting_since: None,
            committing: 0,
        };
        coordinator.run(&received);
        coordinator
            .results
            .into_iter()
            .map(|result| result.expect("every selection has a result"))
            .collect()
    })
}
