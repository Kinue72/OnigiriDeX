package com.android.server.desktopmode;

public class MultiResolutionManager {
    public static Resolution DUAL_MODE_DEFAULT;
    public static java.util.Map RESOLUTION_TABLE;
    public android.content.Context mContext;
    public android.content.ContentResolver mResolver;
    public IStateManager mStateManager;
    public Resolution mMaxSupportedResolution;

    public static final class Resolution {
        public String name;
        public int width;
        public int height;
        public Resolution(int width, int height, String name) {}
        public final boolean isSupportedOn(Resolution max) { return false; }
    }
}
