import GLib from 'gi://GLib';
import St from 'gi://St';
import {Extension, InjectionManager} from 'resource:///org/gnome/shell/extensions/extension.js';
import * as Main from 'resource:///org/gnome/shell/ui/main.js';
import {AuthPrompt} from 'resource:///org/gnome/shell/gdm/authPrompt.js';
import {ScreenShield} from 'resource:///org/gnome/shell/ui/screenShield.js';

const FIRST_FRAME_MS = 50;

export default class InstantUnlock extends Extension {
    enable() {
        this._injections = new InjectionManager();

        // Unlocking switches the other extensions back on, which freezes the desktop.
        // Show the desktop first. The queue keeps a quick lock from overlapping with it.
        let switching = Promise.resolve();
        this._injections.overrideMethod(Main.extensionManager, '_sessionUpdated',
            original => function () {
                switching = switching
                    .then(() => Main.sessionMode.isLocked || new Promise(resolve =>
                        GLib.timeout_add_once(GLib.PRIORITY_DEFAULT, FIRST_FRAME_MS, resolve)))
                    .then(() => original.call(this))
                    .catch(logError);
                return switching;
            });

        // Show and hide the lock screen at once instead of sliding it.
        this._injections.overrideMethod(ScreenShield.prototype, '_resetLockScreen',
            original => function () {
                original.call(this, {animateLockScreen: false, fadeToBlack: false});
            });
        this._injections.overrideMethod(ScreenShield.prototype, '_continueDeactivate',
            original => function (animate) {
                original.call(this, animate);
                this._lockDialogGroup.remove_all_transitions();
                this._lockDialogGroup.translation_y = -global.screen_height;
                this._completeDeactivate();
            });

        // GNOME keeps "place finger on reader" up for 2 seconds even after a match.
        this._injections.overrideMethod(AuthPrompt.prototype, 'finish',
            () => function (onComplete) {
                this._userVerifier.clear();
                onComplete();
            });

        // Each style sheet that goes or comes restyles the whole shell for about
        // 0.3 seconds, so leave the sheets in place while the screen is locked.
        this._keptSheets = new Map();
        const kept = this._keptSheets;
        const unloadStylesheet = St.Theme.prototype.unload_stylesheet;
        this._injections.overrideMethod(St.Theme.prototype, 'unload_stylesheet',
            original => function (file) {
                if (file && Main.sessionMode.currentMode === 'unlock-dialog')
                    kept.set(file.get_uri(), file);
                else
                    original.call(this, file);
            });
        this._injections.overrideMethod(St.Theme.prototype, 'load_stylesheet',
            original => function (file) {
                return kept.delete(file.get_uri()) || original.call(this, file);
            });

        // Space Bar writes a new temporary sheet on every unlock, so drop its old one.
        Main.screenShield.connectObject('lock-screen-shown', () => {
            const theme = St.ThemeContext.get_for_stage(global.stage).get_theme();
            kept.forEach((file, uri) => {
                if (!file.query_exists(null)) {
                    kept.delete(uri);
                    unloadStylesheet.call(theme, file);
                }
            });
        }, this);
    }

    disable() {
        Main.screenShield.disconnectObject(this);
        this._injections.clear();
        this._injections = null;

        const theme = St.ThemeContext.get_for_stage(global.stage).get_theme();
        this._keptSheets.forEach(file => theme.unload_stylesheet(file));
        this._keptSheets = null;
    }
}
