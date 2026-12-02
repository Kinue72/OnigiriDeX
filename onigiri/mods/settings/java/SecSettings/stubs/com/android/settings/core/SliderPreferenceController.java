package com.android.settings.core;
import androidx.preference.Preference;
import com.samsung.android.settings.cube.*;
public abstract class SliderPreferenceController extends BasePreferenceController
        implements Preference.OnPreferenceChangeListener {
    public SliderPreferenceController(android.content.Context c, String key) { super(c, key); }
    public abstract int getMax();
    public abstract int getMin();
    public abstract int getSliderPosition();
    public abstract boolean setSliderPosition(int position);
    public boolean onPreferenceChange(Preference p, Object v) { throw null; }
    public android.content.Intent getLaunchIntent() { throw null; }
    public String getStatusText() { throw null; }
    public ControlValue getValue() { throw null; }
    public boolean isControllable() { throw null; }
    public Controllable.ControllableType needUserInteraction(Object o) { throw null; }
    public boolean runDefaultAction() { throw null; }
    public ControlResult setValue(ControlValue v) { throw null; }
    public int getSliceHighlightMenuRes() { throw null; }
}
