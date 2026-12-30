package moe.foss.onigiri;

/**
 * What the light sensor's readings mean for the monitor (MonitorBrightness's Auto). Plain Java: the
 * host runs its test (scripts/tests/test_monitor_light.py).
 *
 * <p>In a car the light jumps all the time: street lights, trees, bridges. The monitor keeps the
 * level it has until the light has clearly changed and stays changed, then moves once.
 */
final class MonitorLight {
    private static final double FAST_MS = 1000, SLOW_MS = 10000;
    /** A reading counts for no more than this, however long the sensor was quiet before it. */
    private static final double MAX_TICK_MS = 500;
    private static final double BRIGHTER = Math.log(1.8), DARKER = Math.log(2.5);
    private static final long BRIGHTER_MS = 3000, DARKER_MS = 8000;
    /** Added to each reading, so that a lux or two in the dark is no change. */
    private static final double DARK = 8;
    /** How many of the curve's points away a learned level still counts. */
    private static final double REACH = 3;

    private double mRaw, mFast, mSlow;
    private long mTime = -1, mBrighter = -1, mDarker = -1;

    /** Takes a reading and returns the light to set the monitor for: {@code held}, or a new one. */
    double update(long now, double lux, double held) {
        mRaw = Math.log(Math.max(0, lux) + DARK);
        if (mTime < 0) {
            mFast = mSlow = mRaw;
        } else {
            double ms = Math.min(now - mTime, MAX_TICK_MS);
            mFast += (mRaw - mFast) * (1 - Math.exp(-ms / FAST_MS));
            mSlow += (mRaw - mSlow) * (1 - Math.exp(-ms / SLOW_MS));
        }
        mTime = now;
        if (held < 0) {
            return lux();
        }
        double level = Math.log(held + DARK);
        mBrighter = since(mBrighter, now, Math.min(mFast, mSlow) > level + BRIGHTER);
        mDarker = since(mDarker, now, Math.max(mFast, mSlow) < level - DARKER);
        if (mBrighter >= 0 && now - mBrighter >= BRIGHTER_MS
                || mDarker >= 0 && now - mDarker >= DARKER_MS) {
            mBrighter = mDarker = -1;
            return lux();
        }
        return held;
    }

    private static long since(long start, long now, boolean changed) {
        return !changed ? -1 : start < 0 ? now : start;
    }

    /** The light of the moment, without its flicker. */
    double lux() {
        return Math.max(0, Math.exp(mFast) - DARK);
    }

    /** Whether nothing changes until the next reading. */
    boolean settled() {
        return mBrighter < 0 && mDarker < 0
                && Math.abs(mRaw - mFast) < 0.02 && Math.abs(mRaw - mSlow) < 0.02;
    }

    /** The level at {@code position} (0 to 1) of a curve of evenly spread points. */
    static double at(int[] curve, double position) {
        double[] points = new double[curve.length];
        for (int i = 0; i < curve.length; i++) {
            points[i] = curve[i];
        }
        return at(points, position * (curve.length - 1));
    }

    private static double at(double[] points, double p) {
        int i = (int) Math.min(points.length - 2, Math.floor(p));
        return points[i] + (points[i + 1] - points[i]) * (p - i);
    }

    /**
     * Makes the curve give {@code level} at {@code position}. The points around it follow, less the
     * further they are, so one move of the slider never leaves a cliff beside it.
     */
    static int[] learn(int[] curve, double position, int level) {
        double p = position * (curve.length - 1);
        double[] points = new double[curve.length], weights = new double[curve.length];
        for (int i = 0; i < curve.length; i++) {
            points[i] = curve[i];
            weights[i] = Math.max(0, 1 - Math.abs(i - p) / REACH);
        }
        // The points around the slider's: one, when it is right at that point.
        int below = (int) Math.floor(p), above = (int) Math.ceil(p);
        // Points that reach 0 or 100 stop there: further rounds let the others make up for them.
        for (int round = 0; round < 50; round++) {
            double shift = (level - at(points, p)) / at(weights, p);
            for (int i = 0; i < points.length; i++) {
                points[i] = Math.max(0, Math.min(100, points[i] + shift * weights[i]));
            }
            if (points[below] > points[above]) {
                points[below] = points[above] = at(points, p);
            }
        }
        for (int i = above + 1; i < points.length; i++) {
            points[i] = Math.max(points[i], points[i - 1]);
        }
        for (int i = below - 1; i >= 0; i--) {
            points[i] = Math.min(points[i], points[i + 1]);
        }
        int[] learned = new int[points.length];
        for (int i = 0; i < points.length; i++) {
            learned[i] = (int) Math.round(points[i]);
        }
        return learned;
    }
}
