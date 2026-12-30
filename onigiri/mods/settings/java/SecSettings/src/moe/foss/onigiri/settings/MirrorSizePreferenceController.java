package moe.foss.onigiri.settings;

import android.content.Context;
import android.content.Intent;
import android.os.SemSystemProperties;
import androidx.preference.ListPreference;
import androidx.preference.Preference;
import androidx.preference.PreferenceScreen;
import com.android.settings.core.BasePreferenceController;
import com.samsung.android.settings.cube.ControlResult;
import com.samsung.android.settings.cube.ControlValue;
import com.samsung.android.settings.cube.Controllable;

/**
 * How big things are while a monitor mirrors the phone: persist.sys.onigiri.mirror_size, read by
 * onigiri-mirror.sh (medium when unset), which applies a change within a few seconds.
 */
public class MirrorSizePreferenceController extends BasePreferenceController
        implements Preference.OnPreferenceChangeListener {
    private static final String PROP = "persist.sys.onigiri.mirror_size";

    public MirrorSizePreferenceController(Context context, String key) {
        super(context, key);
    }

    @Override
    public int getAvailabilityStatus() {
        return AVAILABLE;
    }

    @Override
    public void displayPreference(PreferenceScreen screen) {
        super.displayPreference(screen);
        Preference preference = screen.findPreference(getPreferenceKey());
        preference.setOnPreferenceChangeListener(this);
        updateState(preference);
    }

    @Override
    public void updateState(Preference preference) {
        ListPreference list = (ListPreference) preference;
        list.setValue(SemSystemProperties.get(PROP, "medium"));
        list.setSummary(list.getEntry());
    }

    @Override
    public boolean onPreferenceChange(Preference preference, Object value) {
        SemSystemProperties.set(PROP, (String) value);
        updateState(preference);
        return true;
    }

    // Samsung leaves these abstract, and Settings' indexers call them on every controller.

    @Override
    public Intent getLaunchIntent() {
        return null;
    }

    @Override
    public String getStatusText() {
        return null;
    }

    @Override
    public ControlValue getValue() {
        return null;
    }

    @Override
    public boolean isControllable() {
        return false;
    }

    @Override
    public Controllable.ControllableType needUserInteraction(Object value) {
        return Controllable.ControllableType.NO_INTERACTION;
    }

    @Override
    public boolean runDefaultAction() {
        return false;
    }

    @Override
    public ControlResult setValue(ControlValue value) {
        return null;
    }

    @Override
    public int getSliceHighlightMenuRes() {
        return 0;
    }
}
