package android.widget;

import android.content.Context;
import android.content.res.Configuration;
import android.graphics.Insets;
import android.graphics.Rect;
import android.graphics.drawable.Drawable;
import android.view.Display;
import android.view.Gravity;
import android.view.MotionEvent;
import android.view.SurfaceView;
import android.view.TextureView;
import android.view.VelocityTracker;
import android.view.View;
import android.view.ViewConfiguration;
import android.view.ViewGroup;
import android.view.ViewParent;
import android.view.WindowInsets;
import android.view.WindowManager;
import android.webkit.WebView;
import java.lang.ref.WeakReference;

/**
 * Onigiri: lets overflowing non-scrollable content scroll on the near-square cover display.
 *
 * The Flip5 cover is 748x720 px (352x339 dp, or 308x352 dp with Hide camera cutout on). Apps that
 * build a modal or verification screen as a static vertical LinearLayout or FrameLayout without a
 * ScrollView (such as VCB Digibank's Smart OTP PIN confirmation activities and dialogs) overflow
 * the screen vertically, clipping the top and hiding the submit button below the fold.
 *
 * Hooked from android.R.id.content (FrameLayout / AppCompat ContentFrameLayout) only on the
 * primary cover display for normal application and dialog windows. When the single visible content
 * subtree has no scrollable containers, surfaces, vertical weights, or match_parent
 * RelativeLayout/ConstraintLayout roots and overflows vertically, the child is measured
 * unconstrained and android.R.id.content scrolls it with its own mScrollY without mutating the
 * view hierarchy.
 */
public final class OnigiriCoverScroll {

    private static final int CONTENT_ID = 0x01020002; // com.android.internal.R.id.content
    private static final int MAX_SCAN_NODES = 256;

    private final OverScroller mScroller;
    private final int mTouchSlop;
    private final int mMinFlingVelocity;
    private final int mMaxFlingVelocity;

    private boolean mActive;
    private boolean mHasPrevDrawState;
    private boolean mPrevVerticalScrollBar;
    private boolean mPrevWillNotDraw;
    private boolean mAwakenedOnce;
    private WeakReference<View> mActiveChild;

    private int mContentHeight;
    private int mExtraBottom;
    private int mMaxScroll;

    private VelocityTracker mVelocityTracker;
    private boolean mIsDragging;
    private int mActivePointerId = MotionEvent.INVALID_POINTER_ID;
    private float mLastX;
    private float mLastY;

    private final Rect mTempRect = new Rect();
    private final int[] mHostLoc = new int[2];
    private final int[] mRootLoc = new int[2];

    private OnigiriCoverScroll(Context context) {
        mScroller = new OverScroller(context);
        ViewConfiguration vc = ViewConfiguration.get(context);
        mTouchSlop = vc.getScaledTouchSlop();
        mMinFlingVelocity = vc.getScaledMinimumFlingVelocity();
        mMaxFlingVelocity = vc.getScaledMaximumFlingVelocity();
    }

    public static OnigiriCoverScroll afterMeasure(
            FrameLayout host, OnigiriCoverScroll state, int widthSpec, int heightSpec) {
        if (host.getId() != CONTENT_ID) {
            if (state != null) {
                state.deactivate(host);
            }
            return state;
        }
        if (!isCoverAppContent(host) || isScrollableOrForeignWidget(host)) {
            if (state != null) {
                state.deactivate(host);
            }
            return state;
        }
        if (View.MeasureSpec.getMode(heightSpec) == View.MeasureSpec.UNSPECIFIED) {
            if (state != null) {
                state.deactivate(host);
            }
            return state;
        }
        View child = singleVisibleChild(host);
        if (child == null || hasScrollableAncestor(host)) {
            if (state != null) {
                state.deactivate(host);
            }
            return state;
        }

        int padL = host.getPaddingLeft();
        int padT = host.getPaddingTop();
        int padR = host.getPaddingRight();
        int padB = host.getPaddingBottom();
        Drawable fg = host.getForeground();
        if (fg != null && host.getForegroundGravity() == Gravity.FILL) {
            Rect fgPad = state != null ? state.mTempRect : new Rect();
            if (fg.getPadding(fgPad)) {
                padL = Math.max(padL, fgPad.left);
                padT = Math.max(padT, fgPad.top);
                padR = Math.max(padR, fgPad.right);
                padB = Math.max(padB, fgPad.bottom);
            }
        }
        int padH = padL + padR;
        int padV = padT + padB;
        int availH = host.getMeasuredHeight() - padV;
        if (availH <= 0) {
            if (state != null) {
                state.deactivate(host);
            }
            return state;
        }

        int scan = scanSubtree(child);
        if (scan <= 0) {
            if (state != null) {
                state.deactivate(host);
            }
            return state;
        }

        ViewGroup.LayoutParams rawLp = child.getLayoutParams();
        if (!(rawLp instanceof FrameLayout.LayoutParams)) {
            if (state != null) {
                state.deactivate(host);
            }
            return state;
        }
        FrameLayout.LayoutParams lp = (FrameLayout.LayoutParams) rawLp;
        int childWidthSpec = ViewGroup.getChildMeasureSpec(
                widthSpec, padH + lp.leftMargin + lp.rightMargin, lp.width);
        int unspecHeightSpec = View.MeasureSpec.makeMeasureSpec(0, View.MeasureSpec.UNSPECIFIED);
        child.measure(childWidthSpec, unspecHeightSpec);

        int neededH = child.getMeasuredHeight() + lp.topMargin + lp.bottomMargin;
        if (neededH <= availH) {
            int origHeightSpec = ViewGroup.getChildMeasureSpec(
                    heightSpec, padV + lp.topMargin + lp.bottomMargin, lp.height);
            child.measure(childWidthSpec, origHeightSpec);
            if (state != null) {
                state.deactivate(host);
            }
            return state;
        }

        if (state == null) {
            state = new OnigiriCoverScroll(host.getContext());
        }
        state.activate(host, child, neededH + padV);
        return state;
    }

    /**
     * Adjusts overflowing child top if vertical gravity pushed it negative, updates max scroll,
     * and returns true when scrollbars should be awakened once to hint scrollability.
     */
    public boolean afterLayout(FrameLayout host) {
        if (!mActive) {
            return false;
        }
        View child = singleVisibleChild(host);
        if (child == null) {
            deactivate(host);
            return false;
        }

        int padT = host.getPaddingTop();
        int padB = host.getPaddingBottom();
        Drawable fg = host.getForeground();
        if (fg != null && host.getForegroundGravity() == Gravity.FILL && fg.getPadding(mTempRect)) {
            padT = Math.max(padT, mTempRect.top);
            padB = Math.max(padB, mTempRect.bottom);
        }

        FrameLayout.LayoutParams lp = (FrameLayout.LayoutParams) child.getLayoutParams();
        int desiredTop = padT + lp.topMargin;
        if (child.getTop() < desiredTop) {
            child.offsetTopAndBottom(desiredTop - child.getTop());
        }

        mExtraBottom = computeNavOverlap(host);
        int contentBottom = child.getBottom() + lp.bottomMargin + padB + mExtraBottom;
        int hostH = host.getHeight();
        mContentHeight = Math.max(contentBottom, hostH);
        mMaxScroll = Math.max(0, mContentHeight - hostH);

        if (mMaxScroll == 0) {
            deactivate(host);
            return false;
        }

        int clamped = OnigiriCoverScrollPolicy.clampScroll(host.getScrollY(), mMaxScroll);
        if (clamped != host.getScrollY()) {
            host.scrollTo(host.getScrollX(), clamped);
        }

        if (!mAwakenedOnce) {
            mAwakenedOnce = true;
            return true;
        }
        return false;
    }

    public boolean isActive() {
        return mActive && mMaxScroll > 0;
    }

    public boolean onInterceptTouchEvent(FrameLayout host, MotionEvent ev) {
        if (!isActive()) {
            return false;
        }
        int action = ev.getActionMasked();
        if (action == MotionEvent.ACTION_MOVE && mIsDragging) {
            return true;
        }

        switch (action) {
            case MotionEvent.ACTION_DOWN: {
                mLastX = ev.getX();
                mLastY = ev.getY();
                mActivePointerId = ev.getPointerId(0);
                initOrResetVelocityTracker();
                mVelocityTracker.addMovement(ev);
                mScroller.computeScrollOffset();
                mIsDragging = !mScroller.isFinished();
                break;
            }
            case MotionEvent.ACTION_MOVE: {
                int idx = findPointerIndex(ev);
                if (idx < 0) {
                    break;
                }
                float x = ev.getX(idx);
                float y = ev.getY(idx);
                float dx = Math.abs(x - mLastX);
                float dy = Math.abs(y - mLastY);
                if (dy > mTouchSlop && dy > dx) {
                    mIsDragging = true;
                    mLastX = x;
                    mLastY = y;
                    initVelocityTrackerIfNotExists();
                    mVelocityTracker.addMovement(ev);
                    ViewParent parent = host.getParent();
                    if (parent != null) {
                        parent.requestDisallowInterceptTouchEvent(true);
                    }
                }
                break;
            }
            case MotionEvent.ACTION_POINTER_UP:
                onSecondaryPointerUp(ev);
                break;
            case MotionEvent.ACTION_UP:
            case MotionEvent.ACTION_CANCEL:
                endDrag();
                break;
            default:
                break;
        }
        return mIsDragging;
    }

    public boolean onTouchEvent(FrameLayout host, MotionEvent ev) {
        if (!isActive()) {
            return false;
        }
        initVelocityTrackerIfNotExists();
        mVelocityTracker.addMovement(ev);

        switch (ev.getActionMasked()) {
            case MotionEvent.ACTION_DOWN: {
                if (!mScroller.isFinished()) {
                    mScroller.abortAnimation();
                }
                mLastX = ev.getX();
                mLastY = ev.getY();
                mActivePointerId = ev.getPointerId(0);
                return true;
            }
            case MotionEvent.ACTION_MOVE: {
                int idx = findPointerIndex(ev);
                if (idx < 0) {
                    break;
                }
                float x = ev.getX(idx);
                float y = ev.getY(idx);
                float dx = Math.abs(x - mLastX);
                float dy = mLastY - y;
                if (!mIsDragging && Math.abs(dy) > mTouchSlop && Math.abs(dy) > dx) {
                    mIsDragging = true;
                    // Consume the slop from mLastY as well so the next MOVE frame doesn't jump.
                    mLastY += dy > 0 ? -mTouchSlop : mTouchSlop;
                    dy = mLastY - y;
                    ViewParent parent = host.getParent();
                    if (parent != null) {
                        parent.requestDisallowInterceptTouchEvent(true);
                    }
                }
                if (mIsDragging) {
                    int deltaY = (int) dy;
                    mLastX = x;
                    mLastY -= deltaY;
                    if (deltaY != 0) {
                        int oldY = host.getScrollY();
                        int newY = OnigiriCoverScrollPolicy.clampScroll(oldY + deltaY, mMaxScroll);
                        if (newY != oldY) {
                            host.scrollTo(host.getScrollX(), newY);
                        }
                    }
                }
                return true;
            }
            case MotionEvent.ACTION_POINTER_DOWN: {
                int idx = ev.getActionIndex();
                mLastX = ev.getX(idx);
                mLastY = ev.getY(idx);
                mActivePointerId = ev.getPointerId(idx);
                return true;
            }
            case MotionEvent.ACTION_POINTER_UP:
                onSecondaryPointerUp(ev);
                return true;
            case MotionEvent.ACTION_UP: {
                if (mIsDragging && mVelocityTracker != null) {
                    mVelocityTracker.computeCurrentVelocity(1000, mMaxFlingVelocity);
                    int yVel = (int) mVelocityTracker.getYVelocity(mActivePointerId);
                    if (Math.abs(yVel) >= mMinFlingVelocity) {
                        mScroller.fling(host.getScrollX(), host.getScrollY(),
                                0, -yVel, 0, 0, 0, mMaxScroll);
                        host.postInvalidateOnAnimation();
                    }
                }
                endDrag();
                return true;
            }
            case MotionEvent.ACTION_CANCEL:
                endDrag();
                return true;
            default:
                break;
        }
        return false;
    }

    public void computeScroll(FrameLayout host) {
        if (!isActive()) {
            return;
        }
        if (mScroller.computeScrollOffset()) {
            int oldY = host.getScrollY();
            int currY = OnigiriCoverScrollPolicy.clampScroll(mScroller.getCurrY(), mMaxScroll);
            if (currY != oldY) {
                host.scrollTo(host.getScrollX(), currY);
            }
            if (!mScroller.isFinished()) {
                host.postInvalidateOnAnimation();
            }
        }
    }

    public boolean canScrollVertically(FrameLayout host, int direction) {
        if (!isActive()) {
            return false;
        }
        int scrollY = host.getScrollY();
        if (direction > 0) {
            return scrollY < mMaxScroll;
        }
        return scrollY > 0;
    }

    public int computeVerticalScrollRange(FrameLayout host) {
        return Math.max(mContentHeight, host.getHeight());
    }

    public int computeVerticalScrollOffset(FrameLayout host) {
        return Math.max(0, host.getScrollY());
    }

    public int computeVerticalScrollExtent(FrameLayout host) {
        return host.getHeight();
    }

    public boolean requestChildRectangleOnScreen(
            FrameLayout host, View child, Rect rectangle, boolean immediate) {
        if (!isActive() || child == null || rectangle == null) {
            return false;
        }
        mTempRect.set(rectangle);
        try {
            host.offsetDescendantRectToMyCoords(child, mTempRect);
        } catch (IllegalArgumentException e) {
            return false;
        }
        int delta = OnigiriCoverScrollPolicy.computeScrollDelta(
                mTempRect.top, mTempRect.bottom,
                host.getScrollY(), host.getHeight() - mExtraBottom, mMaxScroll);
        if (delta == 0) {
            return false;
        }
        if (immediate) {
            mScroller.abortAnimation();
            host.scrollBy(0, delta);
        } else {
            mScroller.startScroll(host.getScrollX(), host.getScrollY(), 0, delta);
            host.postInvalidateOnAnimation();
        }
        return true;
    }

    public void onDetached(FrameLayout host) {
        mScroller.abortAnimation();
        endDrag();
        mAwakenedOnce = false;
        mActiveChild = null;
        if (mActive && host.getScrollY() != 0) {
            host.scrollTo(host.getScrollX(), 0);
        }
    }

    private void activate(FrameLayout host, View child, int contentHeight) {
        View prevChild = mActiveChild != null ? mActiveChild.get() : null;
        if (prevChild != child) {
            mActiveChild = new WeakReference<>(child);
            mAwakenedOnce = false;
            mScroller.abortAnimation();
            if (host.getScrollY() != 0) {
                host.scrollTo(host.getScrollX(), 0);
            }
        }
        if (!mHasPrevDrawState) {
            mPrevVerticalScrollBar = host.isVerticalScrollBarEnabled();
            mPrevWillNotDraw = host.willNotDraw();
            mHasPrevDrawState = true;
        }
        mActive = true;
        mContentHeight = contentHeight;
        if (!host.isVerticalScrollBarEnabled()) {
            host.setVerticalScrollBarEnabled(true);
        }
        if (host.willNotDraw()) {
            host.setWillNotDraw(false);
        }
    }

    private void deactivate(FrameLayout host) {
        if (!mActive && mMaxScroll == 0) {
            return;
        }
        mActive = false;
        mContentHeight = 0;
        mExtraBottom = 0;
        mMaxScroll = 0;
        mAwakenedOnce = false;
        mActiveChild = null;
        mScroller.abortAnimation();
        endDrag();
        if (host.getScrollY() != 0) {
            host.scrollTo(host.getScrollX(), 0);
        }
        if (mHasPrevDrawState) {
            host.setVerticalScrollBarEnabled(mPrevVerticalScrollBar);
            host.setWillNotDraw(mPrevWillNotDraw);
            mHasPrevDrawState = false;
        }
    }

    private int computeNavOverlap(FrameLayout host) {
        WindowInsets wi = host.getRootWindowInsets();
        if (wi == null) {
            return 0;
        }
        Insets nav = wi.getInsets(WindowInsets.Type.navigationBars());
        if (nav.bottom <= 0) {
            return 0;
        }
        View root = host.getRootView();
        if (root == null) {
            return 0;
        }
        host.getLocationInWindow(mHostLoc);
        root.getLocationInWindow(mRootLoc);
        return OnigiriCoverScrollPolicy.computeOverlap(
                mHostLoc[1] - mRootLoc[1], host.getHeight(), root.getHeight(), nav.bottom);
    }

    private int findPointerIndex(MotionEvent ev) {
        if (mActivePointerId == MotionEvent.INVALID_POINTER_ID) {
            return -1;
        }
        return ev.findPointerIndex(mActivePointerId);
    }

    private void onSecondaryPointerUp(MotionEvent ev) {
        int idx = ev.getActionIndex();
        if (ev.getPointerId(idx) == mActivePointerId) {
            int newIdx = idx == 0 ? 1 : 0;
            mLastX = ev.getX(newIdx);
            mLastY = ev.getY(newIdx);
            mActivePointerId = ev.getPointerId(newIdx);
            if (mVelocityTracker != null) {
                mVelocityTracker.clear();
            }
        }
    }

    private void initOrResetVelocityTracker() {
        if (mVelocityTracker == null) {
            mVelocityTracker = VelocityTracker.obtain();
        } else {
            mVelocityTracker.clear();
        }
    }

    private void initVelocityTrackerIfNotExists() {
        if (mVelocityTracker == null) {
            mVelocityTracker = VelocityTracker.obtain();
        }
    }

    private void endDrag() {
        mIsDragging = false;
        mActivePointerId = MotionEvent.INVALID_POINTER_ID;
        if (mVelocityTracker != null) {
            mVelocityTracker.recycle();
            mVelocityTracker = null;
        }
    }

    private static boolean isCoverAppContent(FrameLayout host) {
        Display display = host.getDisplay();
        if (display == null) {
            return false;
        }
        Configuration cfg = host.getResources().getConfiguration();
        boolean desktop = cfg.isDexMode() || cfg.isNewDexMode() || cfg.isDesktopModeEnabled();
        if (!OnigiriCoverScrollPolicy.isCoverGeometry(
                display.getDisplayId(),
                cfg.semDisplayDeviceType,
                desktop,
                cfg.screenWidthDp,
                cfg.screenHeightDp)) {
            return false;
        }
        View root = host.getRootView();
        if (root == null) {
            return false;
        }
        ViewGroup.LayoutParams rootLp = root.getLayoutParams();
        if (!(rootLp instanceof WindowManager.LayoutParams)) {
            return false;
        }
        int type = ((WindowManager.LayoutParams) rootLp).type;
        return type == WindowManager.LayoutParams.TYPE_BASE_APPLICATION
                || type == WindowManager.LayoutParams.TYPE_APPLICATION;
    }

    private static View singleVisibleChild(FrameLayout host) {
        View found = null;
        int count = host.getChildCount();
        for (int i = 0; i < count; i++) {
            View child = host.getChildAt(i);
            if (child.getVisibility() == View.GONE) {
                continue;
            }
            if (found != null) {
                return null;
            }
            found = child;
        }
        return found;
    }

    private static boolean hasScrollableAncestor(View view) {
        ViewParent p = view.getParent();
        while (p instanceof View) {
            View pv = (View) p;
            if (isScrollableOrForeignWidget(pv)) {
                return true;
            }
            p = pv.getParent();
        }
        return false;
    }

    /**
     * Single-pass subtree scan:
     *   -1 = disqualified (scrollable, surface, weighted vertical LinearLayout, match_parent
     *        RelativeLayout/ConstraintLayout, or too large),
     *    0 = safe static subtree with no vertical overflow,
     *    1 = safe static subtree with detected vertical overflow.
     */
    private static int scanSubtree(View root) {
        int[] nodes = new int[1];
        return scanNode(root, nodes);
    }

    private static int scanNode(View v, int[] nodes) {
        if (v.getVisibility() == View.GONE) {
            return 0;
        }
        if (++nodes[0] > MAX_SCAN_NODES) {
            return -1;
        }
        if (isScrollableOrForeignWidget(v)) {
            return -1;
        }
        if (!(v instanceof TextView) && (v.canScrollVertically(1) || v.canScrollVertically(-1))) {
            return -1;
        }

        ViewGroup.LayoutParams lp = v.getLayoutParams();
        if (lp != null && lp.height == ViewGroup.LayoutParams.MATCH_PARENT
                && isConstraintOrRelative(v)) {
            return -1;
        }

        boolean overflow = (v.getMeasuredHeightAndState() & View.MEASURED_STATE_TOO_SMALL) != 0;

        if (!(v instanceof ViewGroup)) {
            return overflow ? 1 : 0;
        }

        ViewGroup vg = (ViewGroup) v;
        int count = vg.getChildCount();
        boolean isVerticalLinear = (v instanceof LinearLayout)
                && ((LinearLayout) v).getOrientation() == LinearLayout.VERTICAL;
        boolean isFrame = (v instanceof FrameLayout);

        int linearSum = isVerticalLinear ? (v.getPaddingTop() + v.getPaddingBottom()) : 0;
        int frameInnerH = isFrame
                ? Math.max(0, v.getMeasuredHeight() - v.getPaddingTop() - v.getPaddingBottom())
                : 0;

        for (int i = 0; i < count; i++) {
            View child = vg.getChildAt(i);
            if (child.getVisibility() == View.GONE) {
                continue;
            }
            ViewGroup.LayoutParams clp = child.getLayoutParams();
            if (isVerticalLinear && clp instanceof LinearLayout.LayoutParams) {
                LinearLayout.LayoutParams llp = (LinearLayout.LayoutParams) clp;
                if (llp.weight > 0f) {
                    return -1;
                }
                linearSum += child.getMeasuredHeight() + llp.topMargin + llp.bottomMargin;
            } else if (isFrame && clp instanceof ViewGroup.MarginLayoutParams) {
                ViewGroup.MarginLayoutParams mlp = (ViewGroup.MarginLayoutParams) clp;
                if (child.getMeasuredHeight() + mlp.topMargin + mlp.bottomMargin > frameInnerH) {
                    overflow = true;
                }
            }
            int childRes = scanNode(child, nodes);
            if (childRes < 0) {
                return -1;
            }
            if (childRes > 0) {
                overflow = true;
            }
        }

        if (isVerticalLinear && linearSum > v.getMeasuredHeight()) {
            overflow = true;
        }
        return overflow ? 1 : 0;
    }

    private static boolean isScrollableOrForeignWidget(View v) {
        if (v instanceof ScrollView
                || v instanceof AbsListView
                || v instanceof WebView
                || v instanceof SurfaceView
                || v instanceof TextureView) {
            return true;
        }
        for (Class<?> c = v.getClass(); c != null && c != View.class && c != ViewGroup.class;
                c = c.getSuperclass()) {
            if (OnigiriCoverScrollPolicy.isDisqualifiedClassName(c.getName())) {
                return true;
            }
        }
        return false;
    }

    private static boolean isConstraintOrRelative(View v) {
        if (v instanceof RelativeLayout) {
            return true;
        }
        for (Class<?> c = v.getClass(); c != null && c != View.class && c != ViewGroup.class;
                c = c.getSuperclass()) {
            if (c.getName().endsWith(".ConstraintLayout")) {
                return true;
            }
        }
        return false;
    }
}
