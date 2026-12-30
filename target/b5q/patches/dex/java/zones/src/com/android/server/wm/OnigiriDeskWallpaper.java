package com.android.server.wm;

import android.graphics.Rect;
import com.android.server.UiThread;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.function.Consumer;

/**
 * Stops a live wallpaper from drawing while windows cover most of the DeX desktop: it kept the
 * GPU busy behind them, which warmed the phone until everything else dropped frames. The
 * wallpaper is only told that it is hidden. Its surface stays, so the last frame still shows
 * between the windows and through the taskbar.
 *
 * Called from the hooks services.jar patch 0014 adds, with the WM lock held.
 */
public final class OnigiriDeskWallpaper implements Runnable, Consumer<Task> {
    /** Windows opening, closing or moving settle first. */
    private static final int SETTLE_MS = 500;
    /** Points of the work area that are looked at: out of these, how many must be covered. */
    private static final int COLUMNS = 16;
    private static final int ROWS = 10;
    private static final int PAUSE_AT = COLUMNS * ROWS * 80 / 100;
    private static final int RESUME_BELOW = COLUMNS * ROWS * 70 / 100;

    private static OnigiriDeskWallpaper sDesk;

    private final DisplayContent mDisplay;
    private final Rect mFrame = new Rect();
    private final boolean[] mCovered = new boolean[COLUMNS * ROWS];
    private int mCount;
    private WindowState mPaused;
    private boolean mWaiting;

    private OnigiriDeskWallpaper(DisplayContent display) {
        mDisplay = display;
    }

    /** First in DisplayContent.prepareSurfaces, which follows every change to the windows. */
    public static void onSurfaces(DisplayContent display) {
        if (!display.isExternalDisplayInfoForDesktop()) {
            return;
        }
        if (sDesk == null || sDesk.mDisplay != display) {
            sDesk = new OnigiriDeskWallpaper(display);
        }
        sDesk.check();
    }

    /** What WindowState.sendAppVisibilityToClients tells the app of a window. */
    public static boolean shown(WindowState window, boolean visible) {
        return visible && (sDesk == null || sDesk.mPaused != window);
    }

    private void check() {
        WindowState wallpaper = liveWallpaper();
        if (mPaused != null) {
            if (mPaused != wallpaper || covered() < RESUME_BELOW) {
                mPaused = null;
                if (wallpaper != null) {
                    wallpaper.sendAppVisibilityToClients();
                }
            }
        } else if (wallpaper != null && !mWaiting && covered() >= PAUSE_AT) {
            mWaiting = true;
            UiThread.getHandler().postDelayed(this, SETTLE_MS);
        }
    }

    @Override
    public void run() {
        WindowManagerService wm = mDisplay.mWmService;
        synchronized (wm.mGlobalLock) {
            mWaiting = false;
            if (sDesk != this || wm.mRoot.getDisplayContent(mDisplay.mDisplayId) != mDisplay) {
                return;
            }
            WindowState wallpaper = liveWallpaper();
            if (mPaused != null || wallpaper == null || covered() < PAUSE_AT) {
                return;
            }
            if (!wallpaper.isDrawn()) {
                // Without a first frame there would be nothing to show.
                mWaiting = true;
                UiThread.getHandler().postDelayed(this, SETTLE_MS);
                return;
            }
            mPaused = wallpaper;
            wallpaper.sendAppVisibilityToClients();
        }
    }

    /** The app-drawn wallpaper showing on the desktop; SystemUI draws the still ones, only once. */
    private WindowState liveWallpaper() {
        ArrayList tokens = mDisplay.mWallpaperController.mWallpaperTokens;
        for (int i = tokens.size() - 1; i >= 0; i--) {
            WallpaperWindowToken token = (WallpaperWindowToken) tokens.get(i);
            if (!token.isVisible()) {
                continue;
            }
            for (int j = token.getChildCount() - 1; j >= 0; j--) {
                WindowState window = (WindowState) token.getChildAt(j);
                if (!"com.android.systemui".equals(window.getOwningPackage())) {
                    return window;
                }
            }
        }
        return null;
    }

    private int covered() {
        mDisplay.getStableRect(mFrame);
        Arrays.fill(mCovered, false);
        mCount = 0;
        mDisplay.getDefaultTaskDisplayArea().forAllLeafTasks(this, true);
        return mCount;
    }

    @Override
    public void accept(Task task) {
        // Not requested any more: on its way out, to the taskbar for one.
        if (!task.isVisible() || !task.isVisibleRequested() || !task.isActivityTypeStandard()) {
            return;
        }
        Rect bounds = task.getBounds();
        for (int i = 0; i < mCovered.length; i++) {
            int x = mFrame.left + mFrame.width() * (2 * (i % COLUMNS) + 1) / (2 * COLUMNS);
            int y = mFrame.top + mFrame.height() * (2 * (i / COLUMNS) + 1) / (2 * ROWS);
            if (!mCovered[i] && bounds.contains(x, y)) {
                mCovered[i] = true;
                mCount++;
            }
        }
    }
}
