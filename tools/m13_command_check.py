"""Drive the real `portstride copy` program against one disposable volume.

A refusal of the volume's top folder is a recorded finding, so the image is still
cleaned up. Any other surprise raises, which leaves the image for inspection.
Payload stays well under the 64 MiB fixture limit.
"""
import hashlib
import os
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


def check(binary, mount, portable):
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

        os.mkdir(host + '/back', 0o700)
        code, output = copy('copy back', [mount + '/My Folder'], host + '/back')
        skipped = [line for line in output.splitlines() if line.startswith('Not copied')]
        expect(all('/._' in line for line in skipped), 'an ordinary file was not copied back')
        expect(code == (3 if skipped else 0), f'copy back exited {code}: {output}')
        expect(tree(host + '/back/My Folder', sidecars=True) == original, 'round trip differs')
        report['sidecars_skipped_on_copy_back'] = len(skipped)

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
        expect(not [n for n in os.listdir(mount) if 'portstride-' in n], 'temporary entries remain')
    report['result'] = 'passed'
    return report
