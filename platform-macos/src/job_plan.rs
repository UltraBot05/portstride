use rustix::fs::{self, AtFlags, Mode, OFlags, Stat};
use std::{
    collections::{BTreeMap, BTreeSet},
    ffi::{OsStr, OsString},
    io,
    os::{fd::OwnedFd, unix::ffi::OsStrExt},
    sync::atomic::{AtomicBool, Ordering},
};

const MAX_ITEMS: usize = 10_000;
const MAX_DEPTH: usize = 64;
const MAX_COMPONENT_BYTES: usize = 255;
const DIR_FLAGS: OFlags = OFlags::RDONLY
    .union(OFlags::DIRECTORY)
    .union(OFlags::NOFOLLOW)
    .union(OFlags::CLOEXEC);

#[derive(Debug)]
pub(super) enum PlanError {
    Io(io::Error),
    UnsupportedName,
    UnknownNameBehavior,
    Collision,
    DestinationInsideSource,
    DirectoryAlias,
    EntryIo {
        path: Vec<OsString>,
        phase: &'static str,
        error: io::Error,
    },
    LimitExceeded,
    NameNotAllowed(Vec<OsString>),
    CrossesVolume(Vec<OsString>),
    NamesDifferByCase(Vec<OsString>),
    PathTooLong(Vec<OsString>),
    Cancelled,
    SelectedUnsupported(UnsupportedKind),
}
impl From<io::Error> for PlanError {
    fn from(value: io::Error) -> Self {
        Self::Io(value)
    }
}
impl From<rustix::io::Errno> for PlanError {
    fn from(value: rustix::io::Errno) -> Self {
        Self::Io(value.into())
    }
}

// This is an explicit fixture-volume assumption, not the result of a filesystem probe.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(super) enum NameBehavior {
    Unknown,
    FixtureConventionalAssumption,
    /// Printable UTF-8, for APFS destinations.
    AnyPrintable,
    /// Also avoids names that FAT-family volumes or Windows cannot represent.
    Portable,
}
fn require_name_behavior(behavior: NameBehavior) -> Result<(), PlanError> {
    match behavior {
        NameBehavior::Unknown => Err(PlanError::UnknownNameBehavior),
        _ => Ok(()),
    }
}
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(super) enum UnsupportedKind {
    Symlink,
    HardLink,
    Special,
    SelectedDirectory,
    /// A `._` file, which may hold another file's metadata. Reported, never copied.
    AppleDouble,
    /// A `._` file in AppleDouble format beside its main file: metadata macOS
    /// stores separately on volumes such as exFAT.
    MetadataSidecar,
    /// The `Icon\r` file of a folder with a custom icon. Its image is a resource
    /// fork, which is metadata, so the file has no contents worth copying.
    FolderIcon,
}
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(super) enum ItemKind {
    Directory,
    File,
    Unsupported(UnsupportedKind),
}
#[derive(Debug)]
pub(super) struct PlannedItem {
    path: Vec<OsString>,
    source_path: Vec<OsString>,
    stat: Stat,
    kind: ItemKind,
}
#[derive(Debug)]
pub(super) struct Plan {
    items: Vec<PlannedItem>,
    source_directories: BTreeMap<Vec<OsString>, Stat>,
    source_root: Stat,
    /// The source root is only the folder holding the selection, so unrelated
    /// changes in it do not matter; its identity still does.
    source_root_is_parent: bool,
    destination_root: Stat,
}

impl PlannedItem {
    pub(super) fn path(&self) -> &[OsString] {
        &self.path
    }
    pub(super) fn source_path(&self) -> &[OsString] {
        &self.source_path
    }
    pub(super) fn stat(&self) -> &Stat {
        &self.stat
    }
    pub(super) fn kind(&self) -> ItemKind {
        self.kind
    }
}
impl Plan {
    pub(super) fn items(&self) -> &[PlannedItem] {
        &self.items
    }
    pub(super) fn source_directories(&self) -> &BTreeMap<Vec<OsString>, Stat> {
        &self.source_directories
    }
    pub(super) fn source_root(&self) -> &Stat {
        &self.source_root
    }
    pub(super) fn source_root_is_parent(&self) -> bool {
        self.source_root_is_parent
    }
    pub(super) fn destination_root(&self) -> &Stat {
        &self.destination_root
    }
}

#[derive(Default)]
struct Mappings {
    paths: BTreeSet<Vec<Vec<u8>>>,
}
impl Mappings {
    fn insert(&mut self, path: &[OsString]) -> Result<(), PlanError> {
        let mut key = Vec::with_capacity(path.len());
        for part in path {
            let bytes = part.as_bytes();
            if bytes.len() > MAX_COMPONENT_BYTES
                || bytes.last() == Some(&b'.')
                || reserved_name(bytes)
                || !bytes.first().is_some_and(u8::is_ascii_alphanumeric)
                || !bytes
                    .iter()
                    .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'.' | b'_' | b'-'))
            {
                return Err(PlanError::UnsupportedName);
            }
            key.push(bytes.iter().map(u8::to_ascii_lowercase).collect());
        }
        if !self.paths.insert(key) {
            return Err(PlanError::Collision);
        }
        Ok(())
    }
}
fn reserved_name(bytes: &[u8]) -> bool {
    let base = bytes.split(|b| *b == b'.').next().unwrap_or_default();
    let folded: Vec<u8> = base.iter().map(u8::to_ascii_uppercase).collect();
    matches!(
        folded.as_slice(),
        b"CON"
            | b"PRN"
            | b"AUX"
            | b"NUL"
            | b"COM1"
            | b"COM2"
            | b"COM3"
            | b"COM4"
            | b"COM5"
            | b"COM6"
            | b"COM7"
            | b"COM8"
            | b"COM9"
            | b"LPT1"
            | b"LPT2"
            | b"LPT3"
            | b"LPT4"
            | b"LPT5"
            | b"LPT6"
            | b"LPT7"
            | b"LPT8"
            | b"LPT9"
    )
}
fn identity(st: &Stat) -> (u64, u64) {
    (st.st_dev as u64, st.st_ino)
}
fn same_snapshot(a: &Stat, b: &Stat) -> bool {
    identity(a) == identity(b)
        && a.st_mode == b.st_mode
        && a.st_nlink == b.st_nlink
        && a.st_size == b.st_size
        && a.st_mtime == b.st_mtime
        && a.st_mtime_nsec == b.st_mtime_nsec
        && a.st_ctime == b.st_ctime
        && a.st_ctime_nsec == b.st_ctime_nsec
}
fn source_kind(st: &Stat) -> ItemKind {
    match fs::FileType::from_raw_mode(st.st_mode) {
        fs::FileType::Directory => ItemKind::Directory,
        fs::FileType::RegularFile if st.st_nlink == 1 => ItemKind::File,
        fs::FileType::RegularFile => ItemKind::Unsupported(UnsupportedKind::HardLink),
        fs::FileType::Symlink => ItemKind::Unsupported(UnsupportedKind::Symlink),
        _ => ItemKind::Unsupported(UnsupportedKind::Special),
    }
}
fn open_child(parent: &OwnedFd, name: &OsStr, expected: &Stat) -> Result<OwnedFd, PlanError> {
    let fd = fs::openat(parent, name, DIR_FLAGS, Mode::empty())?;
    if identity(&fs::fstat(&fd)?) != identity(expected) {
        return Err(PlanError::DirectoryAlias);
    }
    Ok(fd)
}
fn destination_outside(source: &OwnedFd, destination: &OwnedFd) -> Result<(), PlanError> {
    let source_id = identity(&fs::fstat(source)?);
    let mut current = fs::openat(destination, ".", DIR_FLAGS, Mode::empty())?;
    for _ in 0..=MAX_DEPTH {
        let id = identity(&fs::fstat(&current)?);
        if id == source_id {
            return Err(PlanError::DestinationInsideSource);
        }
        let parent = fs::openat(&current, "..", DIR_FLAGS, Mode::empty())?;
        if identity(&fs::fstat(&parent)?) == id {
            return Ok(());
        }
        current = parent;
    }
    Err(PlanError::LimitExceeded)
}
fn destination_names(destination: &OwnedFd) -> Result<BTreeSet<Vec<u8>>, PlanError> {
    let mut names = BTreeSet::new();
    let mut count = 0;
    for entry in fs::Dir::read_from(destination)? {
        let entry = entry?;
        let bytes = entry.file_name().to_bytes();
        if bytes == b"." || bytes == b".." {
            continue;
        }
        if bytes.len() > MAX_COMPONENT_BYTES || !bytes.is_ascii() {
            return Err(PlanError::UnsupportedName);
        }
        if count >= MAX_ITEMS {
            return Err(PlanError::LimitExceeded);
        }
        count += 1;
        names.insert(bytes.iter().map(u8::to_ascii_lowercase).collect());
    }
    Ok(names)
}
fn check_absent(names: &BTreeSet<Vec<u8>>, name: &OsStr) -> Result<(), PlanError> {
    let key: Vec<u8> = name.as_bytes().iter().map(u8::to_ascii_lowercase).collect();
    if names.contains(&key) {
        Err(PlanError::Collision)
    } else {
        Ok(())
    }
}
pub(super) fn recheck_absent(destination: &OwnedFd, name: &OsStr) -> Result<(), PlanError> {
    check_absent(&destination_names(destination)?, name)
}

fn add_item(
    parent: &OwnedFd,
    path: Vec<OsString>,
    allow_sidecar: bool,
    mappings: &mut Mappings,
    items: &mut Vec<PlannedItem>,
) -> Result<(), PlanError> {
    if items.len() >= MAX_ITEMS || path.len() > MAX_DEPTH {
        return Err(PlanError::LimitExceeded);
    }
    let name = path.last().ok_or(PlanError::UnsupportedName)?;
    let main_name = name.as_bytes().strip_prefix(b"._");
    let sidecar = allow_sidecar && main_name.is_some();
    if let (true, Some(main_name)) = (sidecar, main_name) {
        // It is never written, so only the rest of its name needs checking.
        Mappings::default().insert(&[OsStr::from_bytes(main_name).to_os_string()])?;
    } else {
        mappings.insert(&path)?;
    }
    let stat = fs::statat(parent, name, AtFlags::SYMLINK_NOFOLLOW).map_err(|error| {
        PlanError::EntryIo {
            path: path.clone(),
            phase: "stat",
            error: error.into(),
        }
    })?;
    let mut kind = source_kind(&stat);
    if sidecar {
        if kind != ItemKind::File {
            return Err(PlanError::UnsupportedName);
        }
        kind = ItemKind::Unsupported(UnsupportedKind::AppleDouble);
    }
    items.push(PlannedItem {
        source_path: path.clone(),
        path,
        stat,
        kind,
    });
    Ok(())
}
pub(super) fn plan_files(
    source: &OwnedFd,
    destination: &OwnedFd,
    names: &[OsString],
    behavior: NameBehavior,
) -> Result<Plan, PlanError> {
    if names.len() > MAX_ITEMS
        || names
            .iter()
            .any(|name| name.as_bytes().len() > MAX_COMPONENT_BYTES)
    {
        return Err(PlanError::LimitExceeded);
    }
    let selections: Vec<Vec<OsString>> = names.iter().cloned().map(|name| vec![name]).collect();
    plan_selected(source, destination, &selections, behavior)
}
pub(super) fn plan_selected(
    source: &OwnedFd,
    destination: &OwnedFd,
    selections: &[Vec<OsString>],
    behavior: NameBehavior,
) -> Result<Plan, PlanError> {
    require_name_behavior(behavior)?;
    destination_outside(source, destination)?;
    let source_stat = fs::fstat(source)?;
    let destination_names = destination_names(destination)?;
    if selections.len() > MAX_ITEMS {
        return Err(PlanError::LimitExceeded);
    }
    let mut component_count = 0usize;
    for path in selections {
        component_count = component_count
            .checked_add(path.len())
            .ok_or(PlanError::LimitExceeded)?;
        if component_count > MAX_ITEMS {
            return Err(PlanError::LimitExceeded);
        }
        if path.is_empty() || path.len() > MAX_DEPTH {
            return Err(PlanError::LimitExceeded);
        }
        // Validate each component before copying or passing it to an at-style call.
        for component in path {
            Mappings::default().insert(std::slice::from_ref(component))?;
        }
    }
    let mut selections = selections.to_vec();
    selections.sort();
    let mut mappings = Mappings::default();
    let mut items = Vec::new();
    let mut source_directories = BTreeMap::new();
    let mut directory_ids = BTreeSet::from([identity(&source_stat)]);
    for path in selections {
        let mut current = fs::openat(source, ".", DIR_FLAGS, Mode::empty())?;
        let mut prefix = Vec::new();
        for name in &path[..path.len() - 1] {
            prefix.push(name.clone());
            let stat = fs::statat(&current, name, AtFlags::SYMLINK_NOFOLLOW).map_err(|error| {
                PlanError::EntryIo {
                    path: prefix.clone(),
                    phase: "stat directory",
                    error: error.into(),
                }
            })?;
            if fs::FileType::from_raw_mode(stat.st_mode) != fs::FileType::Directory {
                return Err(PlanError::DirectoryAlias);
            }
            if let Some(previous) = source_directories.get(&prefix) {
                if !same_snapshot(previous, &stat) {
                    return Err(PlanError::DirectoryAlias);
                }
            } else {
                if !directory_ids.insert(identity(&stat)) {
                    return Err(PlanError::DirectoryAlias);
                }
                source_directories.insert(prefix.clone(), stat);
            }
            current = open_child(&current, name, &stat)?;
        }
        let name = path.last().ok_or(PlanError::UnsupportedName)?.clone();
        add_item(
            &current,
            vec![name.clone()],
            false,
            &mut mappings,
            &mut items,
        )?;
        if let Some(item) = items.last_mut() {
            item.source_path = path;
            if item.kind == ItemKind::Directory {
                item.kind = ItemKind::Unsupported(UnsupportedKind::SelectedDirectory);
            }
        }
        check_absent(&destination_names, &name)?;
    }
    if !same_snapshot(&source_stat, &fs::fstat(source)?) {
        return Err(PlanError::DirectoryAlias);
    }
    Ok(Plan {
        items,
        source_directories,
        source_root: source_stat,
        source_root_is_parent: false,
        destination_root: fs::fstat(destination)?,
    })
}
pub(super) fn plan_tree(
    source: &OwnedFd,
    destination: &OwnedFd,
    behavior: NameBehavior,
) -> Result<Plan, PlanError> {
    require_name_behavior(behavior)?;
    destination_outside(source, destination)?;
    let destination_names = destination_names(destination)?;
    let root = fs::openat(source, ".", DIR_FLAGS, Mode::empty())?;
    let root_stat = fs::fstat(source)?;
    let mut stack = vec![(root, Vec::<OsString>::new(), root_stat)];
    let mut directories = BTreeSet::from([identity(&fs::fstat(source)?)]);
    let mut mappings = Mappings::default();
    let mut items = Vec::new();
    while let Some((dir, prefix, expected)) = stack.pop() {
        if !same_snapshot(&expected, &fs::fstat(&dir)?) {
            return Err(PlanError::DirectoryAlias);
        }
        let mut names = Vec::new();
        for entry in fs::Dir::read_from(&dir).map_err(|error| PlanError::EntryIo {
            path: prefix.clone(),
            phase: "open directory",
            error: error.into(),
        })? {
            let entry = entry.map_err(|error| PlanError::EntryIo {
                path: prefix.clone(),
                phase: "read directory",
                error: error.into(),
            })?;
            let bytes = entry.file_name().to_bytes();
            if bytes == b"." || bytes == b".." {
                continue;
            }
            if bytes.len() > MAX_COMPONENT_BYTES {
                return Err(PlanError::UnsupportedName);
            }
            if names.len() + items.len() >= MAX_ITEMS {
                return Err(PlanError::LimitExceeded);
            }
            use std::os::unix::ffi::OsStringExt;
            names.push(OsString::from_vec(bytes.to_vec()));
        }
        if !same_snapshot(&expected, &fs::fstat(&dir)?) {
            return Err(PlanError::DirectoryAlias);
        }
        names.sort();
        let mut children = Vec::new();
        for name in names {
            let mut path = prefix.clone();
            path.push(name.clone());
            add_item(&dir, path.clone(), true, &mut mappings, &mut items)?;
            let item = items.last().ok_or(PlanError::LimitExceeded)?;
            // A sidecar is never written, so it cannot conflict.
            let sidecar = item.kind == ItemKind::Unsupported(UnsupportedKind::AppleDouble);
            if prefix.is_empty() && !sidecar {
                check_absent(&destination_names, &name)?;
            }
            if item.kind == ItemKind::Directory {
                if !directories.insert(identity(&item.stat)) {
                    return Err(PlanError::DirectoryAlias);
                }
                if stack.len() + children.len() >= MAX_DEPTH {
                    return Err(PlanError::LimitExceeded);
                }
                let child = open_child(&dir, &name, &item.stat).map_err(|error| match error {
                    PlanError::Io(error) => PlanError::EntryIo {
                        path: path.clone(),
                        phase: "open directory",
                        error,
                    },
                    other => other,
                })?;
                children.push((child, path, item.stat));
            }
        }
        children.reverse();
        stack.extend(children);
    }
    if !same_snapshot(&root_stat, &fs::fstat(source)?) {
        return Err(PlanError::DirectoryAlias);
    }
    Ok(Plan {
        items,
        source_directories: BTreeMap::new(),
        source_root: root_stat,
        source_root_is_parent: false,
        destination_root: fs::fstat(destination)?,
    })
}

const MAX_SELECTION_ITEMS: usize = 100_000;
const MAX_SELECTION_COMPONENTS: usize = 2_000_000;

fn printable(name: &str) -> bool {
    // Bidirectional controls and line separators can make a printed name misleading.
    !name.chars().any(|c| {
        c.is_control()
            || matches!(c, '\u{61c}' | '\u{2028}' | '\u{2029}' | '\u{200e}' | '\u{200f}' | '\u{202a}'..='\u{202e}' | '\u{2066}'..='\u{2069}')
    })
}
fn name_allowed(name: &OsStr, behavior: NameBehavior) -> bool {
    let Some(text) = name.to_str() else {
        return false;
    };
    let main = text.strip_prefix("._").unwrap_or(text);
    let stage_like = text
        .get(..12)
        .is_some_and(|start| start.eq_ignore_ascii_case(".portstride-"));
    let portable = !main.ends_with(['.', ' '])
        && !main.contains(['"', '*', ':', '<', '>', '?', '|', '\\'])
        && !reserved_name(main.as_bytes());
    !main.is_empty()
        && text.encode_utf16().count() <= MAX_COMPONENT_BYTES
        && printable(text)
        && !stage_like
        && (behavior == NameBehavior::AnyPrintable || portable)
}
/// Whether anything already occupies `name`, as the filesystem itself compares
/// names. A stray `._name` counts: macOS would treat it as the new entry's metadata.
pub(super) fn occupied(destination: &OwnedFd, name: &OsStr) -> io::Result<bool> {
    let mut sidecar = OsString::from("._");
    sidecar.push(name);
    for candidate in [name, &sidecar] {
        match fs::statat(destination, candidate, AtFlags::SYMLINK_NOFOLLOW) {
            Ok(_) => return Ok(true),
            Err(rustix::io::Errno::NOENT) => {}
            Err(rustix::io::Errno::NAMETOOLONG) if candidate != name => {}
            Err(error) => return Err(error.into()),
        }
    }
    Ok(false)
}

/// Whether an AppleDouble header describes the whole file. Unexplained data could
/// be a user's own, so it must not pass as metadata.
fn apple_double_layout(header: &[u8], size: u64) -> bool {
    let word = |at: usize| {
        let bytes = header.get(at..at + 4)?;
        Some(u32::from_be_bytes(bytes.try_into().ok()?))
    };
    let Some(count) = header
        .get(24..26)
        .map(|b| usize::from(b[0]) << 8 | usize::from(b[1]))
    else {
        return false;
    };
    if word(0) != Some(0x0005_1607)
        || word(4) != Some(0x0002_0000)
        || !(1..=MAX_APPLE_DOUBLE_ENTRIES).contains(&count)
    {
        return false;
    }
    let mut described = 26 + 12 * count as u64;
    for entry in 0..count {
        let at = 26 + 12 * entry;
        let (Some(id), Some(offset), Some(length)) = (word(at), word(at + 4), word(at + 8)) else {
            return false;
        };
        let end = u64::from(offset) + u64::from(length);
        // Entry 1 is a data fork, which would be file contents.
        if !(2..=15).contains(&id) || end > size {
            return false;
        }
        described = described.max(end);
    }
    size.saturating_sub(described) <= APPLE_DOUBLE_PADDING
}
const MAX_APPLE_DOUBLE_ENTRIES: usize = 15;
const APPLE_DOUBLE_PADDING: u64 = 4096;

/// Whether a planned regular file is AppleDouble metadata. Any doubt answers no,
/// which keeps the file listed as not copied.
fn is_apple_double(directory: &OwnedFd, name: &OsStr, expected: &Stat) -> bool {
    let flags = OFlags::RDONLY | OFlags::NOFOLLOW | OFlags::NONBLOCK | OFlags::CLOEXEC;
    let Ok(file) = fs::openat(directory, name, flags, Mode::empty()) else {
        return false;
    };
    let mut header = [0; 26 + 12 * MAX_APPLE_DOUBLE_ENTRIES];
    fs::fstat(&file).is_ok_and(|stat| identity(&stat) == identity(expected))
        && rustix::io::read(&file, &mut header).is_ok_and(|count| {
            apple_double_layout(
                &header[..count],
                u64::try_from(expected.st_size).unwrap_or_default(),
            )
        })
}

struct SelectionPlanner<'a> {
    behavior: NameBehavior,
    /// Longest relative path that still fits below the destination.
    max_path_bytes: usize,
    /// Path components stored so far. Each item keeps its whole path, so this, and
    /// not only the item count, bounds memory.
    components: usize,
    cancel: &'a AtomicBool,
    items: Vec<PlannedItem>,
    directories: BTreeSet<(u64, u64)>,
}
impl SelectionPlanner<'_> {
    fn entry_error(path: &[OsString], phase: &'static str, error: io::Error) -> PlanError {
        PlanError::EntryIo {
            path: path.to_vec(),
            phase,
            error,
        }
    }
    fn add(
        &mut self,
        parent: &OwnedFd,
        path: Vec<OsString>,
        parent_device: u64,
    ) -> Result<(), PlanError> {
        if self.items.len() >= MAX_SELECTION_ITEMS || path.len() > MAX_DEPTH {
            return Err(PlanError::LimitExceeded);
        }
        if self.cancel.load(Ordering::Relaxed) {
            return Err(PlanError::Cancelled);
        }
        self.components += path.len();
        if self.components > MAX_SELECTION_COMPONENTS {
            return Err(PlanError::LimitExceeded);
        }
        if path.iter().map(|part| part.len() + 1).sum::<usize>() > self.max_path_bytes {
            return Err(PlanError::PathTooLong(path));
        }
        let name = path.last().ok_or(PlanError::UnsupportedName)?;
        let icon = path.len() > 1 && name.as_bytes() == b"Icon\r";
        if !icon && !name_allowed(name, self.behavior) {
            return Err(PlanError::NameNotAllowed(path));
        }
        let stat = fs::statat(parent, name, AtFlags::SYMLINK_NOFOLLOW)
            .map_err(|error| Self::entry_error(&path, "stat", error.into()))?;
        if stat.st_dev as u64 != parent_device {
            return Err(PlanError::CrossesVolume(path));
        }
        let mut kind = source_kind(&stat);
        if icon {
            // Only the empty file macOS creates; anything else keeps the name rule.
            if kind != ItemKind::File || stat.st_size != 0 {
                return Err(PlanError::NameNotAllowed(path));
            }
            kind = ItemKind::Unsupported(UnsupportedKind::FolderIcon);
        }
        if kind == ItemKind::File && name.as_bytes().starts_with(b"._") {
            kind = ItemKind::Unsupported(UnsupportedKind::AppleDouble);
        }
        let child = if kind == ItemKind::Directory {
            if !self.directories.insert(identity(&stat)) {
                return Err(PlanError::DirectoryAlias);
            }
            Some(
                open_child(parent, name, &stat).map_err(|error| match error {
                    PlanError::Io(error) => Self::entry_error(&path, "open directory", error),
                    other => other,
                })?,
            )
        } else {
            None
        };
        self.items.push(PlannedItem {
            source_path: path.clone(),
            path: path.clone(),
            stat,
            kind,
        });
        match child {
            Some(child) => self.add_children(&child, &path, &stat),
            None => Ok(()),
        }
    }
    fn add_children(
        &mut self,
        directory: &OwnedFd,
        path: &[OsString],
        expected: &Stat,
    ) -> Result<(), PlanError> {
        use std::os::unix::ffi::OsStringExt;
        let read_error =
            |error: rustix::io::Errno| Self::entry_error(path, "read directory", error.into());
        let mut names = Vec::new();
        for entry in fs::Dir::read_from(directory).map_err(read_error)? {
            let name = entry.map_err(read_error)?.file_name().to_bytes().to_vec();
            if name == b"." || name == b".." {
                continue;
            }
            if names.len() + self.items.len() >= MAX_SELECTION_ITEMS {
                return Err(PlanError::LimitExceeded);
            }
            names.push(OsString::from_vec(name));
        }
        names.sort();
        let mut folded = BTreeSet::new();
        for name in &names {
            let mut child = path.to_vec();
            child.push(name.clone());
            let key = child
                .last()
                .map(|name| name.to_string_lossy().to_lowercase());
            if !key.is_some_and(|key| folded.insert(key)) {
                return Err(PlanError::NamesDifferByCase(child));
            }
            let index = self.items.len();
            self.add(directory, child, expected.st_dev as u64)?;
            let has_main_file = name
                .as_bytes()
                .strip_prefix(b"._")
                .is_some_and(|main| names.binary_search(&OsStr::from_bytes(main).into()).is_ok());
            if let Some(item) = self.items.get_mut(index)
                && item.kind == ItemKind::Unsupported(UnsupportedKind::AppleDouble)
                && has_main_file
                && is_apple_double(directory, name, &item.stat)
            {
                item.kind = ItemKind::Unsupported(UnsupportedKind::MetadataSidecar);
            }
        }
        if !same_snapshot(expected, &fs::fstat(directory)?) {
            return Err(PlanError::DirectoryAlias);
        }
        Ok(())
    }
}
/// Plan one selected file or folder named `name` inside `parent`.
pub(super) fn plan_selection(
    parent: &OwnedFd,
    name: &OsStr,
    destination: &OwnedFd,
    behavior: NameBehavior,
    max_path_bytes: usize,
    cancel: &AtomicBool,
) -> Result<Plan, PlanError> {
    require_name_behavior(behavior)?;
    let source_root = fs::fstat(parent)?;
    let selected = fs::statat(parent, name, AtFlags::SYMLINK_NOFOLLOW)?;
    match source_kind(&selected) {
        ItemKind::Unsupported(kind) => return Err(PlanError::SelectedUnsupported(kind)),
        ItemKind::Directory => {
            destination_outside(&open_child(parent, name, &selected)?, destination)?;
        }
        ItemKind::File if name.as_bytes().starts_with(b"._") => {
            return Err(PlanError::SelectedUnsupported(UnsupportedKind::AppleDouble));
        }
        ItemKind::File => {}
    }
    if occupied(destination, name)? {
        return Err(PlanError::Collision);
    }
    let mut planner = SelectionPlanner {
        behavior,
        max_path_bytes,
        components: 0,
        cancel,
        items: Vec::new(),
        directories: BTreeSet::new(),
    };
    planner.add(parent, vec![name.to_os_string()], selected.st_dev as u64)?;
    Ok(Plan {
        items: planner.items,
        source_directories: BTreeMap::new(),
        source_root,
        source_root_is_parent: true,
        destination_root: fs::fstat(destination)?,
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn selection_names_follow_the_destination() {
        let any = NameBehavior::AnyPrintable;
        let portable = NameBehavior::Portable;
        for name in ["My File.txt", ".hidden", "é", "e\u{301}", "日本語", "a&b's"] {
            assert!(name_allowed(OsStr::new(name), any), "{name}");
            assert!(name_allowed(OsStr::new(name), portable), "{name}");
        }
        for name in ["what?", "a:b", "end.", "end ", "con.txt", "back\\slash"] {
            assert!(name_allowed(OsStr::new(name), any), "{name}");
            assert!(!name_allowed(OsStr::new(name), portable), "{name}");
        }
        for name in [
            "tab\t",
            "\u{202e}gpj.exe",
            ".portstride-x",
            ".PortStride-x",
            "._",
        ] {
            assert!(!name_allowed(OsStr::new(name), any), "{name:?}");
        }
        assert!(!name_allowed(OsStr::from_bytes(b"\xff"), any));
        for name in ["\u{61c}x", "a\u{2028}b", "a\u{2029}b"] {
            assert!(!name_allowed(OsStr::new(name), any), "{name:?}");
        }
    }

    #[test]
    fn only_fully_described_apple_double_files_count_as_metadata() {
        fn file(entries: &[(u32, u32, u32)]) -> Vec<u8> {
            let mut data = vec![0, 5, 0x16, 7, 0, 2, 0, 0];
            data.extend([0; 16]);
            data.extend((entries.len() as u16).to_be_bytes());
            for (id, offset, length) in entries {
                for word in [id, offset, length] {
                    data.extend(word.to_be_bytes());
                }
            }
            data
        }
        let normal = file(&[(9, 50, 3760), (2, 3810, 286)]);
        assert!(apple_double_layout(&normal, 4096));
        assert!(!apple_double_layout(&normal, 4000), "entry past the end");
        assert!(!apple_double_layout(&normal, 5_000_000), "unexplained data");
        assert!(!apple_double_layout(&normal[..40], 4096), "cut short");
        assert!(!apple_double_layout(&normal[..8], 8));
        assert!(!apple_double_layout(&file(&[]), 26));
        assert!(!apple_double_layout(&file(&[(1, 38, 10)]), 48), "data fork");
        assert!(!apple_double_layout(
            &file(&[(2, u32::MAX, u32::MAX)]),
            4096
        ));
        let mut version = normal.clone();
        version[5] = 1;
        assert!(!apple_double_layout(&version, 4096));
    }

    #[test]
    fn unknown_name_behavior_is_rejected() {
        assert!(matches!(
            require_name_behavior(NameBehavior::Unknown),
            Err(PlanError::UnknownNameBehavior)
        ));
        assert!(require_name_behavior(NameBehavior::FixtureConventionalAssumption).is_ok());
    }

    #[test]
    fn destination_recheck_rejects_case_alias() {
        let names = BTreeSet::from([b"report.txt".to_vec()]);
        assert!(matches!(
            check_absent(&names, OsStr::new("REPORT.TXT")),
            Err(PlanError::Collision)
        ));
        assert!(check_absent(&names, OsStr::new("other.txt")).is_ok());
        let _: fn(&OwnedFd, &OsStr) -> Result<(), PlanError> = recheck_absent;
    }

    #[test]
    fn case_and_duplicate_mappings_are_rejected() {
        let mut mappings = Mappings::default();
        mappings.insert(&[OsString::from("Report")]).unwrap();
        assert!(matches!(
            mappings.insert(&[OsString::from("report")]),
            Err(PlanError::Collision)
        ));
        assert!(matches!(
            mappings.insert(&[OsString::from("Report")]),
            Err(PlanError::Collision)
        ));
    }

    #[test]
    fn unknown_and_traversal_names_are_rejected() {
        for name in [
            "..",
            "../escape",
            "é",
            "e\u{301}",
            ".hidden",
            "name.",
            "con.txt",
            "LPT1",
        ] {
            assert!(matches!(
                Mappings::default().insert(&[OsString::from(name)]),
                Err(PlanError::UnsupportedName)
            ));
        }
    }
}
