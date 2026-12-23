"""Observe the filesystem behavior the copier relies on, inside one new folder.

Unsupported behavior is a recorded result, not an error. Nothing is cleaned up:
the disposable image that holds the folder is removed by its own procedure.
Results describe one mount at one time, not every volume of that type.
"""
import ctypes
import errno
import os
import secrets

LIBC = ctypes.CDLL(None, use_errno=True)
LIBC.renamex_np.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint]
LIBC.setxattr.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_char_p, ctypes.c_size_t, ctypes.c_uint32, ctypes.c_int]
RENAME_EXCL = 0x4  # <sys/stdio.h>; the flag behind the copier's no-replace commit


def rename_exclusive(source, destination):
    if LIBC.renamex_np(os.fsencode(source), os.fsencode(destination), RENAME_EXCL):
        return ctypes.get_errno()
    return 0


def set_xattr(path):
    if LIBC.setxattr(os.fsencode(path), b'org.portstride.fixture', b'value', 5, 0, 0):
        return ctypes.get_errno()
    return 0


def seen(status):
    return {'inode': status.st_ino, 'mode': oct(status.st_mode & 0o7777), 'owned': status.st_uid == os.geteuid(),
            'links': status.st_nlink, 'size': status.st_size}


def create(path, data):
    """Return what the open file looks like empty, then after its first synced write."""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        empty = seen(os.fstat(fd))
        if os.write(fd, data) != len(data):
            raise OSError('short probe write')
        os.fsync(fd)
        return {'empty': empty, 'written': seen(os.fstat(fd)), 'by_name': seen(os.lstat(path))}
    finally:
        os.close(fd)


def read(path):
    with open(path, 'rb') as f:
        return f.read()


def outcome(code):
    return {'errno': code, 'error': errno.errorcode.get(code, 'unknown') if code else None}


def probe(base):
    folder = 'portstride-probe-' + secrets.token_hex(16)
    root = os.path.join(base, folder)
    os.mkdir(root, 0o700)
    def path(name):
        return os.path.join(root, name)
    def sidecars():
        return sorted(name for name in os.listdir(root) if name.startswith('._'))

    directory = seen(os.lstat(root))
    first = create(path('first'), b'first')
    create(path('second'), b'second')
    plain_sidecars = sidecars()

    onto_existing = outcome(rename_exclusive(path('first'), path('second')))
    onto_existing['destination_unchanged'] = read(path('second')) == b'second'

    # A fresh file keeps this check independent of the previous rename's outcome.
    source = create(path('source'), b'moved')
    to_absent = outcome(rename_exclusive(path('source'), path('moved')))
    to_absent['committed'] = not os.path.lexists(path('source')) and os.path.lexists(path('moved'))
    if to_absent['committed']:
        to_absent['after'] = seen(os.lstat(path('moved')))

    # Without exclusive rename there is no commit whose identity could be compared.
    rename_identity = to_absent['after']['inode'] == source['by_name']['inode'] if to_absent['committed'] else None
    create(path('tagged'), b'tagged')
    xattr = outcome(set_xattr(path('tagged')))
    xattr['sidecars'] = sidecars()

    entries = [directory, first['by_name']]
    return {
        'folder': folder, 'directory': directory, 'file': first, 'rename_onto_existing': onto_existing,
        'rename_to_absent': to_absent, 'plain_sidecars': plain_sidecars, 'xattr': xattr,
        'compatible': {
            'private_modes': all(e['owned'] and int(e['mode'], 8) & 0o077 == 0 for e in entries),
            'identity_stable_on_first_write': first['empty']['inode'] == first['written']['inode'] == first['by_name']['inode'],
            'identity_stable_on_rename': rename_identity,
            'exclusive_rename': to_absent['errno'] == 0 and to_absent['committed']
                                and onto_existing['errno'] == errno.EEXIST and onto_existing['destination_unchanged'],
            'no_sidecars_from_plain_files': not plain_sidecars,
            'no_sidecars_after_xattr': not xattr['sidecars'],
        }}
