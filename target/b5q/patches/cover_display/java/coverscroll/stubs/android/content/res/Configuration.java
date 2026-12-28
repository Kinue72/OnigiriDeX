package android.content.res;

public final class Configuration {
    public int screenWidthDp;
    public int screenHeightDp;
    public int semDisplayDeviceType;
    public int dexMode; // DEX_MODE_NONE 0, STANDALONE 1, DUAL 2, NEXT_GEN 3

    public boolean isDesktopModeEnabled() {
        return false;
    }
}
