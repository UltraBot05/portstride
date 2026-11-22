#!/usr/bin/env python3
"""Draft fixture bridge; independent review and separate write approval required.

Relies on trusted ancestors, ACLs, workspace executable and no concurrent
writers or mount changes. No cleanup, detach, or automatic retry is performed.
The transaction itself can remove an identified staging file after failure.
"""
import argparse
import hashlib
import json
import os
import plistlib
import re
import secrets
import stat
import subprocess
from m13_attach import DIR, FILE, bound, ident, write_all
from m13_attachment_evidence import correlate

TESTS = (
    'copy_transaction::copy_fixture::copies_empty_and_larger_than_buffer',
    'copy_orchestrator::tests::nested_tree_and_empty_directory_are_created',
)
NEXT_TESTS = (
    'copy_transaction::copy_fixture::provider_rejects_existing_final_entry_and_preserves_it',
    'copy_orchestrator::tests::conflict_after_plan_stops_after_prior_commit',
    'copy_orchestrator::tests::cancellation_inside_transaction_reports_remaining_items',
    'copy_orchestrator::tests::hundreds_of_small_files_and_large_binary_are_verified',
)
BENCHMARK_TESTS = ('copy_orchestrator::tests::bounded_sequential_benchmark_evidence',)
METADATA_TESTS = ('copy_orchestrator::tests::bounded_metadata_observation',)
PRIOR_DIGEST = '913dccfae890d1a979c79725a7902d39000deb7700c41c9dd3e1bac997febac8'
PRIOR_REVISION = '893f4b69c297709fd1f34fd9eb0c837399392d6f'
REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def digest_fd(fd):
    os.lseek(fd, 0, os.SEEK_SET)
    digest = hashlib.sha256()
    while data := os.read(fd, 1024 * 1024):
        digest.update(data)
    return digest.hexdigest()


def require_digest(fd, expected):
    if not re.fullmatch(r'[0-9a-f]{64}', expected or '') or digest_fd(fd) != expected:
        raise ValueError('test binary digest differs from reviewed digest')


def verify_revision(expected):
    if not re.fullmatch(r'[0-9a-f]{40}', expected or ''):
        raise ValueError('reviewed revision must be a full commit hash')
    result = subprocess.run(['/usr/bin/git', '-C', REPO, 'rev-parse', 'HEAD'], stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False)
    if result.returncode or result.stdout.strip().decode('ascii') != expected:
        raise ValueError('source revision differs from reviewed revision')
    result = subprocess.run(['/usr/bin/git', '-C', REPO, 'diff', '--quiet', 'HEAD', '--'], stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False)
    if result.returncode:
        raise ValueError('tracked source differs from reviewed revision')


def verify_test_names(binary, tests=TESTS):
    result = subprocess.run([binary, '--list'], stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False)
    if result.returncode:
        raise ValueError('test listing failed')
    lines = result.stdout.decode('utf-8').splitlines()
    if any(lines.count(name + ': test') != 1 for name in tests):
        raise ValueError('approved tests are absent or ambiguous')


class TestFailure(RuntimeError):
    def __init__(self, result):
        super().__init__('test failed or did not run exactly once')
        self.result = result


def run_test(binary, parent, name):
    if name not in TESTS + NEXT_TESTS + BENCHMARK_TESTS + METADATA_TESTS:
        raise ValueError('test not approved by this bridge')
    env = os.environ.copy()
    env['TMPDIR'] = parent
    args = [binary, name, '--exact', '--test-threads=1']
    if name in BENCHMARK_TESTS + METADATA_TESTS:
        args.extend(['--ignored', '--nocapture'])
    result = subprocess.run(args, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False)
    if result.returncode or b'test result: ok. 1 passed; 0 failed' not in result.stdout:
        raise TestFailure(result)
    return result


def verify_run(root, mount_fd, image_fd, expected_image, expected_mount):
    image_path = root + '/image.dmg'
    image_stat = os.stat(image_path, follow_symlinks=False)
    if ident(image_fd) != expected_image or [image_stat.st_dev, image_stat.st_ino] != expected_image:
        raise ValueError('backing image changed')
    mount_path = root + '/mounts/PortstrideM13'
    mount_stat = os.stat(mount_path, follow_symlinks=False)
    if ident(mount_fd) != expected_mount or [mount_stat.st_dev, mount_stat.st_ino] != expected_mount:
        raise ValueError('mount identity changed')
    result = subprocess.run(['/usr/bin/hdiutil', 'info', '-plist'], stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False)
    if result.returncode:
        raise ValueError('attachment information unavailable')
    info = plistlib.loads(result.stdout)
    images = info.get('images')
    if not isinstance(images, list) or len(images) != 1 or images[0].get('image-path') != image_path:
        raise ValueError('ambiguous backing attachment')
    entities = images[0].get('system-entities')
    if not isinstance(entities, list) or correlate(image_path, root + '/mounts', {'system-entities': entities}, info) != mount_path:
        raise ValueError('attachment does not identify expected mount')
    mount_listing = subprocess.run(['/sbin/mount'], stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False)
    if mount_listing.returncode:
        raise ValueError('mount table unavailable')
    lines = [line for line in mount_listing.stdout.decode('utf-8').splitlines() if ' on ' + mount_path + ' (' in line]
    if len(lines) != 1 or ' (apfs, ' not in lines[0] or lines[0].split(' on ', 1)[0] not in [item.get('dev-entry') for item in entities if item.get('mount-point') == mount_path]:
        raise ValueError('filesystem or mounted device mismatch')
    if os.fpathconf(mount_fd, 11) != 0:
        raise ValueError('case behavior unavailable or changed')


def validate_prior_batch(records, digest, revision, mount_identity):
    if len(records) != 7 + 2 * len(TESTS):
        raise ValueError('prior batch incomplete or unexpected')
    start, parent = records[5:7]
    if start.get('state') != 'fixture_setup_started' or start.get('binary_sha256') != digest or start.get('source_revision') != revision or start.get('mount') != mount_identity:
        raise ValueError('prior batch pins or mount differ')
    if parent.get('state') != 'fixture_parent_created' or not re.fullmatch(r'portstride-test-parent-[0-9a-f]{32}', parent.get('name', '')) or not isinstance(parent.get('identity'), list) or len(parent['identity']) != 2:
        raise ValueError('prior fixture parent not identified')
    for index, name in enumerate(TESTS):
        start, result = records[7 + 2 * index:9 + 2 * index]
        if start.get('state') != 'test_started' or start.get('test') != name or result.get('state') != 'test_passed' or result.get('test') != name:
            raise ValueError('prior test incomplete or unexpected')
    return parent


def validate_benchmark_prior(records, mount_identity):
    boundary = 7 + 2 * len(TESTS)
    first = validate_prior_batch(records[:boundary], PRIOR_DIGEST, PRIOR_REVISION, mount_identity)
    if 'batch' in records[5]:
        raise ValueError('unexpected first batch schema')
    if len(records) != boundary + 2 + 2 * len(NEXT_TESTS):
        raise ValueError('next batch incomplete or unexpected')
    start, parent = records[boundary:boundary + 2]
    if start.get('state') != 'fixture_setup_started' or start.get('batch') != 'next' or start.get('binary_sha256') != PRIOR_DIGEST or start.get('source_revision') != PRIOR_REVISION or start.get('mount') != mount_identity:
        raise ValueError('next batch pins or mount differ')
    if parent.get('state') != 'fixture_parent_created' or not re.fullmatch(r'portstride-test-parent-[0-9a-f]{32}', parent.get('name', '')) or not isinstance(parent.get('identity'), list) or len(parent['identity']) != 2 or parent['name'] == first['name'] or parent['identity'] == first['identity']:
        raise ValueError('next fixture parent not identified')
    for index, name in enumerate(NEXT_TESTS):
        start, result = records[boundary + 2 + 2 * index:boundary + 4 + 2 * index]
        if start.get('state') != 'test_started' or start.get('test') != name or result.get('state') != 'test_passed' or result.get('test') != name:
            raise ValueError('next test incomplete or unexpected')
    return [first, parent]


def validate_metadata_prior(records, mount_identity, benchmark_digest, benchmark_revision):
    if not re.fullmatch(r'[0-9a-f]{64}', benchmark_digest or '') or not re.fullmatch(r'[0-9a-f]{40}', benchmark_revision or ''):
        raise ValueError('prior benchmark pins required')
    boundary = 7 + 2 * len(TESTS) + 2 + 2 * len(NEXT_TESTS)
    parents = validate_benchmark_prior(records[:boundary], mount_identity)
    if len(records) != boundary + 5:
        raise ValueError('benchmark batch incomplete or unexpected')
    start, parent, test_start, pending, passed = records[boundary:]
    if start.get('state') != 'fixture_setup_started' or start.get('batch') != 'benchmark' or start.get('binary_sha256') != benchmark_digest or start.get('source_revision') != benchmark_revision or start.get('mount') != mount_identity:
        raise ValueError('benchmark pins or mount differ')
    if parent.get('state') != 'fixture_parent_created' or not re.fullmatch(r'portstride-test-parent-[0-9a-f]{32}', parent.get('name', '')) or not isinstance(parent.get('identity'), list) or len(parent['identity']) != 2 or any(parent['name'] == prior['name'] or parent['identity'] == prior['identity'] for prior in parents):
        raise ValueError('benchmark fixture parent not identified')
    test = BENCHMARK_TESTS[0]
    if test_start.get('state') != 'test_started' or test_start.get('test') != test or pending.get('state') != 'test_finished_pending_verification' or pending.get('test') != test or pending.get('exit_code') != 0 or not isinstance(pending.get('stdout'), str) or not isinstance(pending.get('stderr'), str) or passed.get('state') != 'test_passed' or passed.get('test') != test:
        raise ValueError('benchmark test incomplete or unexpected')
    return parents + [parent]


def check_benchmark_space(host_fd, mount_fd):
    # These reserves cover the planned logical payload, not filesystem overhead.
    host, mount = os.fstatvfs(host_fd), os.fstatvfs(mount_fd)
    if host.f_bavail * host.f_frsize < 8 * 1024**3 + 64 * 1024**2 or mount.f_bavail * mount.f_frsize < 64 * 1024**2:
        raise ValueError('insufficient free space for bounded benchmark')


def finish_benchmark(test, result, record, postcheck):
    record({'state':'test_finished_pending_verification', 'test':test, 'exit_code':result.returncode, 'stdout':result.stdout.decode('utf-8', 'replace'), 'stderr':result.stderr.decode('utf-8', 'replace')})
    postcheck()
    record({'state':'test_passed', 'test':test})


def run(root, binary, approved, reviewed_digest=None, reviewed_revision=None, batch='first', benchmark_digest=None, benchmark_revision=None):
    if not approved:
        raise PermissionError('separate fixture-write approval required')
    if batch not in ('first', 'next', 'benchmark', 'metadata'):
        raise ValueError('unknown batch')
    tests = {'first': TESTS, 'next': NEXT_TESTS, 'benchmark': BENCHMARK_TESTS, 'metadata': METADATA_TESTS}[batch]
    parent, name = os.path.split(root)
    if os.path.dirname(parent) != '/private/tmp' or not os.path.basename(parent).startswith('portstride-m13-parent-') or not name.startswith('portstride-m13-'):
        raise ValueError('unexpected run location')
    expected_dir = os.path.join(REPO, 'target', 'debug', 'deps')
    if os.path.dirname(binary) != expected_dir or not os.path.basename(binary).startswith('portstride_platform_macos-'):
        raise ValueError('expected prebuilt platform test binary')
    binary_fd = os.open(binary, FILE)
    parent_fd = os.open(parent, DIR)
    try:
        root_fd = os.open(name, DIR, dir_fd=parent_fd)
        try:
            manifest_fd = os.open('manifest.jsonl', os.O_RDWR | os.O_APPEND | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=root_fd)
            image_fd = os.open('image.dmg', FILE, dir_fd=root_fd)
            mount_parent_fd = os.open('mounts', DIR, dir_fd=root_fd)
            mount_fd = os.open('PortstrideM13', DIR, dir_fd=mount_parent_fd)
            try:
                b = os.fstat(binary_fd)
                if not stat.S_ISREG(b.st_mode) or b.st_uid != os.geteuid() or b.st_nlink != 1 or not b.st_mode & 0o100:
                    raise ValueError('unsafe test binary')
                require_digest(binary_fd, reviewed_digest)
                verify_revision(reviewed_revision)
                with os.fdopen(os.dup(manifest_fd), 'r', encoding='utf-8') as f:
                    records = [json.loads(line) for line in f]
                if len(records) < 5 or records[0].get('state') != 'prepared' or records[0].get('run') != name or records[1] != {'state':'command_returned','exit_code':0} or records[2].get('state') != 'created' or records[3].get('state') != 'attach_started' or records[4].get('state') != 'attachment_preliminary' or records[4].get('mount') != root + '/mounts/PortstrideM13':
                    raise ValueError('unexpected manifest state')
                p, r = os.fstat(parent_fd), os.fstat(root_fd)
                if p.st_uid != os.geteuid() or p.st_mode & 0o077 or r.st_uid != os.geteuid() or r.st_mode & 0o077:
                    raise ValueError('untrusted parent or run')
                for fd in (manifest_fd, image_fd):
                    s = os.fstat(fd)
                    if not stat.S_ISREG(s.st_mode) or s.st_nlink != 1 or s.st_uid != os.geteuid():
                        raise ValueError('unsafe manifest or image')
                mount_identity = ident(mount_fd)
                if batch == 'first':
                    if len(records) != 5:
                        raise ValueError('first batch already started or unexpected state')
                    prior_parents = []
                elif batch == 'next':
                    prior_parents = [validate_prior_batch(records, reviewed_digest, reviewed_revision, mount_identity)]
                elif batch == 'benchmark':
                    prior_parents = validate_benchmark_prior(records, mount_identity)
                else:
                    prior_parents = validate_metadata_prior(records, mount_identity, benchmark_digest, benchmark_revision)
                def check():
                    named_parent = os.stat(parent, follow_symlinks=False)
                    if [named_parent.st_dev, named_parent.st_ino] != records[0]['parent'] or ident(parent_fd) != records[0]['parent']:
                        raise ValueError('parent identity changed')
                    bound(parent_fd, name, root_fd, records[0]['root'])
                    bound(root_fd, 'manifest.jsonl', manifest_fd, records[0]['manifest'])
                    bound(root_fd, 'image.dmg', image_fd, records[2]['identity'])
                    bound(root_fd, 'mounts', mount_parent_fd, records[3]['mount_root'])
                    bound(mount_parent_fd, 'PortstrideM13', mount_fd, mount_identity)
                    bs = os.stat(binary, follow_symlinks=False)
                    if [bs.st_dev, bs.st_ino] != ident(binary_fd):
                        raise ValueError('test binary changed')
                    require_digest(binary_fd, reviewed_digest)
                    verify_revision(reviewed_revision)
                    verify_run(root, mount_fd, image_fd, records[2]['identity'], mount_identity)
                def record(value):
                    write_all(manifest_fd, (json.dumps(value, sort_keys=True) + '\n').encode())
                    os.fsync(manifest_fd)
                check()
                verify_test_names(binary, tests)
                check()
                for prior_parent in prior_parents:
                    previous_fd = os.open(prior_parent['name'], DIR, dir_fd=mount_fd)
                    try:
                        bound(mount_fd, prior_parent['name'], previous_fd, prior_parent['identity'])
                    finally:
                        os.close(previous_fd)
                if batch in ('benchmark', 'metadata'):
                    check_benchmark_space(parent_fd, mount_fd)
                record({'state':'fixture_setup_started', 'batch':batch, 'mount':mount_identity, 'binary_sha256':reviewed_digest, 'source_revision':reviewed_revision})
                fixture_name = 'portstride-test-parent-' + secrets.token_hex(16)
                os.mkdir(fixture_name, 0o700, dir_fd=mount_fd)
                fixture_fd = os.open(fixture_name, DIR, dir_fd=mount_fd)
                try:
                    fixture_identity = ident(fixture_fd)
                    record({'state':'fixture_parent_created', 'name':fixture_name, 'identity':fixture_identity})
                    for test in tests:
                        check()
                        bound(mount_fd, fixture_name, fixture_fd, fixture_identity)
                        record({'state':'test_started', 'test':test})
                        try:
                            result = run_test(binary, root + '/mounts/PortstrideM13/' + fixture_name, test)
                        except TestFailure as error:
                            result = error.result
                            record({'state':'test_failed', 'test':test, 'exit_code':result.returncode, 'stdout':result.stdout.decode('utf-8', 'replace'), 'stderr':result.stderr.decode('utf-8', 'replace')})
                            raise
                        if batch in ('benchmark', 'metadata'):
                            def postcheck():
                                check()
                                bound(mount_fd, fixture_name, fixture_fd, fixture_identity)
                            finish_benchmark(test, result, record, postcheck)
                        else:
                            record({'state':'test_passed', 'test':test, 'stdout':result.stdout.decode('utf-8', 'replace'), 'stderr':result.stderr.decode('utf-8', 'replace')})
                finally:
                    os.close(fixture_fd)
            finally:
                for fd in (mount_fd, mount_parent_fd, image_fd, manifest_fd):
                    os.close(fd)
        finally:
            os.close(root_fd)
    finally:
        os.close(parent_fd)
        os.close(binary_fd)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('run_directory')
    parser.add_argument('test_binary')
    approvals = parser.add_mutually_exclusive_group()
    approvals.add_argument('--execute-approved-fixture-writes', action='store_true')
    approvals.add_argument('--execute-approved-next-fixture-writes', action='store_true')
    approvals.add_argument('--execute-approved-benchmark-fixture-writes', action='store_true')
    approvals.add_argument('--execute-approved-metadata-fixture-writes', action='store_true')
    parser.add_argument('--reviewed-sha256', required=True)
    parser.add_argument('--reviewed-revision', required=True)
    parser.add_argument('--batch', choices=('first', 'next', 'benchmark', 'metadata'), required=True)
    parser.add_argument('--prior-benchmark-sha256')
    parser.add_argument('--prior-benchmark-revision')
    args = parser.parse_args()
    approved = {'first': args.execute_approved_fixture_writes, 'next': args.execute_approved_next_fixture_writes, 'benchmark': args.execute_approved_benchmark_fixture_writes, 'metadata': args.execute_approved_metadata_fixture_writes}[args.batch]
    run(args.run_directory, args.test_binary, approved, args.reviewed_sha256, args.reviewed_revision, args.batch, args.prior_benchmark_sha256, args.prior_benchmark_revision)


if __name__ == '__main__':
    main()
