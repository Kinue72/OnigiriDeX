package com.android.server.wm;

import android.graphics.Rect;
import android.view.Display;

public class DisplayContent {
    public Display mDisplay;
    public int mDisplayId;
    public final WallpaperController mWallpaperController = null;
    public WindowManagerService mWmService;
    public Rect getBounds() { return null; }
    public boolean isExternalDisplayInfoForDesktop() { return false; }
    public final TaskDisplayArea getDefaultTaskDisplayArea() { return null; }
    public final void getStableRect(Rect out) {}
}
