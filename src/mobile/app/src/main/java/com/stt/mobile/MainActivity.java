package com.stt.mobile;

import android.Manifest;
import android.app.Activity;
import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.content.pm.PackageManager;
import android.net.Uri;
import android.os.Bundle;
import android.os.Build;
import android.os.Handler;
import android.graphics.Color;
import android.util.Log;
import android.view.View;
import android.view.Window;
import android.view.WindowManager;
import androidx.activity.ComponentActivity;
import java.io.File;
import java.io.IOException;
import java.io.InputStream;
import java.util.ArrayList;
import java.util.List;
import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;

public class MainActivity extends ComponentActivity {
    private static final String TAG = "PocketVoice";
    private static final int PORT = 27000;
    private static final int MAX_LOG_ROWS = 200;
    private static final int APP_BACKGROUND = Color.rgb(241, 246, 247);
    private static final int REQUEST_POST_NOTIFICATIONS = 1001;
    private static final int REQUEST_IMPORT_MODEL_PACK = 1002;
    private static final String PREFS_NAME = "pocketvoice_prefs";
    private static final String PREF_BACKEND_POLICY = "backend_policy";
    private static final String POLICY_AUTO = "auto";
    private static final String POLICY_STANDARD = "standard";
    private static final String POLICY_FAST = "fast";
    private static final String POLICY_MIXED = "mixed";
    private static final String POLICY_RESCUE = "rescue";
    private static final String POLICY_FIRERED = "firered";
    private static final String POLICY_FIRERED_QNN = "firered_qnn";
    private static final String POLICY_ZIPFORMER_QNN = "zipformer_qnn";

    private final Handler handler = new Handler();
    private final Object logLock = new Object();
    private final List<String> logs = new ArrayList<>();
    private volatile String modelDir = "";
    private volatile String lastError = "";
    private String lastLoggedStatus = "";
    private volatile String lastImportStatus = "";
    private volatile boolean recognitionCacheEnabled = false;
    private volatile boolean historyUpdating = false;
    private volatile boolean historyCleanupPending = false;
    private volatile String historyError = "";
    private RecognitionProcess recognitionProcess;
    private static MainActivity activeInstance = null;

    private static volatile boolean nativeLibLoaded = false;

    static {
        String primaryAbi = Build.SUPPORTED_ABIS != null && Build.SUPPORTED_ABIS.length > 0
                ? Build.SUPPORTED_ABIS[0]
                : "";
        if (primaryAbi.startsWith("x86")) {
            Log.w(TAG, "Skipping arm64 stt_native load on x86 ABI: " + primaryAbi);
        } else {
            try {
                System.loadLibrary("stt_native");
                nativeLibLoaded = true;
                Log.i(TAG, "Native lib loaded");
            } catch (UnsatisfiedLinkError e) {
                Log.e(TAG, "Native lib not found: " + e.getMessage());
            }
        }
    }

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        activeInstance = this;
        if (BuildConfig.PROCESS_ISOLATION_TRIAL && nativeLibLoaded) {
            recognitionProcess = RecognitionProcess.get(this);
            recognitionProcess.connect();
        } else if (nativeLibLoaded && !openLocalHistory(this)) {
            historyError = "无法读取本地历史";
        }

        configureSystemBars();
        modelDir = resolveModelDir();
        setContentView(ComposeUi.createView(this, new ComposeUiHost() {
            @Override
            public String getSnapshotJson() {
                return snapshotJson();
            }

            @Override
            public void start() {
                runOnUiThread(() -> startServer());
            }

            @Override
            public void stop() {
                runOnUiThread(() -> stopServer());
            }

            @Override
            public void setCacheEnabled(boolean enabled) {
                MainActivity.this.setCacheEnabled(enabled);
            }

            @Override
            public void setLocalHistoryEnabled(boolean enabled) {
                MainActivity.this.setLocalHistoryEnabled(enabled);
            }

            @Override
            public void clearLog() {
                MainActivity.this.clearLog();
            }

            @Override
            public void setBackendPolicy(String policy) {
                runOnUiThread(() -> applyBackendPolicy(policy));
            }

            @Override
            public void importModelPack() {
                runOnUiThread(() -> openModelPackPicker());
            }
        }));

        addLog("Model path: " + modelDir);
        addLog("Ready");

        if (!isVisibleValidation(getIntent())) requestNotificationPermissionIfNeeded();
        handler.postDelayed(statusChecker, 1000);
        maybeAutoStart(getIntent());
    }

    @Override
    protected void onNewIntent(Intent intent) {
        super.onNewIntent(intent);
        maybeAutoStart(intent);
    }

    @Override
    protected void onActivityResult(int requestCode, int resultCode, Intent data) {
        super.onActivityResult(requestCode, resultCode, data);
        if (requestCode != REQUEST_IMPORT_MODEL_PACK || resultCode != RESULT_OK || data == null) {
            return;
        }
        Uri uri = data.getData();
        if (uri == null) {
            lastImportStatus = "导入失败：未选择文件";
            addLog(lastImportStatus);
            return;
        }
        importModelPack(uri);
    }

    private void maybeAutoStart(Intent intent) {
        if (isVisibleValidation(intent)) {
            getWindow().addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
        }
        if (intent != null && intent.getBooleanExtra("autoStart", false)) {
            handler.postDelayed(() -> startServer(), 500);
        }
    }

    private boolean isVisibleValidation(Intent intent) {
        return intent != null && "com.stt.mobile.ar1validation".equals(getPackageName())
                && intent.getBooleanExtra("keepScreenOnForValidation", false);
    }

    private void requestNotificationPermissionIfNeeded() {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.TIRAMISU) return;
        if (checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) == PackageManager.PERMISSION_GRANTED) return;
        requestPermissions(new String[] { Manifest.permission.POST_NOTIFICATIONS }, REQUEST_POST_NOTIFICATIONS);
    }

    private void configureSystemBars() {
        Window window = getWindow();
        window.clearFlags(WindowManager.LayoutParams.FLAG_FULLSCREEN);
        window.setBackgroundDrawable(new android.graphics.drawable.ColorDrawable(APP_BACKGROUND));
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
            window.setDecorFitsSystemWindows(false);
            window.setStatusBarContrastEnforced(false);
            window.setNavigationBarContrastEnforced(false);
        }
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.P) {
            WindowManager.LayoutParams attrs = window.getAttributes();
            attrs.layoutInDisplayCutoutMode =
                    WindowManager.LayoutParams.LAYOUT_IN_DISPLAY_CUTOUT_MODE_SHORT_EDGES;
            window.setAttributes(attrs);
        }
        window.setStatusBarColor(APP_BACKGROUND);
        window.setNavigationBarColor(APP_BACKGROUND);
        window.getDecorView().setSystemUiVisibility(
                View.SYSTEM_UI_FLAG_LAYOUT_STABLE
                        | View.SYSTEM_UI_FLAG_LAYOUT_FULLSCREEN
                        | View.SYSTEM_UI_FLAG_LAYOUT_HIDE_NAVIGATION
                        | View.SYSTEM_UI_FLAG_LIGHT_STATUS_BAR
                        | View.SYSTEM_UI_FLAG_LIGHT_NAVIGATION_BAR);
    }

    @Override
    public void onWindowFocusChanged(boolean hasFocus) {
        super.onWindowFocusChanged(hasFocus);
        if (hasFocus) {
            configureSystemBars();
        }
    }

    private void addLog(String msg) {
        synchronized (logLock) {
            logs.add(msg);
            if (logs.size() > MAX_LOG_ROWS) {
                logs.remove(0);
            }
        }
        Log.i(TAG, msg);
    }

    private File modelsRoot() {
        return new File(getApplicationContext().getExternalFilesDir(null), "models");
    }

    private void openModelPackPicker() {
        Intent intent = new Intent(Intent.ACTION_OPEN_DOCUMENT);
        intent.addCategory(Intent.CATEGORY_OPENABLE);
        intent.setType("application/zip");
        intent.putExtra(Intent.EXTRA_MIME_TYPES, new String[] {
                "application/zip",
                "application/x-zip-compressed"
        });
        startActivityForResult(intent, REQUEST_IMPORT_MODEL_PACK);
    }

    private void importModelPack(Uri uri) {
        if ("导入中".equals(lastImportStatus)) return;
        addLog("Importing model pack...");
        lastImportStatus = "导入中";
        Thread importThread = new Thread(() -> {
            try {
                String importedDirName = unzipModelPack(uri);
                modelDir = resolveModelDir();
                lastImportStatus = "导入完成：" + importedDirName;
                addLog(lastImportStatus);
            } catch (IOException e) {
                lastImportStatus = "导入失败：" + e.getMessage();
                addLog(lastImportStatus);
                Log.e(TAG, "Model pack import failed", e);
            }
        }, "model-pack-import");
        importThread.start();
    }

    private String unzipModelPack(Uri uri) throws IOException {
        File root = modelsRoot();
        try (RecognitionLease lease = BuildConfig.PROCESS_ISOLATION_TRIAL ? RecognitionLease.acquire(this) : null) {
            InputStream raw = getContentResolver().openInputStream(uri);
            if (raw == null) throw new IOException("无法读取压缩包");
            return ModelPackImport.install(root, raw);
        }
    }

    private String resolveModelDir() {
        return SttForegroundService.resolveModelDir(this, getBackendPolicy());
    }

    private SharedPreferences preferences() {
        return getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE);
    }

    private String getBackendPolicy() {
        String value = preferences().getString(PREF_BACKEND_POLICY, POLICY_AUTO);
        if (POLICY_STANDARD.equals(value) || POLICY_FAST.equals(value)
                || POLICY_MIXED.equals(value) || POLICY_RESCUE.equals(value)
                || POLICY_FIRERED.equals(value) || POLICY_FIRERED_QNN.equals(value)
                || POLICY_ZIPFORMER_QNN.equals(value)) {
            return value;
        }
        return POLICY_AUTO;
    }

    private void setBackendPolicy(String policy) {
        String normalized = POLICY_AUTO;
        if (POLICY_STANDARD.equals(policy) || POLICY_FAST.equals(policy)
                || POLICY_MIXED.equals(policy) || POLICY_RESCUE.equals(policy)
                || POLICY_FIRERED.equals(policy) || POLICY_FIRERED_QNN.equals(policy)
                || POLICY_ZIPFORMER_QNN.equals(policy)) {
            normalized = policy;
        }
        preferences().edit().putString(PREF_BACKEND_POLICY, normalized).apply();
        addLog("Backend policy: " + normalized);
    }

    private void setCacheEnabled(boolean enabled) {
        recognitionCacheEnabled = enabled;
        if (recognitionProcess != null) {
            recognitionProcess.setCacheEnabled(enabled);
        } else if (nativeLibLoaded) {
            nativeSetRecognitionCacheEnabled(enabled);
        }
        addLog("Cache: " + (enabled ? "on" : "off"));
    }

    private void setLocalHistoryEnabled(boolean enabled) {
        if (!nativeLibLoaded || historyUpdating) return;
        historyUpdating = true;
        historyError = "";
        new Thread(() -> {
            try {
                boolean applied = recognitionProcess != null
                        ? recognitionProcess.setHistoryEnabled(enabled)
                        : applyLocalHistory(this, enabled);
                historyCleanupPending = !enabled && !applied;
                if (!applied) {
                    historyError = enabled ? "无法启用本地历史" : "未能完全清除本地历史，请重试";
                }
            } finally {
                historyUpdating = false;
            }
        }, "PocketVoiceHistory").start();
    }

    private void clearLog() {
        synchronized (logLock) {
            logs.clear();
        }
        addLog("Log cleared");
    }

    private void applyBackendPolicy(String policy) {
        String before = getBackendPolicy();
        setBackendPolicy(policy);
        modelDir = resolveModelDir();
        if (SttForegroundService.isActive() && !before.equals(getBackendPolicy())) {
            addLog("Restarting to apply backend policy...");
            try {
                SttForegroundService.restartForPolicy(this);
            } catch (RuntimeException error) {
                lastError = "无法重新启动语音服务";
                addLog(lastError);
                Log.e(TAG, lastError, error);
            }
        }
    }

    private String getStatusSafe() {
        String status = SttForegroundService.getStatus();
        if (status.startsWith("error:")) {
            lastError = status.substring("error:".length()).trim();
        }
        return status;
    }

    private String snapshotJson() {
        String nativeStatus = getStatusSafe();
        String status = nativeStatus;
        if (nativeStatus.startsWith("error:")) {
            status = "error";
        }

        JSONObject json = new JSONObject();
        try {
            JSONObject runtime = nativeLibLoaded
                    ? new JSONObject(recognitionProcess != null ? recognitionProcess.snapshot() : nativeGetRuntimeSnapshot())
                    : new JSONObject();
            json.put("status", status);
            String displayedModelDir = status.equals("running") ? runtime.optString("modelDir", "") : "";
            if (displayedModelDir.isEmpty()) displayedModelDir = SttForegroundService.getActiveModelDir();
            if (displayedModelDir.isEmpty()) displayedModelDir = modelDir;
            String fallbackBackend = "unknown";
            if (displayedModelDir.contains("sensevoice")) {
                fallbackBackend = "sensevoice_qnn";
            } else if (displayedModelDir.contains("qwen3-asr-0.6b")) {
                fallbackBackend = "qwen3_asr_cpu";
            } else if (displayedModelDir.contains("fire-red-asr2-ctc")) {
                fallbackBackend = "fire_red_asr2_ctc";
            }
            String runtimeBackend = runtime.optString("backend", "");
            if (runtimeBackend.isEmpty() || runtimeBackend.equalsIgnoreCase("unknown")) {
                runtimeBackend = fallbackBackend;
            }
            json.put(
                    "backend",
                    runtimeBackend
            );
            json.put("cpuFallback", runtime.optBoolean("cpuFallback", false));
            json.put("backendPolicy", getBackendPolicy());
            json.put("modelDir", displayedModelDir);
            json.put("port", PORT);
            json.put("lastText", runtime.optString("lastText", ""));
            json.put("lastAudioMs", runtime.optInt("lastAudioMs", 0));
            json.put("lastRecognizeMs", runtime.optInt("lastRecognizeMs", 0));
            json.put("lastUpdatedMs", runtime.optLong("lastUpdatedMs", 0));
            json.put("totalRequests", runtime.optInt("totalRequests", 0));
            json.put("cacheHits", runtime.optInt("cacheHits", 0));
            json.put("cacheEnabled", runtime.optBoolean("cacheEnabled", recognitionCacheEnabled));
            json.put("localHistoryAvailable", nativeLibLoaded && (recognitionProcess == null || recognitionProcess.available()));
            json.put("localHistoryEnabled", nativeLibLoaded && (recognitionProcess != null
                    ? recognitionProcess.isHistoryEnabled() : nativeIsLocalHistoryEnabled()));
            json.put("historyUpdating", historyUpdating);
            json.put("historyCleanupPending", historyCleanupPending);
            json.put("historyError", historyError);
            json.put("importStatus", lastImportStatus);
            json.put("history", runtime.optJSONArray("history"));
            json.put("lastError", lastError);
            JSONArray logRows = new JSONArray();
            synchronized (logLock) {
                for (String row : logs) {
                    logRows.put(row);
                }
            }
            json.put("logs", logRows);
        } catch (JSONException e) {
            return "{\"status\":\"error\",\"lastError\":\"snapshot failed\"}";
        }
        return json.toString();
    }

    private final Runnable statusChecker = new Runnable() {
        @Override
        public void run() {
            String status = getStatusSafe();
            if (!status.equals(lastLoggedStatus)) {
                addLog("Status: " + status);
                lastLoggedStatus = status;
            }
            handler.postDelayed(this, 1000);
        }
    };

    @Override
    protected void onDestroy() {
        handler.removeCallbacks(statusChecker);
        if (activeInstance == this) activeInstance = null;
        super.onDestroy();
    }

    private void startServer() {
        if (!nativeLibLoaded) {
            lastError = "本机识别引擎不可用";
            addLog(lastError);
            return;
        }
        if (SttForegroundService.isActive()) return;
        if ("导入中".equals(lastImportStatus)) {
            lastError = "模型导入尚未完成";
            addLog(lastError);
            return;
        }
        lastError = "";
        SttForegroundService.start(this);
    }

    private void stopServer() {
        try {
            SttForegroundService.stop(this);
        } catch (RuntimeException error) {
            lastError = "无法停止语音服务";
            addLog(lastError);
            Log.e(TAG, lastError, error);
        }
    }

    public static class StartReceiver extends BroadcastReceiver {
        @Override
        public void onReceive(Context context, Intent intent) {
            if (activeInstance == null) {
                Log.w(TAG, "StartReceiver ignored: MainActivity is not active");
                return;
            }
            activeInstance.runOnUiThread(() -> activeInstance.startServer());
        }
    }

    static boolean supportsQwenAr1() {
        return nativeLibLoaded && nativeSupportsQwenAr1();
    }

    static boolean hasNativeEngine() {
        return nativeLibLoaded;
    }

    private static native boolean nativeSupportsQwenAr1();
    static native boolean nativeInit(String modelDir, String nativeLibraryDir, boolean fireRedCpuOnly,
                                     String fallbackFireRedCpuDir);
    static native void nativeStart();
    static native void nativeEnableDecodeWatchdog();
    static native long nativeStopOverdueDecode(long timeoutMs);
    static native void nativeStop();
    static native String nativeGetStatus();
    static native String nativeGetRuntimeSnapshot();
    static native void nativeSetRecognitionCacheEnabled(boolean enabled);
    private static native boolean nativeOpenLocalHistory(String path);
    static native boolean nativeSetLocalHistoryEnabled(boolean enabled);
    private static native boolean nativeWithdrawLocalHistory(String path);
    static native boolean nativeIsLocalHistoryEnabled();

    static boolean openLocalHistory(Context context) {
        return nativeLibLoaded && nativeOpenLocalHistory(localHistoryPath(context));
    }

    static boolean applyLocalHistory(Context context, boolean enabled) {
        if (!nativeLibLoaded) return false;
        return enabled ? openLocalHistory(context) && nativeSetLocalHistoryEnabled(true)
                       : nativeWithdrawLocalHistory(localHistoryPath(context));
    }

    private static String localHistoryPath(Context context) {
        return new File(context.getNoBackupFilesDir(), "pocketvoice-history").getAbsolutePath();
    }
}
