// SPDX-License-Identifier: GPL-2.0-only

const MAX_SEQUENCE = 0xFFFFFF;
export const MAX_RECORD_BYTES = 15;
export const COALESCE_MS = 50;

export function parseRingEvent(text) {
    if (typeof text !== 'string' || text.length > MAX_RECORD_BYTES)
        return null;

    const match = /^([0-9]{1,8}) ([0-9]{1,3}) ([01])\n$/.exec(text);
    if (!match || match[0].length !== text.length)
        return null;

    const sequence = Number(match[1]);
    const percent = Number(match[2]);
    if (sequence > MAX_SEQUENCE || percent > 100)
        return null;

    return {sequence, percent, muted: match[3] === '1'};
}

// Source callbacks and the timer run on one main loop. Each attachment has a
// separate baseline, even when a replug uses the same path.
export class RingEvents {
    constructor(read, watch, schedule, cancel, show) {
        this._read = read;
        this._watch = watch;
        this._schedule = schedule;
        this._cancel = cancel;
        this._show = show;
        this._devices = new Map();
        this._pending = null;
    }

    attach(path) {
        if (this._devices.has(path))
            return;

        const device = {sequence: null, stop: null};
        // Arm first, then baseline. Notifications queued while arming will
        // be compared with the baseline when the main loop dispatches them.
        device.stop = this._watch(path, () => this._changed(path, device), () => {
            if (this._devices.get(path) === device)
                this.detach(path);
        });
        if (!device.stop)
            return;

        device.sequence = this._readEvent(path)?.sequence ?? null;
        this._devices.set(path, device);
    }

    detach(path) {
        const device = this._devices.get(path);
        if (!device)
            return;

        this._devices.delete(path);
        if (this._pending?.path === path)
            this._cancelPending();
        device.stop();
    }

    clear() {
        for (const path of this._devices.keys())
            this.detach(path);
    }

    _readEvent(path) {
        return parseRingEvent(this._read(path));
    }

    _cancelPending() {
        const {source} = this._pending;
        this._pending = null;
        this._cancel(source);
    }

    _changed(path, device) {
        if (this._devices.get(path) !== device)
            return;

        const event = this._readEvent(path);
        if (!event) {
            if (this._pending?.path === path)
                this._cancelPending();
            return;
        }

        const previous = device.sequence;
        device.sequence = event.sequence;
        if (event.sequence === 0) {
            if (this._pending?.path === path)
                this._cancelPending();
            return;
        }
        if (previous === null || previous === event.sequence)
            return;

        if (this._pending) {
            Object.assign(this._pending, {path, device, event});
        } else {
            const batch = {path, device, event};
            batch.source = this._schedule(COALESCE_MS, () => this._flush(batch));
            this._pending = batch;
        }
    }

    _flush(batch) {
        if (this._pending !== batch)
            return;

        this._pending = null;
        const {path, device, event: queued} = batch;
        // Render only the event that armed this batch (or replaced it via a
        // notification). A desktop write can silently invalidate the record.
        const event = this._readEvent(path);
        if (!event)
            return;
        if (event.sequence === 0)
            device.sequence = 0;
        if (event.sequence !== queued.sequence ||
            event.percent !== queued.percent || event.muted !== queued.muted)
            return;

        this._show(queued);
    }
}
