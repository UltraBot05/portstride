"""Drive the real `portstride copy` program against one disposable volume.

A refusal of the volume's top folder is a recorded finding, so the image is still
cleaned up. Any other surprise raises, which leaves the image for inspection.
Payload stays well under the 64 MiB fixture limit.
"""
import hashlib
import os
import re
import signal
import subprocess
import tempfile
import time
import unicodedata

TRUST_REASONS = ('must belong to you', 'other users can replace')


def put(path, data):
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    with open(path, 'xb') as f:
        f.write(data)


def tree(folder, sidecars=False):
    """Relative path to digest, or None for folders. macOS adds `._` files itself.

    Paths are compared in composed form, because exFAT lists them decomposed.
    """
    found = {}
    def fail(error):
        raise error
    for parent, folders, files in os.walk(folder, onerror=fail):
        for name in folders + files:
            path = os.path.join(parent, name)
            if name.startswith('._') and not sidecars:
                continue
            key = unicodedata.normalize('NFC', os.path.relpath(path, folder))
            expect(key not in found, 'two entries have equivalent names')
            if name in folders:
                found[key] = None
            else:
                with open(path, 'rb') as f:
                    found[key] = hashlib.sha256(f.read()).hexdigest()
    return found


def expect(condition, message):
    if not condition:
        raise ValueError('command check failed: ' + message)


def command(binary, sources, destination):
    return [binary, 'copy', *sources, '--accept-metadata-loss', '--destination', destination]


def temporary_entries(folder):
    return [n for _, folders, files in os.walk(folder) for n in folders + files if 'portstride-' in n]


def check_workers(binary, mount, host, steps):
    """Copy with eight workers: many empty files, one failure, and an interruption."""
    workers = ['--workers', '8']
    def expect_complete_or_absent(name, code):
        original, copied = tree(f'{host}/{name}'), tree(f'{mount}/{name}')
        wrong = sorted(path for path, digest in copied.items() if original.get(path, 'extra') != digest)
        expect(code == 3 and not wrong, f'{name} exited {code}, wrong files: {wrong}')
        expect(len(copied) < len(original), f'{name} was copied completely')
        expect(not temporary_entries(mount), 'temporary entries remain')
        return {'expected': len(original), 'copied': len(copied)}

    # Empty files can share an inode number on exFAT, so they are mixed with others.
    for number in range(100):
        put(f'{host}/many/{number % 5}/empty {number}', b'')
        put(f'{host}/many/{number % 5}/small {number}', os.urandom(1 + number * 200))
    for number in range(10):
        put(f'{host}/many/large {number}', os.urandom(500_000))
    result = subprocess.run(command(binary, [host + '/many'], mount) + workers, capture_output=True, text=True, timeout=300)
    steps.append({'step': 'eight workers', 'exit': result.returncode, 'output': (result.stdout + result.stderr)[-2000:]})
    expect(result.returncode == 0, f'eight workers exited {result.returncode}: {result.stdout}{result.stderr}')
    expect(tree(mount + '/many') == tree(host + '/many'), 'copy with eight workers differs')
    expect(not temporary_entries(mount), 'temporary entries remain')

    for number in range(40):
        put(f'{host}/failing/f{number:02}', os.urandom(4000) if number % 2 else b'')
    bad = f'{host}/failing/f20'
    os.chmod(bad, 0)
    result = subprocess.run(command(binary, [host + '/failing'], mount) + workers, capture_output=True, text=True, timeout=300)
    os.chmod(bad, 0o600)
    steps.append({'step': 'one failure among eight workers', 'exit': result.returncode, 'output': (result.stdout + result.stderr)[-4000:]})
    failed = expect_complete_or_absent('failing', result.returncode)

    for number in range(24):
        put(f'{host}/stopped/f{number:02}', os.urandom(500_000))
    process = subprocess.Popen(command(binary, [host + '/stopped'], mount) + workers, stdout=subprocess.PIPE,
                               stderr=subprocess.STDOUT, text=True)
    while process.poll() is None and not temporary_entries(mount):
        time.sleep(0.001)
    process.send_signal(signal.SIGTERM)
    output, _ = process.communicate(timeout=300)
    steps.append({'step': 'interrupt eight workers', 'exit': process.returncode, 'output': output[-4000:]})
    stopped = expect_complete_or_absent('stopped', process.returncode)

    # Stop once the first file has its real name, while others are being renamed.
    # The copy may finish first, so the exit code is recorded, not required.
    for number in range(64):
        put(f'{host}/renaming/f{number:02}', os.urandom(2000) if number % 2 else b'')
    process = subprocess.Popen(command(binary, [host + '/renaming'], mount) + workers, stdout=subprocess.PIPE,
                               stderr=subprocess.STDOUT, text=True)
    first = f'{mount}/renaming'
    while process.poll() is None and not (os.path.isdir(first) and any(n.startswith('f') for n in os.listdir(first))):
        pass
    process.send_signal(signal.SIGTERM)
    output, _ = process.communicate(timeout=300)
    steps.append({'step': 'interrupt while renaming', 'exit': process.returncode, 'output': output[-4000:]})
    original, copied = tree(f'{host}/renaming'), tree(first)
    wrong = sorted(path for path, digest in copied.items() if original.get(path, 'extra') != digest)
    complete = len(copied) == len(original)
    expect(process.returncode == (0 if complete else 3) and not wrong,
           f'renaming exited {process.returncode} with {len(copied)} files, wrong: {wrong}')
    # An empty file under a real name must be one that is reported as copied.
    unreported = [path for path in copied if f'renaming/{path}"' in output]
    expect(not unreported, f'files exist but are reported as not copied: {unreported}')
    expect(not temporary_entries(mount), 'temporary entries remain')
    return {'failure': failed, 'interrupted': stopped,
            'interrupted_while_renaming': {'expected': len(original), 'copied': len(copied)}}


def check(binary, mount, portable, four_gib_limit=False):
    """`portable` is whether the volume must refuse names Windows cannot use."""
    steps = []
    def copy(label, sources, destination):
        result = subprocess.run(command(binary, sources, destination), capture_output=True, text=True, timeout=300)
        steps.append({'step': label, 'exit': result.returncode, 'output': (result.stdout + result.stderr)[-2000:]})
        return result.returncode, result.stdout + result.stderr

    top = os.stat(mount, follow_symlinks=False)
    report = {'top_folder': {'mode': oct(top.st_mode & 0o7777), 'uid': top.st_uid, 'gid': top.st_gid,
                             'owned': top.st_uid == os.geteuid()}, 'steps': steps}
    with tempfile.TemporaryDirectory(prefix='portstride-m13-host-', dir='/private/tmp') as host:
        folder = host + '/from/My Folder'
        for name, data in (('Résumé.txt', b'text'), ('empty', b''), ('.hidden', b'h'), ('deep/er/日本.bin', os.urandom(5_000_000))):
            put(folder + '/' + name, data)
        os.mkdir(folder + '/empty folder', 0o700)
        put(host + '/from/single file', os.urandom(70_000))
        put(host + '/odd/what?.txt', b'odd')
        put(host + '/from/big', bytes(40 << 20))
        original = tree(folder)

        code, output = copy('copy to top folder', [folder, host + '/from/single file'], mount)
        if code == 1 and any(reason in output for reason in TRUST_REASONS):
            report['result'] = 'top folder refused'
            return report
        expect(code == 0, f'copy to the volume exited {code}: {output}')
        expect(tree(mount + '/My Folder') == original, 'copied folder differs')
        expect(tree(folder) == original, 'source changed')
        with open(mount + '/single file', 'rb') as a, open(host + '/from/single file', 'rb') as b:
            expect(a.read() == b.read(), 'copied file differs')

        code, _ = copy('repeat must refuse', [host + '/from/single file', folder], mount)
        expect(code == 1 and tree(mount + '/My Folder') == original, 'repeat was not refused cleanly')

        code, _ = copy('unportable name', [host + '/odd'], mount)
        expect(code == (1 if portable else 0), f'unportable name exited {code}')
        expect(os.path.lexists(mount + '/odd') != portable, 'unportable name left the wrong entries')

        if four_gib_limit:
            # Sparse, so it takes no space on the host. The volume has room for it.
            with open(host + '/too large', 'xb') as f:
                f.truncate(1 << 32)
            code, output = copy('file over 4 GiB', [host + '/too large'], mount)
            expect(code == 1 and 'holds at most 4294967295 per file' in output, f'large file exited {code}: {output}')
            expect(not os.path.lexists(mount + '/too large'), 'a refused file left an entry')

        os.mkdir(host + '/back', 0o700)
        code, output = copy('copy back', [mount + '/My Folder'], host + '/back')
        expect(code == 0, f'copy back exited {code}: {output}')
        skipped = re.search(r'^(\d+) hidden macOS metadata file', output, re.MULTILINE)
        expect(tree(host + '/back/My Folder', sidecars=True) == original, 'round trip differs')
        report['sidecars_skipped_on_copy_back'] = int(skipped[1]) if skipped else 0

        before = set(os.listdir(mount))
        process = subprocess.Popen(command(binary, [host + '/from/big'], mount), stdout=subprocess.PIPE,
                                   stderr=subprocess.STDOUT, text=True)
        while process.poll() is None and not any(n.startswith('.portstride-') for n in os.listdir(mount)):
            time.sleep(0.001)
        process.send_signal(signal.SIGTERM)
        output, _ = process.communicate(timeout=300)
        steps.append({'step': 'interrupt', 'exit': process.returncode, 'output': output[-2000:]})
        added = {n for n in os.listdir(mount) if not n.startswith('._')} - before
        expect(process.returncode == 3 and not added, f'interrupt exited {process.returncode}, left {sorted(added)}')
        expect(not temporary_entries(mount), 'temporary entries remain')
        report['eight_workers'] = check_workers(binary, mount, host, steps)
    report['result'] = 'passed'
    return report
