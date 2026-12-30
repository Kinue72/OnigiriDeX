package android.widget;

/**
 * Pure geometry, clamping, and widget-classification rules for {@link OnigiriCoverScroll}.
 * Kept free of Android SDK imports so host tests run directly against the ROM code.
 */
final class OnigiriCoverScrollPolicy {

    static final int DISPLAY_COVER = 5; // Configuration.SEM_DISPLAY_DEVICE_TYPE_SUB
    static final int MAX_COVER_DP = 420;

    private OnigiriCoverScrollPolicy() {}

    static boolean isCoverGeometry(
            int displayId,
            int semDisplayDeviceType,
            boolean desktopMode,
            int screenWidthDp,
            int screenHeightDp) {
        if (displayId != 0 || semDisplayDeviceType != DISPLAY_COVER || desktopMode) {
            return false;
        }
        return screenWidthDp > 0 && screenHeightDp > 0
                && screenWidthDp < MAX_COVER_DP && screenHeightDp < MAX_COVER_DP;
    }

    static boolean isDisqualifiedClassName(String name) {
        if (name == null) {
            return false;
        }
        int start = name.lastIndexOf('.') + 1;
        return name.indexOf("NestedScrollView", start) >= 0
                || name.indexOf("RecyclerView", start) >= 0
                || name.indexOf("ViewPager", start) >= 0
                || name.indexOf("CoordinatorLayout", start) >= 0
                || name.indexOf("DrawerLayout", start) >= 0
                || name.indexOf("SwipeRefreshLayout", start) >= 0
                || name.indexOf("ComposeView", start) >= 0
                || name.indexOf("AndroidComposeView", start) >= 0
                || name.indexOf("FlutterView", start) >= 0
                || name.indexOf("FlutterSurfaceView", start) >= 0
                || name.indexOf("FlutterTextureView", start) >= 0
                || name.indexOf("ReactRootView", start) >= 0
                || name.indexOf("MapView", start) >= 0
                || name.indexOf("CameraView", start) >= 0
                || name.indexOf("PreviewView", start) >= 0
                || name.indexOf("PagedView", start) >= 0
                || name.indexOf("SlidingPaneLayout", start) >= 0;
    }

    static int clampScroll(int y, int maxScroll) {
        if (y < 0 || maxScroll <= 0) {
            return 0;
        }
        return Math.min(y, maxScroll);
    }

    static int computeOverlap(int hostTopInRoot, int hostHeight, int rootHeight, int navBottom) {
        if (navBottom <= 0 || hostHeight <= 0 || rootHeight <= 0) {
            return 0;
        }
        int overlap = (hostTopInRoot + hostHeight) - (rootHeight - navBottom);
        if (overlap <= 0) {
            return 0;
        }
        return Math.min(overlap, navBottom);
    }

    static int computeScrollDelta(
            int childTop, int childBottom, int scrollY, int viewportHeight, int maxScroll) {
        if (viewportHeight <= 0 || maxScroll <= 0) {
            return 0;
        }
        int screenBottom = scrollY + viewportHeight;
        int delta = 0;
        if (childBottom > screenBottom && childTop > scrollY) {
            if (childBottom - childTop > viewportHeight) {
                delta = childTop - scrollY;
            } else {
                delta = childBottom - screenBottom;
            }
            delta = Math.min(delta, maxScroll - scrollY);
        } else if (childTop < scrollY && childBottom < screenBottom) {
            if (childBottom - childTop > viewportHeight) {
                delta = childBottom - screenBottom;
            } else {
                delta = childTop - scrollY;
            }
            delta = Math.max(delta, -scrollY);
        }
        return delta;
    }
}
