package com.android.wm.shell.freeform;

import android.content.Context;
import android.graphics.PixelFormat;
import android.graphics.PointF;
import android.graphics.Rect;
import android.view.Display;
import android.view.Gravity;
import android.view.KeyEvent;
import android.view.MotionEvent;
import android.view.WindowManager;
import com.android.wm.shell.common.DisplayController;
import com.android.wm.shell.common.DisplayLayout;

public final class OnigiriZoneGuide {
    private static final int TYPE_SECURE_SYSTEM_OVERLAY = 2015;
    private static final Rect frame = new Rect();
    private static final Rect target = new Rect();
    private static OnigiriZones zones;
    private static OnigiriZoneOverlay overlay;
    private static int display = -1;
    private static int space;
    private static boolean shift;

    private OnigiriZoneGuide() {}

    public static void touch(MotionEvent event) {
        switch (event.getActionMasked()) {
            case MotionEvent.ACTION_DOWN:
                clear();
                zones = OnigiriZones.current();
                space = OnigiriZones.space();
                break;
            case MotionEvent.ACTION_CANCEL:
                clear();
                return;
        }
        shift = (event.getMetaState() & KeyEvent.META_SHIFT_ON) != 0;
    }

    public static boolean move(DisplayController controller, int id, float x, float y) {
        if (zones == null || id == Display.DEFAULT_DISPLAY) {
            hide();
            return false;
        }
        DisplayLayout layout = controller.getDisplayLayout(id);
        Context context = controller.getDisplayContext(id);
        if (layout == null || context == null) {
            hide();
            return false;
        }
        layout.getStableBoundsForDesktopMode(frame);
        int reach = Math.round(16 * context.getResources().getDisplayMetrics().density);
        int px = Math.round(x);
        int py = Math.round(y);
        if (shift) {
            int[] span = zones.spanAt(frame, px, py, reach);
            zones.rect(frame, span[0], span[1], span[2], span[3], space, target);
        } else if (px <= frame.left + reach || px >= frame.right - reach || py >= frame.bottom - reach
                || zones.count() >= 3 && py <= frame.top + reach) {
            zones.zoneRect(frame, zones.zoneAt(frame, px, py), space, target);
        } else {
            hide();
            return false;
        }

        if (display != id) {
            hide();
            Context window = context.createWindowContext(TYPE_SECURE_SYSTEM_OVERLAY, null);
            WindowManager.LayoutParams params = new WindowManager.LayoutParams(-1, -1,
                    TYPE_SECURE_SYSTEM_OVERLAY, WindowManager.LayoutParams.FLAG_NOT_FOCUSABLE
                    | WindowManager.LayoutParams.FLAG_NOT_TOUCHABLE | WindowManager.LayoutParams.FLAG_LAYOUT_IN_SCREEN
                    | WindowManager.LayoutParams.FLAG_LAYOUT_NO_LIMITS, PixelFormat.TRANSLUCENT);
            params.setFitInsetsTypes(0);
            params.gravity = Gravity.TOP | Gravity.LEFT;
            params.setTitle("OnigiriZones");
            OnigiriZoneOverlay view = new OnigiriZoneOverlay(window);
            try {
                window.getSystemService(WindowManager.class).addView(view, params);
            } catch (WindowManager.InvalidDisplayException e) {
                return false;
            }
            overlay = view;
            display = id;
        }
        overlay.show(zones, frame, space);
        overlay.select(target);
        return true;
    }

    public static boolean finish(DisplayController controller, int id, PointF at, Rect bounds) {
        // A quick flick can reach the edge only as the button is released.
        boolean snap = move(controller, id, at.x, at.y);
        if (snap) {
            bounds.set(target);
        }
        clear();
        return snap;
    }

    public static void clear() {
        hide();
        zones = null;
    }

    private static void hide() {
        if (overlay != null) {
            overlay.getContext().getSystemService(WindowManager.class).removeViewImmediate(overlay);
            overlay = null;
            display = -1;
        }
    }
}
