package com.android.settings.core;
import com.samsung.android.settings.cube.*;
public abstract class BasePreferenceController extends com.android.settingslib.core.AbstractPreferenceController {
    public static final int AVAILABLE = 0;
    public BasePreferenceController(android.content.Context c, String key) { super(c); }
    public abstract int getAvailabilityStatus();
    public String getPreferenceKey() { throw null; }
    public void updateState(androidx.preference.Preference p) { }
    public abstract android.content.Intent getLaunchIntent();
    public abstract String getStatusText();
    public abstract ControlValue getValue();
    public abstract boolean isControllable();
    public abstract Controllable.ControllableType needUserInteraction(Object o);
    public abstract boolean runDefaultAction();
    public abstract ControlResult setValue(ControlValue v);
    public abstract int getSliceHighlightMenuRes();
}
