package com.android.settings.widget;
public class SeekBarPreference extends androidx.preference.Preference {
    public boolean mContinuousUpdates;
    public android.widget.SeekBar.OnSeekBarChangeListener mOnSeekBarChangeListener;
    public SeekBarPreference() { super(null, null); }
}
