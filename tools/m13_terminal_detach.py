#!/usr/bin/env python3
"""Preflight or separately approved non-force detach of a manifest-bound image.

Run only in a trusted normal-Terminal session with no concurrent storage changes.
Output is private JSON lines containing complete raw command output (base64).
Before invocation redirect stdout to a newly created private 0600 regular file on
a filesystem other than the image. This script does not create the evidence file.
Never use sudo.
"""
import argparse
import m13_attach as attachment
import m13_evidence as durable
import m13_fixture_bridge as bridge
import m13_image_create as creation
import base64
import hashlib
import json
import os
import plistlib
import re
import stat
import subprocess
import sys

DIR = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
FILE = os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC


_archive = None
_archive_number = 500


def next_archive_number(archive):
    # A preflight and a later detach each keep their own records; never reuse a name.
    used = [int(m.group(1)) for m in (re.fullmatch(r'operation-(\d{3})\.json(\.complete)?', x) for x in os.listdir(archive)) if m]
    return max([499, *used]) + 1


def archive_event(kind, argv, exit_code, stdout, stderr):
    global _archive_number
    if _archive is None:
        return
    name = f'operation-{_archive_number:03}.json'
    _archive_number += 1
    digest = durable.store_command(_archive, name, argv, exit_code, stdout, stderr)
    durable.checkpoint(_archive, name, digest)


def require_prerequisites(root, recovery):
    archive = attachment.archive_path(root)
    with open(root + '/manifest.jsonl', 'rb') as source:
        raw = source.read(durable.MAX_BYTES + 1)
    if len(raw) > durable.MAX_BYTES:
        raise ValueError('manifest exceeds archive bound')
    records = [json.loads(line) for line in raw.splitlines()]
    if len(records) < 3:
        raise ValueError('creation manifest incomplete')
    attachment.require_creation_checkpoint(root, records[:3], require_current=False)
    with open(os.path.join(archive, 'manifest-003.jsonl'), 'rb') as source:
        if source.read(durable.MAX_BYTES + 1) != b''.join(raw.splitlines(keepends=True)[:3]):
            raise ValueError('creation manifest archive differs')
    if recovery:
        available = sorted(x for x in os.listdir(archive) if x.startswith(('manifest-', 'operation-')))
        return archive, records, {'recovery': True, 'available_records': available,
                                  'missing_or_incomplete_stages': [x.get('state') for x in records[3:]]}
    if len(records) == 5:
        batch = 'first'
    elif len(records) == 7 + 2 * len(bridge.TESTS):
        batch = 'next'
    elif len(records) == 7 + 2 * len(bridge.TESTS) + 2 + 2 * len(bridge.NEXT_TESTS):
        batch = 'benchmark'
    elif len(records) == 7 + 2 * len(bridge.TESTS) + 2 + 2 * len(bridge.NEXT_TESTS) + 5:
        batch = 'metadata'
    elif len(records) == 7 + 2 * len(bridge.TESTS) + 2 + 2 * len(bridge.NEXT_TESTS) + 10:
        batch = 'metadata_completed'
    else:
        raise ValueError('incomplete or unexpected fixture manifest; recovery authorization required')
    if batch == 'metadata_completed':
        bridge.require_prerequisites(root, records, 'metadata')
        prior_name = 'manifest-404.jsonl'
        with open(os.path.join(archive, prior_name), 'rb') as f:
            prior = f.read(durable.MAX_BYTES + 1)
        durable.checkpoint(archive, prior_name, hashlib.sha256(prior).hexdigest())
        if prior != raw:
            raise ValueError('final metadata batch checkpoint differs')
    else:
        bridge.require_prerequisites(root, records, batch)
    return archive, records, {'recovery': False, 'completed_manifest_records': len(records)}


def unique(xs, label):
    if len(xs) != 1:
        raise ValueError('expected exactly one ' + label)
    return xs[0]


def parse_mounts(output):
    result = []
    for line in output.decode('utf-8', 'strict').splitlines():
        source, sep, rest = line.partition(' on ')
        mount, sep2, _ = rest.rpartition(' (')
        if not sep or not sep2 or not source or not mount.startswith('/'):
            raise ValueError('unrecognized mount listing')
        result.append((source, mount))
    return result


def validate_fat_graph(devices, mounted, all_disks, containers, mounts, expected_mount):
    whole = unique([x for x in all_disks if x.get('DeviceIdentifier') in devices], 'whole image disk')
    if whole.get('OSInternal') is not False or whole.get('Content') not in ('GUID_partition_scheme', 'FDisk_partition_scheme'):
        raise ValueError('unexpected image disk')
    parts = whole.get('Partitions')
    if not isinstance(parts, list) or not parts:
        raise ValueError('unrecognized image partitions')
    expected_devices = {whole['DeviceIdentifier']} | {x.get('DeviceIdentifier') for x in parts}
    if set(devices) != expected_devices:
        raise ValueError('image and partition graph differ')
    volume = unique([x for x in parts if x.get('MountPoint')], 'mounted partition')
    if volume['MountPoint'] != expected_mount or mounted.get('dev-entry') != '/dev/' + volume['DeviceIdentifier']:
        raise ValueError('mounted partition differs')
    if any(x is not volume and x.get('Content') != 'EFI' for x in parts):
        raise ValueError('unexpected image partition')
    if any(s.get('DeviceIdentifier') in expected_devices for c in containers for s in c.get('PhysicalStores', [])):
        raise ValueError('unexpected APFS store on image')
    relevant = [(src, point) for src, point in mounts if src.removeprefix('/dev/') in devices or point == expected_mount or point.startswith(expected_mount + '/')]
    if relevant != [('/dev/' + volume['DeviceIdentifier'], expected_mount)]:
        raise ValueError('unexpected mount, alias, or nested mount')
    return tuple(sorted(expected_devices))


def validate_topology(info, disks, apfs, mounts, image, expected_mount, filesystem='apfs'):
    if filesystem not in creation.FILESYSTEMS:
        raise ValueError('unknown filesystem')
    images = info.get('images')
    if not isinstance(images, list) or len(images) != 1:
        raise ValueError('unexpected image attachments')
    img = unique([x for x in images if isinstance(x, dict) and x.get('image-path') == image], 'image')
    entities = img.get('system-entities')
    if not isinstance(entities, list) or not all(isinstance(x, dict) for x in entities):
        raise ValueError('invalid image entities')
    devices = [e.get('dev-entry', '').removeprefix('/dev/') for e in entities]
    if not devices or len(set(devices)) != len(devices) or any(not re.fullmatch(r'disk\d+(s\d+)*', d) for d in devices):
        raise ValueError('invalid or duplicate image devices')
    mounted = unique([e for e in entities if e.get('mount-point')], 'image mount')
    if mounted['mount-point'] != expected_mount:
        raise ValueError('unexpected image mount')
    all_disks = disks.get('AllDisksAndPartitions')
    containers = apfs.get('Containers')
    if not isinstance(all_disks, list) or not isinstance(containers, list):
        raise ValueError('invalid disk or APFS records')
    if filesystem in ('exfat', 'fat32'):
        return validate_fat_graph(devices, mounted, all_disks, containers, mounts, expected_mount)
    whole = unique([x for x in all_disks if x.get('DeviceIdentifier') in devices and x.get('Content') == 'GUID_partition_scheme' and x.get('OSInternal') is False], 'whole image disk')
    parts = whole.get('Partitions')
    if not isinstance(parts, list) or not parts or any(x.get('DeviceIdentifier') not in devices for x in parts):
        raise ValueError('unrecognized image partitions')
    store = unique([x for x in parts if x.get('Content') == 'Apple_APFS'], 'APFS physical store')
    if any(x.get('Content') not in ('Apple_APFS', 'EFI') or x.get('MountPoint') for x in parts):
        raise ValueError('unexpected image partition or mounted partition')
    store_id = store['DeviceIdentifier']
    container = unique([x for x in containers if any(s.get('DeviceIdentifier') == store_id for s in x.get('PhysicalStores', []))], 'APFS container')
    stores=container.get('PhysicalStores'); volumes=container.get('Volumes')
    if not isinstance(stores,list) or len(stores)!=1 or stores[0].get('DeviceIdentifier')!=store_id or not isinstance(volumes,list) or len(volumes)!=1:
        raise ValueError('unexpected APFS stores or volumes')
    vol=volumes[0]; container_id=container.get('ContainerReference'); volume_id=vol.get('DeviceIdentifier')
    if not container.get('APFSContainerUUID') or not vol.get('APFSVolumeUUID'):
        raise ValueError('container or volume UUID unavailable')
    expected_devices={whole['DeviceIdentifier'],container_id,volume_id} | {x.get('DeviceIdentifier') for x in parts}
    if set(devices)!=expected_devices or mounted.get('dev-entry') != '/dev/'+volume_id:
        raise ValueError('image and APFS graph differ')
    if not store.get('DiskUUID') or store.get('DiskUUID') != stores[0].get('DiskUUID'):
        raise ValueError('physical store UUID differs or is unavailable')
    disk_container=unique([x for x in all_disks if x.get('DeviceIdentifier')==container_id], 'disk container')
    if [x.get('DeviceIdentifier') for x in disk_container.get('APFSPhysicalStores',[])] != [store_id]:
        raise ValueError('physical stores disagree')
    disk_vol=unique(disk_container.get('APFSVolumes',[]), 'disk volume')
    if disk_vol.get('DeviceIdentifier')!=volume_id or disk_vol.get('VolumeUUID')!=vol.get('APFSVolumeUUID') or disk_vol.get('MountPoint')!=expected_mount or disk_vol.get('MountedSnapshots')!=[]:
        raise ValueError('volume records disagree or snapshots mounted')
    relevant=[(src,point) for src,point in mounts if src.removeprefix('/dev/') in devices or src.removeprefix('/dev/').startswith(volume_id+'s') or point==expected_mount or point.startswith(expected_mount.rstrip('/')+'/')]
    if relevant != [('/dev/'+volume_id, expected_mount)]:
        raise ValueError('unexpected mount, alias, or nested mount')
    return tuple(sorted(expected_devices))


def validate_absence(info, disks, apfs, mounts, expected_mount, devices):
    if not isinstance(info, dict) or info.get('images') != []:
        raise ValueError('attachment absence unconfirmed')
    entries = disks.get('AllDisksAndPartitions') if isinstance(disks, dict) else None
    all_disks = disks.get('AllDisks') if isinstance(disks, dict) else None
    containers = apfs.get('Containers') if isinstance(apfs, dict) else None
    if not isinstance(entries, list) or not isinstance(all_disks, list) or not isinstance(containers, list):
        raise ValueError('device absence unconfirmed')
    def identifier(entry):
        if not isinstance(entry, dict) or not re.fullmatch(r'disk\d+(s\d+)*', entry.get('DeviceIdentifier', '')):
            raise ValueError('unrecognized disk entry')
        return entry['DeviceIdentifier']
    if any(not isinstance(x, str) or not re.fullmatch(r'disk\d+(s\d+)*', x) for x in all_disks) or set(all_disks) & set(devices) or any(any(x.startswith(d + 's') for d in devices) for x in all_disks):
        raise ValueError('disk list incomplete or affected device remains')
    for entry in entries:
        names = [identifier(entry)]
        for key in ('Partitions', 'APFSPhysicalStores', 'APFSVolumes'):
            children = entry.get(key, [])
            if not isinstance(children, list):
                raise ValueError('unrecognized disk children')
            names.extend(identifier(child) for child in children)
            if key == 'APFSVolumes':
                for child in children:
                    snapshots = child.get('MountedSnapshots', [])
                    if not isinstance(snapshots, list): raise ValueError('unrecognized mounted snapshots')
                    for snapshot in snapshots:
                        if not isinstance(snapshot, dict) or not re.fullmatch(r'disk\d+(s\d+)*', snapshot.get('SnapshotBSD', '')):
                            raise ValueError('unrecognized snapshot')
                        names.append(snapshot['SnapshotBSD'])
        if set(names) & set(devices) or any(any(n.startswith(d + 's') for d in devices) for n in names):
            raise ValueError('device remains or was reused')
    for container in containers:
        if not isinstance(container, dict) or not re.fullmatch(r'disk\d+(s\d+)*', container.get('ContainerReference', '')):
            raise ValueError('unrecognized APFS container')
        names = [container['ContainerReference']]
        for key in ('PhysicalStores', 'Volumes'):
            children = container.get(key)
            if not isinstance(children, list):
                raise ValueError('unrecognized APFS children')
            names.extend(identifier(child) for child in children)
        if set(names) & set(devices):
            raise ValueError('APFS device remains or was reused')
    if any(p == expected_mount or p.startswith(expected_mount + '/') or src.removeprefix('/dev/') in devices or any(src.removeprefix('/dev/').startswith(d+'s') for d in devices) for src, p in mounts):
        raise ValueError('mount absence unconfirmed')


def validate_evidence_sink():
    s = os.fstat(1)
    if not stat.S_ISREG(s.st_mode) or s.st_uid != os.geteuid() or s.st_nlink != 1 or stat.S_IMODE(s.st_mode) != 0o600:
        raise ValueError('stdout must be a private owned 0600 regular file')
    return s.st_dev


def check_evidence_binding(sink, image, manifest, mount):
    if sink.st_dev == mount.st_dev or (sink.st_dev, sink.st_ino) in ((image.st_dev, image.st_ino), (manifest.st_dev, manifest.st_ino)):
        raise ValueError('evidence file is on image or aliases a protected file')


def establish_evidence_binding(root, filesystem='apfs'):
    parent, name = os.path.split(root)
    if os.path.dirname(parent) != '/private/tmp' or not os.path.basename(parent).startswith('portstride-m13-parent-') or not re.fullmatch(r'portstride-m13-[0-9a-f]{32}', name):
        raise ValueError('not an M1.3 private run')
    p = os.open(parent, DIR)
    try:
        r = os.open(name, DIR, dir_fd=p)
        try:
            image = os.open('image.dmg', FILE, dir_fd=r)
            try:
                manifest = os.open('manifest.jsonl', FILE, dir_fd=r)
                try:
                    mounts = os.open('mounts', DIR, dir_fd=r)
                    try:
                        mount = os.open(creation.volume_name(filesystem), DIR, dir_fd=mounts)
                        try:
                            check_evidence_binding(os.fstat(1), os.fstat(image), os.fstat(manifest), os.fstat(mount))
                        finally:
                            os.close(mount)
                    finally:
                        os.close(mounts)
                finally:
                    os.close(manifest)
            finally:
                os.close(image)
        finally:
            os.close(r)
    finally:
        os.close(p)


def emit(record):
    data = json.dumps(record, sort_keys=True).encode()
    archive_event('event', ['event', record.get('kind', 'unknown')], 0, data, b'')
    print(data.decode(), flush=True)
    os.fsync(1)


def command(argv):
    try:
        result=subprocess.run(argv,stdout=subprocess.PIPE,stderr=subprocess.PIPE,check=False)
    except OSError as error:
        archive_event('command', argv, None, b'', str(error).encode())
        emit({'kind':'command','argv':argv,'launch_errno':error.errno})
        raise
    archive_event('command', argv, result.returncode, result.stdout, result.stderr)
    emit({'kind':'command','argv':argv,'exit_code':result.returncode,'stdout_base64':base64.b64encode(result.stdout).decode(),'stderr_base64':base64.b64encode(result.stderr).decode()})
    if result.returncode:
        raise RuntimeError('command failed; retain evidence, do not retry')
    return result.stdout


def open_bound(parent_fd,name,flags,expected):
    fd=os.open(name,flags,dir_fd=parent_fd);s=os.fstat(fd);n=os.stat(name,dir_fd=parent_fd,follow_symlinks=False)
    if [s.st_dev,s.st_ino]!=expected or [n.st_dev,n.st_ino]!=expected:
        os.close(fd);raise ValueError('manifest identity or binding changed')
    return fd


def recorded_mount_identity(attachment_record, setups):
    # Attachment records it; every later fixture batch must agree.
    found = [x['mount'] for x in setups]
    if attachment_record.get('mount_identity') is not None:
        found.append(attachment_record['mount_identity'])
    if not found or any(x != found[0] for x in found):
        raise ValueError('mount identity missing or inconsistent')
    return found[0]


def preflight(root, expected_digest, recovery=False, filesystem='apfs'):
    volume = creation.volume_name(filesystem)
    parent,name=os.path.split(root)
    if os.path.dirname(parent)!='/private/tmp' or not os.path.basename(parent).startswith('portstride-m13-parent-') or not re.fullmatch(r'portstride-m13-[0-9a-f]{32}',name):
        raise ValueError('not an M1.3 private run')
    p=os.open(parent,DIR);r=os.open(name,DIR,dir_fd=p)
    try:
        for fd in (p,r):
            s=os.fstat(fd)
            if s.st_uid!=os.geteuid() or s.st_mode&0o077:raise ValueError('run is not private')
        m=os.open('manifest.jsonl',FILE,dir_fd=r)
        try:
            st=os.fstat(m)
            if not stat.S_ISREG(st.st_mode) or st.st_uid!=os.geteuid() or st.st_nlink!=1:raise ValueError('unsafe manifest')
            with os.fdopen(os.dup(m),'rb') as f:raw=f.read(4*1024*1024+1)
            if len(raw)>4*1024*1024 or hashlib.sha256(raw).hexdigest()!=expected_digest:raise ValueError('manifest fingerprint mismatch')
            records=[json.loads(line) for line in raw.splitlines()]
            if len(records)<(3 if recovery else 5) or records[0].get('run')!=name or records[0].get('state')!='prepared' or records[1]!={'state':'command_returned','exit_code':0} or records[2].get('state')!='created' or (not recovery and (records[3].get('state')!='attach_started' or records[4].get('state')!='attachment_preliminary')):raise ValueError('unexpected provenance')
            bridge.require_filesystem(records[0], filesystem)
            def same(fd,expected):
                s=os.fstat(fd);return [s.st_dev,s.st_ino]==expected
            if not same(p,records[0]['parent']) or not same(r,records[0]['root']) or not same(m,records[0]['manifest']):raise ValueError('run identity changed')
            named_parent=os.stat(parent,follow_symlinks=False);named_root=os.stat(name,dir_fd=p,follow_symlinks=False);named_manifest=os.stat('manifest.jsonl',dir_fd=r,follow_symlinks=False)
            if [named_parent.st_dev,named_parent.st_ino]!=records[0]['parent'] or [named_root.st_dev,named_root.st_ino]!=records[0]['root'] or [named_manifest.st_dev,named_manifest.st_ino]!=records[0]['manifest']:raise ValueError('run binding changed')
            image_fd=open_bound(r,'image.dmg',FILE,records[2]['identity'])
            mounts_fd=open_bound(r,'mounts',DIR,records[3]['mount_root'])
            try:
                if not stat.S_ISREG(os.fstat(image_fd).st_mode) or os.fstat(image_fd).st_nlink!=1 or os.fstat(image_fd).st_uid!=os.geteuid():raise ValueError('invalid image')
                mount=creation.mount_path(root,filesystem)
                if not recovery and records[4].get('mount')!=mount:raise ValueError('mount differs from manifest')
                setups=[x for x in records if x.get('state')=='fixture_setup_started' and x.get('mount')]
                if recovery:
                    expected_mount = setups[0]['mount'] if setups else None
                else:
                    expected_mount = recorded_mount_identity(records[4], setups)
                mount_fd=os.open(volume,DIR,dir_fd=mounts_fd) if recovery and expected_mount is None else open_bound(mounts_fd,volume,DIR,expected_mount)
                try:
                    validate_evidence_sink()
                    check_evidence_binding(os.fstat(1), os.fstat(image_fd), os.fstat(m), os.fstat(mount_fd))
                    if recovery and expected_mount is None:
                        expected_mount = [os.fstat(mount_fd).st_dev, os.fstat(mount_fd).st_ino]
                    image=root+'/image.dmg'
                    info=plistlib.loads(command(['/usr/bin/hdiutil','info','-plist']))
                    disks=plistlib.loads(command(['/usr/sbin/diskutil','list','-plist']))
                    apfs=plistlib.loads(command(['/usr/sbin/diskutil','apfs','list','-plist']))
                    mounts=parse_mounts(command(['/sbin/mount']))
                    ids=validate_topology(info,disks,apfs,mounts,image,mount,filesystem)
                    # Recheck pinned names and descriptors after command collection.
                    for par,n,fd,expected in [(p,name,r,records[0]['root']),(r,'manifest.jsonl',m,records[0]['manifest']),(r,'image.dmg',image_fd,records[2]['identity']),(r,'mounts',mounts_fd,records[3]['mount_root']),(mounts_fd,volume,mount_fd,expected_mount)]:
                        check=open_bound(par,n,DIR if fd in (r,mounts_fd,mount_fd) else FILE,expected);os.close(check)
                    os.lseek(m, 0, os.SEEK_SET)
                    with os.fdopen(os.dup(m), 'rb') as current_manifest:
                        current_bytes = current_manifest.read(4*1024*1024+1)
                    if hashlib.sha256(current_bytes).hexdigest() != expected_digest:
                        raise ValueError('manifest content changed during preflight')
                    return {'mount':mount,'image':image,'devices':ids}
                finally:os.close(mount_fd)
            finally:os.close(image_fd);os.close(mounts_fd)
        finally:os.close(m)
    finally:os.close(r);os.close(p)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('run_directory');parser.add_argument('--manifest-sha256',required=True)
    approvals=parser.add_mutually_exclusive_group()
    approvals.add_argument('--approved-detach',action='store_true',help='normal detach approval')
    approvals.add_argument('--approved-recovery-detach',action='store_true',help='separate recovery detach approval')
    parser.add_argument('--filesystem',choices=tuple(creation.FILESYSTEMS),default='apfs')
    parser.add_argument('--recovery',action='store_true',help='preflight interrupted run')
    args=parser.parse_args()
    if not re.fullmatch(r'[0-9a-f]{64}',args.manifest_sha256):parser.error('invalid fingerprint')
    try:
        validate_evidence_sink()
        establish_evidence_binding(args.run_directory,args.filesystem)
    except Exception:
        print('private evidence file and safe run binding required', file=sys.stderr)
        raise SystemExit(1)
    global _archive, _archive_number
    recovery = args.recovery or args.approved_recovery_detach
    if args.approved_detach and recovery:
        parser.error('normal and recovery modes differ')
    try:
        _archive, _, status = require_prerequisites(args.run_directory, recovery)
        _archive_number = next_archive_number(_archive) if _archive else 500
        emit({'kind':'prerequisites_checked', **status})
        evidence=preflight(args.run_directory,args.manifest_sha256,recovery,args.filesystem)
        emit({'kind':'preflight_passed','evidence':evidence})
        if not (args.approved_detach or args.approved_recovery_detach):return
        # Fresh checks are repeated immediately before the single non-force operation.
        evidence=preflight(args.run_directory,args.manifest_sha256,recovery,args.filesystem)
        command(['/usr/bin/hdiutil','detach',evidence['mount']])
        info=plistlib.loads(command(['/usr/bin/hdiutil','info','-plist']))
        mounts=parse_mounts(command(['/sbin/mount']))
        disks=plistlib.loads(command(['/usr/sbin/diskutil','list','-plist']))
        apfs=plistlib.loads(command(['/usr/sbin/diskutil','apfs','list','-plist']))
        validate_absence(info, disks, apfs, mounts, evidence['mount'], evidence['devices'])
        emit({'kind':'detach_verified'})
    except Exception as error:
        try:
            emit({'kind':'stopped_or_uncertain','error':str(error)})
        except Exception:
            print('evidence write failed; operation state is uncertain', file=sys.stderr)
        raise SystemExit(1)


if __name__=='__main__':main()
