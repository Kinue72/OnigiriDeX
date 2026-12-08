package android.content.res;

public final class Configuration {
    public int screenWidthDp;
    public int screenHeightDp;
    public int semDisplayDeviceType;

    public boolean isDexMode() {
        return false;
    }

    public boolean isNewDexMode() {
        return false;
    }

    public boolean isDesktopModeEnabled() {
        return false;
    }
}
