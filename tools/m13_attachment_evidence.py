"""Conservative preliminary correlation of parsed hdiutil plist records.

This is not authority to write to or detach a mount. File, mount and device
identities, filesystem properties and trust assumptions require separate checks.
"""
import os


def correlate(image_path, mount_root, attach, info):
    if not all(isinstance(p, str) and os.path.isabs(p) and os.path.normpath(p) == p for p in (image_path, mount_root)):
        raise ValueError('paths must be absolute and normalized')
    entities = attach.get('system-entities')
    images = info.get('images')
    if not isinstance(entities, list) or not isinstance(images, list):
        raise ValueError('invalid attachment data')
    matches = [item for item in images if isinstance(item, dict) and item.get('image-path') == image_path]
    if len(matches) != 1 or not isinstance(matches[0].get('system-entities'), list):
        raise ValueError('backing image must have one live attachment')
    live = matches[0]['system-entities']
    if not all(isinstance(item, dict) for item in entities + live):
        raise ValueError('invalid device data')
    devices = [item.get('dev-entry') for item in entities if item.get('dev-entry')]
    live_devices = [item.get('dev-entry') for item in live if item.get('dev-entry')]
    if not devices or len(devices) != len(set(devices)) or not set(devices).issubset(live_devices):
        raise ValueError('device correlation failed')
    mounts = [item.get('mount-point') for item in entities if item.get('mount-point')]
    if len(mounts) != 1 or not isinstance(mounts[0], str):
        raise ValueError('expected one mount')
    mount = mounts[0]
    if not os.path.isabs(mount) or os.path.normpath(mount) != mount or os.path.commonpath([mount_root, mount]) != mount_root or mount == mount_root:
        raise ValueError('mount outside root')
    if sum(item.get('mount-point') == mount and item.get('dev-entry') in devices for item in live) != 1:
        raise ValueError('mount correlation failed')
    return mount
