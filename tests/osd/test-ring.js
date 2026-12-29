// SPDX-License-Identifier: GPL-2.0-only

import Gio from 'gi://Gio';
import GLib from 'gi://GLib';
import GUdev from 'gi://GUdev?version=1.0';

import {parseRingEvent, RingEvents} from '../../gnome-extension/gsx1200-osd@local/ringEvents.js';
import {readRingFile, watchRingDevices, watchRingFile} from '../../gnome-extension/gsx1200-osd@local/ringSource.js';

function equal(actual, expected) {
    if (JSON.stringify(actual) !== JSON.stringify(expected))
        throw new Error(`Expected ${JSON.stringify(expected)}, got ${JSON.stringify(actual)}`);
}

const report = (sequence, percent, muted = false) => ({sequence, percent, muted});

function fixture() {
    const files = new Map();
    const watches = new Map();
    const timers = new Map();
    const shown = [];
    let nextTimer = 0;

    const events = new RingEvents(
        path => files.get(path),
        (path, changed, gone) => {
            if (!files.has(path))
                return null;
            watches.set(path, {changed, gone});
            return () => watches.delete(path);
        },
        (ms, fire) => {
            equal(ms, 50);
            timers.set(++nextTimer, fire);
            return nextTimer;
        },
        id => timers.delete(id),
        event => shown.push(event));

    function notify(path, text) {
        files.set(path, text);
        watches.get(path)?.changed();
    }

    function flush() {
        for (const [id, fire] of timers) {
            timers.delete(id);
            fire();
        }
    }

    return {files, watches, timers, shown, events, notify, flush};
}

const cases = {
    'parses levels, mute, the zero baseline and the 24-bit limit'() {
        equal(parseRingEvent('0 0 1\n'), report(0, 0, true));
        equal(parseRingEvent('42 100 0\n'), report(42, 100));
        equal(parseRingEvent('0001 02 0\n'), report(1, 2));
        equal(parseRingEvent('16777215 100 1\n'), report(16777215, 100, true));
    },

    'rejects malformed and out-of-bounds records'() {
        for (const text of [undefined, null, 0, '', '1 0 0', '1  0 0\n', '1\t0 0\n',
            '1 0 0\n\n', '1 0 0\r\n', '1 0 0\n2 2 0\n', '1 0 0\n\0', '1 0 0\n ',
            '１ 0 0\n', '\uFEFF1 0 0\n', '1 10.5 0\n', '+1 0 0\n', '-1 0 0\n',
            '1 -1 0\n', '1 101 0\n', '1 10 2\n', '1 10 01\n', '16777216 0 0\n',
            `${'1'.repeat(1000)} 0 0\n`])
            equal(parseRingEvent(text), null);
    },

    'enable, duplicate notifications and idle produce no timer or OSD'() {
        const f = fixture();
        f.files.set('amp', '1 32 0\n');
        f.events.attach('amp');
        const watch = f.watches.get('amp');
        f.events.attach('amp');
        equal(f.watches.get('amp') === watch, true);
        f.notify('amp', '01 32 0\n');
        equal(f.timers.size, 0);
        equal(f.shown, []);
    },

    'an absent or invalid initial record fails quiet and baselines first valid data'() {
        const f = fixture();
        f.events.attach('amp');
        equal(f.watches.size, 0);
        f.files.set('amp', '');
        f.events.attach('amp');
        f.notify('amp', '1 30 0\n');
        equal(f.timers.size, 0);
        f.notify('amp', '2 32 0\n');
        f.flush();
        equal(f.shown, [report(2, 32)]);
    },

    'a burst has one timer and displays its newest confirmed value once'() {
        const f = fixture();
        f.files.set('amp', '1 6 0\n');
        f.events.attach('amp');
        f.notify('amp', '2 4 0\n');
        const firstTimer = [...f.timers.keys()];
        f.notify('amp', '3 2 0\n');
        f.notify('amp', '4 0 1\n');
        equal([...f.timers.keys()], firstTimer);
        f.flush();
        f.notify('amp', '4 0 1\n');
        equal(f.timers.size, 0);
        equal(f.shown, [report(4, 0, true)]);
        f.notify('amp', '5 2 0\n');
        f.flush();
        equal(f.shown, [report(4, 0, true), report(5, 2)]);
    },

    'the OSD waits for notification of a newer record'() {
        const f = fixture();
        f.files.set('amp', '10 10 0\n');
        f.events.attach('amp');
        f.notify('amp', '11 12 0\n');
        f.files.set('amp', '12 14 0\n');
        f.flush();
        equal(f.shown, []);
        f.notify('amp', '12 14 0\n');
        f.flush();
        equal(f.shown, [report(12, 14)]);
    },

    'an invalidated record cannot flash when the timer fires'() {
        const f = fixture();
        f.files.set('amp', '1 10 0\n');
        f.events.attach('amp');
        f.notify('amp', '2 12 0\n');
        f.files.set('amp', '');
        f.flush();
        equal(f.shown, []);
        f.notify('amp', '3 14 0\n');
        f.notify('amp', 'invalid\n');
        equal(f.timers.size, 0);
        f.notify('amp', '4 16 0\n');
        f.files.set('amp', '4 32 0\n');
        f.flush();
        equal(f.shown, []);
    },

    'sequence zero cancels a scheduled OSD and baselines without a flash'() {
        const f = fixture();
        f.files.set('amp', '0 0 0\n');
        f.events.attach('amp');
        f.notify('amp', '1 12 0\n');
        equal(f.timers.size, 1);
        f.notify('amp', '0 0 0\n');
        equal(f.timers.size, 0);
        f.notify('amp', '2 14 0\n');
        // A desktop write does not have to notify readers of invalidation.
        f.files.set('amp', '0 0 0\n');
        f.flush();
        equal(f.shown, []);
        f.notify('amp', '3 16 0\n');
        f.flush();
        equal(f.shown, [report(3, 16)]);
    },

    'the counter can wrap to one without losing a wheel update'() {
        const f = fixture();
        f.files.set('amp', '16777215 20 0\n');
        f.events.attach('amp');
        f.notify('amp', '1 22 0\n');
        f.flush();
        equal(f.shown, [report(1, 22)]);
    },

    'unplug cancels queued work and a same-path replug baselines anew'() {
        const f = fixture();
        f.files.set('amp', '4 70 0\n');
        f.events.attach('amp');
        const old = f.watches.get('amp');
        f.notify('amp', '5 72 0\n');
        const [oldTimer] = f.timers.values();
        old.gone();
        equal(f.watches.size, 0);
        equal(f.timers.size, 0);
        f.files.set('amp', '1 26 0\n');
        f.events.attach('amp');
        oldTimer();
        old.changed();
        old.gone();
        equal(f.watches.size, 1);
        equal(f.timers.size, 0);
        equal(f.shown, []);
        f.notify('amp', '2 28 0\n');
        f.flush();
        equal(f.shown, [report(2, 28)]);
    },

    'lock/disable clears every watch and pending timer; unlock does not flash'() {
        const f = fixture();
        f.files.set('a', '1 10 0\n');
        f.files.set('b', '1 20 0\n');
        f.events.attach('a');
        f.events.attach('b');
        f.notify('a', '2 12 0\n');
        f.notify('b', '2 22 0\n');
        f.events.clear();
        f.events.clear();
        equal(f.watches.size, 0);
        equal(f.timers.size, 0);
        f.notify('b', '3 24 0\n');
        f.events.attach('a');
        f.events.attach('b');
        f.flush();
        equal(f.shown, []);
    },

    'USB discovery matches the amp and main interface, and binds after probe'() {
        equal(typeof GUdev.Client.new, 'function');
        const calls = [];
        const path = '/sys/devices/usb/amp:1.3';
        function device(p, subtype = 'usb_interface', intf = '03', vendor = '1395', product = '00a1') {
            return {
                get_sysfs_path: () => p,
                get_devtype: () => subtype,
                get_sysfs_attr: () => intf,
                get_parent_with_subsystem: () => ({
                    get_sysfs_attr: attr => attr === 'idVendor' ? vendor : product,
                }),
            };
        }
        let event;
        const devices = [device(path), device('/sys/devices/usb/chat', 'usb_interface', '00'),
            device('/sys/devices/usb/other', 'usb_interface', '03', '1395', '00a2'),
            device('/sys/devices/usb/wrong-vendor', 'usb_interface', '03', '1396'),
            device('/sys/devices/usb/dev', 'usb_device'), device('/elsewhere')];
        const client = {
            connect(_name, cb) {
                event = cb;
                return 42;
            },
            disconnect(id) {
                equal(id, 42);
                event = null;
            },
            query_by_subsystem(subsystem) {
                equal(subsystem, 'usb');
                equal(typeof event, 'function');
                return devices;
            },
        };
        const cleanup = watchRingDevices(client, {
            attach: p => calls.push(['attach', p]),
            detach: p => calls.push(['detach', p]),
        }, () => calls.push(['error']));
        event(client, 'unbind', devices[0]);
        event(client, 'bind', devices[0]);
        event(client, 'change', devices[0]);
        event(client, 'remove', devices[0]);
        event(client, 'bind', null);
        cleanup();
        equal(event, null);
        const file = `${path}/gsx1200_ring_event`;
        equal(calls, [['attach', file], ['detach', file], ['attach', file], ['detach', file], ['error']]);
    },

    'private Gio file monitor delivers change and deletion'() {
        const [file, stream] = Gio.File.new_tmp('gsx-osd-test-XXXXXX');
        const output = stream.get_output_stream();
        const loop = new GLib.MainLoop(null, false);
        let stop;
        let removed = false;
        let shown;
        let failure;
        let limit;
        try {
            output.write_all(new TextEncoder().encode('0 16 0\n'), null);
            equal(parseRingEvent(readRingFile(file.get_path())), report(0, 16));
            stop = watchRingFile(file.get_path(), () => {
                try {
                    shown = parseRingEvent(readRingFile(file.get_path()));
                    if (shown?.sequence === 1)
                        file.delete(null);
                } catch (error) {
                    failure = error;
                    loop.quit();
                }
            }, () => {
                removed = true;
                loop.quit();
            });
            equal(typeof stop, 'function');
            stream.seek(0, GLib.SeekType.SET, null);
            output.write_all(new TextEncoder().encode('1 18 0\n'), null);
            limit = GLib.timeout_add_once(GLib.PRIORITY_DEFAULT, 2000, () => {
                limit = null;
                loop.quit();
            });
            loop.run();
            if (failure)
                throw failure;
            equal(shown, report(1, 18));
            equal(removed, true);
            equal(readRingFile(file.get_path()), null);
        } finally {
            if (limit)
                GLib.source_remove(limit);
            stop?.();
            stream.close(null);
            if (file.query_exists(null))
                file.delete(null);
        }
    },
};

for (const [name, run] of Object.entries(cases)) {
    run();
    print(`PASS ${name}`);
}
print(`${Object.keys(cases).length} tests passed`);
