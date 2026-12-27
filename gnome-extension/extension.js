import {Extension} from 'resource:///org/gnome/shell/extensions/extension.js';

import {
    WINDOW_MARGIN,
    bottomRightFrame,
    isMainPomodoroWindow,
} from './windowGeometry.js';

export default class PomodoroWindowExtension extends Extension {
    enable() {
        this._windows = new Map();
        this._windowCreatedId = global.display.connect(
            'window-created',
            (_display, window) => this._watchWindow(window, false));

        // Also manage a timer that is already running when the extension is
        // enabled. Its first frame has already happened, so configure it now.
        for (const actor of global.get_window_actors())
            this._watchWindow(actor.meta_window, true);
    }

    disable() {
        if (this._windowCreatedId) {
            global.display.disconnect(this._windowCreatedId);
            this._windowCreatedId = 0;
        }

        if (!this._windows)
            return;

        for (const [window, record] of this._windows) {
            this._disconnect(window, record);
            if (record.configured)
                this._restorePinning(window, record);
        }
        this._windows.clear();
    }

    _watchWindow(window, frameReady) {
        if (!window || this._windows.has(window))
            return;

        const actor = window.get_compositor_private();
        if (!actor)
            return;

        const record = {
            actor,
            firstFrameId: 0,
            unmanagedId: 0,
            configured: false,
            wasAbove: false,
            wasSticky: false,
        };
        record.unmanagedId = window.connect(
            'unmanaged', () => this._removeWindow(window));
        this._windows.set(window, record);

        if (frameReady) {
            this._configureWindow(window);
            return;
        }

        // A new window's application ID, title, and size are reliable once
        // its first frame arrives. Waiting also avoids moving it at 1x1 or
        // fighting GTK's initial size allocation.
        record.firstFrameId = actor.connect('first-frame', () => {
            this._disconnectFirstFrame(record);
            this._configureWindow(window);
        });
    }

    _configureWindow(window) {
        const record = this._windows.get(window);
        if (!record || record.configured)
            return;

        // The Settings and Report windows share the application ID, so the
        // exact main-window title is required as well.
        if (!isMainPomodoroWindow(
            window.get_gtk_application_id(), window.get_title())) {
            this._removeWindow(window);
            return;
        }

        const currentMonitor = global.display.get_current_monitor();
        const monitor = currentMonitor >= 0
            ? currentMonitor
            : window.get_monitor();
        const workArea = window.get_work_area_for_monitor(monitor);
        const target = bottomRightFrame(
            workArea, window.get_frame_rect(), WINDOW_MARGIN);

        record.wasAbove = window.is_above();
        record.wasSticky = window.is_on_all_workspaces();

        window.move_resize_frame(
            false, target.x, target.y, target.width, target.height);
        window.make_above();
        window.stick();
        record.configured = true;
    }

    _restorePinning(window, record) {
        // Do not undo window state that already existed before the extension
        // configured this window. The one-time position is intentionally left
        // alone when the extension is disabled.
        if (!record.wasAbove && window.is_above())
            window.unmake_above();
        if (!record.wasSticky && window.is_on_all_workspaces())
            window.unstick();
    }

    _removeWindow(window) {
        const record = this._windows.get(window);
        if (!record)
            return;

        this._disconnect(window, record);
        this._windows.delete(window);
    }

    _disconnectFirstFrame(record) {
        if (!record.firstFrameId)
            return;

        record.actor.disconnect(record.firstFrameId);
        record.firstFrameId = 0;
    }

    _disconnect(window, record) {
        this._disconnectFirstFrame(record);
        if (record.unmanagedId) {
            window.disconnect(record.unmanagedId);
            record.unmanagedId = 0;
        }
    }
}
