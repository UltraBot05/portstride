//! Copy selected files and folders into one destination folder.
//!
//! [`prepare`] checks everything it can without writing. Running the prepared copy
//! then copies and verifies files, and stops at the first failure. Only
//! file contents are copied. Nothing is overwritten, moved or deleted, except the
//! copier's own temporary files.
use crate::{
    copy_orchestrator::{Destination, ItemResult, Job, Outcome, folder_name, open_dir},
    copy_pool::{Context, Limits, run_jobs},
    copy_transaction::{
        CommitMethod, CommitState, CopyFailure, ReservationDisposition, StageDisposition,
    },
    device::{combine, device},
    job_plan::{ItemKind, NameBehavior, Plan, PlanError, UnsupportedKind, plan_selection},
};
use portstride_engine::{
    Capabilities,
    schedule::{Device, Strategy, Workload, choose},
};
use rustix::fs;
use std::{
    collections::BTreeSet,
    ffi::OsString,
    io,
    os::{fd::OwnedFd, unix::fs::MetadataExt},
    path::{Path, PathBuf},
    sync::{
        Arc,
        atomic::{AtomicBool, Ordering},
    },
    time::Duration,
};

/// Files share one full flush of the drive until they hold this many bytes.
const GROUP_BYTES: u64 = 64 * 1024 * 1024;

/// Why a copy was refused. Nothing has been written.
#[derive(Debug)]
pub struct Refusal {
    pub path: PathBuf,
    pub reason: String,
}
fn refuse(path: impl Into<PathBuf>, reason: impl Into<String>) -> Refusal {
    Refusal {
        path: path.into(),
        reason: reason.into(),
    }
}

/// The caller's explicit acceptance that dates, permissions, ACLs, extended
/// attributes and other metadata are not copied.
pub struct MetadataLossAccepted;

pub struct Prepared {
    destination: PathBuf,
    /// Each selection's parent folder and plan. Folders are reopened, and their
    /// identity checked again, when its turn comes, so few files stay open.
    selections: Vec<(PathBuf, Plan)>,
    pub files: usize,
    pub bytes: u64,
    /// False when the volume did not report its free space.
    pub free_space_known: bool,
    strategy: Strategy,
}
impl Prepared {
    /// The real folder, after following links in the requested path.
    pub fn destination(&self) -> &Path {
        &self.destination
    }
    /// How many files will be copied at once, and why.
    pub fn strategy(&self) -> &Strategy {
        &self.strategy
    }
}
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Progress {
    pub files_done: usize,
    pub bytes_done: u64,
    /// Files being copied or saved now.
    pub active: usize,
}
#[derive(Debug, PartialEq, Eq)]
pub enum Status {
    Copied {
        bytes: u64,
        /// Committed over a reserved empty file, because the volume has no
        /// exclusive rename.
        reserved: bool,
    },
    FolderCreated,
    /// Not a regular file or folder; the reason says what it is.
    NotCopied(&'static str),
    /// A `._` file holding only metadata, whose loss the caller accepted.
    MetadataNotCopied,
    Failed(String),
    Cancelled,
    /// Given up because another item failed.
    Stopped,
    NotAttempted,
}
#[derive(Debug)]
pub struct Item {
    /// Relative to the destination folder.
    pub path: PathBuf,
    pub status: Status,
    /// Anything the copier may have left behind that needs attention.
    pub residue: Option<String>,
}
#[derive(Debug)]
pub struct Report {
    pub items: Vec<Item>,
}
impl Report {
    pub fn copied(&self) -> usize {
        self.items
            .iter()
            .filter(|item| matches!(item.status, Status::Copied { .. }))
            .count()
    }
    /// Every planned file and folder was copied, apart from metadata the caller
    /// agreed to lose, and nothing was left behind.
    pub fn complete(&self) -> bool {
        self.items.iter().all(|item| {
            item.residue.is_none()
                && matches!(
                    item.status,
                    Status::Copied { .. } | Status::FolderCreated | Status::MetadataNotCopied
                )
        })
    }
}

fn unsupported(kind: UnsupportedKind) -> &'static str {
    match kind {
        UnsupportedKind::Symlink => "symbolic link",
        UnsupportedKind::HardLink => "file with several hard links",
        UnsupportedKind::Special => "not a regular file or folder",
        UnsupportedKind::SelectedDirectory => "folder",
        UnsupportedKind::AppleDouble | UnsupportedKind::MetadataSidecar => {
            "file with a macOS metadata name"
        }
        UnsupportedKind::FolderIcon => "macOS folder icon",
    }
}
fn join(parts: &[OsString]) -> PathBuf {
    parts.iter().collect()
}
fn plan_refusal(parent: &Path, selected: &Path, error: PlanError) -> Refusal {
    match error {
        PlanError::NameNotAllowed(path) => refuse(
            parent.join(join(&path)),
            "this name cannot be copied safely to the destination",
        ),
        PlanError::CrossesVolume(path) => refuse(
            parent.join(join(&path)),
            "this folder is on another volume; select it separately",
        ),
        PlanError::EntryIo { path, phase, error } => {
            refuse(parent.join(join(&path)), format!("{phase}: {error}"))
        }
        PlanError::SelectedUnsupported(kind) => {
            refuse(selected, format!("cannot copy a {}", unsupported(kind)))
        }
        PlanError::Collision => refuse(
            selected,
            "this name already exists in the destination; rename one or choose another folder",
        ),
        PlanError::NamesDifferByCase(path) => refuse(
            parent.join(join(&path)),
            "another name in this folder differs only by case; rename one",
        ),
        PlanError::DestinationInsideSource => {
            refuse(selected, "the destination is inside this folder")
        }
        PlanError::PathTooLong(path) => refuse(
            parent.join(join(&path)),
            "its path would be too long in the destination",
        ),
        PlanError::Cancelled => refuse(selected, "stopped at your request"),
        PlanError::LimitExceeded => refuse(
            selected,
            "too many items for one selection, or more than 64 nested folders; select less at a time",
        ),
        PlanError::DirectoryAlias => refuse(selected, "it changed while it was being checked"),
        PlanError::Io(error) => refuse(selected, error.to_string()),
        PlanError::UnsupportedName | PlanError::UnknownNameBehavior => {
            refuse(selected, "unsupported name")
        }
    }
}

// Mode bits do not cover ACLs; the documentation states that limit.
fn check_destination(path: &Path) -> Result<(), Refusal> {
    let user = rustix::process::geteuid().as_raw();
    for (depth, folder) in path.ancestors().enumerate() {
        let metadata =
            std::fs::symlink_metadata(folder).map_err(|error| refuse(folder, error.to_string()))?;
        let shared = metadata.mode() & 0o022 != 0;
        let sticky = metadata.mode() & 0o1000 != 0;
        if !metadata.is_dir() {
            return Err(refuse(folder, "the destination is not a folder"));
        }
        if depth == 0 && (metadata.uid() != user || shared) {
            return Err(refuse(
                folder,
                "the destination must belong to you and not be writable by other users",
            ));
        }
        if depth > 0 && ((metadata.uid() != user && metadata.uid() != 0) || (shared && !sticky)) {
            return Err(refuse(
                folder,
                "other users can replace folders here, which is unsafe for the destination",
            ));
        }
    }
    Ok(())
}
fn check_space(
    files: &[(PathBuf, u64)],
    destination: &Path,
    capabilities: &Capabilities,
) -> Result<u64, Refusal> {
    let mut total = 0u64;
    for (path, bytes) in files {
        if capabilities.max_file_bytes.is_some_and(|max| *bytes > max) {
            return Err(refuse(
                path,
                format!(
                    "this file has {bytes} bytes, but the destination format holds at most {} per file. Choose a drive formatted as exFAT or APFS. Reformatting this one erases everything on it, so back it up first",
                    capabilities.max_file_bytes.unwrap_or_default()
                ),
            ));
        }
        total = total
            .checked_add(*bytes)
            .ok_or_else(|| refuse(path, "the total size is too large"))?;
    }
    match capabilities.available_bytes {
        Some(free) if total > free => Err(refuse(
            destination,
            format!(
                "not enough free space: {total} bytes needed, {free} available. Free some space, choose another destination or select less"
            ),
        )),
        _ => Ok(total),
    }
}

/// Check a copy without writing anything.
///
/// `workers` is the number of files to copy at once, or None to choose by the
/// drives. Setting `cancel` stops the check, which is then refused.
pub fn prepare(
    sources: &[PathBuf],
    destination: &Path,
    workers: Option<usize>,
    cancel: &AtomicBool,
) -> Result<Prepared, Refusal> {
    let requested = destination;
    let destination = std::fs::canonicalize(requested)
        .map_err(|error| refuse(requested, format!("cannot open the destination: {error}")))?;
    if folder_name(&destination).is_none() {
        return Err(refuse(destination, "this destination is not supported"));
    }
    check_destination(&destination)?;
    let open = |path: &Path| open_dir(path).map_err(|error| refuse(path, error.to_string()));
    let folder = open(&destination)?;
    let held = fs::fstat(&folder).map_err(|error| refuse(&destination, error.to_string()))?;
    let capabilities = crate::probe(&destination);
    if capabilities.probe_identity != Some((held.st_dev as u64, held.st_ino)) {
        return Err(refuse(
            destination,
            "the destination could not be identified",
        ));
    }
    if capabilities.writable != Some(true) || capabilities.mount_read_only != Some(false) {
        return Err(refuse(
            destination,
            "the destination is not known to be writable",
        ));
    }
    let behavior = match capabilities.filesystem.as_deref() {
        Some("apfs") => NameBehavior::AnyPrintable,
        _ => NameBehavior::Portable,
    };
    // The copier reopens folders by full path, which the system limits.
    let max_path_bytes =
        (libc::PATH_MAX as usize).saturating_sub(destination.as_os_str().len() + 1);
    let mut names = BTreeSet::new();
    let (mut selections, mut files) = (Vec::new(), Vec::new());
    let mut source_drive = None;
    let mut last_volume = None;
    for source in sources {
        let metadata =
            std::fs::symlink_metadata(source).map_err(|error| refuse(source, error.to_string()))?;
        if metadata.is_symlink() {
            return Err(refuse(source, "cannot copy a symbolic link"));
        }
        let path =
            std::fs::canonicalize(source).map_err(|error| refuse(source, error.to_string()))?;
        let (Some(parent), Some(name)) = (path.parent(), path.file_name()) else {
            return Err(refuse(source, "cannot copy the top of the filesystem"));
        };
        if !names.insert(name.to_string_lossy().to_lowercase()) {
            return Err(refuse(source, "another selection has the same name"));
        }
        let source_folder = open(parent)?;
        // A selected folder can be the top of another volume, so its own drive
        // counts, not its parent's.
        if last_volume != Some(metadata.dev()) {
            last_volume = Some(metadata.dev());
            let drive = if metadata.is_dir() {
                device(open(&path)?)
            } else {
                device(&source_folder)
            };
            source_drive = Some(match source_drive.take() {
                Some(other) => combine(other, drive),
                None => drive,
            });
        }
        let plan = plan_selection(
            &source_folder,
            name,
            &folder,
            behavior,
            max_path_bytes,
            cancel,
        )
        .map_err(|error| plan_refusal(parent, source, error))?;
        files.extend(
            plan.items()
                .iter()
                .filter(|item| item.kind() == ItemKind::File)
                .map(|item| {
                    let bytes = u64::try_from(item.stat().st_size).unwrap_or(u64::MAX);
                    (parent.join(join(item.path())), bytes)
                }),
        );
        selections.push((parent.to_path_buf(), plan));
    }
    let bytes = check_space(&files, &destination, &capabilities)?;
    let open_files = rustix::process::getrlimit(rustix::process::Resource::Nofile)
        .current
        .unwrap_or(u64::MAX);
    let work = Workload {
        files: files.len(),
        bytes,
    };
    let source_drive = source_drive.unwrap_or_else(Device::unknown);
    let strategy = choose(&work, &source_drive, &device(&folder), open_files, workers);
    Ok(Prepared {
        strategy,
        destination,
        selections,
        files: files.len(),
        bytes,
        free_space_known: capabilities.available_bytes.is_some(),
    })
}

fn residue(failure: &CopyFailure) -> Option<String> {
    let mut notes = Vec::new();
    if failure.commit == CommitState::Unknown {
        notes.push(
            "the result is uncertain: check whether this file exists and is complete before using it",
        );
    }
    if !matches!(
        failure.staging,
        StageDisposition::NotCreated | StageDisposition::Removed
    ) {
        notes.push("a temporary file named .portstride-… may remain beside it");
    }
    match failure.reservation {
        ReservationDisposition::NotCreated | ReservationDisposition::Removed => {}
        ReservationDisposition::LeftInPlace | ReservationDisposition::Unknown => {
            notes.push("an empty file with this name may remain; it is not a copy");
        }
    }
    (!notes.is_empty()).then(|| notes.join("; "))
}
fn describe(result: ItemResult) -> Item {
    let mut left = None;
    let status = match result.outcome {
        Outcome::DirectoryCreated => Status::FolderCreated,
        Outcome::Committed(done, ..) => Status::Copied {
            bytes: done.progress.verified,
            reserved: done.commit == CommitMethod::ReservedReplace,
        },
        Outcome::Unsupported(UnsupportedKind::MetadataSidecar) => Status::MetadataNotCopied,
        Outcome::Unsupported(kind) => Status::NotCopied(unsupported(kind)),
        Outcome::DirectoryCreationUncertain { error } => {
            left = Some("a folder with this name may have been created".to_owned());
            Status::Failed(error)
        }
        Outcome::Failed { phase, error } => Status::Failed(format!("{phase}: {error}")),
        Outcome::TransactionFailed(failure) => {
            left = residue(&failure);
            Status::Failed(failure.cause.to_string())
        }
        Outcome::CancelledTransaction(failure) => {
            left = residue(&failure);
            Status::Cancelled
        }
        Outcome::Stopped(failure) => {
            left = residue(&failure);
            Status::Stopped
        }
        Outcome::Cancelled => Status::Cancelled,
        Outcome::NotAttempted => Status::NotAttempted,
    };
    Item {
        path: join(&result.path),
        status,
        residue: left,
    }
}

fn untouched(plan: &Plan) -> Vec<Item> {
    plan.items()
        .iter()
        .map(|item| Item {
            path: join(item.path()),
            status: Status::NotAttempted,
            residue: None,
        })
        .collect()
}

impl Prepared {
    /// Copy the prepared items. Setting `cancel` stops before the next commit.
    pub fn run(
        self,
        _: MetadataLossAccepted,
        cancel: &AtomicBool,
        progress: &mut dyn FnMut(Progress),
    ) -> Report {
        let destination = match Destination::open(self.destination.clone()) {
            Ok(destination) => destination,
            Err(error) => {
                let mut items: Vec<Item> = self
                    .selections
                    .iter()
                    .flat_map(|(_, plan)| untouched(plan))
                    .collect();
                if let Some(first) = items.first_mut() {
                    first.status = Status::Failed(format!("open folders: {error}"));
                }
                return Report { items };
            }
        };
        // Files selected one by one usually share a folder, which then stays open.
        let mut last: Option<(PathBuf, Arc<OwnedFd>)> = None;
        let context = Context {
            limits: Limits {
                workers: self.strategy.max,
                start: self.strategy.start,
                group_files: self.strategy.group_files,
                group_bytes: GROUP_BYTES,
                longest_wait: Duration::from_secs(1),
            },
            cancel,
            hook: &|_, _| Ok(()),
            free_space: &|| crate::probe(&self.destination).available_bytes,
        };
        let results = run_jobs(
            self.selections,
            &mut |parent, plan| {
                let source = match &last {
                    Some((path, folder)) if *path == parent => Arc::clone(folder),
                    _ => match open_dir(&parent) {
                        Ok(folder) => Arc::new(folder),
                        Err(error) => return Err(Box::new((error, plan))),
                    },
                };
                last = Some((parent.clone(), Arc::clone(&source)));
                Ok(Job::selected(parent, source, &destination, plan))
            },
            &context,
            &mut |state| {
                progress(Progress {
                    files_done: state.files_done,
                    bytes_done: state.bytes_done,
                    active: state.active,
                })
            },
        );
        let items = results
            .into_iter()
            .flat_map(|result| result.outcomes)
            .map(describe)
            .collect();
        Report { items }
    }
}

static INTERRUPTED: AtomicBool = AtomicBool::new(false);
extern "C" fn interrupted(_: libc::c_int) {
    INTERRUPTED.store(true, Ordering::Relaxed);
}
/// Turn Ctrl-C, termination and hang-up into a flag, so a copy can remove its
/// temporary file before the process ends. A signal the parent chose to ignore,
/// as `nohup` does, stays ignored.
pub fn cancel_on_interrupt() -> io::Result<&'static AtomicBool> {
    for signal in [libc::SIGINT, libc::SIGTERM, libc::SIGHUP] {
        // SAFETY: an all-zero sigaction is valid, and the handler only stores to
        // an atomic, which is async-signal-safe.
        let result = unsafe {
            let mut action: libc::sigaction = std::mem::zeroed();
            if libc::sigaction(signal, std::ptr::null(), &mut action) == 0
                && action.sa_sigaction == libc::SIG_IGN
            {
                continue;
            }
            action = std::mem::zeroed();
            action.sa_sigaction = interrupted as extern "C" fn(libc::c_int) as usize;
            action.sa_flags = libc::SA_RESTART;
            libc::sigaction(signal, &action, std::ptr::null_mut())
        };
        if result != 0 {
            return Err(io::Error::last_os_error());
        }
    }
    Ok(&INTERRUPTED)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn cancelling_during_the_check_refuses_the_copy() {
        let mut nonce = [0; 16];
        getrandom::getrandom(&mut nonce).unwrap();
        let name = format!("portstride-check-{:032x}", u128::from_le_bytes(nonce));
        let destination = std::env::temp_dir().join(name);
        std::fs::create_dir(&destination).unwrap();
        let sources = [PathBuf::from(concat!(env!("CARGO_MANIFEST_DIR"), "/src"))];
        let refusal = |cancel| {
            prepare(&sources, &destination, None, &AtomicBool::new(cancel))
                .err()
                .map(|refusal| refusal.reason)
        };
        assert_eq!(refusal(false), None);
        assert_eq!(refusal(true).as_deref(), Some("stopped at your request"));
        std::fs::remove_dir(&destination).unwrap();
    }

    #[test]
    fn space_and_file_limits_refuse_only_known_excess() {
        let files = [(PathBuf::from("a"), 60), (PathBuf::from("b"), 50)];
        let mut capabilities = Capabilities::unknown();
        let check = |c: &Capabilities| check_space(&files, Path::new("to"), c);
        assert_eq!(check(&capabilities).unwrap(), 110);
        capabilities.available_bytes = Some(110);
        capabilities.max_file_bytes = Some(60);
        assert_eq!(check(&capabilities).unwrap(), 110);
        capabilities.available_bytes = Some(109);
        let refusal = check(&capabilities).unwrap_err();
        assert_eq!(refusal.path, Path::new("to"));
        assert!(refusal.reason.contains("Free some space"));
        capabilities.max_file_bytes = Some(59);
        let refusal = check(&capabilities).unwrap_err();
        assert_eq!(refusal.path, Path::new("a"));
        assert!(refusal.reason.contains("exFAT"));
        assert!(refusal.reason.contains("erases"));
    }
}
