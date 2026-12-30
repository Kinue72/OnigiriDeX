package moe.foss.onigiri.dex;

import android.animation.AnimatorSet;
import android.os.SystemClock;
import android.view.Choreographer;
import android.view.Display;
import android.view.View;
import android.view.ViewGroup;

/**
 * Opens the DeX apps menu once it is ready to move. Stock starts the animation 100 ms after the
 * tap, while the menu still lays out its icons and draws them for the first time: long frames that
 * the animation then skipped over.
 */
public final class MenuOpening implements Choreographer.FrameCallback {
    /** Only for a menu that never fills: a hot or busy phone needs up to half a second. */
    private static final int GIVE_UP_MS = 1000;
    private static final int CALM_FRAMES = 2;
    /**
     * Too faint to see, but drawn: a menu at alpha 0 is not, and its first drawing would then be
     * the animation's first frame.
     */
    private static final float UNSEEN = 0.005f;

    private static MenuOpening sWaiting;

    private final AnimatorSet mAnimation;
    private final View mMenu;
    private final long mSince = SystemClock.uptimeMillis();
    private final long mLongFrame;
    private long mLast;
    private int mEmpty;
    private int mShown;
    private int mCalm;

    private MenuOpening(AnimatorSet animation, View menu, float refreshRate) {
        mAnimation = animation;
        mMenu = menu;
        mLongFrame = (long) (1.5e9f / refreshRate);
    }

    /** In place of the AnimatorSet.start() of the menu's animator, which opens and closes it. */
    public static void start(AnimatorSet animation, View menu, boolean open, boolean atOnce) {
        sWaiting = null;
        Display display = menu.getContext().getDisplay();
        if (!open || atOnce || display.getDisplayId() == Display.DEFAULT_DISPLAY) {
            animation.start();
            return;
        }
        animation.setStartDelay(0);
        // Started, then held: Home hides the menu's blurred panel once its animation starts.
        animation.start();
        animation.pause();
        menu.setAlpha(UNSEEN);
        sWaiting = new MenuOpening(animation, menu, display.getRefreshRate());
        Choreographer.getInstance().postFrameCallback(sWaiting);
    }

    @Override
    public void doFrame(long now) {
        // Closed again, or opened anew.
        if (sWaiting != this) {
            return;
        }
        // The menu is laid out without its icons first; they come with a later frame.
        int shown = laidOut(mMenu);
        if (mEmpty == 0) {
            mEmpty = shown;
        }
        boolean calm = mEmpty != 0 && shown > mEmpty && shown == mShown && now - mLast < mLongFrame;
        mCalm = calm ? mCalm + 1 : 0;
        mShown = shown;
        mLast = now;
        if (mCalm >= CALM_FRAMES || SystemClock.uptimeMillis() - mSince >= GIVE_UP_MS) {
            sWaiting = null;
            // Its first frame gives the menu its full alpha back.
            mAnimation.resume();
        } else {
            Choreographer.getInstance().postFrameCallback(this);
        }
    }

    private static int laidOut(View view) {
        if (!(view instanceof ViewGroup)) {
            return view.isLaidOut() ? 1 : 0;
        }
        ViewGroup group = (ViewGroup) view;
        int count = 0;
        for (int i = group.getChildCount() - 1; i >= 0; i--) {
            count += laidOut(group.getChildAt(i));
        }
        return count;
    }
}
