package moe.foss.onigiri.dex;

import android.content.Context;
import android.os.Bundle;

import androidx.preference.CheckBoxPreference;

import com.android.launcher3.settings.ScreenResolutionPreferenceActivity;

import java.util.ArrayList;
import java.util.List;

/**
 * The DeX "Display resolution" screen, listing every size the connected monitor offers, largest
 * first and not grouped by aspect ratio, with its native size marked "(Recommended)". Samsung's
 * screen listed eight fixed 16:9, 16:10 and 21:9 sizes.
 *
 * system_server writes the sizes ("<width>x<height>", comma-separated, native first) to the DeX
 * setting onigiri_resolution_modes. The screen's XML holds ROWS radio rows; each shown row keeps
 * its size in its extras, which the Done button saves as resolution_user_setting.
 */
public final class ResolutionList {
    private static final int ROWS = 32;
    private static final String ROW = "onigiri_resolution_";
    private static final String SIZE = "onigiri_size";

    private ResolutionList() {}

    /** From onCreatePreferences: wires the rows to the screen's radio click handling. */
    public static void bind(ScreenResolutionPreferenceActivity.a fragment) {
        for (int i = 0; i < ROWS; i++) {
            CheckBoxPreference row = (CheckBoxPreference) fragment.W(ROW + i);
            row.g = fragment;
            fragment.C0.put(Integer.valueOf(i), row);
        }
    }

    /** From onResume: shows the connected monitor's sizes and checks the saved one. */
    public static void update(ScreenResolutionPreferenceActivity.a fragment) {
        Context context = fragment.x0;
        String max = setting(context, "resolution_max", "FHD");
        String user = setting(context, "resolution_user_setting", max);
        List<String> sizes = sizes(setting(context, "onigiri_resolution_modes", ""));
        String nativeSize = size(max);
        if (sizes.isEmpty() && nativeSize != null) {
            sizes.add(nativeSize);
        }
        String selected = size(user);
        if (!sizes.contains(selected)) {
            selected = sizes.isEmpty() ? null : sizes.get(0);
        }
        for (int i = 0; i < ROWS; i++) {
            CheckBoxPreference row = (CheckBoxPreference) fragment.C0.get(Integer.valueOf(i));
            if (i >= sizes.size()) {
                row.I(false);
                row.E(false);
                continue;
            }
            String size = sizes.get(i);
            if (row.p == null) {
                row.p = new Bundle();
            }
            row.p.putString(SIZE, size);
            row.D(label(size) + (i == 0 ? fragment.w0 : ""));
            row.I(size.equals(selected));
            row.E(true);
        }
        fragment.D0 = selected == null ? user : selected;
    }

    /** The size of a row, for the Done button; its key when it has none. */
    public static String value(CheckBoxPreference row) {
        String size = row.p == null ? null : row.p.getString(SIZE);
        return size != null ? size : row.m;
    }

    /** The summary of "Display resolution" in the DeX settings. */
    public static String summary(Context context, String max, String user) {
        String nativeSize = size(max);
        String selected = size(user);
        // As stock: DeX on PC and wireless DeX always use the native size.
        if (selected == null || c3.r.t(context) || s3.h.i(context) || !fits(selected, nativeSize)) {
            selected = nativeSize;
        }
        return selected != null ? label(selected) : max;
    }

    private static String setting(Context context, String key, String fallback) {
        Object value = s3.h.a(context, key, fallback).h;
        return value instanceof String ? (String) value : fallback;
    }

    private static List<String> sizes(String list) {
        List<String> sizes = new ArrayList<>();
        for (String item : list.split(",")) {
            String size = size(item.trim());
            if (size != null && !sizes.contains(size)) {
                sizes.add(size);
            }
        }
        return sizes;
    }

    /** "<width>x<height>" for a saved size, either so named or by a stock name (FHD, WQHD...). */
    private static String size(String value) {
        if (value == null || value.isEmpty()) {
            return null;
        }
        int x = value.indexOf('x');
        if (x > 0) {
            try {
                int width = Integer.parseInt(value.substring(0, x));
                int height = Integer.parseInt(value.substring(x + 1));
                return width > 0 && height > 0 ? width + "x" + height : null;
            } catch (NumberFormatException e) {
                return null;
            }
        }
        s3.k named = s3.k.a(value);
        // ADB is the shell's "every resolution" switch, not a size.
        return named == null || "ADB".equals(value) ? null : named.c + "x" + named.d;
    }

    private static boolean fits(String size, String max) {
        if (max == null) {
            return true;
        }
        int x = size.indexOf('x');
        int mx = max.indexOf('x');
        return Integer.parseInt(size.substring(0, x)) <= Integer.parseInt(max.substring(0, mx))
                && Integer.parseInt(size.substring(x + 1)) <= Integer.parseInt(max.substring(mx + 1));
    }

    private static String label(String size) {
        return size.replace("x", " x ");
    }
}
