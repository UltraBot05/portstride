//! Restricted transaction for trusted source and destination directories.
//!
//! The caller must establish an explicit copy intention and trust both directory
//! chains, their ACLs and the filesystem to prevent concurrent substitutions,
//! mount changes and hostile name equivalence. The selected source descriptor
//! must be the user's intended file. Identity checks detect observed changes; they
//! do not establish those assumptions or sandbox hostile code in this process.
//! Final names are disjoint from staging names. Planning decides which other names
//! are acceptable; the filesystem's own refusal decides equivalent names at commit.
use rustix::fs::{self, AtFlags, Mode, OFlags, RenameFlags};
use sha2::{Digest, Sha256};
use std::{
    ffi::OsString,
    fs::File,
    io::{self, Read, Seek, SeekFrom, Write},
    os::{
        fd::OwnedFd,
        unix::{ffi::OsStrExt, fs::MetadataExt},
    },
    path::PathBuf,
    sync::atomic::{AtomicBool, Ordering},
};

pub(super) const BUFFER: usize = 1024 * 1024;
const DIR_FLAGS: OFlags = OFlags::RDONLY
    .union(OFlags::DIRECTORY)
    .union(OFlags::NOFOLLOW)
    .union(OFlags::CLOEXEC);

// The caller must establish trust in the parent and ancestors, including ACLs,
// and prevent concurrent entry or mount changes. Identity checks cannot prove it.
pub(super) struct Authorization<'a> {
    folders: Folders<'a>,
    source_name: &'a std::ffi::OsStr,
    final_name: &'a std::ffi::OsStr,
    component: &'a str,
    root: &'a std::path::Path,
    source_identity: std::fs::Metadata,
}
/// The open folders around one file. A commit gets them again, so that files
/// waiting for a shared flush keep few descriptors open.
#[derive(Clone, Copy)]
pub(super) struct Folders<'a> {
    pub(super) source_dir: &'a OwnedFd,
    pub(super) dir: &'a OwnedFd,
    pub(super) parent: &'a OwnedFd,
}
pub(super) struct AuthorizationRequest<'a> {
    pub(super) source_dir: &'a std::os::fd::OwnedFd,
    pub(super) source: &'a File,
    pub(super) source_name: &'a std::ffi::OsStr,
    pub(super) dir: &'a std::os::fd::OwnedFd,
    pub(super) parent: &'a std::os::fd::OwnedFd,
    pub(super) component: &'a str,
    pub(super) root: &'a std::path::Path,
    pub(super) final_name: &'a std::ffi::OsStr,
    pub(super) metadata: MetadataPolicy,
}
#[derive(Debug)]
pub(super) enum AuthorizationError {
    InvalidName,
    MetadataNotAcknowledged,
    UnsupportedSource,
    SourceChanged,
    DestinationChanged,
    DestinationConflict,
    DestinationAccessUnknownOrDenied,
    Io(io::Error),
}
impl From<io::Error> for AuthorizationError {
    fn from(error: io::Error) -> Self {
        Self::Io(error)
    }
}
impl From<rustix::io::Errno> for AuthorizationError {
    fn from(error: rustix::io::Errno) -> Self {
        Self::Io(error.into())
    }
}
impl<'a> Authorization<'a> {
    pub(super) fn authorize(request: AuthorizationRequest<'a>) -> Result<Self, AuthorizationError> {
        Self::authorize_with_probe(request, crate::probe)
    }

    fn authorize_with_probe(
        request: AuthorizationRequest<'a>,
        probe: impl FnOnce(&std::path::Path) -> portstride_engine::Capabilities,
    ) -> Result<Self, AuthorizationError> {
        if !valid_name(std::ffi::OsStr::new(request.component))
            || !valid_name(request.source_name)
            || !valid_final_name(request.final_name)
        {
            return Err(AuthorizationError::InvalidName);
        }
        if matches!(request.metadata, MetadataPolicy::Declined) {
            return Err(AuthorizationError::MetadataNotAcknowledged);
        }
        let entry = fs::statat(
            request.source_dir,
            request.source_name,
            AtFlags::SYMLINK_NOFOLLOW,
        )?;
        if fs::FileType::from_raw_mode(entry.st_mode) != fs::FileType::RegularFile
            || entry.st_nlink != 1
        {
            return Err(AuthorizationError::UnsupportedSource);
        }
        let source_identity = request.source.metadata()?;
        if !source_identity.is_file()
            || source_identity.nlink() != 1
            || source_identity.dev() != entry.st_dev as u64
            || source_identity.ino() != entry.st_ino
        {
            return Err(AuthorizationError::SourceChanged);
        }
        let authorization = Self {
            folders: Folders {
                source_dir: request.source_dir,
                dir: request.dir,
                parent: request.parent,
            },
            source_name: request.source_name,
            final_name: request.final_name,
            component: request.component,
            root: request.root,
            source_identity,
        };
        check_fixture(authorization.folders, authorization.component)
            .map_err(|_| AuthorizationError::DestinationChanged)?;
        let held = fs::fstat(authorization.folders.dir)?;
        let capabilities = probe(authorization.root);
        if capabilities.probe_identity != Some((held.st_dev as u64, held.st_ino)) {
            return Err(AuthorizationError::DestinationChanged);
        }
        if !destination_access_allowed(capabilities.writable, capabilities.mount_read_only) {
            return Err(AuthorizationError::DestinationAccessUnknownOrDenied);
        }
        match fs::statat(
            authorization.folders.dir,
            authorization.final_name,
            AtFlags::SYMLINK_NOFOLLOW,
        ) {
            Ok(_) => return Err(AuthorizationError::DestinationConflict),
            Err(rustix::io::Errno::NOENT) => {}
            Err(error) => return Err(error.into()),
        }
        Ok(authorization)
    }
}
pub(super) struct Request<'a> {
    authorization: Authorization<'a>,
    source_name: &'a std::ffi::OsStr,
    final_name: &'a std::ffi::OsStr,
    stage: &'a str,
    buffer_size: usize,
}
impl<'a> Request<'a> {
    // The caller must generate an unpredictable, fresh stage name for each request.
    pub(super) fn new(authorization: Authorization<'a>, stage: &'a str) -> Self {
        Self {
            source_name: authorization.source_name,
            final_name: authorization.final_name,
            authorization,
            stage,
            buffer_size: BUFFER,
        }
    }
}
#[derive(Debug)]
pub(super) struct Completed {
    pub(super) progress: Progress,
    pub(super) digest: [u8; 32],
    pub(super) metadata: MetadataProfile,
    pub(super) durability: Durability,
    pub(super) commit: CommitMethod,
}
/// How the verified stage received its final name.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(super) enum CommitMethod {
    /// The filesystem refused atomically to replace any existing entry.
    ExclusiveRename,
    /// The volume lacks exclusive rename. The final name was first reserved with
    /// an exclusively created empty file, which the rename then replaced. A
    /// program swapping that file between the last check and the rename could
    /// lose its data, and a crash there leaves an empty file at the final name.
    ReservedReplace,
}
#[derive(Debug, PartialEq, Eq)]
pub(super) enum MetadataProfile {
    BytesOnly,
}
#[derive(Debug, PartialEq, Eq)]
pub(super) enum Durability {
    StagingSyncSucceededNoPowerLossGuarantee,
}

#[derive(Debug, PartialEq, Eq)]
pub(super) enum StageDisposition {
    NotCreated,
    Removed,
    LeftUnidentified,
    CleanupFailed,
    UnknownAfterCommit,
}
/// The empty file that reserves a final name. It must never be mistaken for a copy.
#[derive(Debug, PartialEq, Eq)]
pub(super) enum ReservationDisposition {
    NotCreated,
    Removed,
    /// Not removed: the entry is no longer our empty file, or removal failed.
    LeftInPlace,
    /// It could not be established whether our empty file remains.
    Unknown,
}
#[derive(Debug, PartialEq, Eq)]
pub(super) enum CommitState {
    NotCommitted,
    Unknown,
}
#[derive(Debug, PartialEq, Eq)]
pub(super) enum FailureKind {
    Cancelled,
    /// Another file in the job failed, so this one was given up.
    Stopped,
    Error,
}
#[derive(Debug)]
struct Cancelled;
impl std::fmt::Display for Cancelled {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str("cancelled")
    }
}
impl std::error::Error for Cancelled {}
#[derive(Debug)]
struct Stopped;
impl std::fmt::Display for Stopped {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str("stopped because another item failed")
    }
}
impl std::error::Error for Stopped {}

static NOT_FAILED: AtomicBool = AtomicBool::new(false);
/// The two reasons to give up a copy that has nothing wrong with it.
#[derive(Clone, Copy)]
pub(super) struct Stop<'a> {
    user: &'a AtomicBool,
    failed: &'a AtomicBool,
}
impl<'a> Stop<'a> {
    pub(super) fn new(user: &'a AtomicBool, failed: &'a AtomicBool) -> Self {
        Self { user, failed }
    }
    pub(super) fn user(user: &'a AtomicBool) -> Self {
        Self::new(user, &NOT_FAILED)
    }
    /// The user's request wins, because it is what they expect to read.
    pub(super) fn check(self) -> io::Result<()> {
        if self.user.load(Ordering::Relaxed) {
            Err(io::Error::other(Cancelled))
        } else if self.failed.load(Ordering::Relaxed) {
            Err(io::Error::other(Stopped))
        } else {
            Ok(())
        }
    }
}
fn failure_kind(cause: &io::Error) -> FailureKind {
    if cause.get_ref().is_some_and(|inner| inner.is::<Cancelled>()) {
        FailureKind::Cancelled
    } else if cause.get_ref().is_some_and(|inner| inner.is::<Stopped>()) {
        FailureKind::Stopped
    } else {
        FailureKind::Error
    }
}
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub(super) struct Progress {
    pub(super) written: u64,
    pub(super) readback: u64,
    pub(super) verified: u64,
    pub(super) flushed: bool,
}
#[derive(Debug)]
pub(super) struct CopyFailure {
    pub(super) progress: Progress,
    pub(super) cleanup_error: Option<io::Error>,
    pub(super) kind: FailureKind,
    pub(super) cause: io::Error,
    pub(super) staging: StageDisposition,
    pub(super) reservation: ReservationDisposition,
    pub(super) commit: CommitState,
}
impl From<io::Error> for CopyFailure {
    fn from(cause: io::Error) -> Self {
        Self {
            progress: Progress::default(),
            cleanup_error: None,
            kind: failure_kind(&cause),
            cause,
            staging: StageDisposition::NotCreated,
            reservation: ReservationDisposition::NotCreated,
            commit: CommitState::NotCommitted,
        }
    }
}
impl From<rustix::io::Errno> for CopyFailure {
    fn from(cause: rustix::io::Errno) -> Self {
        io::Error::from(cause).into()
    }
}

fn same(a: &std::fs::Metadata, b: &std::fs::Metadata) -> bool {
    a.dev() == b.dev()
        && a.ino() == b.ino()
        && a.len() == b.len()
        && a.nlink() == b.nlink()
        && a.mtime() == b.mtime()
        && a.mtime_nsec() == b.mtime_nsec()
        && a.ctime() == b.ctime()
        && a.ctime_nsec() == b.ctime_nsec()
}

fn destination_access_allowed(writable: Option<bool>, read_only: Option<bool>) -> bool {
    writable == Some(true) && read_only == Some(false)
}

pub(super) fn check_limits(
    size: u64,
    available: Option<u64>,
    limit: Option<u64>,
) -> io::Result<()> {
    if available.is_some_and(|free| size > free) {
        return Err(io::Error::other("insufficient capacity"));
    }
    if limit.is_some_and(|max| size > max) {
        return Err(io::Error::other("file too large"));
    }
    Ok(())
}

#[derive(Clone, Copy)]
pub(super) enum MetadataPolicy {
    BytesOnlyAcknowledged,
    Declined,
}

pub(super) fn valid_name(name: &std::ffi::OsStr) -> bool {
    let bytes = name.as_bytes();
    !bytes.is_empty()
        && bytes != b"."
        && bytes != b".."
        && !bytes.contains(&b'/')
        && !bytes.contains(&0)
}

const STAGE_PREFIX: &str = ".portstride-";
// Keep final names out of the staging namespace and away from other files' `._` metadata.
fn valid_final_name(name: &std::ffi::OsStr) -> bool {
    let bytes = name.as_bytes();
    valid_name(name)
        && !bytes.starts_with(b"._")
        && !bytes
            .get(..STAGE_PREFIX.len())
            .is_some_and(|start| start.eq_ignore_ascii_case(STAGE_PREFIX.as_bytes()))
}

fn check_fixture(folders: Folders<'_>, component: &str) -> io::Result<()> {
    let held = fs::fstat(folders.dir)?;
    let named = fs::statat(folders.parent, component, AtFlags::SYMLINK_NOFOLLOW)?;
    if fs::FileType::from_raw_mode(named.st_mode) != fs::FileType::Directory
        || held.st_dev != named.st_dev
        || held.st_ino != named.st_ino
        || held.st_uid != rustix::process::geteuid().as_raw()
        || held.st_mode & 0o022 != 0
    {
        return Err(io::Error::other(
            "destination directory changed or is not trusted",
        ));
    }
    Ok(())
}

enum Reservation {
    None,
    Held(File),
    /// Creation failed in a way that does not prove the file is absent.
    Unknown,
}

/// Whether `name` currently refers to the open file `held`.
///
/// Both identities are read now rather than remembered: exFAT changes a file's
/// inode number when its first data is written, for the descriptor and name alike.
fn names_held(dir: &std::os::fd::OwnedFd, name: &std::ffi::OsStr, held: &File) -> io::Result<bool> {
    let held = fs::fstat(held)?;
    let named = fs::statat(dir, name, AtFlags::SYMLINK_NOFOLLOW)?;
    Ok(named.st_dev == held.st_dev && named.st_ino == held.st_ino)
}

/// Whether `name` is still our reservation and nothing has been written to it.
/// Empty exFAT files may share an inode number, so another empty file is not
/// always distinguishable; a file holding data always is.
fn names_empty_reservation(
    dir: &std::os::fd::OwnedFd,
    name: &std::ffi::OsStr,
    held: &File,
) -> io::Result<bool> {
    let named = fs::statat(dir, name, AtFlags::SYMLINK_NOFOLLOW)?;
    Ok(
        fs::FileType::from_raw_mode(named.st_mode) == fs::FileType::RegularFile
            && named.st_size == 0
            && names_held(dir, name, held)?,
    )
}

/// Commit on a volume without exclusive rename. Exclusive creation of the final
/// name decides conflicts; the rename may then replace only that empty file.
fn commit_reserved(
    target: &Target,
    stage: &File,
    hook: &mut impl FnMut(&str, &File) -> io::Result<()>,
    reservation: &mut Reservation,
    commit_unknown: &mut bool,
) -> io::Result<()> {
    let dir = &target.dir;
    let final_name = target.final_name.as_os_str();
    // Where extended attributes live in `._` files, macOS moves or removes them
    // together with their main file, so an existing one would be lost.
    let mut sidecar = std::ffi::OsString::from("._");
    sidecar.push(final_name);
    match fs::statat(dir, &sidecar, AtFlags::SYMLINK_NOFOLLOW) {
        Ok(_) => {
            return Err(io::Error::new(
                io::ErrorKind::AlreadyExists,
                "destination metadata sidecar exists",
            ));
        }
        Err(rustix::io::Errno::NOENT | rustix::io::Errno::NAMETOOLONG) => {}
        Err(error) => return Err(error.into()),
    }
    let created = fs::openat(
        dir,
        final_name,
        OFlags::WRONLY | OFlags::CREATE | OFlags::EXCL | OFlags::NOFOLLOW | OFlags::CLOEXEC,
        Mode::from_bits_truncate(0o600),
    );
    *reservation = match created {
        Ok(file) => Reservation::Held(File::from(file)),
        Err(rustix::io::Errno::EXIST) => return Err(rustix::io::Errno::EXIST.into()),
        Err(error) => {
            *reservation = Reservation::Unknown;
            return Err(error.into());
        }
    };
    let Reservation::Held(placeholder) = &*reservation else {
        return Err(io::Error::other("reservation missing"));
    };
    hook("reserved", placeholder)?;
    if !names_held(dir, target.stage.as_ref(), stage)? {
        return Err(io::Error::other("stage changed"));
    }
    if !names_empty_reservation(dir, final_name, placeholder)? {
        return Err(io::Error::other("reserved destination changed"));
    }
    // From here an error does not prove which file the final name refers to.
    *commit_unknown = true;
    #[cfg(test)]
    hook("simulate_unknown_before_replace", stage)?;
    fs::renameat(dir, target.stage.as_str(), dir, final_name)?;
    #[cfg(test)]
    hook("replaced", stage)?;
    if !names_held(dir, final_name, stage)? {
        return Err(io::Error::other("commit could not be confirmed"));
    }
    *commit_unknown = false;
    Ok(())
}

/// What a stage belongs to, kept until it is committed or removed.
struct Target {
    /// Held so that a stage can be removed even if the folder's path changes.
    dir: OwnedFd,
    source_name: OsString,
    final_name: OsString,
    component: String,
    root: PathBuf,
    stage: String,
}
/// How far a commit got, which decides what a failure may clean up.
struct Attempt {
    commit_unknown: bool,
    reservation: Reservation,
}
impl Attempt {
    fn new() -> Self {
        Self {
            commit_unknown: false,
            reservation: Reservation::None,
        }
    }
    fn fail(
        self,
        target: &Target,
        stage: &File,
        progress: Progress,
        cause: io::Error,
        hook: &mut impl FnMut(&str, &File) -> io::Result<()>,
    ) -> CopyFailure {
        if self.commit_unknown {
            return CopyFailure {
                progress,
                cleanup_error: None,
                kind: failure_kind(&cause),
                cause,
                staging: StageDisposition::UnknownAfterCommit,
                reservation: match self.reservation {
                    Reservation::None => ReservationDisposition::NotCreated,
                    Reservation::Held(_) | Reservation::Unknown => ReservationDisposition::Unknown,
                },
                commit: CommitState::Unknown,
            };
        }
        let reservation = self.reservation;
        let dir = &target.dir;
        let cleanup = hook("before_cleanup", stage);
        let (reservation, reservation_error) = match (&reservation, &cleanup) {
            (Reservation::None, _) => (ReservationDisposition::NotCreated, None),
            (Reservation::Unknown, _) => (ReservationDisposition::Unknown, None),
            (Reservation::Held(_), Err(_)) => (ReservationDisposition::LeftInPlace, None),
            (Reservation::Held(file), Ok(())) => {
                match names_empty_reservation(dir, &target.final_name, file) {
                    Ok(true) => match fs::unlinkat(dir, &target.final_name, AtFlags::empty()) {
                        Ok(()) => (ReservationDisposition::Removed, None),
                        Err(error) => (ReservationDisposition::LeftInPlace, Some(error.into())),
                    },
                    Ok(false) => (ReservationDisposition::LeftInPlace, None),
                    Err(error) => (ReservationDisposition::Unknown, Some(error)),
                }
            }
        };
        let (staging, stage_error) = match cleanup {
            Err(error) => (StageDisposition::CleanupFailed, Some(error)),
            Ok(()) => match names_held(dir, target.stage.as_ref(), stage) {
                Ok(true) => match fs::unlinkat(dir, target.stage.as_str(), AtFlags::empty()) {
                    Ok(()) => (StageDisposition::Removed, None),
                    Err(error) => (StageDisposition::CleanupFailed, Some(error.into())),
                },
                Ok(false) => (StageDisposition::LeftUnidentified, None),
                Err(error) => (StageDisposition::LeftUnidentified, Some(error)),
            },
        };
        CopyFailure {
            progress,
            cleanup_error: match (stage_error, reservation_error) {
                (Some(stage), Some(reservation)) => Some(io::Error::other(format!(
                    "staging: {stage}; reservation: {reservation}"
                ))),
                (stage, reservation) => stage.or(reservation),
            },
            kind: failure_kind(&cause),
            cause,
            staging,
            reservation,
            commit: CommitState::NotCommitted,
        }
    }
}

/// A complete, compared copy under its temporary name. It must be committed or
/// discarded; dropping it leaves the temporary file behind.
#[must_use]
pub(super) struct Staged {
    target: Target,
    source: File,
    initial: std::fs::Metadata,
    capabilities: portstride_engine::Capabilities,
    stage: File,
    digest: [u8; 32],
    progress: Progress,
}
impl Staged {
    pub(super) fn bytes(&self) -> u64 {
        self.progress.verified
    }
}

#[cfg(test)]
pub(super) fn copy(
    request: Request<'_>,
    policy: MetadataPolicy,
    cancel: &AtomicBool,
) -> Result<Completed, CopyFailure> {
    copy_with_hook(&request, policy, cancel, &mut |_, _| Ok(()))
}

/// One file through all three steps.
#[cfg(test)]
pub(super) fn copy_with_hook(
    request: &Request<'_>,
    policy: MetadataPolicy,
    cancel: &AtomicBool,
    hook: &mut impl FnMut(&str, &File) -> io::Result<()>,
) -> Result<Completed, CopyFailure> {
    let stop = Stop::user(cancel);
    let mut staged = [stage_file(request, policy, stop, hook)?];
    let flushed = flush_group(&mut staged);
    let [staged] = staged;
    match flushed {
        Ok(()) => commit_staged(staged, request.authorization.folders, stop, hook),
        Err(error) => Err(discard(staged, error, hook)),
    }
}

/// Copy the bytes to a temporary file and compare them. Nothing has the final name yet.
pub(super) fn stage_file(
    request: &Request<'_>,
    policy: MetadataPolicy,
    stop: Stop<'_>,
    hook: &mut impl FnMut(&str, &File) -> io::Result<()>,
) -> Result<Staged, CopyFailure> {
    let folders = request.authorization.folders;
    let stage_suffix = request.stage.strip_prefix(STAGE_PREFIX);
    let valid_stage = stage_suffix.is_some_and(|suffix| {
        suffix.len() == 32
            && suffix
                .bytes()
                .all(|byte| byte.is_ascii_digit() || (b'a'..=b'f').contains(&byte))
    });
    if request.source_name != request.authorization.source_name
        || request.final_name != request.authorization.final_name
        || !valid_stage
        || request.buffer_size == 0
        || request.buffer_size > BUFFER
    {
        return Err(io::Error::other("invalid filename component").into());
    }
    if matches!(policy, MetadataPolicy::Declined) {
        return Err(io::Error::other("bytes-only metadata policy not acknowledged").into());
    }
    stop.check()?;
    check_fixture(folders, request.authorization.component)?;
    let initial_entry = fs::statat(
        folders.source_dir,
        request.source_name,
        AtFlags::SYMLINK_NOFOLLOW,
    )?;
    if fs::FileType::from_raw_mode(initial_entry.st_mode) != fs::FileType::RegularFile
        || initial_entry.st_nlink != 1
    {
        return Err(io::Error::other("unsupported source").into());
    }
    let mut source = File::from(fs::openat(
        folders.source_dir,
        request.source_name,
        OFlags::RDONLY | OFlags::NONBLOCK | OFlags::NOFOLLOW | OFlags::CLOEXEC,
        Mode::empty(),
    )?);
    let initial = source.metadata()?;
    if !initial.is_file()
        || initial.nlink() != 1
        || initial.dev() != initial_entry.st_dev as u64
        || initial.ino() != initial_entry.st_ino
        || !same(&request.authorization.source_identity, &initial)
    {
        return Err(io::Error::other("source changed").into());
    }
    let initial_dir = fs::fstat(folders.dir)?;
    let capabilities = crate::probe(request.authorization.root);
    if capabilities.probe_identity != Some((initial_dir.st_dev as u64, initial_dir.st_ino)) {
        return Err(io::Error::other("destination probe identity unavailable or changed").into());
    }
    if !destination_access_allowed(capabilities.writable, capabilities.mount_read_only) {
        return Err(io::Error::other("destination is not writable").into());
    }
    check_limits(
        initial.len(),
        capabilities.available_bytes,
        capabilities.max_file_bytes,
    )?;
    stop.check()?;
    check_fixture(folders, request.authorization.component)?;
    // Before the stage exists, so that failing here leaves nothing behind.
    let held_dir = folders.dir.try_clone()?;
    let stage = File::from(fs::openat(
        folders.dir,
        request.stage,
        OFlags::RDWR | OFlags::CREATE | OFlags::EXCL | OFlags::NOFOLLOW | OFlags::CLOEXEC,
        Mode::from_bits_truncate(0o600),
    )?);
    let target = Target {
        dir: held_dir,
        source_name: request.source_name.to_owned(),
        final_name: request.final_name.to_owned(),
        component: request.authorization.component.to_owned(),
        root: request.authorization.root.to_owned(),
        stage: request.stage.to_owned(),
    };
    let buffer_size = request.buffer_size;
    let mut progress = Progress::default();
    let result: io::Result<[u8; 32]> = (|| {
        crate::acl::clear(&stage)?;
        hook("stage_created", &stage)?;
        let mut buffer = vec![0u8; buffer_size];
        let mut source_hash = Sha256::new();
        loop {
            stop.check()?;
            let count = read_chunk(&mut source, &mut buffer, stop)?;
            if count == 0 {
                break;
            }
            // A source that keeps growing must not fill the destination.
            if progress.written.saturating_add(count as u64) > initial.len() {
                return Err(io::Error::other("source changed"));
            }
            source_hash.update(&buffer[..count]);
            stop.check()?;
            hook("before_write", &stage)?;
            write_chunk(&mut &stage, &buffer[..count], stop, &mut progress.written)?;
        }
        stop.check()?;
        hook("before_sync", &stage)?;
        // Hands the bytes to the drive. The group flush later makes them permanent.
        hand_to_drive(&stage)?;
        hook("before_verify", &stage)?;
        (&stage).seek(SeekFrom::Start(0))?;
        let mut staged_hash = Sha256::new();
        loop {
            stop.check()?;
            let count = read_chunk(&mut &stage, &mut buffer, stop)?;
            if count == 0 {
                break;
            }
            staged_hash.update(&buffer[..count]);
            progress.readback += count as u64;
        }
        let digest: [u8; 32] = source_hash.finalize().into();
        let staged_digest: [u8; 32] = staged_hash.finalize().into();
        if digest != staged_digest
            || progress.written != progress.readback
            || progress.written != initial.len()
        {
            return Err(io::Error::other("verification mismatch"));
        }
        progress.verified = progress.readback;
        Ok(digest)
    })();
    match result {
        Ok(digest) => Ok(Staged {
            target,
            source,
            initial,
            capabilities,
            stage,
            digest,
            progress,
        }),
        Err(cause) => Err(Attempt::new().fail(&target, &stage, progress, cause, hook)),
    }
}

/// Every flush made by the tests: the file's inode, and whether it was a full one.
#[cfg(test)]
pub(super) static FLUSHES: std::sync::Mutex<Vec<(u64, bool)>> = std::sync::Mutex::new(Vec::new());
fn hand_to_drive(file: &File) -> io::Result<()> {
    #[cfg(test)]
    FLUSHES
        .lock()
        .unwrap()
        .push((file.metadata()?.ino(), false));
    Ok(fs::fsync(file)?)
}
fn flush_drive(file: &File) -> io::Result<()> {
    #[cfg(test)]
    FLUSHES.lock().unwrap().push((file.metadata()?.ino(), true));
    file.sync_all()
}

/// Ask the drive to save everything handed to it so far, once for the whole group.
///
/// `sync_all` is `F_FULLFSYNC` on macOS, which covers data that `fsync` already sent
/// to the same device. That is why every stage must be on one device.
pub(super) fn flush_group(group: &mut [Staged]) -> io::Result<()> {
    let Some(first) = group.first() else {
        return Ok(());
    };
    let device = first.stage.metadata()?.dev();
    for staged in group.iter() {
        if staged.stage.metadata()?.dev() != device {
            return Err(io::Error::other("staged files are on different devices"));
        }
    }
    flush_drive(&first.stage)?;
    for staged in group {
        staged.progress.flushed = true;
    }
    Ok(())
}

/// Remove the temporary file of a copy that will not be committed.
pub(super) fn discard(
    staged: Staged,
    cause: io::Error,
    hook: &mut impl FnMut(&str, &File) -> io::Result<()>,
) -> CopyFailure {
    Attempt::new().fail(&staged.target, &staged.stage, staged.progress, cause, hook)
}

/// Check everything again and give a flushed copy its final name.
pub(super) fn commit_staged(
    staged: Staged,
    folders: Folders<'_>,
    stop: Stop<'_>,
    hook: &mut impl FnMut(&str, &File) -> io::Result<()>,
) -> Result<Completed, CopyFailure> {
    let Staged {
        target,
        source,
        initial,
        capabilities,
        stage,
        digest,
        progress,
    } = staged;
    let (target, stage) = (&target, &stage);
    let mut attempt = Attempt::new();
    let result: io::Result<Completed> = (|| {
        if !progress.flushed {
            return Err(io::Error::other("copy was not flushed"));
        }
        stop.check()?;
        hook("before_commit", stage)?;
        check_fixture(folders, &target.component)?;
        let held_dir = fs::fstat(&target.dir)?;
        let current_dir = fs::fstat(folders.dir)?;
        if held_dir.st_dev != current_dir.st_dev || held_dir.st_ino != current_dir.st_ino {
            return Err(io::Error::other("destination changed"));
        }
        let reopened_dir = fs::open(&target.root, DIR_FLAGS, Mode::empty())?;
        let named_dir = fs::fstat(&reopened_dir)?;
        let current_capabilities = crate::probe(&target.root);
        if current_capabilities.probe_identity != capabilities.probe_identity
            || current_capabilities.volume_id != capabilities.volume_id
            || !destination_access_allowed(
                current_capabilities.writable,
                current_capabilities.mount_read_only,
            )
        {
            return Err(io::Error::other("destination capabilities changed"));
        }
        check_limits(initial.len(), None, current_capabilities.max_file_bytes)?;
        if held_dir.st_dev != named_dir.st_dev || held_dir.st_ino != named_dir.st_ino {
            return Err(io::Error::other("destination changed"));
        }
        let entry = fs::statat(
            folders.source_dir,
            &target.source_name,
            AtFlags::SYMLINK_NOFOLLOW,
        )?;
        if !same(&initial, &source.metadata()?)
            || entry.st_dev as u64 != initial.dev()
            || entry.st_ino != initial.ino()
        {
            return Err(io::Error::other("source changed"));
        }
        if !names_held(&target.dir, target.stage.as_ref(), stage)? {
            return Err(io::Error::other("stage changed"));
        }
        // A final spelling can alias the stage on case-folding filesystems.
        match fs::statat(&target.dir, &target.final_name, AtFlags::SYMLINK_NOFOLLOW) {
            Ok(_) => {
                return Err(io::Error::new(
                    io::ErrorKind::AlreadyExists,
                    "destination exists",
                ));
            }
            Err(rustix::io::Errno::NOENT) => {}
            Err(error) => return Err(error.into()),
        }
        stop.check()?;
        hook("commit_call", stage)?;
        #[cfg(test)]
        if let Err(error) = hook("simulate_unknown_before_rename", stage) {
            attempt.commit_unknown = true;
            return Err(error);
        }
        #[cfg(test)]
        let exclusive_rename_available = hook("simulate_no_exclusive_rename", stage).is_ok();
        #[cfg(not(test))]
        let exclusive_rename_available = true;
        let renamed = if exclusive_rename_available {
            fs::renameat_with(
                &target.dir,
                target.stage.as_str(),
                &target.dir,
                &target.final_name,
                RenameFlags::NOREPLACE,
            )
        } else {
            Err(rustix::io::Errno::NOTSUP)
        };
        let commit = match renamed {
            Ok(()) => CommitMethod::ExclusiveRename,
            // Only the volume's own refusal selects the weaker method, never its name.
            Err(rustix::io::Errno::NOTSUP) => {
                commit_reserved(
                    target,
                    stage,
                    hook,
                    &mut attempt.reservation,
                    &mut attempt.commit_unknown,
                )?;
                CommitMethod::ReservedReplace
            }
            Err(error) => {
                attempt.commit_unknown = error != rustix::io::Errno::EXIST;
                return Err(error.into());
            }
        };
        #[cfg(test)]
        if let Err(error) = hook("simulate_unknown_after_rename", stage) {
            attempt.commit_unknown = true;
            return Err(error);
        }
        // A ledger failure after successful rename must not turn a committed copy into failure.
        let _ = hook("committed", stage);
        Ok(Completed {
            progress,
            digest,
            metadata: MetadataProfile::BytesOnly,
            durability: Durability::StagingSyncSucceededNoPowerLossGuarantee,
            commit,
        })
    })();
    result.map_err(|cause| attempt.fail(target, stage, progress, cause, hook))
}

pub(super) fn write_chunk(
    writer: &mut impl Write,
    mut bytes: &[u8],
    stop: Stop<'_>,
    written: &mut u64,
) -> io::Result<()> {
    while !bytes.is_empty() {
        stop.check()?;
        match writer.write(bytes) {
            Ok(0) => return Err(io::Error::new(io::ErrorKind::WriteZero, "short write")),
            Ok(count) => {
                *written = written
                    .checked_add(count as u64)
                    .ok_or_else(|| io::Error::other("byte count overflow"))?;
                bytes = &bytes[count..];
            }
            Err(error) if error.kind() == io::ErrorKind::Interrupted => continue,
            Err(error) => return Err(error),
        }
    }
    Ok(())
}

pub(super) fn read_chunk(
    reader: &mut impl Read,
    buffer: &mut [u8],
    stop: Stop<'_>,
) -> io::Result<usize> {
    loop {
        stop.check()?;
        match reader.read(buffer) {
            Err(error) if error.kind() == io::ErrorKind::Interrupted => continue,
            result => return result,
        }
    }
}

#[cfg(test)]
#[path = "copy_fixture.rs"]
mod copy_fixture;
