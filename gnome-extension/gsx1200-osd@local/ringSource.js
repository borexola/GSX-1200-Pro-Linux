// SPDX-License-Identifier: GPL-2.0-only

import Gio from 'gi://Gio';

import {MAX_RECORD_BYTES} from './ringEvents.js';

const ATTRIBUTE = 'gsx1200_ring_event';

function interfacePath(device) {
    const path = device.get_sysfs_path();
    if (device.get_devtype() === 'usb_interface' && path?.startsWith('/sys/devices/'))
        return path;
    return null;
}

function isGsxMain(device) {
    if (device.get_sysfs_attr('bInterfaceNumber') !== '03')
        return false;

    const parent = device.get_parent_with_subsystem('usb', 'usb_device');
    return parent?.get_sysfs_attr('idVendor') === '1395' &&
        parent.get_sysfs_attr('idProduct') === '00a1';
}

// Subscribe before enumerating, so a device added during setup isn't missed.
export function watchRingDevices(client, events, reportError) {
    function attach(device, path) {
        if (isGsxMain(device))
            events.attach(`${path}/${ATTRIBUTE}`);
    }

    const signal = client.connect('uevent', (_client, action, device) => {
        try {
            const path = interfacePath(device);
            if (!path)
                return;

            if (action === 'unbind' || action === 'remove')
                events.detach(`${path}/${ATTRIBUTE}`);
            else if (action === 'add' || action === 'bind')
                attach(device, path);
        } catch {
            reportError();
        }
    });
    try {
        for (const device of client.query_by_subsystem('usb')) {
            const path = interfacePath(device);
            if (path)
                attach(device, path);
        }
    } catch (error) {
        client.disconnect(signal);
        throw error;
    }
    return () => client.disconnect(signal);
}

export function readRingFile(path) {
    try {
        const stream = Gio.File.new_for_path(path).read(null);
        try {
            const bytes = stream.read_bytes(MAX_RECORD_BYTES + 1, null);
            return String.fromCharCode(...bytes.get_data());
        } finally {
            stream.close(null);
        }
    } catch {
        return null;
    }
}

export function watchRingFile(path, changed, gone) {
    try {
        const file = Gio.File.new_for_path(path);
        if (!file.query_exists(null))
            return null;

        // A direct inode watch keeps kernfs notifications working after cache
        // reclaim; retain the parent watch for unplug/move notifications too.
        const monitor = file.monitor_file(
            Gio.FileMonitorFlags.WATCH_MOVES | Gio.FileMonitorFlags.WATCH_HARD_LINKS, null);
        monitor.set_rate_limit(0);
        const signal = monitor.connect('changed', (_monitor, _file, _other, event) => {
            if (event === Gio.FileMonitorEvent.CHANGED)
                changed();
            else if (event === Gio.FileMonitorEvent.DELETED ||
                     event === Gio.FileMonitorEvent.MOVED_OUT ||
                     event === Gio.FileMonitorEvent.RENAMED ||
                     event === Gio.FileMonitorEvent.UNMOUNTED)
                gone();
        });
        return () => {
            monitor.disconnect(signal);
            monitor.cancel();
        };
    } catch {
        // A missing attribute (including with the stock driver) is normal.
        return null;
    }
}
