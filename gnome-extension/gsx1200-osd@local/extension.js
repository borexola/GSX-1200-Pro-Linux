// SPDX-License-Identifier: GPL-2.0-only

import Gio from 'gi://Gio';
import GLib from 'gi://GLib';
import GUdev from 'gi://GUdev?version=1.0';

import {Extension} from 'resource:///org/gnome/shell/extensions/extension.js';
import * as Main from 'resource:///org/gnome/shell/ui/main.js';

import {RingEvents} from './ringEvents.js';
import {readRingFile, watchRingDevices, watchRingFile} from './ringSource.js';

export default class Gsx1200Osd extends Extension {
    enable() {
        this._sessionId = Main.sessionMode.connect('updated', () => this._syncSession());
        this._syncSession();
    }

    disable() {
        Main.sessionMode.disconnect(this._sessionId);
        this._sessionId = null;
        this._stopWatching();
    }

    _syncSession() {
        if (Main.sessionMode.isLocked) {
            this._stopWatching();
        } else if (!this._events) {
            this._events = new RingEvents(
                readRingFile, watchRingFile,
                (delay, callback) => GLib.timeout_add_once(GLib.PRIORITY_DEFAULT, delay, callback),
                source => GLib.source_remove(source),
                event => this._show(event));
            try {
                const client = GUdev.Client.new(['usb']);
                this._disconnectUsb = watchRingDevices(client, this._events, () => {
                    console.warn('GSX 1200 wheel indicator could not handle a USB event');
                });
            } catch {
                this._stopWatching();
                console.warn('GSX 1200 wheel indicator could not watch USB devices');
            }
        }
    }

    _stopWatching() {
        this._disconnectUsb?.();
        this._disconnectUsb = null;
        this._events?.clear();
        this._events = null;
    }

    _show({percent, muted}) {
        if (Main.sessionMode.isLocked)
            return;

        try {
            const monitor = global.display.get_current_monitor();
            if (!Main.layoutManager.monitors[monitor])
                return;

            const silent = muted || percent === 0;
            const icons = ['audio-volume-low-symbolic', 'audio-volume-medium-symbolic',
                'audio-volume-high-symbolic'];
            const name = silent ? 'audio-volume-muted-symbolic' : icons[Math.ceil(3 * percent / 100) - 1];
            const icon = new Gio.ThemedIcon({name});
            const label = muted ? `GSX 1200 · ${percent}% (${this.gettext('Muted')})` : `GSX 1200 · ${percent}%`;
            Main.osdWindowManager.showOne(monitor, icon, label, silent ? 0 : percent / 100, 1);
        } catch {
            console.warn('GSX 1200 wheel indicator could not show the volume');
        }
    }
}
