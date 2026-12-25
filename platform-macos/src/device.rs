//! Finds out what kind of drive holds a folder, by reading the I/O Registry.
//!
//! Nothing here opens or changes a drive. Whatever cannot be read, or is not a
//! single physical drive, is reported as unknown.
use portstride_engine::schedule::{Device, Medium};
use rustix::fs;
use std::{
    ffi::{CStr, CString, c_char, c_void},
    os::fd::AsFd,
};

type CfType = *const c_void;
type IoObject = u32;
type IoName = [c_char; 128];
const UTF8: u32 = 0x0800_0100;
const PLANE: &CStr = c"IOService";
/// More steps than any real path from a volume to its drive.
const MOST_STEPS: usize = 64;

// Declared as in the macOS SDK's CoreFoundation and IOKit headers.
#[link(name = "CoreFoundation", kind = "framework")]
unsafe extern "C" {
    fn CFRelease(object: CfType);
    fn CFGetTypeID(object: CfType) -> libc::c_ulong;
    fn CFStringGetTypeID() -> libc::c_ulong;
    fn CFDictionaryGetTypeID() -> libc::c_ulong;
    fn CFStringCreateWithCString(allocator: CfType, text: *const c_char, encoding: u32) -> CfType;
    fn CFStringGetCString(
        text: CfType,
        buffer: *mut c_char,
        size: libc::c_long,
        encoding: u32,
    ) -> u8;
    fn CFDictionaryGetValue(dictionary: CfType, key: *const c_void) -> CfType;
}
#[link(name = "IOKit", kind = "framework")]
unsafe extern "C" {
    fn IOBSDNameMatching(port: u32, options: u32, name: *const c_char) -> CfType;
    fn IOServiceGetMatchingService(port: u32, matching: CfType) -> IoObject;
    fn IORegistryEntryCreateCFProperty(
        entry: IoObject,
        key: CfType,
        allocator: CfType,
        options: u32,
    ) -> CfType;
    fn IORegistryEntryGetParentIterator(
        entry: IoObject,
        plane: *const c_char,
        iterator: *mut IoObject,
    ) -> libc::c_int;
    fn IOIteratorNext(iterator: IoObject) -> IoObject;
    fn IOObjectRelease(object: IoObject) -> libc::c_int;
}

/// A CoreFoundation object that this code owns. Never null.
struct Cf(CfType);
impl Cf {
    fn owned(object: CfType) -> Option<Self> {
        // Lazily, because dropping an owner of null would crash.
        (!object.is_null()).then(|| Self(object))
    }
    fn string(text: &CStr) -> Option<Self> {
        // SAFETY: the text ends with NUL, and a null allocator is the default one.
        Self::owned(unsafe { CFStringCreateWithCString(std::ptr::null(), text.as_ptr(), UTF8) })
    }
}
impl Drop for Cf {
    fn drop(&mut self) {
        // SAFETY: the object is not null and is released once.
        unsafe { CFRelease(self.0) };
    }
}
/// The text of a CoreFoundation string, or None for anything else.
fn text(object: CfType) -> Option<String> {
    let mut buffer: IoName = [0; 128];
    // SAFETY: the type is checked first, the size matches the buffer, and success
    // means that the buffer holds text ending with NUL.
    unsafe {
        if object.is_null()
            || CFGetTypeID(object) != CFStringGetTypeID()
            || CFStringGetCString(object, buffer.as_mut_ptr(), buffer.len() as _, UTF8) == 0
        {
            return None;
        }
        CStr::from_ptr(buffer.as_ptr())
            .to_str()
            .ok()
            .map(str::to_owned)
    }
}

/// An I/O Registry object that this code owns. Never zero.
struct Entry(IoObject);
impl Entry {
    fn owned(object: IoObject) -> Option<Self> {
        (object != 0).then(|| Self(object))
    }
    fn named(disk: &str) -> Option<Self> {
        let name = CString::new(disk).ok()?;
        // SAFETY: the name ends with NUL. The lookup takes over the dictionary.
        unsafe {
            let matching = IOBSDNameMatching(0, 0, name.as_ptr());
            if matching.is_null() {
                return None;
            }
            Self::owned(IOServiceGetMatchingService(0, matching))
        }
    }
    fn property(&self, key: &CStr) -> Option<Cf> {
        let key = Cf::string(key)?;
        // SAFETY: the entry and the key are valid, and the caller owns the result.
        Cf::owned(unsafe { IORegistryEntryCreateCFProperty(self.0, key.0, std::ptr::null(), 0) })
    }
    /// The entry above this one, if there is exactly one.
    fn only_parent(&self) -> Option<Self> {
        let mut iterator = 0;
        // SAFETY: the plane's name fits its type, and the iterator is written on
        // success.
        let status =
            unsafe { IORegistryEntryGetParentIterator(self.0, PLANE.as_ptr(), &mut iterator) };
        if status != 0 {
            return None;
        }
        let iterator = Self::owned(iterator)?;
        // SAFETY: the iterator is valid, and the caller owns each result.
        let next = || Self::owned(unsafe { IOIteratorNext(iterator.0) });
        let parent = next()?;
        if next().is_some() {
            return None;
        }
        Some(parent)
    }
}
impl Drop for Entry {
    fn drop(&mut self) {
        // SAFETY: the object is not zero and is released once.
        unsafe { IOObjectRelease(self.0) };
    }
}

fn medium(value: Option<&str>) -> Medium {
    match value {
        Some("Solid State") => Medium::SolidState,
        Some("Rotational") => Medium::Rotational,
        _ => Medium::Unknown,
    }
}
/// `disk3` is a whole disk, and `disk3s1` is a part of one.
fn is_whole(name: &str) -> bool {
    name.strip_prefix("disk")
        .is_some_and(|rest| !rest.is_empty() && rest.bytes().all(|b| b.is_ascii_digit()))
}
/// Go up from a volume to its physical drive. A volume on several drives, or on
/// another volume, has no single answer.
fn drive(volume: &str) -> (Medium, Option<String>) {
    let unknown = (Medium::Unknown, None);
    let mut disk = None;
    let Some(mut entry) = Entry::named(volume) else {
        return unknown;
    };
    for _ in 0..MOST_STEPS {
        let name = entry.property(c"BSD Name").and_then(|name| text(name.0));
        disk = name.filter(|name| is_whole(name)).or(disk);
        if let Some(found) = entry.property(c"Device Characteristics") {
            // SAFETY: the type is checked before use as a dictionary. The value
            // belongs to the dictionary, which outlives it.
            let value = unsafe {
                if CFGetTypeID(found.0) != CFDictionaryGetTypeID() {
                    return unknown;
                }
                Cf::string(c"Medium Type")
                    .and_then(|key| text(CFDictionaryGetValue(found.0, key.0)))
            };
            return (medium(value.as_deref()), disk);
        }
        match entry.only_parent() {
            Some(parent) => entry = parent,
            None => return unknown,
        }
    }
    unknown
}

/// What holds for both, when a copy reads from two drives.
pub(super) fn combine(a: Device, b: Device) -> Device {
    let medium = if a.medium == b.medium {
        a.medium
    } else if [a.medium, b.medium].contains(&Medium::Rotational) {
        Medium::Rotational
    } else {
        Medium::Unknown
    };
    let local = match (a.local, b.local) {
        (Some(a), Some(b)) => Some(a && b),
        _ => None,
    };
    Device {
        medium,
        local,
        disk: a.disk.filter(|disk| Some(disk) == b.disk.as_ref()),
    }
}
/// The drive that holds an open file or folder.
pub(super) fn device(directory: impl AsFd) -> Device {
    let Ok(stat) = fs::fstatfs(directory) else {
        return Device::unknown();
    };
    let local = stat.f_flags & libc::MNT_LOCAL as u32 != 0;
    let source: Vec<u8> = stat
        .f_mntfromname
        .iter()
        .map(|&unit| unit as u8)
        .take_while(|&unit| unit != 0)
        .collect();
    let (medium, disk) = std::str::from_utf8(&source)
        .ok()
        .and_then(|name| name.strip_prefix("/dev/"))
        .map_or((Medium::Unknown, None), drive);
    Device {
        medium,
        local: Some(local),
        disk,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn only_the_documented_values_are_trusted() {
        assert_eq!(medium(Some("Solid State")), Medium::SolidState);
        assert_eq!(medium(Some("Rotational")), Medium::Rotational);
        for other in [None, Some(""), Some("solid state"), Some("Magnetic")] {
            assert_eq!(medium(other), Medium::Unknown);
        }
    }

    #[test]
    fn whole_disks_are_told_from_their_parts() {
        assert!(is_whole("disk3") && is_whole("disk12"));
        for part in ["disk3s1", "disk3s1s1", "disk", "rdisk3", ""] {
            assert!(!is_whole(part), "{part}");
        }
    }

    #[test]
    fn names_that_are_not_disks_are_unknown() {
        for name in ["", "disk99999", "disk0\0s1", "../disk0", "server/share"] {
            assert_eq!(drive(name), (Medium::Unknown, None), "{name}");
        }
    }

    #[test]
    fn folders_without_a_drive_are_unknown() {
        // /dev is not stored on a disk.
        let device = device(std::fs::File::open("/dev").unwrap());
        assert_eq!((device.medium, device.disk), (Medium::Unknown, None));
    }

    #[test]
    fn two_drives_are_only_as_good_as_the_worse_one() {
        let drive = |medium, local, disk: &str| Device {
            medium,
            local: Some(local),
            disk: Some(disk.into()),
        };
        let a = drive(Medium::SolidState, true, "disk0");
        assert_eq!(combine(a.clone(), a.clone()), a);
        let b = drive(Medium::SolidState, true, "disk4");
        let both = combine(a.clone(), b);
        assert_eq!((both.medium, both.disk), (Medium::SolidState, None));
        let slow = drive(Medium::Rotational, false, "disk5");
        let both = combine(slow, a.clone());
        assert_eq!((both.medium, both.local), (Medium::Rotational, Some(false)));
        let both = combine(a, Device::unknown());
        assert_eq!((both.medium, both.local), (Medium::Unknown, None));
    }

    /// Compares with diskutil, so it holds on any Mac.
    #[test]
    fn the_system_drive_matches_diskutil() {
        let device = device(std::fs::File::open("/").unwrap());
        let info = std::process::Command::new("/usr/sbin/diskutil")
            .args(["info", "-plist", "/"])
            .output()
            .unwrap();
        let info = String::from_utf8(info.stdout).unwrap();
        let solid_state = info
            .split("<key>SolidState</key>")
            .nth(1)
            .is_some_and(|rest| rest.trim_start().starts_with("<true/>"));
        assert_eq!(device.local, Some(true));
        assert_eq!(device.medium == Medium::SolidState, solid_state);
        if solid_state {
            let disk = device.disk.unwrap();
            assert!(is_whole(&disk));
            assert!(
                info.contains(&format!("<string>{disk}s")),
                "{disk} does not hold the system volume: {info}"
            );
        }
    }
}
