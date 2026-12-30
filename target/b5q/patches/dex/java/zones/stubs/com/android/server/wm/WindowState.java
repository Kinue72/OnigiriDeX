package com.android.server.wm;

public class WindowState extends WindowContainer {
    public final Task getTask() { return null; }
    public DisplayContent getDisplayContent() { return null; }
    public final String getOwningPackage() { return null; }
    public final boolean isDrawn() { return false; }
    public final void sendAppVisibilityToClients() {}
}
