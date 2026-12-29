package moe.foss.onigiri.dex;

import android.content.Context;
import android.content.res.ColorStateList;
import android.graphics.drawable.GradientDrawable;
import android.os.SemSystemProperties;
import android.os.SystemClock;
import android.provider.Settings;
import android.util.AttributeSet;
import android.util.DisplayMetrics;
import android.view.Gravity;
import android.view.ViewGroup;
import android.widget.FrameLayout;
import android.widget.ImageView;
import android.widget.SeekBar;

/**
 * The Monitor brightness slider in the DeX panel, drawn like the volume slider under it. It shows
 * while sys.onigiri.monitor.level holds a level or "ready", and writes what services.jar's
 * MonitorBrightness reads.
 */
public final class MonitorBrightnessRow extends FrameLayout
        implements SeekBar.OnSeekBarChangeListener, Runnable {
    private static final String LEVEL = "onigiri_monitor_level";
    private static final String ADJUST = "onigiri_monitor_adjust";
    private static final long WRITE_MS = 150;
    private static final long POLL_MS = 1000;

    private final SeekBar mSlider;
    private int mPending = -1;
    private long mWritten = -POLL_MS;
    private boolean mTracking;

    public MonitorBrightnessRow(Context context, AttributeSet attrs) {
        super(context, attrs);
        GradientDrawable box = new GradientDrawable();
        box.setCornerRadius(px("qs_volume_slider_corner_radius"));
        // The tint of the volume slider's box, from the wallpaper.
        box.setColor(ua.a.a(context));
        box.setStroke(px("qs_tile_bg_stroke_width"), context.getColor(id("qs_tile_bg_stroke_color", "color")));
        setBackground(box);

        int height = px("qs_volume_seek_bar_height");
        FrameLayout track = new FrameLayout(context);
        addView(track, new LayoutParams(px("qs_volume_slider_Width"), height, Gravity.CENTER));

        mSlider = new SeekBar(context);
        mSlider.setMax(100);
        // A bar is at most 48 pixels thick unless told otherwise.
        mSlider.setMaxHeight(height);
        mSlider.setBackground(null);
        mSlider.setSplitTrack(false);
        mSlider.setPaddingRelative(0, 0, 0, 0);
        mSlider.setProgressDrawable(context.getDrawable(id("qs_volume_progress_drawable", "drawable")));
        mSlider.setThumb(context.getDrawable(id("qs_volume_thumb", "drawable")));
        mSlider.setThumbOffset(0);
        mSlider.setContentDescription(context.getString(id("onigiri_monitor_brightness", "string")));
        mSlider.setOnSeekBarChangeListener(this);
        track.addView(mSlider, new LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, height));

        ImageView sun = new ImageView(context);
        sun.setImageResource(id("onigiri_monitor_sun", "drawable"));
        sun.setImageTintList(ColorStateList.valueOf(context.getColor(id("volume_qs_icon_color", "color"))));
        int size = height * 4 / 7;
        LayoutParams start = new LayoutParams(size, size, Gravity.START | Gravity.CENTER_VERTICAL);
        start.setMarginStart((height - size) / 2);
        track.addView(sun, start);
    }

    @Override
    protected void onMeasure(int width, int height) {
        super.onMeasure(width,
                MeasureSpec.makeMeasureSpec(px("qs_volume_slider_height"), MeasureSpec.EXACTLY));
    }

    @Override
    protected void onAttachedToWindow() {
        super.onAttachedToWindow();
        ViewGroup.MarginLayoutParams params = (ViewGroup.MarginLayoutParams) getLayoutParams();
        params.bottomMargin = px("qs_panel_item_margin_bottom");
        setLayoutParams(params);
    }

    private int id(String name, String type) {
        return getResources().getIdentifier(name, type, getContext().getPackageName());
    }

    private int px(String dimen) {
        return getResources().getDimensionPixelSize(id(dimen, "dimen"));
    }

    @Override
    protected void onWindowVisibilityChanged(int visibility) {
        super.onWindowVisibilityChanged(visibility);
        removeCallbacks(this);
        if (visibility == VISIBLE) {
            run();
        }
    }

    @Override
    protected void onDetachedFromWindow() {
        removeCallbacks(this);
        super.onDetachedFromWindow();
    }

    /** Follows the level the monitor is set to, once a second. */
    @Override
    public void run() {
        String level = SemSystemProperties.get("sys.onigiri.monitor.level", "");
        boolean known = level.matches("\\d+");
        DisplayMetrics screen = getResources().getDisplayMetrics();
        // A low screen (1080p at 2x) only has room for the volume slider.
        boolean room = screen.heightPixels >= 600 * screen.density;
        setVisibility(room && (known || level.equals("ready")) ? VISIBLE : GONE);
        if (!mTracking && SystemClock.uptimeMillis() - mWritten > POLL_MS) {
            mSlider.setProgress(known ? Integer.parseInt(level)
                    : Settings.Global.getInt(getContext().getContentResolver(), LEVEL, 50));
        }
        removeCallbacks(this);
        postDelayed(this, POLL_MS);
    }

    @Override
    public void onProgressChanged(SeekBar slider, int level, boolean user) {
        if (!user) {
            return;
        }
        mPending = level;
        if (SystemClock.uptimeMillis() - mWritten >= WRITE_MS) {
            write();
        }
    }

    @Override
    public void onStartTrackingTouch(SeekBar slider) {
        mTracking = true;
    }

    @Override
    public void onStopTrackingTouch(SeekBar slider) {
        mTracking = false;
        write();
    }

    private void write() {
        if (mPending < 0) {
            return;
        }
        Settings.Global.putInt(getContext().getContentResolver(), LEVEL, mPending);
        // An unchanged level still counts: Auto learns it for the light of the moment.
        Settings.Global.putLong(getContext().getContentResolver(), ADJUST, System.currentTimeMillis());
        mPending = -1;
        mWritten = SystemClock.uptimeMillis();
    }
}
