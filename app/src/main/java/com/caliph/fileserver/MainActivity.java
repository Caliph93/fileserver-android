package com.caliph.fileserver;

import android.Manifest;
import android.app.Activity;
import android.app.DownloadManager;
import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;
import android.content.IntentFilter;
import android.content.SharedPreferences;
import android.content.pm.PackageManager;
import android.content.res.Configuration;
import android.graphics.Color;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.os.Environment;
import android.provider.Settings;
import android.util.TypedValue;
import android.view.View;
import android.webkit.CookieManager;
import android.webkit.JavascriptInterface;
import android.webkit.PermissionRequest;
import android.webkit.URLUtil;
import android.webkit.ValueCallback;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceError;
import android.webkit.WebResourceRequest;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.ImageView;
import android.widget.ProgressBar;
import android.widget.TextView;
import android.widget.Toast;

import androidx.activity.OnBackPressedCallback;
import androidx.activity.result.ActivityResultLauncher;
import androidx.activity.result.contract.ActivityResultContracts;
import androidx.annotation.NonNull;
import androidx.appcompat.app.AppCompatActivity;
import androidx.core.content.ContextCompat;
import androidx.core.graphics.Insets;
import androidx.core.view.ViewCompat;
import androidx.core.view.WindowCompat;
import androidx.core.view.WindowInsetsCompat;
import androidx.core.view.WindowInsetsControllerCompat;
import androidx.lifecycle.Lifecycle;

import com.google.android.material.button.MaterialButton;

import java.io.File;
import java.util.List;

public class MainActivity extends AppCompatActivity {
    private static final String PREFS = "ui_prefs";
    private static final String KEY_ASKED_NOTIFICATION = "asked_notification";

    private static final String PAGE_ENHANCE_JS = """
            (function () {
                var style = document.getElementById('fsEnhanceStyle');
                if (!style) {
                    style = document.createElement('style');
                    style.id = 'fsEnhanceStyle';
                    style.textContent = `
                        .fs-server-row { display: flex; align-items: stretch; gap: 8px; margin: 0 0 8px 0; }
                        .fs-server-row .serverinfo { flex: 1 1 auto; min-width: 0; margin: 0; }
                        .fs-exit-btn { flex: 0 0 42px; width: 42px; min-width: 42px; height: auto; padding: 0; margin: 0; box-sizing: border-box; display: flex; align-items: center; justify-content: center; border-radius: 8px; color: var(--danger); }
                        .fs-exit-btn:hover { color: var(--danger); background: rgba(255, 77, 77, 0.12); border-color: var(--danger); }
                        .fs-exit-btn svg { width: 18px; height: 18px; display: block; }
                        #list-root .name a.fs-back-btn { display: inline-flex; align-items: center; gap: 8px; height: 32px; padding: 0 13px 0 10px; border: 1px solid var(--border); border-radius: 8px; background: var(--btn-bg); color: var(--text); font-weight: 600; font-size: 0.9em; line-height: 1; text-decoration: none; overflow: visible; text-overflow: clip; transition: background .12s ease, border-color .12s ease, color .12s ease; }
                        #list-root .name a.fs-back-btn:hover { background: var(--btn-hover); border-color: var(--link); color: var(--link); text-decoration: none; }
                        #list-root .name a.fs-back-btn svg { width: 18px; height: 18px; color: var(--link); flex: 0 0 auto; display: block; }
                    `;
                    document.head.appendChild(style);
                }

                var box = document.querySelector('.serverinfo');
                if (box && !box.closest('.fs-server-row') && window.FileServerApp) {
                    var row = document.createElement('div');
                    row.className = 'fs-server-row';
                    box.parentNode.insertBefore(row, box);
                    row.appendChild(box);
                    var btn = document.createElement('button');
                    btn.id = 'exitServerBtn';
                    btn.type = 'button';
                    btn.className = 'btn small icon-btn fs-exit-btn';
                    btn.title = 'Exit';
                    btn.setAttribute('aria-label', 'Exit');
                    btn.innerHTML = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M10 4H6a2 2 0 0 0-2 2v12a2 2 0 0 0 2 2h4"/><path d="M14 8l4 4-4 4"/><path d="M18 12H9"/></svg>';
                    btn.addEventListener('click', function () {
                        if (window.FileServerApp) window.FileServerApp.exitApp();
                    });
                    row.appendChild(btn);
                }

                var heading = document.querySelector('#list-root .header h2');
                if (heading && document.body) {
                    var rel = document.body.getAttribute('data-rel') || '';
                    while (rel.charAt(0) === '/') rel = rel.slice(1);
                    heading.textContent = '📂 ' + (rel || '/');
                }

                var back = null;
                var links = document.querySelectorAll('#list-root ul > li.dir a');
                for (var i = 0; i < links.length; i++) {
                    if (links[i].textContent.indexOf('⬅️') !== -1) {
                        back = links[i];
                        break;
                    }
                }
                if (back && !back.classList.contains('fs-back-btn')) {
                    back.classList.add('fs-back-btn');
                    back.title = 'Back to parent folder';
                    back.setAttribute('aria-label', 'Back to parent folder');
                    back.innerHTML = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M19 12H5"/><path d="M11 18l-6-6 6-6"/></svg><span>Back</span>';
                }
            })();
            """;

    private WebView webView;
    private View overlay;
    private ImageView overlayIcon;
    private ProgressBar overlayProgress;
    private ProgressBar pageProgress;
    private TextView overlayTitle;
    private TextView overlayMessage;
    private MaterialButton overlayPrimary;
    private MaterialButton overlaySecondary;

    private ValueCallback<Uri[]> filePathCallback;
    private ActivityResultLauncher<String[]> fileChooserLauncher;
    private ActivityResultLauncher<String[]> storagePermissionLauncher;
    private ActivityResultLauncher<String> notificationPermissionLauncher;

    private String loadedUrl = null;
    private boolean receiverRegistered = false;

    private final BroadcastReceiver stateReceiver = new BroadcastReceiver() {
        @Override
        public void onReceive(Context context, Intent intent) {
            applyState(ServerStatus.state);
        }
    };

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        WindowCompat.setDecorFitsSystemWindows(getWindow(), false);
        setContentView(R.layout.activity_main);

        View root = findViewById(R.id.root);
        ViewCompat.setOnApplyWindowInsetsListener(root, (view, insets) -> {
            Insets bars = insets.getInsets(
                    WindowInsetsCompat.Type.systemBars()
                            | WindowInsetsCompat.Type.displayCutout()
            );
            view.setPadding(bars.left, bars.top, bars.right, bars.bottom);
            return insets;
        });
        updateSystemBarAppearance();

        webView = findViewById(R.id.webView);
        overlay = findViewById(R.id.overlay);
        overlayIcon = findViewById(R.id.overlayIcon);
        overlayProgress = findViewById(R.id.overlayProgress);
        pageProgress = findViewById(R.id.pageProgress);
        overlayTitle = findViewById(R.id.overlayTitle);
        overlayMessage = findViewById(R.id.overlayMessage);
        overlayPrimary = findViewById(R.id.overlayPrimary);
        overlaySecondary = findViewById(R.id.overlaySecondary);

        setupLaunchers();
        setupWebView();
        setupBackNavigation();

        IntentFilter filter = new IntentFilter(FileServerService.ACTION_STATE);
        ContextCompat.registerReceiver(
                this,
                stateReceiver,
                filter,
                ContextCompat.RECEIVER_NOT_EXPORTED
        );
        receiverRegistered = true;
    }

    private void setupLaunchers() {
        fileChooserLauncher = registerForActivityResult(
                new ActivityResultContracts.OpenMultipleDocuments(),
                uris -> deliverFileChooserResult(uris)
        );

        storagePermissionLauncher = registerForActivityResult(
                new ActivityResultContracts.RequestMultiplePermissions(),
                result -> {
                    if (hasStoragePermission()) {
                        startServerIfNeeded();
                    } else {
                        showPermissionOverlay();
                    }
                }
        );

        notificationPermissionLauncher = registerForActivityResult(
                new ActivityResultContracts.RequestPermission(),
                granted -> {
                    if (hasStoragePermission()) {
                        startServerIfNeeded();
                    }
                }
        );
    }

    private void deliverFileChooserResult(List<Uri> uris) {
        if (filePathCallback != null) {
            if (uris == null || uris.isEmpty()) {
                filePathCallback.onReceiveValue(null);
            } else {
                filePathCallback.onReceiveValue(uris.toArray(new Uri[0]));
            }
            filePathCallback = null;
        }
    }

    private void setupWebView() {
        WebSettings settings = webView.getSettings();
        settings.setJavaScriptEnabled(true);
        settings.setDomStorageEnabled(true);
        settings.setDatabaseEnabled(true);
        settings.setAllowFileAccess(false);
        settings.setAllowContentAccess(true);
        settings.setLoadsImagesAutomatically(true);
        settings.setMediaPlaybackRequiresUserGesture(false);
        settings.setMixedContentMode(WebSettings.MIXED_CONTENT_NEVER_ALLOW);

        TypedValue tv = new TypedValue();
        if (getTheme().resolveAttribute(
                com.google.android.material.R.attr.colorSurface,
                tv,
                true
        )) {
            webView.setBackgroundColor(tv.data);
        }

        CookieManager cookieManager = CookieManager.getInstance();
        cookieManager.setAcceptCookie(true);
        cookieManager.setAcceptThirdPartyCookies(webView, false);

        webView.addJavascriptInterface(new AppBridge(), "FileServerApp");
        webView.setWebViewClient(new WebViewClient() {
            @Override
            public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest request) {
                Uri uri = request.getUrl();
                String scheme = uri.getScheme();
                if ("http".equalsIgnoreCase(scheme) || "https".equalsIgnoreCase(scheme)) {
                    return false;
                }
                try {
                    startActivity(new Intent(Intent.ACTION_VIEW, uri));
                } catch (Exception ignored) {
                }
                return true;
            }

            @Override
            public void onPageFinished(WebView view, String url) {
                pageProgress.setVisibility(View.GONE);
                view.evaluateJavascript(PAGE_ENHANCE_JS, null);
            }

            @Override
            public void onReceivedError(
                    WebView view,
                    WebResourceRequest request,
                    WebResourceError error
            ) {
                if (request.isForMainFrame()) {
                    String description = error.getDescription() != null
                            ? error.getDescription().toString()
                            : getString(R.string.error_unknown);
                    showPageError(description);
                }
            }
        });

        webView.setWebChromeClient(new WebChromeClient() {
            @Override
            public void onProgressChanged(WebView view, int newProgress) {
                if (newProgress >= 100) {
                    pageProgress.setVisibility(View.GONE);
                } else {
                    pageProgress.setVisibility(View.VISIBLE);
                    pageProgress.setProgress(newProgress);
                }
            }

            @Override
            public boolean onShowFileChooser(
                    WebView view,
                    ValueCallback<Uri[]> callback,
                    FileChooserParams params
            ) {
                if (filePathCallback != null) {
                    filePathCallback.onReceiveValue(null);
                    filePathCallback = null;
                }
                filePathCallback = callback;
                try {
                    fileChooserLauncher.launch(new String[]{"*/*"});
                    return true;
                } catch (Exception error) {
                    filePathCallback = null;
                    callback.onReceiveValue(null);
                    return false;
                }
            }

            @Override
            public void onPermissionRequest(PermissionRequest request) {
                request.deny();
            }
        });

        webView.setDownloadListener(this::handleDownload);
    }

    private void handleDownload(
            String url,
            String userAgent,
            String contentDisposition,
            String mimetype,
            long contentLength
    ) {
        try {
            if (!url.startsWith("http://") && !url.startsWith("https://")) {
                throw new IllegalArgumentException("Unsupported URL");
            }

            String fileName = URLUtil.guessFileName(url, contentDisposition, mimetype);
            if (fileName == null || fileName.trim().isEmpty()) {
                fileName = "download";
            }
            fileName = uniqueDownloadName(fileName);

            DownloadManager.Request request = new DownloadManager.Request(Uri.parse(url));
            request.setMimeType(mimetype);
            request.addRequestHeader("User-Agent", userAgent);
            String cookie = CookieManager.getInstance().getCookie(url);
            if (cookie != null && !cookie.isEmpty()) {
                request.addRequestHeader("Cookie", cookie);
            }
            request.setTitle(fileName);
            request.setDescription(getString(R.string.download_description));
            request.setNotificationVisibility(
                    DownloadManager.Request.VISIBILITY_VISIBLE_NOTIFY_COMPLETED
            );
            request.setDestinationInExternalPublicDir(Environment.DIRECTORY_DOWNLOADS, fileName);

            DownloadManager manager = (DownloadManager) getSystemService(DOWNLOAD_SERVICE);
            if (manager == null) {
                throw new IllegalStateException("Download manager unavailable");
            }
            manager.enqueue(request);
            Toast.makeText(this, R.string.toast_download_started, Toast.LENGTH_SHORT).show();
        } catch (Exception error) {
            Toast.makeText(this, R.string.toast_download_failed, Toast.LENGTH_LONG).show();
        }
    }

    private String uniqueDownloadName(String name) {
        try {
            File dir = Environment.getExternalStoragePublicDirectory(Environment.DIRECTORY_DOWNLOADS);
            File target = new File(dir, name);
            if (!target.exists()) {
                return name;
            }

            int dot = name.lastIndexOf('.');
            String base = dot > 0 ? name.substring(0, dot) : name;
            String ext = dot > 0 ? name.substring(dot) : "";
            for (int i = 1; i < 10000; i++) {
                String candidate = base + " (" + i + ")" + ext;
                if (!new File(dir, candidate).exists()) {
                    return candidate;
                }
            }
        } catch (Exception ignored) {
        }
        return name;
    }

    private void setupBackNavigation() {
        getOnBackPressedDispatcher().addCallback(this, new OnBackPressedCallback(true) {
            @Override
            public void handleOnBackPressed() {
                if (ServerStatus.state == ServerStatus.STATE_RUNNING
                        && webView.getVisibility() == View.VISIBLE) {
                    if (webView.canGoBack()) {
                        webView.goBack();
                    } else {
                        moveTaskToBack(true);
                    }
                    return;
                }
                finish();
            }
        });
    }

    @Override
    protected void onResume() {
        super.onResume();
        updateSystemBarAppearance();

        if (!hasStoragePermission()) {
            showPermissionOverlay();
            return;
        }

        if (ServerStatus.state == ServerStatus.STATE_IDLE) {
            showStartingOverlay();
            if (!requestNotificationPermissionIfNeeded()) {
                startServerIfNeeded();
            }
        } else {
            applyState(ServerStatus.state);
        }
    }

    @Override
    protected void onPause() {
        super.onPause();
        CookieManager.getInstance().flush();
    }

    @Override
    protected void onDestroy() {
        if (receiverRegistered) {
            unregisterReceiver(stateReceiver);
            receiverRegistered = false;
        }
        if (filePathCallback != null) {
            filePathCallback.onReceiveValue(null);
            filePathCallback = null;
        }
        if (webView != null) {
            webView.destroy();
        }
        super.onDestroy();
    }

    @Override
    public void onConfigurationChanged(@NonNull Configuration newConfig) {
        super.onConfigurationChanged(newConfig);
        updateSystemBarAppearance();
    }

    private void updateSystemBarAppearance() {
        boolean night = (getResources().getConfiguration().uiMode
                & Configuration.UI_MODE_NIGHT_MASK) == Configuration.UI_MODE_NIGHT_YES;
        WindowInsetsControllerCompat controller = WindowCompat.getInsetsController(
                getWindow(),
                getWindow().getDecorView()
        );
        controller.setAppearanceLightStatusBars(!night);
        controller.setAppearanceLightNavigationBars(!night);
    }

    private boolean hasStoragePermission() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
            return Environment.isExternalStorageManager();
        }
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.M) {
            return ContextCompat.checkSelfPermission(
                    this,
                    Manifest.permission.WRITE_EXTERNAL_STORAGE
            ) == PackageManager.PERMISSION_GRANTED;
        }
        return true;
    }

    private void requestStoragePermission() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
            try {
                Intent intent = new Intent(
                        Settings.ACTION_MANAGE_APP_ALL_FILES_ACCESS_PERMISSION,
                        Uri.parse("package:" + getPackageName())
                );
                startActivity(intent);
            } catch (Exception error) {
                try {
                    startActivity(new Intent(Settings.ACTION_MANAGE_ALL_FILES_ACCESS_PERMISSION));
                } catch (Exception ignored) {
                    Toast.makeText(this, R.string.toast_storage_settings_failed, Toast.LENGTH_LONG).show();
                }
            }
            return;
        }

        storagePermissionLauncher.launch(new String[]{
                Manifest.permission.READ_EXTERNAL_STORAGE,
                Manifest.permission.WRITE_EXTERNAL_STORAGE
        });
    }

    private void startServerIfNeeded() {
        if (ServerStatus.state == ServerStatus.STATE_RUNNING
                || ServerStatus.state == ServerStatus.STATE_STARTING) {
            applyState(ServerStatus.state);
            return;
        }

        ServerStatus.state = ServerStatus.STATE_STARTING;
        ServerStatus.error = "";
        showStartingOverlay();

        Intent serviceIntent = new Intent(this, FileServerService.class)
                .setAction(FileServerService.ACTION_START);
        ContextCompat.startForegroundService(this, serviceIntent);
    }

    private void applyState(int state) {
        if (!hasStoragePermission()) {
            showPermissionOverlay();
            return;
        }

        switch (state) {
            case ServerStatus.STATE_STARTING:
                showStartingOverlay();
                break;
            case ServerStatus.STATE_RUNNING:
                showRunningUi();
                break;
            case ServerStatus.STATE_ERROR:
                showErrorOverlay(ServerStatus.error);
                break;
            case ServerStatus.STATE_STOPPED:
                showStoppedOverlay();
                break;
            default:
                startServerIfNeeded();
                break;
        }
    }

    private void showRunningUi() {
        boolean wasHidden = webView.getVisibility() != View.VISIBLE;
        overlay.setVisibility(View.GONE);
        webView.setVisibility(View.VISIBLE);

        String url = "http://127.0.0.1:" + ServerStatus.port + "/";
        if (wasHidden || !url.equals(loadedUrl)) {
            loadedUrl = url;
            pageProgress.setProgress(0);
            webView.loadUrl(url);
        }
    }

    private void showStartingOverlay() {
        setOverlay(
                false,
                true,
                getString(R.string.overlay_starting_title),
                getString(R.string.overlay_starting_message),
                null,
                null,
                null,
                null
        );
    }

    private void showPermissionOverlay() {
        setOverlay(
                true,
                false,
                getString(R.string.overlay_permission_title),
                getString(R.string.overlay_permission_message),
                getString(R.string.action_grant),
                this::requestStoragePermission,
                getString(R.string.action_close),
                this::finish
        );
    }

    private void showErrorOverlay(String error) {
        String message = getString(
                R.string.overlay_error_message,
                error == null || error.trim().isEmpty()
                        ? getString(R.string.error_unknown)
                        : error
        );
        setOverlay(
                true,
                false,
                getString(R.string.overlay_error_title),
                message,
                getString(R.string.action_retry),
                this::retryFromError,
                getString(R.string.action_close),
                this::finish
        );
    }

    private void showPageError(String description) {
        setOverlay(
                true,
                false,
                getString(R.string.overlay_page_error_title),
                getString(R.string.overlay_error_message, description),
                getString(R.string.action_retry),
                this::retryFromError,
                getString(R.string.action_close),
                this::finish
        );
    }

    private void showStoppedOverlay() {
        setOverlay(
                true,
                false,
                getString(R.string.overlay_stopped_title),
                getString(R.string.overlay_stopped_message),
                getString(R.string.action_start),
                this::startServerIfNeeded,
                getString(R.string.action_close),
                this::finish
        );
    }

    private void setOverlay(
            boolean showIcon,
            boolean showProgress,
            String title,
            String message,
            String primaryText,
            Runnable primaryAction,
            String secondaryText,
            Runnable secondaryAction
    ) {
        webView.setVisibility(View.INVISIBLE);
        pageProgress.setVisibility(View.GONE);
        overlay.setVisibility(View.VISIBLE);

        overlayIcon.setVisibility(showIcon ? View.VISIBLE : View.GONE);
        overlayProgress.setVisibility(showProgress ? View.VISIBLE : View.GONE);
        overlayTitle.setText(title);
        overlayMessage.setText(message);

        if (primaryText == null || primaryAction == null) {
            overlayPrimary.setVisibility(View.GONE);
            overlayPrimary.setOnClickListener(null);
        } else {
            overlayPrimary.setVisibility(View.VISIBLE);
            overlayPrimary.setText(primaryText);
            overlayPrimary.setOnClickListener(view -> primaryAction.run());
        }

        if (secondaryText == null || secondaryAction == null) {
            overlaySecondary.setVisibility(View.GONE);
            overlaySecondary.setOnClickListener(null);
        } else {
            overlaySecondary.setVisibility(View.VISIBLE);
            overlaySecondary.setText(secondaryText);
            overlaySecondary.setOnClickListener(view -> secondaryAction.run());
        }
    }

    private void retryFromError() {
        if (ServerStatus.state == ServerStatus.STATE_RUNNING) {
            String url = "http://127.0.0.1:" + ServerStatus.port + "/";
            overlay.setVisibility(View.GONE);
            webView.setVisibility(View.VISIBLE);
            loadedUrl = url;
            pageProgress.setProgress(0);
            webView.loadUrl(url);
        } else {
            startServerIfNeeded();
        }
    }

    private final class AppBridge {
        @JavascriptInterface
        public void exitApp() {
            runOnUiThread(MainActivity.this::exitAndStopServer);
        }
    }

    private void exitAndStopServer() {
        try {
            Intent stopIntent = new Intent(this, FileServerService.class)
                    .setAction(FileServerService.ACTION_STOP);
            startService(stopIntent);
        } catch (Exception ignored) {
        }
        finishAndRemoveTask();
    }

    private boolean requestNotificationPermissionIfNeeded() {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.TIRAMISU) {
            return false;
        }
        if (ContextCompat.checkSelfPermission(
                this,
                Manifest.permission.POST_NOTIFICATIONS
        ) == PackageManager.PERMISSION_GRANTED) {
            return false;
        }

        SharedPreferences prefs = getSharedPreferences(PREFS, MODE_PRIVATE);
        if (prefs.getBoolean(KEY_ASKED_NOTIFICATION, false)) {
            return false;
        }
        if (!getLifecycle().getCurrentState().isAtLeast(Lifecycle.State.RESUMED)) {
            return false;
        }

        prefs.edit().putBoolean(KEY_ASKED_NOTIFICATION, true).apply();
        notificationPermissionLauncher.launch(Manifest.permission.POST_NOTIFICATIONS);
        return true;
    }
}
