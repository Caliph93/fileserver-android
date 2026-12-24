package com.caliph.fileserver;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.app.Service;
import android.content.Context;
import android.content.Intent;
import android.os.Build;
import android.os.IBinder;
import android.os.Looper;
import android.os.Handler;

import androidx.annotation.NonNull;
import androidx.annotation.Nullable;
import androidx.core.app.NotificationCompat;

import com.chaquo.python.PyObject;
import com.chaquo.python.Python;
import com.chaquo.python.android.AndroidPlatform;

import org.json.JSONArray;
import org.json.JSONObject;

import java.util.ArrayList;
import java.util.List;

public class FileServerService extends Service {
    public static final String ACTION_START = "com.caliph.fileserver.action.START";
    public static final String ACTION_STOP = "com.caliph.fileserver.action.STOP";
    public static final String ACTION_STATE = "com.caliph.fileserver.action.STATE";

    private static final String CHANNEL_ID = "file_server";
    private static final int NOTIFICATION_ID = 1001;
    private static final String STORAGE_ROOT = "/storage/emulated/0";

    private final Handler mainHandler = new Handler(Looper.getMainLooper());
    private volatile boolean workerRunning = false;
    private volatile boolean stopping = false;

    @Override
    public void onCreate() {
        super.onCreate();
        createNotificationChannel();
        startForeground(
                NOTIFICATION_ID,
                buildNotification(
                        getString(R.string.notif_starting_title),
                        getString(R.string.notif_starting_text),
                        null,
                        true
                )
        );
    }

    @Override
    public int onStartCommand(Intent intent, int flags, int startId) {
        String action = intent != null ? intent.getAction() : null;

        if (ACTION_STOP.equals(action)) {
            stopServer();
            return START_NOT_STICKY;
        }

        stopping = false;

        if (workerRunning || ServerStatus.state == ServerStatus.STATE_RUNNING) {
            return START_STICKY;
        }

        workerRunning = true;
        ServerStatus.state = ServerStatus.STATE_STARTING;
        ServerStatus.error = "";
        broadcastState();

        new Thread(this::startPythonServer, "fileserver-start").start();
        return START_STICKY;
    }

    private void startPythonServer() {
        try {
            if (stopping) {
                return;
            }

            if (!Python.isStarted()) {
                Python.start(new AndroidPlatform(getApplicationContext()));
            }

            if (stopping) {
                return;
            }

            PyObject bridge = Python.getInstance().getModule("android_bridge");
            PyObject result = bridge.callAttr("start_server", STORAGE_ROOT);
            JSONObject json = new JSONObject(result.toString());

            if (stopping) {
                try {
                    bridge.callAttr("stop_server");
                } catch (Throwable ignored) {
                }
                return;
            }

            if (!json.optBoolean("ok", false)) {
                throw new RuntimeException(json.optString("error", "Unable to start server"));
            }

            int port = json.optInt("port", 8000);
            List<String> urls = readUrls(json.optJSONArray("urls"));
            String displayUrls = joinUrls(urls);

            ServerStatus.port = port;
            ServerStatus.urls = displayUrls;
            ServerStatus.error = "";
            ServerStatus.state = ServerStatus.STATE_RUNNING;

            broadcastState();
            String summary = urls.isEmpty() ? "http://127.0.0.1:" + port + "/" : displayUrls;
            updateNotification(
                    buildNotification(
                            getString(R.string.notif_running_title),
                            urls.isEmpty() ? summary : urls.get(0),
                            summary,
                            false
                    )
            );
        } catch (Throwable error) {
            if (stopping) {
                return;
            }
            String message = error.getMessage();
            if (message == null || message.trim().isEmpty()) {
                message = error.toString();
            }
            ServerStatus.error = message;
            ServerStatus.state = ServerStatus.STATE_ERROR;
            broadcastState();
            mainHandler.post(() -> {
                stopForeground(STOP_FOREGROUND_REMOVE);
                stopSelf();
            });
        } finally {
            workerRunning = false;
        }
    }

    @Override
    public void onTimeout(int startId, int fgsType) {
        stopServer();
    }

    private void stopServer() {
        stopping = true;
        new Thread(() -> {
            try {
                if (Python.isStarted()) {
                    Python.getInstance().getModule("android_bridge").callAttr("stop_server");
                }
            } catch (Throwable ignored) {
            }
            mainHandler.post(() -> {
                ServerStatus.state = ServerStatus.STATE_STOPPED;
                ServerStatus.error = "";
                broadcastState();
                stopForeground(STOP_FOREGROUND_REMOVE);
                stopSelf();
            });
        }, "fileserver-stop").start();
    }

    private List<String> readUrls(JSONArray array) {
        List<String> urls = new ArrayList<>();
        if (array == null) {
            return urls;
        }
        for (int i = 0; i < array.length(); i++) {
            String url = array.optString(i, "");
            if (!url.isEmpty()) {
                urls.add(url);
            }
        }
        return urls;
    }

    private String joinUrls(List<String> urls) {
        StringBuilder builder = new StringBuilder();
        for (String url : urls) {
            if (builder.length() > 0) {
                builder.append("\n");
            }
            builder.append(url);
        }
        return builder.toString();
    }

    private void broadcastState() {
        Intent intent = new Intent(ACTION_STATE);
        intent.setPackage(getPackageName());
        sendBroadcast(intent);
    }

    private void createNotificationChannel() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            NotificationChannel channel = new NotificationChannel(
                    CHANNEL_ID,
                    getString(R.string.notif_channel_name),
                    NotificationManager.IMPORTANCE_LOW
            );
            channel.setDescription(getString(R.string.notif_channel_desc));
            channel.setShowBadge(false);
            NotificationManager manager = getSystemService(NotificationManager.class);
            if (manager != null) {
                manager.createNotificationChannel(channel);
            }
        }
    }

    private Notification buildNotification(String title, String text, String bigText, boolean starting) {
        Intent openIntent = new Intent(this, MainActivity.class);
        openIntent.addFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP | Intent.FLAG_ACTIVITY_CLEAR_TOP);
        PendingIntent openPendingIntent = PendingIntent.getActivity(
                this,
                1,
                openIntent,
                PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_IMMUTABLE
        );

        NotificationCompat.Builder builder = new NotificationCompat.Builder(this, CHANNEL_ID)
                .setSmallIcon(R.drawable.ic_notification)
                .setContentTitle(title)
                .setContentText(text)
                .setOngoing(true)
                .setOnlyAlertOnce(true)
                .setShowWhen(false)
                .setPriority(NotificationCompat.PRIORITY_LOW)
                .setCategory(NotificationCompat.CATEGORY_SERVICE)
                .setContentIntent(openPendingIntent);

        if (bigText != null && !bigText.isEmpty()) {
            builder.setStyle(new NotificationCompat.BigTextStyle().bigText(bigText));
        }

        if (!starting) {
            Intent stopIntent = new Intent(this, FileServerService.class).setAction(ACTION_STOP);
            PendingIntent stopPendingIntent = PendingIntent.getService(
                    this,
                    2,
                    stopIntent,
                    PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_IMMUTABLE
            );
            builder.addAction(R.drawable.ic_notification, getString(R.string.notif_open), openPendingIntent);
            builder.addAction(R.drawable.ic_notification, getString(R.string.notif_stop), stopPendingIntent);
        }

        return builder.build();
    }

    private void updateNotification(Notification notification) {
        NotificationManager manager = (NotificationManager) getSystemService(Context.NOTIFICATION_SERVICE);
        if (manager != null) {
            manager.notify(NOTIFICATION_ID, notification);
        }
    }

    @Nullable
    @Override
    public IBinder onBind(@NonNull Intent intent) {
        return null;
    }
}
