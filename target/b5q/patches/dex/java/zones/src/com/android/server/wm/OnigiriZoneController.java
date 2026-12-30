package com.android.server.wm;

import android.app.ActivityOptions;
import android.content.Context;
import android.graphics.PixelFormat;
import android.graphics.Rect;
import android.os.IBinder;
import android.os.SystemProperties;
import android.view.Display;
import android.view.Gravity;
import android.view.KeyEvent;
import android.view.WindowManager;
import com.android.server.UiThread;
import java.util.function.Consumer;

/**
 * Onigiri zones in system_server: where new DeX windows open, the keyboard shortcuts, and
 * keeping tiled windows together when a line moves or the layout is swapped. Called from the
 * hooks services.jar patch 0003 adds to the stock classes: onKey takes the WM lock, the others
 * are called with it held.
 *
 * An instance walks the freeform windows of a DeX desktop, which sit inside a desk task: with a
 * target layout it moves the tiled ones to it, without one it looks for a window tiled outside
 * the main zone.
 */
public final class OnigiriZoneController implements Consumer<Task> {
    private static final int WINDOWING_MODE_FULLSCREEN = 1;
    private static final int WINDOWING_MODE_FREEFORM = 5;
    private static final int RESIZE_MODE_USER_FORCED = 3;

    private final ActivityTaskManagerService mAtm;
    private final OnigiriZones mFrom;
    private final OnigiriZones mTo;
    private final Rect mFrame;
    private final int mGap;
    private final Task mSkip;
    private boolean mSideInUse;

    private OnigiriZoneController(ActivityTaskManagerService atm, OnigiriZones from, OnigiriZones to,
            Rect frame, int gap, Task skip) {
        mAtm = atm;
        mFrom = from;
        mTo = to;
        mFrame = frame;
        mGap = gap;
        mSkip = skip;
    }

    @Override
    public void accept(Task task) {
        if (task == mSkip || !task.isVisible() || task.getWindowingMode() != WINDOWING_MODE_FREEFORM
                || !task.isActivityTypeStandard()) {
            return;
        }
        Rect bounds = new Rect(task.getBounds());
        if (mTo == null) {
            int[] span = mFrom.span(mFrame, mGap, bounds);
            int main = mFrom.main * 4;
            mSideInUse |= span != null && (span[0] > mFrom.cells[main] || span[1] > mFrom.cells[main + 1]
                    || span[2] < mFrom.cells[main + 2] || span[3] < mFrom.cells[main + 3]);
        } else if (mFrom.fit(mTo, mFrame, mGap, bounds)) {
            mAtm.resizeTask(task.mTaskId, bounds, RESIZE_MODE_USER_FORCED);
        }
    }

    /**
     * Last in LaunchParamsController.calculate, before the assistant overlay policy. A brand-new
     * DeX window opens in the zone its app was given in Settings, otherwise in the main zone
     * while a window is tiled outside it.
     */
    public static void applyLaunch(Task task, ActivityRecord activity, ActivityOptions options,
            LaunchParamsController.LaunchParams params) {
        // Relaunching an existing window keeps its place.
        if (task != null && task.getChildCount() != 0 || activity == null || params == null) {
            return;
        }
        TaskDisplayArea area = params.mPreferredTaskDisplayArea;
        // Undefined means inherit the display area mode, which is freeform on DeX. DeX reopens an
        // app it last showed maximized in fullscreen; only an app given a zone leaves it.
        int mode = params.mWindowingMode != 0 || area == null ? params.mWindowingMode : area.getWindowingMode();
        if (area == null || mode != WINDOWING_MODE_FREEFORM && mode != WINDOWING_MODE_FULLSCREEN) {
            return;
        }
        // Explicit placement (launcher drag) wins.
        Rect asked = options != null ? options.getLaunchBounds() : null;
        // The new ActivityRecord has no type until it joins its task.
        if (asked != null && !asked.isEmpty() || !activity.isActivityTypeStandardOrUndefined()
                || area.getDisplayContent() == null || !area.getDisplayContent().isExternalDisplayInfoForDesktop()) {
            return;
        }
        OnigiriZones zones = OnigiriZones.current();
        if (zones == null) {
            return;
        }
        Rect frame = new Rect();
        area.getDisplayContent().getStableRect(frame);
        int gap = OnigiriZones.space();
        for (int i = 0; i < zones.count(); i++) {
            if (activity.packageName.equals(SystemProperties.get("persist.sys.onigiri.dex_zone_app." + i, ""))) {
                params.mWindowingMode = WINDOWING_MODE_FREEFORM;
                place(params, zones, frame, i, gap);
                return;
            }
        }
        // Any other app DeX reopens maximized stays that way.
        if (params.mWindowingMode == WINDOWING_MODE_FULLSCREEN) {
            return;
        }
        OnigiriZoneController probe = new OnigiriZoneController(null, zones, null, frame, gap, null);
        area.forAllLeafTasks(probe, true);
        if (probe.mSideInUse) {
            place(params, zones, frame, zones.main, gap);
        }
    }

    private static void place(LaunchParamsController.LaunchParams params, OnigiriZones zones, Rect frame,
            int zone, int gap) {
        params.mBoundsSet = true;
        // SystemUI puts any other new window where the app last was, or cascades it.
        params.mBoundsSetFromOptions = true;
        zones.zoneRect(frame, zone, gap, params.mBounds);
    }

    public static boolean intercept(WindowManagerService wm, KeyEvent event, IBinder focus) {
        if (!event.isMetaPressed() || event.getAction() != KeyEvent.ACTION_DOWN || event.getRepeatCount() != 0) {
            return false;
        }
        int key = event.getKeyCode();
        boolean arrow = key >= KeyEvent.KEYCODE_DPAD_UP && key <= KeyEvent.KEYCODE_DPAD_RIGHT;
        if (!arrow && (key < KeyEvent.KEYCODE_0 || key > KeyEvent.KEYCODE_5)) {
            return false;
        }
        int id;
        synchronized (wm.mGlobalLock) {
            Object target = wm.mInputToWindowMap.get(focus);
            if (!(target instanceof WindowState)) {
                return false;
            }
            WindowState window = (WindowState) target;
            DisplayContent display = window.getDisplayContent();
            if (display == null || !display.isExternalDisplayInfoForDesktop()) {
                return false;
            }
            if (arrow) {
                return !event.isCtrlPressed() && !event.isAltPressed() && onArrow(wm.mAtmService, window.getTask(), event);
            }
            id = display.mDisplayId;
        }
        return onKey(wm, event, id);
    }

    private static boolean onArrow(ActivityTaskManagerService atm, Task task, KeyEvent event) {
        OnigiriZones zones;
        if (event.isShiftPressed() || (zones = OnigiriZones.current()) == null) {
            return false;
        }
        if (task == null || task.getDisplayContent() == null) {
            return false;
        }
        boolean freeform = task.inFreeformWindowingMode();
        if (!freeform && !(task.inFullscreenWindowingMode() && task.isActivityTypeStandardOrUndefined())) {
            return false;
        }
        int key = event.getKeyCode();
        int dx = key == KeyEvent.KEYCODE_DPAD_LEFT ? -1 : key == KeyEvent.KEYCODE_DPAD_RIGHT ? 1 : 0;
        int dy = key == KeyEvent.KEYCODE_DPAD_UP ? -1 : key == KeyEvent.KEYCODE_DPAD_DOWN ? 1 : 0;
        Rect frame = new Rect();
        task.getDisplayContent().getStableRect(frame);
        int gap = OnigiriZones.space();
        Rect bounds = task.getBounds();
        int[] span = freeform ? zones.span(frame, gap, bounds) : null;
        if (span == null && dy != 0) {
            return false;
        }
        int tiled = span != null ? zones.zoneOf(span) : -1;
        // Not in one zone: a freeform window starts from the zone under its middle; a maximized
        // one has no place of its own and goes beside the main zone, or in it.
        int from = tiled >= 0 ? tiled
                : freeform ? zones.zoneAt(frame, bounds.centerX(), bounds.centerY()) : zones.main;
        int zone = zones.beside(from, dx, dy);
        if (zone < 0) {
            if (dy != 0) {
                return false;
            }
            if (tiled >= 0) {
                return true;
            }
            zone = from;
        }
        Rect target = new Rect();
        zones.zoneRect(frame, zone, gap, target);
        if (freeform) {
            atm.resizeTask(task.mTaskId, target, 0);
        } else {
            // A maximized window restores into the zone, the way stock restores into a half.
            ActivityRecord top = task.topRunningActivity(false);
            if (top != null) {
                task.setLastNonFullscreenBounds(target);
                atm.mActivityClientController.toggleFreeformWindowingMode(top.token);
            }
        }
        return true;
    }

    public static boolean onKey(WindowManagerService wm, KeyEvent event, int displayId) {
        int digit = event.getKeyCode() - KeyEvent.KEYCODE_0;
        if (digit < 0 || digit >= OnigiriZones.NAMES.length || !event.isCtrlPressed() || !event.isAltPressed()) {
            return false;
        }
        String name = OnigiriZones.NAMES[digit];
        // init saves the properties: set them before taking the WM lock.
        OnigiriZones from = OnigiriZones.current();
        if (from != null && from.name.equals(name)) {
            SystemProperties.set(OnigiriZones.LINES_PROP + name, "");
        } else {
            SystemProperties.set(OnigiriZones.LAYOUT_PROP, name);
        }
        OnigiriZones to = OnigiriZones.named(name);
        if (to == null) {
            return true;
        }
        synchronized (wm.mGlobalLock) {
            DisplayContent display = wm.mRoot.getDisplayContent(displayId);
            if (display == null) {
                return true;
            }
            TaskDisplayArea area = display.getDefaultTaskDisplayArea();
            Rect shown = new Rect();
            display.getStableRect(shown);
            if (from != null) {
                Rect frame = new Rect(shown);
                area.forAllLeafTasks(new OnigiriZoneController(wm.mAtmService, from, to, frame,
                        OnigiriZones.space(), null), true);
            }
            UiThread.getHandler().post(new Flash(wm.mContext, display.mDisplay, to, shown,
                    OnigiriZones.space()));
        }
        return true;
    }

    public static void onResize(ActivityTaskManagerService atm, Task task, Rect bounds) {
        DisplayContent display = task.getDisplayContent();
        if (display == null || !display.isExternalDisplayInfoForDesktop() || !task.inFreeformWindowingMode()
                || bounds.isEmpty()) {
            return;
        }
        Rect start = new Rect(task.getBounds());
        if (start.left != bounds.left && start.right != bounds.right
                || start.top != bounds.top && start.bottom != bounds.bottom || start.equals(bounds)) {
            return;
        }
        OnigiriZones from = OnigiriZones.current();
        if (from == null) {
            return;
        }
        Rect frame = new Rect();
        display.getStableRect(frame);
        int gap = OnigiriZones.space();
        // A window put in a zone lands exactly on its lines; a border drag seldom does, however short.
        int[] span = from.span(frame, gap, bounds);
        if (span != null) {
            Rect zone = new Rect();
            from.rect(frame, span[0], span[1], span[2], span[3], gap, zone);
            if (zone.equals(bounds)) {
                return;
            }
        }
        OnigiriZones to = OnigiriZones.named(from.name);
        int min = OnigiriZones.minSize(task.getConfiguration().densityDpi);
        if (to.resize(frame, gap, min, start, bounds)) {
            SystemProperties.set(OnigiriZones.LINES_PROP + to.name, to.lines());
            display.getDefaultTaskDisplayArea().forAllLeafTasks(
                    new OnigiriZoneController(atm, from, to, frame, gap, task), true);
        }
    }

    /** The taskbar changed or a window came to a display: once that settles, tiled windows follow. */
    public static void fitLater(DisplayContent display) {
        if (display == null || !display.isExternalDisplayInfoForDesktop()) {
            return;
        }
        if (sFollow == null || sFollow.mDisplay != display) {
            sFollow = new Follow(display);
        }
        UiThread.getHandler().removeCallbacks(sFollow);
        UiThread.getHandler().postDelayed(sFollow, Follow.SETTLE_MS);
    }

    private static Follow sFollow;

    /**
     * Fits tiled windows to the work area again. DeX brings them back where they last were: there
     * was no taskbar yet when it started, or the taskbar had the height of another screen zoom.
     */
    private static final class Follow implements Runnable, Consumer<Task> {
        private static final int SETTLE_MS = 400;
        /** The heights of the taskbar at each step of DeX's screen zoom, and none. */
        private static final int[] TASKBARS = {0, 56, 75, 84, 112};

        private final DisplayContent mDisplay;
        private final Rect[] mBefore = new Rect[TASKBARS.length];
        private final Rect mNow = new Rect();
        private OnigiriZones mZones;

        Follow(DisplayContent display) {
            mDisplay = display;
        }

        @Override
        public void run() {
            WindowManagerService wm = mDisplay.mWmService;
            synchronized (wm.mGlobalLock) {
                if (wm.mRoot.getDisplayContent(mDisplay.mDisplayId) != mDisplay
                        || !mDisplay.isExternalDisplayInfoForDesktop()) {
                    return;
                }
                Rect screen = mDisplay.getBounds();
                mDisplay.getStableRect(mNow);
                mZones = OnigiriZones.current();
                // The taskbar goes away for a moment when it is built again.
                if (mZones == null || mNow.bottom >= screen.bottom) {
                    return;
                }
                for (int i = 0; i < TASKBARS.length; i++) {
                    mBefore[i] = new Rect(mNow);
                    mBefore[i].bottom = screen.bottom - TASKBARS[i];
                }
                mDisplay.getDefaultTaskDisplayArea().forAllLeafTasks(this, true);
            }
        }

        @Override
        public void accept(Task task) {
            if (!task.inFreeformWindowingMode() || !task.isActivityTypeStandard()) {
                return;
            }
            Rect bounds = new Rect(task.getBounds());
            if (mZones.follow(mBefore, mNow, OnigiriZones.space(), bounds)) {
                mDisplay.mWmService.mAtmService.resizeTask(task.mTaskId, bounds, RESIZE_MODE_USER_FORCED);
            }
        }
    }

    /** Shows the zones of a layout over a display for a moment. Runs on the UI thread. */
    private static final class Flash implements Runnable {
        private static final int SHOWN_MS = 700;
        private static final int TYPE_SECURE_SYSTEM_OVERLAY = 2015;
        private static final int SYSTEM_FLAG_SHOW_FOR_ALL_USERS = 0x10;

        private final Context mContext;
        private final Display mDisplay;
        private final OnigiriZones mZones;
        private final Rect mFrame;
        private final int mGap;
        private OnigiriZoneOverlay mView;

        Flash(Context context, Display display, OnigiriZones zones, Rect frame, int gap) {
            mContext = context;
            mDisplay = display;
            mZones = zones;
            mFrame = frame;
            mGap = gap;
        }

        @Override
        public void run() {
            if (mView != null) {
                mView.getContext().getSystemService(WindowManager.class).removeViewImmediate(mView);
                return;
            }
            Context context = mContext.createDisplayContext(mDisplay)
                    .createWindowContext(TYPE_SECURE_SYSTEM_OVERLAY, null);
            WindowManager windows = context.getSystemService(WindowManager.class);
            mView = new OnigiriZoneOverlay(context);
            mView.show(mZones, mFrame, mGap);
            WindowManager.LayoutParams params = new WindowManager.LayoutParams(
                    WindowManager.LayoutParams.MATCH_PARENT, WindowManager.LayoutParams.MATCH_PARENT,
                    TYPE_SECURE_SYSTEM_OVERLAY,
                    WindowManager.LayoutParams.FLAG_NOT_FOCUSABLE | WindowManager.LayoutParams.FLAG_NOT_TOUCHABLE
                            | WindowManager.LayoutParams.FLAG_LAYOUT_IN_SCREEN
                            | WindowManager.LayoutParams.FLAG_LAYOUT_NO_LIMITS,
                    PixelFormat.TRANSLUCENT);
            params.setTitle("OnigiriZones");
            params.gravity = Gravity.TOP | Gravity.LEFT;
            params.privateFlags |= SYSTEM_FLAG_SHOW_FOR_ALL_USERS;
            // The overlay draws in display pixels.
            params.setFitInsetsTypes(0);
            try {
                windows.addView(mView, params);
            } catch (WindowManager.InvalidDisplayException e) {
                // The monitor went away since the key press.
                return;
            }
            UiThread.getHandler().postDelayed(this, SHOWN_MS);
        }
    }
}
