package moe.foss.onigiri.dex;

import android.animation.AnimatorSet;
import android.animation.ValueAnimator;
import android.os.SystemClock;
import android.view.Choreographer;
import android.view.Display;
import android.view.View;
import android.view.ViewGroup;
import com.honeyspace.ui.honeypots.verticalapplist.presentation.view.VerticalApplistIconViewContainer;

/**
 * Opens the DeX apps menu once it is ready to move. Stock starts the animation 100 ms after the
 * tap, while the menu still lays out its icons and draws them for the first time: long frames that
 * the animation then skipped over.
 */
public final class MenuOpening implements Choreographer.VsyncCallback {
    /** Only for a menu that never fills: a hot or busy phone needs up to half a second. */
    private static final int GIVE_UP_MS = 1000;
    private static final int CALM_FRAMES = 2;
    /** A frame up to this long is calm at any rate: the phone may not keep up with 240 Hz. */
    private static final long SHORT_FRAME_NS = 12_000_000;
    /**
     * Too faint to see, but drawn: a menu at alpha 0 is not, and its first drawing would then be
     * the animation's first frame.
     */
    private static final float UNSEEN = 0.005f;

    private static MenuOpening sWaiting;

    private final AnimatorSet mAnimation;
    private final View mMenu;
    private final long mSince = SystemClock.uptimeMillis();
    private long mLast;
    private boolean mIcons;
    private int mShown;
    private int mCalm;

    private MenuOpening(AnimatorSet animation, View menu) {
        mAnimation = animation;
        mMenu = menu;
    }

    /** In place of the AnimatorSet.start() of the menu's animator, which opens and closes it. */
    public static void start(AnimatorSet animation, View menu, boolean open, boolean atOnce) {
        sWaiting = null;
        if (!open || atOnce || !ValueAnimator.areAnimatorsEnabled()
                || menu.getContext().getDisplay().getDisplayId() == Display.DEFAULT_DISPLAY) {
            animation.start();
            return;
        }
        animation.setStartDelay(0);
        // Started, then held: Home hides the menu's blurred panel once its animation starts.
        animation.start();
        animation.pause();
        menu.setAlpha(UNSEEN);
        sWaiting = new MenuOpening(animation, menu);
        Choreographer.getInstance().postVsyncCallback(sWaiting);
    }

    @Override
    public void onVsync(Choreographer.FrameData frame) {
        // Closed again, or opened anew.
        if (sWaiting != this) {
            return;
        }
        long now = frame.getFrameTimeNanos();
        // The menu is laid out without its icons first; they come with a later frame.
        mIcons = false;
        int shown = laidOut(mMenu);
        boolean calm = mIcons && shown == mShown && now - mLast < longFrame(frame);
        mCalm = calm ? mCalm + 1 : 0;
        mShown = shown;
        mLast = now;
        if (mCalm >= CALM_FRAMES || SystemClock.uptimeMillis() - mSince >= GIVE_UP_MS) {
            sWaiting = null;
            // Its first frame gives the menu its full alpha back.
            mAnimation.resume();
        } else {
            Choreographer.getInstance().postVsyncCallback(this);
        }
    }

    /**
     * One and a half of the frames this app gets, in ns. Not the monitor's: with DeX high refresh
     * off, frames come at the cover's 60 Hz whatever the monitor runs at.
     */
    private static long longFrame(Choreographer.FrameData frame) {
        Choreographer.FrameTimeline[] next = frame.getFrameTimelines();
        long period = next.length < 2 ? 1_000_000_000 / 60
                : next[1].getExpectedPresentationTimeNanos()
                        - next[0].getExpectedPresentationTimeNanos();
        return Math.max(period * 3 / 2, SHORT_FRAME_NS);
    }

    private int laidOut(View view) {
        if (view instanceof VerticalApplistIconViewContainer && view.isLaidOut()) {
            mIcons = true;
        }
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
