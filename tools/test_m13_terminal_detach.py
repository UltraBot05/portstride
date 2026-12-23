import unittest
from m13_terminal_detach import validate_topology

class TopologyTests(unittest.TestCase):
    def setUp(self):
        self.path='/fixture/image.dmg'; self.mount='/fixture/mounts/PortstrideM13'
        self.info={'images':[{'image-path':self.path,'system-entities':[{'dev-entry':'/dev/disk40'},{'dev-entry':'/dev/disk40s2'},{'dev-entry':'/dev/disk41'},{'dev-entry':'/dev/disk41s1','mount-point':self.mount}]}]}
        self.apfs={'Containers':[{'ContainerReference':'disk41','APFSContainerUUID':'CONTAINER','PhysicalStores':[{'DeviceIdentifier':'disk40s2','DiskUUID':'STORE'}],'Volumes':[{'DeviceIdentifier':'disk41s1','APFSVolumeUUID':'VOL'}]}]}
        self.disks={'AllDisksAndPartitions':[{'DeviceIdentifier':'disk40','Content':'GUID_partition_scheme','OSInternal':False,'Partitions':[{'DeviceIdentifier':'disk40s2','Content':'Apple_APFS','DiskUUID':'STORE'}]},{'DeviceIdentifier':'disk41','APFSPhysicalStores':[{'DeviceIdentifier':'disk40s2'}],'APFSVolumes':[{'DeviceIdentifier':'disk41s1','VolumeUUID':'VOL','MountPoint':self.mount,'MountedSnapshots':[]}]}]}
        self.mounts=[('/dev/disk41s1',self.mount)]
    def call(self):return validate_topology(self.info,self.disks,self.apfs,self.mounts,self.path,self.mount)
    def test_expected(self):self.assertEqual(self.call(),('disk40','disk40s2','disk41','disk41s1'))
    def test_extra_volume_rejected(self):
        self.apfs['Containers'][0]['Volumes'].append({'DeviceIdentifier':'disk41s2','APFSVolumeUUID':'OTHER'})
        with self.assertRaises(ValueError):self.call()
    def test_nested_mount_rejected(self):
        self.mounts.append(('/dev/disk9s1',self.mount+'/nested'))
        with self.assertRaises(ValueError):self.call()
    def test_image_alias_or_second_attachment_rejected(self):
        self.info['images'].append({'image-path':'/elsewhere','system-entities':[]})
        with self.assertRaises(ValueError):self.call()
    def test_mismatch_store_rejected(self):
        self.apfs['Containers'][0]['PhysicalStores'][0]['DeviceIdentifier']='disk40s3'
        with self.assertRaises(ValueError):self.call()
    def test_duplicate_mount_rejected(self):
        self.mounts.append(('/dev/disk41s1','/another'))
        with self.assertRaises(ValueError):self.call()
    def test_snapshot_rejected(self):
        self.disks['AllDisksAndPartitions'][1]['APFSVolumes'][0]['MountedSnapshots']=[{'DeviceIdentifier':'disk41s1s1'}]
        with self.assertRaises(ValueError):self.call()


class ControlFlowTests(unittest.TestCase):
    def run_main(self, preflight_side, command_side, approve=True):
        from unittest.mock import patch
        import io, m13_terminal_detach as mod
        args=['script','/fixture','--manifest-sha256','a'*64]
        if approve:args.append('--approved-detach')
        with patch.object(mod.sys if hasattr(mod,'sys') else __import__('sys'),'argv',args), patch.object(mod,'preflight',side_effect=preflight_side) as pre, patch.object(mod,'command',side_effect=command_side) as cmd, patch('sys.stdout',new_callable=io.StringIO), patch.object(mod,'validate_evidence_sink',return_value=1), patch.object(mod,'establish_evidence_binding'), patch.object(mod,'require_prerequisites',return_value=(None,[],{})), patch.object(mod.os,'fsync'):
            try:mod.main();exit_code=0
            except SystemExit as e:exit_code=e.code
            return exit_code,pre,cmd
    def evidence(self):return {'mount':'/fixture/mounts/PortstrideM13','image':'/fixture/image.dmg','devices':('disk40','disk40s2','disk41','disk41s1')}
    def test_preflight_mode_never_detaches(self):
        code,pre,cmd=self.run_main([self.evidence()],[],False)
        self.assertEqual(code,0);self.assertEqual(pre.call_count,1);cmd.assert_not_called()
    def test_changed_second_preflight_never_detaches(self):
        code,pre,cmd=self.run_main([self.evidence(),ValueError('changed')],[])
        self.assertEqual(code,1);self.assertEqual(pre.call_count,2);cmd.assert_not_called()
    def test_detach_then_postcheck_failure_never_retries(self):
        code,pre,cmd=self.run_main([self.evidence(),self.evidence()],[b'',RuntimeError('postcheck unavailable')])
        self.assertEqual(code,1);self.assertEqual(cmd.call_count,2)
        self.assertEqual(cmd.call_args_list[0].args[0],['/usr/bin/hdiutil','detach',self.evidence()['mount']])

class PostconditionTests(unittest.TestCase):
    def call(self, info, disks, apfs, mounts=()):
        from m13_terminal_detach import validate_absence
        return validate_absence(info,disks,apfs,mounts,'/fixture/mounts/PortstrideM13',('disk40','disk40s2','disk41','disk41s1'))
    def test_valid_absence(self):
        self.call({'images':[]},{'AllDisks':[],'AllDisksAndPartitions':[]},{'Containers':[]})
    def test_missing_disk_fields_are_unknown(self):
        with self.assertRaises(ValueError):self.call({'images':[]},{},{'Containers':[]})
    def test_invalid_disk_or_apfs_entries_are_unknown(self):
        for disks,apfs in [({'AllDisksAndPartitions':[{}]},{'Containers':[]}),({'AllDisksAndPartitions':[]},{'Containers':[{}]}),({'AllDisksAndPartitions':[{'DeviceIdentifier':'disk9','Partitions':[{}]}]},{'Containers':[]})]:
            with self.subTest(disks=disks,apfs=apfs):
                with self.assertRaises(ValueError):self.call({'images':[]},disks,apfs)
    def test_any_remaining_attachment_is_unknown(self):
        with self.assertRaises(ValueError):self.call({'images':[{'image-path':'/alias'}]},{'AllDisksAndPartitions':[]},{'Containers':[]})
    def test_retained_mount_or_device_is_unknown(self):
        with self.assertRaises(ValueError):self.call({'images':[]},{'AllDisksAndPartitions':[]},{'Containers':[]},[('/dev/disk41s1','/elsewhere')])

class SnapshotAliasTests(TopologyTests):
    def test_snapshot_device_mounted_elsewhere_is_rejected(self):
        self.mounts.append(('/dev/disk41s1s1','/elsewhere'))
        with self.assertRaises(ValueError):self.call()

class StrongerEvidenceTests(TopologyTests):
    def test_missing_container_uuid_rejected(self):
        self.apfs['Containers'][0].pop('APFSContainerUUID')
        with self.assertRaises(ValueError):self.call()
    def test_missing_volume_uuid_rejected(self):
        self.apfs['Containers'][0]['Volumes'][0].pop('APFSVolumeUUID')
        self.disks['AllDisksAndPartitions'][1]['APFSVolumes'][0].pop('VolumeUUID')
        with self.assertRaises(ValueError):self.call()

class StrongerPostconditionTests(PostconditionTests):
    def test_missing_all_disks_rejected(self):
        with self.assertRaises(ValueError):self.call({'images':[]},{'AllDisksAndPartitions':[]},{'Containers':[]})
    def test_snapshot_without_identity_rejected(self):
        disks={'AllDisks':['disk9'],'AllDisksAndPartitions':[{'DeviceIdentifier':'disk9','APFSVolumes':[{'DeviceIdentifier':'disk9s1','MountedSnapshots':[{}]}]}]}
        with self.assertRaises(ValueError):self.call({'images':[]},disks,{'Containers':[]})

class EvidenceSinkTests(unittest.TestCase):
    def test_reject_terminal_or_permissive_file(self):
        from unittest.mock import patch
        import types, m13_terminal_detach as mod, stat
        for mode in (stat.S_IFCHR|0o600, stat.S_IFREG|0o644):
            with self.subTest(mode=mode), patch.object(mod.os,'fstat',return_value=types.SimpleNamespace(st_mode=mode,st_uid=501,st_nlink=1)), patch.object(mod.os,'geteuid',return_value=501):
                with self.assertRaises(ValueError):mod.validate_evidence_sink()
    def test_accept_private_file(self):
        from unittest.mock import patch
        import types, m13_terminal_detach as mod, stat
        with patch.object(mod.os,'fstat',return_value=types.SimpleNamespace(st_mode=stat.S_IFREG|0o600,st_uid=501,st_nlink=1,st_dev=5)), patch.object(mod.os,'geteuid',return_value=501):
            self.assertEqual(mod.validate_evidence_sink(),5)

class SnapshotSchemaTests(unittest.TestCase):
    def test_other_volume_snapshot_with_real_schema_allowed(self):
        from m13_terminal_detach import validate_absence
        disks={'AllDisks':['disk9','disk9s1','disk9s1s1'],'AllDisksAndPartitions':[{'DeviceIdentifier':'disk9','APFSVolumes':[{'DeviceIdentifier':'disk9s1','MountedSnapshots':[{'SnapshotBSD':'disk9s1s1','SnapshotMountPoint':'/other'}]}]}]}
        validate_absence({'images':[]},disks,{'Containers':[]},[], '/fixture/mount',('disk40','disk41','disk41s1'))
    def test_target_snapshot_with_real_schema_rejected(self):
        from m13_terminal_detach import validate_absence
        disks={'AllDisks':['disk9'],'AllDisksAndPartitions':[{'DeviceIdentifier':'disk9','APFSVolumes':[{'DeviceIdentifier':'disk9s1','MountedSnapshots':[{'SnapshotBSD':'disk41s1s1','SnapshotMountPoint':'/other'}]}]}]}
        with self.assertRaises(ValueError):validate_absence({'images':[]},disks,{'Containers':[]},[], '/fixture/mount',('disk40','disk41','disk41s1'))

class CommandEvidenceTests(unittest.TestCase):
    def test_launch_error_is_logged_before_raising(self):
        from unittest.mock import patch
        import m13_terminal_detach as mod
        seen=[]
        with patch.object(mod.subprocess,'run',side_effect=OSError(13,'denied')), patch.object(mod,'emit',side_effect=seen.append):
            with self.assertRaises(OSError):mod.command(['/fake'])
        self.assertEqual(seen[0]['argv'],['/fake'])
        self.assertEqual(seen[0]['launch_errno'],13)

class SinkBindingTests(unittest.TestCase):
    def test_manifest_or_image_sink_rejected(self):
        from m13_terminal_detach import check_evidence_binding
        import types
        image=types.SimpleNamespace(st_dev=1,st_ino=2);manifest=types.SimpleNamespace(st_dev=1,st_ino=3);mount=types.SimpleNamespace(st_dev=4,st_ino=2)
        for sink in [image,manifest,types.SimpleNamespace(st_dev=4,st_ino=20)]:
            with self.assertRaises(ValueError):check_evidence_binding(sink,image,manifest,mount)
    def test_descendant_device_in_all_disks_rejected(self):
        from m13_terminal_detach import validate_absence
        with self.assertRaises(ValueError):validate_absence({'images':[]},{'AllDisks':['disk41s1s1'],'AllDisksAndPartitions':[]},{'Containers':[]},[],'/fixture/mount',('disk40','disk41','disk41s1'))

class SafeSinkFlowTests(unittest.TestCase):
    def test_untrusted_sink_preflight_failure_never_emits(self):
        from unittest.mock import patch
        import io, sys, m13_terminal_detach as mod
        with patch.object(sys,'argv',['script','/fixture','--manifest-sha256','a'*64]), patch.object(mod,'validate_evidence_sink',return_value=1), patch.object(mod,'establish_evidence_binding',side_effect=ValueError('alias')), patch.object(mod,'emit') as emit, patch('sys.stderr',new_callable=io.StringIO):
            with self.assertRaises(SystemExit):mod.main()
            emit.assert_not_called()

class RealEvidenceAliasTests(unittest.TestCase):
    def test_alias_of_manifest_or_image_never_changes_it(self):
        import tempfile, os, sys, io
        from unittest.mock import patch
        import m13_terminal_detach as mod
        with tempfile.TemporaryDirectory(prefix='portstride-m13-parent-',dir='/private/tmp') as parent:
            root=os.path.join(parent,'portstride-m13-'+'a'*32)
            os.mkdir(root,0o700);os.mkdir(root+'/mounts',0o700);os.mkdir(root+'/mounts/PortstrideM13',0o700)
            for name in ('manifest.jsonl','image.dmg'):
                fd=os.open(root+'/'+name,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
                os.write(fd,b'protected');os.close(fd)
            actual_fstat = os.fstat
            mount_identity = os.stat(root+'/mounts/PortstrideM13').st_ino
            def virtual_mount_fstat(fd):
                value = actual_fstat(fd)
                if value.st_ino == mount_identity:
                    items = list(value); items[2] += 10000
                    return os.stat_result(items)
                return value
            for name in ('manifest.jsonl','image.dmg'):
                fd=os.open(root+'/'+name,os.O_WRONLY|os.O_APPEND)
                saved=os.dup(1)
                try:
                    os.dup2(fd,1)
                    with patch.object(sys,'argv',['script',root,'--manifest-sha256','a'*64]),patch('sys.stderr',new_callable=io.StringIO),patch.object(mod.os,'fstat',side_effect=virtual_mount_fstat):
                        with self.assertRaises(SystemExit):mod.main()
                finally:
                    os.dup2(saved,1);os.close(saved);os.close(fd)
                with open(root+'/'+name,'rb') as f:self.assertEqual(f.read(),b'protected')


class ArchiveFlowTests(unittest.TestCase):
    def setUp(self):
        import m13_terminal_detach as mod
        self.mod = mod
        mod._archive = None
        mod._archive_number = 500

    def tearDown(self):
        self.mod._archive = None

    def test_normal_prerequisite_failure_blocks_detach(self):
        from unittest.mock import patch
        import io, sys
        mod = self.mod
        with patch.object(sys, 'argv', ['script', '/run', '--manifest-sha256', 'a' * 64, '--approved-detach']), patch.object(mod, 'validate_evidence_sink'), patch.object(mod, 'establish_evidence_binding'), patch.object(mod, 'require_prerequisites', side_effect=ValueError('missing archive')), patch.object(mod, 'command') as cmd, patch('sys.stdout', new_callable=io.StringIO), patch('sys.stderr', new_callable=io.StringIO):
            with self.assertRaises(SystemExit): mod.main()
            cmd.assert_not_called()

    def test_recovery_has_distinct_approval_and_accepts_incomplete_stage(self):
        from unittest.mock import patch
        import io, sys
        mod = self.mod
        with patch.object(sys, 'argv', ['script', '/run', '--manifest-sha256', 'a' * 64, '--recovery']), patch.object(mod, 'validate_evidence_sink'), patch.object(mod, 'establish_evidence_binding'), patch.object(mod, 'require_prerequisites', return_value=(None, [{'state':'attach_started'}], {'recovery':True})), patch.object(mod, 'preflight', return_value={'mount':'/run/mounts/PortstrideM13','image':'/run/image.dmg','devices':()}), patch.object(mod, 'command') as cmd, patch.object(mod.os, 'fsync'), patch('sys.stdout', new_callable=io.StringIO):
            mod.main()
            cmd.assert_not_called()
        with patch.object(sys, 'argv', ['script', '/run', '--manifest-sha256', 'a' * 64, '--approved-recovery-detach']), patch.object(mod, 'validate_evidence_sink'), patch.object(mod, 'establish_evidence_binding'), patch.object(mod, 'require_prerequisites', return_value=(None, [], {'recovery':True})), patch.object(mod, 'preflight', side_effect=ValueError('identity unprovable')), patch.object(mod, 'command') as cmd, patch.object(mod.os, 'fsync'), patch('sys.stdout', new_callable=io.StringIO), patch('sys.stderr', new_callable=io.StringIO):
            with self.assertRaises(SystemExit): mod.main()
            cmd.assert_not_called()

    def test_archive_failure_before_detach_stops_and_post_failure_does_not_retry(self):
        from unittest.mock import patch
        import io, sys
        mod = self.mod
        e = {'mount':'/run/mounts/PortstrideM13','image':'/run/image.dmg','devices':('disk1',)}
        with patch.object(sys, 'argv', ['script', '/run', '--manifest-sha256', 'a'*64, '--approved-detach']), patch.object(mod, 'validate_evidence_sink'), patch.object(mod, 'establish_evidence_binding'), patch.object(mod, 'require_prerequisites', return_value=('/archive', [], {})), patch.object(mod, 'preflight', return_value=e), patch.object(mod.durable, 'store_command', side_effect=OSError('archive failed')), patch.object(mod, 'command') as cmd, patch('sys.stdout', new_callable=io.StringIO), patch('sys.stderr', new_callable=io.StringIO):
            with self.assertRaises(SystemExit): mod.main()
            cmd.assert_not_called()
        with patch.object(sys, 'argv', ['script', '/run', '--manifest-sha256', 'a'*64, '--approved-detach']), patch.object(mod, 'validate_evidence_sink'), patch.object(mod, 'establish_evidence_binding'), patch.object(mod, 'require_prerequisites', return_value=(None, [], {})), patch.object(mod, 'preflight', return_value=e), patch.object(mod, 'command', side_effect=[b'', RuntimeError('postcheck failed')]) as cmd, patch.object(mod.os, 'fsync'), patch('sys.stdout', new_callable=io.StringIO), patch('sys.stderr', new_callable=io.StringIO):
            with self.assertRaises(SystemExit): mod.main()
            self.assertEqual(cmd.call_count, 2)


class ArchiveNumberTests(unittest.TestCase):
    def test_detach_after_preflight_uses_new_archive_numbers(self):
        import tempfile, os
        import m13_terminal_detach as mod
        with tempfile.TemporaryDirectory() as parent:
            os.chmod(parent, 0o700)
            archive = mod.durable.new_run(parent, 'run-' + '9' * 32)
            self.addCleanup(setattr, mod, '_archive', None)
            for _ in range(2):
                mod._archive = archive
                mod._archive_number = mod.next_archive_number(archive)
                mod.archive_event('event', ['event'], 0, b'', b'')
            self.assertEqual(sorted(x for x in os.listdir(archive) if x.endswith('.json')),
                             ['operation-500.json', 'operation-501.json'])


class RecordedMountIdentityTests(unittest.TestCase):
    def test_attachment_and_batches_must_agree(self):
        from m13_terminal_detach import recorded_mount_identity as identity
        self.assertEqual(identity({'mount_identity': [7, 2]}, []), [7, 2])
        self.assertEqual(identity({'mount_identity': [7, 2]}, [{'mount': [7, 2]}]), [7, 2])
        self.assertEqual(identity({}, [{'mount': [7, 2]}]), [7, 2])
        for record, setups in (({}, []), ({'mount_identity': [7, 2]}, [{'mount': [7, 3]}]),
                               ({}, [{'mount': [7, 2]}, {'mount': [8, 2]}])):
            with self.assertRaises(ValueError): identity(record, setups)


class FatTopologyTests(unittest.TestCase):
    def setUp(self):
        self.path = '/fixture/image.dmg'; self.mount = '/fixture/mounts/PSM13'
        self.info = {'images': [{'image-path': self.path, 'system-entities': [{'dev-entry': '/dev/disk40'}, {'dev-entry': '/dev/disk40s1', 'mount-point': self.mount}]}]}
        self.disks = {'AllDisksAndPartitions': [{'DeviceIdentifier': 'disk40', 'Content': 'FDisk_partition_scheme', 'OSInternal': False,
                      'Partitions': [{'DeviceIdentifier': 'disk40s1', 'Content': 'Windows_NTFS', 'MountPoint': self.mount}]}]}
        self.apfs = {'Containers': []}
        self.mounts = [('/dev/disk40s1', self.mount)]
    def call(self, fs='exfat'):
        return validate_topology(self.info, self.disks, self.apfs, self.mounts, self.path, self.mount, fs)
    def test_expected(self):
        for fs in ('exfat', 'fat32'):
            self.assertEqual(self.call(fs), ('disk40', 'disk40s1'))
    def test_fat_graph_is_not_accepted_as_apfs(self):
        with self.assertRaises(ValueError): self.call('apfs')
    def test_unknown_filesystem_rejected(self):
        with self.assertRaises(ValueError): self.call('ntfs')
    def test_internal_disk_rejected(self):
        self.disks['AllDisksAndPartitions'][0]['OSInternal'] = True
        with self.assertRaises(ValueError): self.call()
    def test_partition_outside_image_rejected(self):
        self.disks['AllDisksAndPartitions'][0]['Partitions'].append({'DeviceIdentifier': 'disk40s2', 'Content': 'EFI'})
        with self.assertRaises(ValueError): self.call()
    def test_second_mounted_partition_rejected(self):
        self.info['images'][0]['system-entities'].append({'dev-entry': '/dev/disk40s2'})
        self.disks['AllDisksAndPartitions'][0]['Partitions'].append({'DeviceIdentifier': 'disk40s2', 'Content': 'EFI', 'MountPoint': '/x'})
        with self.assertRaises(ValueError): self.call()
    def test_apfs_store_on_image_rejected(self):
        self.apfs['Containers'] = [{'ContainerReference': 'disk9', 'PhysicalStores': [{'DeviceIdentifier': 'disk40s1'}], 'Volumes': []}]
        with self.assertRaises(ValueError): self.call()
    def test_alias_or_nested_mount_rejected(self):
        for extra in (('/dev/disk40s1', '/elsewhere'), ('/dev/disk9s1', self.mount + '/n')):
            self.mounts = [('/dev/disk40s1', self.mount), extra]
            with self.assertRaises(ValueError): self.call()


if __name__ == '__main__':
    unittest.main()
