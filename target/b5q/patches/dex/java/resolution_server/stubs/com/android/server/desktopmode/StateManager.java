package com.android.server.desktopmode;

public class StateManager implements IStateManager {
    public InternalState getState() { return null; }

    public static class InternalState {
        public DisplayInfo mConnectedDisplay;
    }
}
