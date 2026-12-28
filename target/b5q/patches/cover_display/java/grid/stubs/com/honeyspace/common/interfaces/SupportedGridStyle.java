package com.honeyspace.common.interfaces;
public interface SupportedGridStyle {
    boolean isCoverGridState();
    String formatGridName(android.content.Context c, String grid, String sep, boolean spaced);
}
