#!/usr/bin/env python3
"""Run one complete M1.3 lifecycle on one new disposable image, under one approval.

Order: create, attach, four fixture batches, independent byte audit, normal
detach, image removal. With --probe, a small compatibility probe replaces the
batches and audit, and needs its own approval. Every stage uses the existing identity-checked helper.
Any failure stops the run at once: nothing is retried, detached or removed
afterwards, and the image and evidence stay in place for review. Recovery detach
needs its own approval. Relies on trusted ancestors and no concurrent writers.
"""
import argparse
import hashlib
import json
import os
import subprocess
import sys
import tempfile

import m13_attach as attach
import m13_evidence as evidence
import m13_fixture_bridge as bridge
import m13_command_check
import m13_image_create as creation
import m13_probe

BATCHES = ('first', 'next', 'benchmark', 'metadata')
# Fixed by the reviewed Rust tests: 3 + 203 + 436 + 1 equal pairs, and the two
# deliberate conflicts whose destinations must keep their original bytes.
EXPECTED_MATCHED = 643
EXPECTED_CONFLICTS = [(hashlib.sha256(a).hexdigest(), hashlib.sha256(b).hexdigest())
                      for a, b in ((b'b', b'keep'), (b'source', b'sentinel'))]


# The benchmark batch needs the creation reserve again after 6 GiB is allocated.
MIN_START_FREE = creation.MIN_FREE + 6 * 1024**3


class StageStopped(RuntimeError):
    def __init__(self, stage, root):
        state = ('image state is uncertain, check it before anything else' if stage in ('detach', 'remove')
                 else 'any image and evidence retained')
        super().__init__(f'stopped at {stage}; {state}; no retry')
        self.stage, self.root = stage, root


def host_free():
    space = os.statvfs('/private/tmp')
    return space.f_bavail * space.f_frsize


def make_parent(**kwargs):
    return tempfile.mkdtemp(**kwargs)


def run_script(module, args, sink):
    script = os.path.join(os.path.dirname(os.path.abspath(__file__)), module + '.py')
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE='1')
    return subprocess.run([sys.executable, script, *args], stdout=sink, env=env, check=False).returncode


def file_digest(path):
    fd = os.open(path, bridge.FILE)
    try:
        return bridge.digest_fd(fd)
    finally:
        os.close(fd)


def audit_copies(parents):
    """Hash every source/destination pair independently of the Rust code."""
    matched, sidecars, different = 0, 0, []
    def fail(error):
        raise error
    # Only fixture folders this run recorded; system folders are not ours to read.
    for folder, directories, files in (entry for parent in parents for entry in os.walk(parent, onerror=fail)):
        if 'destination' in directories and 'source' in directories:
            top = os.path.join(folder, 'destination')
            outputs = [os.path.relpath(os.path.join(d, f), top) for d, _, names in os.walk(top, onerror=fail) for f in names]
            pairs = [(os.path.join(folder, 'source', rel), os.path.join(top, rel)) for rel in outputs]
            directories.clear()
        elif 'destination' in files and 'source' in files:
            pairs = [(os.path.join(folder, 'source'), os.path.join(folder, 'destination'))]
        else:
            continue
        for source, destination in pairs:
            # macOS creates these on FAT-family volumes; the copier never writes them.
            if os.path.basename(destination).startswith('._'):
                sidecars += 1
                continue
            # Missing sources raise here: every output must still have its source.
            digests = file_digest(source), file_digest(destination)
            if digests[0] != digests[1]:
                different.append(digests)
            else:
                matched += 1
    return {'matched': matched, 'appledouble_ignored': sidecars, 'expected_conflicts': len(different),
            'passed': matched == EXPECTED_MATCHED and sorted(different) == sorted(EXPECTED_CONFLICTS)}


def new_output(archive, name):
    return os.open(os.path.join(archive, name), os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)


def scripted_stage(module, args, archive, output):
    sink = new_output(archive, output)
    try:
        if run_script(module, args, sink):
            raise RuntimeError(module + ' stopped or uncertain')
        os.fsync(sink)
        return bridge.digest_fd(sink)
    finally:
        os.close(sink)


def recorded_parents(root, mount):
    with open(root + '/manifest.jsonl', encoding='utf-8') as f:
        return [mount + '/' + r['name'] for r in map(json.loads, f) if r['state'] == 'fixture_parent_created']


def check_size_guard(archive, binary, digest, parent):
    """Offer a sparse source one byte over the FAT32 limit; it must be refused."""
    if file_digest(binary) != digest:
        raise ValueError('test binary changed')
    log = bridge.Archive(archive, 460)
    bridge.verify_test_names(binary, bridge.LIMIT_TESTS, log)
    # The volume cannot hold the source, so it gets its own folder, removed afterwards.
    with tempfile.TemporaryDirectory(prefix='portstride-m13-host-', dir='/private/tmp') as host:
        for test in bridge.LIMIT_TESTS:
            bridge.run_test(binary, parent, test, log, {'PORTSTRIDE_M13_HOST_DIR': host})


def store_observation(archive, label, value, exit_code=0):
    evidence.checkpoint(archive, 'operation-450.json', evidence.store_command(
        archive, 'operation-450.json', ['observation', label], exit_code, json.dumps(value, sort_keys=True).encode(), b''))


def run_disk(filesystem, binary, digest, revision, approved, probe=False, command=False):
    kind = '-probe' if probe else '-command' if command else ''
    if probe and command or filesystem not in creation.FILESYSTEMS or approved != filesystem + kind:
        raise PermissionError('approval must name this exact filesystem and kind of run')
    root = None
    stage = 'pins'
    try:
        # Fail on stale pins before any image exists.
        if not probe and file_digest(binary) != digest:
            raise ValueError('test binary digest differs from reviewed digest')
        bridge.verify_revision(revision)
        if host_free() < MIN_START_FREE:
            raise ValueError('insufficient host free space for the whole run')
        stage = 'create'
        parent = make_parent(prefix='portstride-m13-parent-', dir='/private/tmp')
        root = parent
        root = creation.create(parent, filesystem=filesystem)
        archive = attach.archive_path(root)
        print('run:', root, flush=True)
        stage = 'attach'
        attach.attach(root)
        mount = creation.mount_path(root, filesystem)
        if probe:
            stage = 'probe'
            result = m13_probe.probe(mount)
            store_observation(archive, 'filesystem_compatibility_probe', result)
            print('probe:', json.dumps(result, sort_keys=True), flush=True)
        if command:
            stage = 'command check'
            if file_digest(binary) != digest:
                raise ValueError('program changed')
            result = m13_command_check.check(binary, mount, portable=filesystem in ('exfat', 'fat32'),
                                            four_gib_limit=filesystem == 'fat32')
            store_observation(archive, 'copy_command_check', result)
            print('command:', json.dumps(result, sort_keys=True), flush=True)
        for batch in () if kind else BATCHES:
            stage = 'tests:' + batch
            print(stage, flush=True)
            bridge.run(root, binary, True, digest, revision, batch, digest, revision, filesystem, digest, revision)
        if not kind:
            parents = recorded_parents(root, mount)
            if filesystem == 'fat32':
                stage = 'size guard'
                check_size_guard(archive, binary, digest, parents[-1])
                print('size guard: passed', flush=True)
            stage = 'audit'
            audit = audit_copies(parents)
            store_observation(archive, 'independent_byte_audit', audit, 0 if audit['passed'] else 1)
            print('audit:', audit, flush=True)
            if not audit['passed']:
                raise ValueError('independent byte audit failed')
        stage = 'detach'
        manifest = file_digest(root + '/manifest.jsonl')
        common = ['--manifest-sha256', manifest, '--filesystem', filesystem]
        detached = scripted_stage('m13_terminal_detach', [root, *common, '--approved-detach'], archive, 'detach-output.jsonl')
        stage = 'remove'
        scripted_stage('m13_terminal_remove', [root, archive + '/detach-output.jsonl', *common,
                       '--detach-evidence-sha256', detached, '--approved-remove'], archive, 'removal-output.jsonl')
        return archive
    except Exception as error:
        raise StageStopped(stage, root) from error


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('filesystem', choices=tuple(creation.FILESYSTEMS))
    parser.add_argument('test_binary', nargs='?')
    parser.add_argument('--reviewed-sha256')
    parser.add_argument('--probe', action='store_true', help='run only the compatibility probe')
    parser.add_argument('--command', action='store_true', help='check the copy command instead of the engine tests')
    parser.add_argument('--reviewed-revision', required=True)
    parser.add_argument('--approved-disk', required=True, metavar='APPROVAL',
                        help='the filesystem the owner approved for this one run, or FILESYSTEM-probe or FILESYSTEM-command')
    args = parser.parse_args()
    if not args.probe and not (args.test_binary and args.reviewed_sha256):
        parser.error('a full run needs the test binary and its reviewed digest')
    try:
        print('complete; evidence:', run_disk(args.filesystem, args.test_binary, args.reviewed_sha256,
                                              args.reviewed_revision, args.approved_disk, args.probe, args.command))
    except StageStopped as stopped:
        print(f'{stopped}\ncause: {stopped.__cause__!r}\nrun: {stopped.root}', file=sys.stderr)
        raise SystemExit(1)


if __name__ == '__main__':
    main()
