package com.android.server.desktopmode;

import android.graphics.Point;
import android.hardware.display.DisplayManager;
import android.util.Log;
import android.view.Display;

import java.util.ArrayList;
import java.util.Comparator;
import java.util.LinkedHashSet;
import java.util.List;

/**
 * DeX desktop sizes taken from the connected monitor, like a Linux desktop, in place of Samsung's
 * 16:9, 16:10 and 21:9 table. The table snapped every monitor to one of its sizes, so a 4:3, 5:4,
 * 1:1 or 32:9 monitor got a desktop of another shape. Now the default is the monitor's native size
 * (the mode the kernel connects at: the EDID preferred mode), and any size the monitor offers up to
 * it can be picked; a desktop of another shape is shown with black bars, never stretched.
 *
 * A size is named "<width>x<height>". The stock table's names (FHD, WQHD...) are still read, for
 * settings saved before.
 */
public final class OnigiriResolution {
    private static final String TAG = "[DMS]OnigiriResolution";

    /** The monitor's sizes, largest first, for the DeX "Display resolution" screen. */
    private static final String MODES = "onigiri_resolution_modes";

    private OnigiriResolution() {}

    private static MultiResolutionManager.Resolution of(int width, int height) {
        return new MultiResolutionManager.Resolution(width, height, width + "x" + height);
    }

    /**
     * The monitor's native size, in place of the largest table entry that fits in it.
     * calculateMaxSupportedResolution passes the monitor's size, already turned landscape.
     */
    public static MultiResolutionManager.Resolution max(Point size,
            MultiResolutionManager.Resolution fallback) {
        return size.x > 0 && size.y > 0 ? of(size.x, size.y) : fallback;
    }

    /** A saved size, by name or "<width>x<height>"; null when it is neither. */
    public static MultiResolutionManager.Resolution parse(String value) {
        if (value == null) {
            return null;
        }
        Object named = MultiResolutionManager.RESOLUTION_TABLE.get(value);
        if (named != null) {
            return (MultiResolutionManager.Resolution) named;
        }
        int x = value.indexOf('x');
        try {
            int width = Integer.parseInt(value.substring(0, x));
            int height = Integer.parseInt(value.substring(x + 1));
            return width > 0 && height > 0 ? of(width, height) : null;
        } catch (RuntimeException e) {
            return null;
        }
    }

    /**
     * The size to use for a changed setting: the saved one when the monitor can show it, else the
     * native one. Stock used the table's entry without a null check, so a size it did not know (or
     * the empty value a settings reset writes) crashed system_server.
     */
    public static MultiResolutionManager.Resolution select(String value,
            MultiResolutionManager.Resolution max) {
        MultiResolutionManager.Resolution resolution = parse(value);
        return resolution != null && resolution.isSupportedOn(max) ? resolution : max;
    }

    /**
     * Lists the sizes of the connected monitor that fit in its native size, largest first, after
     * the native size has been saved as resolution_max.
     */
    public static void publish(MultiResolutionManager manager) {
        MultiResolutionManager.Resolution max = manager.mMaxSupportedResolution;
        LinkedHashSet<String> sizes = new LinkedHashSet<>();
        sizes.add(max.width + "x" + max.height);
        try {
            addModes(manager, max, sizes);
        } catch (RuntimeException e) {
            // In system_server: a monitor unplugged meanwhile leaves the list at the native size.
            Log.w(TAG, "Monitor modes unavailable", e);
        }
        DesktopModeSettings.setSettings(manager.mResolver, MODES, String.join(",", sizes));
    }

    private static void addModes(MultiResolutionManager manager,
            MultiResolutionManager.Resolution max, LinkedHashSet<String> sizes) {
        DisplayInfo info = ((StateManager) manager.mStateManager).getState().mConnectedDisplay;
        Display display = info == null ? null
                : manager.mContext.getSystemService(DisplayManager.class).getDisplay(info.mDisplayId);
        if (display != null) {
            List<int[]> modes = new ArrayList<>();
            for (Display.Mode mode : display.getSupportedModes()) {
                int width = mode.getPhysicalWidth();
                int height = mode.getPhysicalHeight();
                if ((width >= height) != (max.width >= max.height)) {
                    int swap = width;
                    width = height;
                    height = swap;
                }
                if (width > 0 && height > 0 && width <= max.width && height <= max.height) {
                    modes.add(new int[] {width, height});
                }
            }
            // Largest area first; of equal areas, the wider first.
            modes.sort(new Comparator<int[]>() {
                @Override
                public int compare(int[] a, int[] b) {
                    return a[0] * a[1] != b[0] * b[1]
                            ? Integer.compare(b[0] * b[1], a[0] * a[1]) : Integer.compare(b[0], a[0]);
                }
            });
            for (int[] mode : modes) {
                sizes.add(mode[0] + "x" + mode[1]);
            }
        }
    }
}
