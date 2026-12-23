//! Removes access rules that a new file or folder inherits from its parent.
//!
//! macOS applies inheritable ACL entries at creation, in addition to the mode, so
//! mode 0600 alone does not keep a copy private.
use std::{
    io,
    os::fd::{AsFd, AsRawFd, RawFd},
};

const ACL_TYPE_EXTENDED: libc::c_int = 0x100;
const ACL_FIRST_ENTRY: libc::c_int = 0;
type Acl = *mut libc::c_void;
// Declared as in the macOS SDK's <sys/acl.h>; the functions are part of libSystem.
unsafe extern "C" {
    fn acl_init(count: libc::c_int) -> Acl;
    fn acl_free(object: *mut libc::c_void) -> libc::c_int;
    fn acl_get_fd_np(fd: libc::c_int, kind: libc::c_int) -> Acl;
    fn acl_set_fd_np(fd: libc::c_int, acl: Acl, kind: libc::c_int) -> libc::c_int;
    fn acl_get_entry(acl: Acl, id: libc::c_int, entry: *mut Acl) -> libc::c_int;
}
struct Owned(Acl);
impl Drop for Owned {
    fn drop(&mut self) {
        // SAFETY: the pointer came from acl_init or acl_get_fd_np and is freed once.
        unsafe { acl_free(self.0) };
    }
}

fn has_entries(fd: RawFd) -> io::Result<bool> {
    // SAFETY: the caller keeps the descriptor open for the duration of the call.
    let acl = unsafe { acl_get_fd_np(fd, ACL_TYPE_EXTENDED) };
    if acl.is_null() {
        let error = io::Error::last_os_error();
        // Either the file has no ACL, or its volume cannot hold one.
        return if matches!(
            error.raw_os_error(),
            Some(libc::ENOENT | libc::ENOTSUP | libc::EOPNOTSUPP)
        ) {
            Ok(false)
        } else {
            Err(error)
        };
    }
    let acl = Owned(acl);
    let mut entry = std::ptr::null_mut();
    // SAFETY: both pointers are valid; the entry is not used after the ACL is freed.
    Ok(unsafe { acl_get_entry(acl.0, ACL_FIRST_ENTRY, &mut entry) } == 0)
}

/// Leaves only the mode in charge of access, or fails.
pub(super) fn clear(file: &impl AsFd) -> io::Result<()> {
    let fd = file.as_fd().as_raw_fd();
    if !has_entries(fd)? {
        return Ok(());
    }
    // SAFETY: no preconditions; a null result is handled below.
    let empty = unsafe { acl_init(1) };
    if empty.is_null() {
        return Err(io::Error::last_os_error());
    }
    let empty = Owned(empty);
    // SAFETY: the descriptor is open and the ACL is a valid empty one.
    if unsafe { acl_set_fd_np(fd, empty.0, ACL_TYPE_EXTENDED) } != 0 {
        return Err(io::Error::last_os_error());
    }
    if has_entries(fd)? {
        return Err(io::Error::other("inherited access rules remain"));
    }
    Ok(())
}
