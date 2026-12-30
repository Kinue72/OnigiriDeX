package com.android.server.wm;

import android.graphics.Rect;
import java.util.function.Consumer;

public final class TaskDisplayArea {
    public void forAllLeafTasks(Consumer callback, boolean topToBottom) {}
    public int getWindowingMode() { return 0; }
    public DisplayContent getDisplayContent() { return null; }
}
