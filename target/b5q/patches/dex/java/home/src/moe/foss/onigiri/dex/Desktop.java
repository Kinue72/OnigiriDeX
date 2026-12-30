package moe.foss.onigiri.dex;

import android.content.Context;
import android.graphics.Outline;
import android.os.SemSystemProperties;
import android.util.DisplayMetrics;
import android.view.Display;
import android.view.MotionEvent;
import android.view.View;
import android.view.ViewConfiguration;
import android.view.ViewGroup;
import android.view.ViewOutlineProvider;

/** Changes to One UI Home's desktop on a monitor. */
public final class Desktop {
    private static final int TALL = 1600;
    private static final int TAP_MS = 400;

    private static Runnable sHold;
    private static long sDown;
    private static float sX, sY, sX2, sY2;
    private static boolean sTwo;

    private Desktop() {
    }

    private static boolean isMonitor(Context context) {
        try {
            return context.getDisplay().getDisplayId() != Display.DEFAULT_DISPLAY;
        } catch (UnsupportedOperationException noDisplay) {
            return false;
        }
    }

    /**
     * Home sizes icons by a share of the screen's height (or width, upright), whatever DeX's screen
     * zoom is, while their labels follow it. Up to 1600 pixels, let that share follow the zoom too.
     */
    public static int iconBase(int screen, Context context) {
        if (!isMonitor(context)) {
            return screen;
        }
        float zoom = context.getResources().getConfiguration().densityDpi
                / (float) DisplayMetrics.DENSITY_MEDIUM;
        return Math.max(screen, Math.round(Math.min(screen, TALL) * zoom));
    }

    /** The app drawer's row height: what it would be in a box of {@code wanted} pixels. */
    public static int rowHeight(Context context, int row, int box, int wanted) {
        return isMonitor(context) && box > 0 && wanted > box
                ? Math.round(row * (float) wanted / box) : row;
    }

    /**
     * Floats the taskbar with the space the zones leave around windows. Its window keeps its size,
     * only the bar drawn in it moves in.
     */
    public static void floatTaskbar(View bar) {
        final float radius = bar == null ? 0 : taskbarRadius(bar.getContext());
        if (radius == 0) {
            return;
        }
        int gap = gap();
        ViewGroup.MarginLayoutParams params = (ViewGroup.MarginLayoutParams) bar.getLayoutParams();
        params.setMargins(gap, 0, gap, gap);
        bar.setLayoutParams(params);
        bar.setOutlineProvider(new ViewOutlineProvider() {
            @Override
            public void getOutline(View view, Outline outline) {
                outline.setRoundRect(0, 0, view.getWidth(), view.getHeight(), radius);
            }
        });
        bar.setClipToOutline(true);
        View content = bar.getRootView().findViewById(bar.getResources().getIdentifier("taskbar_root", "id",
                bar.getContext().getPackageName()));
        content.setPadding(gap, 0, gap, 0);
        // The content is as tall as the window: half the gap centres it in the bar.
        content.setTranslationY(-gap / 2f);
    }

    /** The bar's height, given the taskbar's. */
    public static int barHeight(View bar, int height) {
        return taskbarRadius(bar.getContext()) == 0 ? height : height - gap();
    }

    /** The corners of the taskbar and of the blur behind it. */
    public static float taskbarRadius(Context context) {
        return isMonitor(context) && gap() > 0
                ? 16 * context.getResources().getDisplayMetrics().density : 0;
    }

    private static int gap() {
        return Math.max(0, Math.min(32, SemSystemProperties.getInt("persist.sys.onigiri.dex_zone_gap", 8)));
    }

    /**
     * A touchscreen has no right button: a two-finger tap, or a finger held still, opens the menu a
     * right click on the desktop opens. The desktop only shows it over empty space.
     */
    public static void onTouch(final View home, MotionEvent event) {
        if (!isMonitor(home.getContext()) || event == null
                || event.getToolType(0) != MotionEvent.TOOL_TYPE_FINGER) {
            return;
        }
        int action = event.getActionMasked();
        if (action == MotionEvent.ACTION_DOWN) {
            cancelHold(home);
            sTwo = false;
            sDown = event.getEventTime();
            sX = event.getX();
            sY = event.getY();
            sHold = new Runnable() {
                @Override
                public void run() {
                    sHold = null;
                    home.performContextClick();
                }
            };
            home.postDelayed(sHold, ViewConfiguration.getLongPressTimeout());
            return;
        }
        if (action == MotionEvent.ACTION_POINTER_DOWN) {
            cancelHold(home);
            sTwo = event.getPointerCount() == 2 && event.getEventTime() - sDown < TAP_MS;
            sX2 = event.getX(event.getActionIndex());
            sY2 = event.getY(event.getActionIndex());
            return;
        }
        if (moved(home, event)) {
            cancelHold(home);
            sTwo = false;
        }
        if (action == MotionEvent.ACTION_UP || action == MotionEvent.ACTION_CANCEL) {
            cancelHold(home);
            if (sTwo && action == MotionEvent.ACTION_UP && event.getEventTime() - sDown < TAP_MS) {
                home.performContextClick();
            }
            sTwo = false;
        }
    }

    private static boolean moved(View home, MotionEvent event) {
        int slop = 2 * ViewConfiguration.get(home.getContext()).getScaledTouchSlop();
        for (int i = 0; i < event.getPointerCount(); i++) {
            float x = event.getX(i), y = event.getY(i);
            boolean first = Math.hypot(x - sX, y - sY) <= slop;
            boolean second = sTwo && Math.hypot(x - sX2, y - sY2) <= slop;
            if (!first && !second) {
                return true;
            }
        }
        return false;
    }

    private static void cancelHold(View home) {
        if (sHold != null) {
            home.removeCallbacks(sHold);
            sHold = null;
        }
    }
}
