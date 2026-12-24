package com.caliph.fileserver;

public final class ServerStatus {
    public static final int STATE_IDLE = 0;
    public static final int STATE_STARTING = 1;
    public static final int STATE_RUNNING = 2;
    public static final int STATE_ERROR = 3;
    public static final int STATE_STOPPED = 4;

    public static volatile int state = STATE_IDLE;
    public static volatile int port = 8000;
    public static volatile String urls = "";
    public static volatile String error = "";

    private ServerStatus() {
    }
}
