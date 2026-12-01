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
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.util.ArrayList;
import java.util.List;
import java.util.zip.ZipEntry;
import java.util.zip.ZipInputStream;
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
    private boolean started = false;
    private volatile String modelDir = "";
    private String qnnRuntimeDir = "";
    private volatile String lastError = "";
    private String lastLoggedStatus = "";
    private volatile String lastImportStatus = "";
    private volatile boolean recognitionCacheEnabled = false;
    private volatile boolean stopping = false;
    private boolean pendingPolicyRestart = false;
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
        if (!root.exists() && !root.mkdirs()) {
            throw new IOException("无法创建 models 目录");
        }

        String topLevelDir = null;
        try (InputStream raw = getContentResolver().openInputStream(uri)) {
            if (raw == null) {
                throw new IOException("无法读取压缩包");
            }
            try (ZipInputStream zip = new ZipInputStream(raw)) {
                ZipEntry entry;
                byte[] buffer = new byte[1024 * 1024];
                while ((entry = zip.getNextEntry()) != null) {
                    String name = entry.getName();
                    if (name == null || name.isEmpty()) {
                        zip.closeEntry();
                        continue;
                    }
                    String sanitized = sanitizeZipPath(name);
                    if (sanitized.isEmpty()) {
                        zip.closeEntry();
                        continue;
                    }
                    int slash = sanitized.indexOf('/');
                    if (slash <= 0) {
                        throw new IOException("模型包必须包含顶层目录");
                    }
                    if (topLevelDir == null) {
                        topLevelDir = sanitized.substring(0, slash);
                    }
                    File out = new File(root, sanitized.replace('/', File.separatorChar));
                    ensureInsideRoot(root, out);
                    if (entry.isDirectory()) {
                        if (!out.exists() && !out.mkdirs()) {
                            throw new IOException("无法创建目录: " + out.getName());
                        }
                    } else {
                        File parent = out.getParentFile();
                        if (parent != null && !parent.exists() && !parent.mkdirs()) {
                            throw new IOException("无法创建目录: " + parent.getName());
                        }
                        try (FileOutputStream fos = new FileOutputStream(out)) {
                            int read;
                            while ((read = zip.read(buffer)) != -1) {
                                fos.write(buffer, 0, read);
                            }
                        }
                    }
                    zip.closeEntry();
                }
            }
        }
        if (topLevelDir == null || topLevelDir.isEmpty()) {
            throw new IOException("压缩包为空");
        }
        return topLevelDir;
    }

    private static String sanitizeZipPath(String path) {
        String normalized = path.replace('\\', '/');
        while (normalized.startsWith("/")) {
            normalized = normalized.substring(1);
        }
        if (normalized.contains("..")) {
            return "";
        }
        return normalized;
    }

    private static void ensureInsideRoot(File root, File target) throws IOException {
        String rootPath = root.getCanonicalPath();
        String targetPath = target.getCanonicalPath();
        if (!targetPath.startsWith(rootPath + File.separator) && !targetPath.equals(rootPath)) {
            throw new IOException("非法压缩包路径");
        }
    }

    private String resolveModelDir() {
        File root = new File(getApplicationContext().getExternalFilesDir(null), "models");
        File sensevoice = new File(root, "sensevoice");
        File qwen3 = new File(root, "qwen3-asr-0.6b");
        File qwen3Qnn = new File(root, "qwen3-asr-0.6b-qnn");
        File zipformer = new File(root, "zipformer-ctc");
        File zipformerQnn = new File(root, "zipformer-ctc-qnn");
        File paraformer = new File(root, "paraformer");
        File qwen3QnnTokenizer = new File(qwen3Qnn, "tokenizer");
        File paraformerQnn = new File(root, "paraformer-qnn");
        File paraformerOffline = new File(root, "paraformer-offline");
        File fireRedAsr2Ctc = new File(root, "fire-red-asr2-ctc");
        File fireRedAsr2CtcQnn = new File(root, "fire-red-asr2-ctc-qnn");
        String policy = getBackendPolicy();

        if (POLICY_FIRERED.equals(policy)
                && new File(fireRedAsr2Ctc, "model.int8.onnx").exists()
                && new File(fireRedAsr2Ctc, "tokens.txt").exists()) {
            Log.i(TAG, "Using firered backend policy -> fire-red-asr2-ctc");
            return fireRedAsr2Ctc.getAbsolutePath();
        }

        if (POLICY_FIRERED_QNN.equals(policy)
                && new File(fireRedAsr2CtcQnn, "model.onnx").exists()
                && new File(fireRedAsr2CtcQnn, "tokens.txt").exists()) {
            Log.i(TAG, "Using firered_qnn backend policy -> fire-red-asr2-ctc-qnn (QDQ model.onnx, ORT QNN EP)");
            return fireRedAsr2CtcQnn.getAbsolutePath();
        }

        if (POLICY_ZIPFORMER_QNN.equals(policy)
                && (new File(zipformerQnn, "libmodel.so").exists()
                    || new File(zipformerQnn, "model.bin").exists())
                && new File(zipformerQnn, "tokens.txt").exists()) {
            Log.i(TAG, "Using zipformer_qnn backend policy -> zipformer-ctc-qnn (libmodel.so, HTP)");
            return zipformerQnn.getAbsolutePath();
        }


        if (POLICY_STANDARD.equals(policy)
                && (new File(sensevoice, "model.bin").exists()
                || new File(sensevoice, "libmodel.so").exists())
                && new File(sensevoice, "tokens.txt").exists()) {
            return sensevoice.getAbsolutePath();
        }

        if (POLICY_FAST.equals(policy)
                && new File(paraformerQnn, "libencoder.so").exists()
                && new File(paraformerQnn, "libpredictor.so").exists()
                && new File(paraformerQnn, "libdecoder.so").exists()
                && new File(paraformerQnn, "tokens.txt").exists()) {
            return paraformerQnn.getAbsolutePath();
        }

        if (POLICY_MIXED.equals(policy)
                && paraformerOffline.exists()
                && new File(paraformerOffline, "tokens.txt").exists()
                && (new File(paraformerOffline, "model.int8.onnx").exists()
                    || new File(paraformerOffline, "model.onnx").exists())) {
            Log.i(TAG, "Found Paraformer offline model at: " + paraformerOffline.getAbsolutePath());
            return paraformerOffline.getAbsolutePath();
        }

        if (POLICY_RESCUE.equals(policy)) {
            File ar1 = SttForegroundService.findQwenAr1Model(this, root);
            if (ar1 != null) return ar1.getAbsolutePath();
        }

        if (POLICY_RESCUE.equals(policy)
                && new File(qwen3, "conv_frontend.onnx").exists()
                && new File(qwen3, "encoder.int8.onnx").exists()
                && new File(qwen3, "decoder.int8.onnx").exists()
                && new File(qwen3, "tokenizer").exists()) {
            return qwen3.getAbsolutePath();
        }

        // SenseVoice QNN is the default production path
        if (POLICY_AUTO.equals(policy)
                && (new File(sensevoice, "model.bin").exists()
                || new File(sensevoice, "libmodel.so").exists())
                && new File(sensevoice, "tokens.txt").exists()) {
            return sensevoice.getAbsolutePath();
        }

        // FireRedASR2-CTC (high-accuracy zh-en+20 dialects, single-pass CTC, CPU/QNN friendly)
        if (new File(fireRedAsr2Ctc, "model.int8.onnx").exists()
                && new File(fireRedAsr2Ctc, "tokens.txt").exists()) {
            Log.i(TAG, "Found FireRedASR2-CTC model at: " + fireRedAsr2Ctc.getAbsolutePath());
            return fireRedAsr2Ctc.getAbsolutePath();
        }

        // Paraformer QNN is the fast alternative (73ms decode, HTP)
        if (new File(paraformerQnn, "libencoder.so").exists()
                && new File(paraformerQnn, "libpredictor.so").exists()
                && new File(paraformerQnn, "libdecoder.so").exists()
                && new File(paraformerQnn, "tokens.txt").exists()) {
            return paraformerQnn.getAbsolutePath();
        }

        // Paraformer XNNPACK offline (quality fallback for mixed-language)
        if (paraformerOffline.exists() && new File(paraformerOffline, "tokens.txt").exists()
                && (new File(paraformerOffline, "model.int8.onnx").exists()
                    || new File(paraformerOffline, "model.onnx").exists())) {
            Log.i(TAG, "Found Paraformer offline model at: " + paraformerOffline.getAbsolutePath());
            return paraformerOffline.getAbsolutePath();
        }

        if (new File(zipformer, "model.int8.onnx").exists()
                && new File(zipformer, "bbpe.model").exists()
                && new File(zipformer, "tokens.txt").exists()) {
            return zipformer.getAbsolutePath();
        }

        // Qwen3 QNN is known broken (HTP KV cache override), kept as last resort
        if (new File(qwen3Qnn, "decoder-w4/libmodel.so").exists()
                && new File(qwen3Qnn, "conv_frontend/libmodel.so").exists()
                && new File(qwen3Qnn, "encoder/libmodel.so").exists()
                && new File(qwen3QnnTokenizer, "vocab.json").exists()
                && new File(qwen3QnnTokenizer, "merges.txt").exists()
                && new File(qwen3QnnTokenizer, "tokenizer_config.json").exists()) {
            return qwen3Qnn.getAbsolutePath();
        }

        if (new File(qwen3, "conv_frontend.onnx").exists()
                && new File(qwen3, "encoder.int8.onnx").exists()
                && new File(qwen3, "decoder.int8.onnx").exists()
                && new File(qwen3, "tokenizer").exists()) {
            return qwen3.getAbsolutePath();
        }

        return paraformer.getAbsolutePath();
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
        if (nativeLibLoaded) {
            nativeSetRecognitionCacheEnabled(enabled);
        }
        addLog("Cache: " + (enabled ? "on" : "off"));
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
        if (started && !before.equals(getBackendPolicy())) {
            addLog("Restarting to apply backend policy...");
            pendingPolicyRestart = true;
            stopServer();
        }
    }

    private String prepareQnnRuntimeDir() {
        String packagedRuntime = SttForegroundService.packagedQnnRuntimeDir(this);
        if (packagedRuntime != null) {
            return packagedRuntime;
        }

        File runtimeDir = new File(getFilesDir(), "qnn-runtime");
        if (!runtimeDir.exists() && !runtimeDir.mkdirs()) {
            addLog("QNN runtime dir unavailable: " + runtimeDir.getAbsolutePath());
            return getApplicationInfo().nativeLibraryDir;
        }

        String[] libs = new String[] {
                "libQnnHtp.so",
                "libQnnHtpPrepare.so",
                "libQnnHtpNetRunExtensions.so",
                "libQnnHtpV68Stub.so",
                "libQnnHtpV68CalculatorStub.so",
                "libQnnHtpV68Skel.so",
                "libQnnHtpV69Stub.so",
                "libQnnHtpV69CalculatorStub.so",
                "libQnnHtpV69Skel.so",
                "libQnnHtpV73Stub.so",
                "libQnnHtpV73CalculatorStub.so",
                "libQnnHtpV73Skel.so",
                "libQnnHtpV75Stub.so",
                "libQnnHtpV75CalculatorStub.so",
                "libQnnHtpV75Skel.so",
                "libQnnHtpV79Stub.so",
                "libQnnHtpV79CalculatorStub.so",
                "libQnnHtpV79Skel.so",
                "libQnnHtpV81Stub.so",
                "libQnnHtpV81CalculatorStub.so",
                "libQnnHtpV81Skel.so",
                "libQnnSystem.so",
                "libmodel.so"
        };

        File nativeDir = new File(getApplicationInfo().nativeLibraryDir);
        for (String lib : libs) {
            File source = new File(nativeDir, lib);
            File target = new File(runtimeDir, lib);
            if (!source.exists()) continue;
            if (target.exists() && target.length() == source.length()) continue;
            try {
                copyFile(source, target);
            } catch (IOException e) {
                addLog("QNN runtime copy failed: " + lib);
                Log.e(TAG, "Failed to copy QNN runtime lib " + lib, e);
            }
        }
        return runtimeDir.getAbsolutePath();
    }

    /**
     * Prepare Qwen3 QNN runtime directory.
     * Copies decoder libmodel.so from external storage to internal storage if needed.
     * @return Path to Qwen3 QNN runtime directory
     */
    private String prepareQwen3QnnRuntimeDir() {
        File runtimeDir = new File(getFilesDir(), "qnn-runtime-qwen3");
        if (!runtimeDir.exists() && !runtimeDir.mkdirs()) {
            addLog("Qwen3 QNN runtime dir unavailable: " + runtimeDir.getAbsolutePath());
            return null;
        }
        
        // Check if we need to copy decoder libmodel.so
        File qnnModelDir = modelDir.endsWith("-qnn") ? new File(modelDir) : new File(modelDir + "-qnn");
        File decoderSource = new File(qnnModelDir, "decoder-w4/libmodel.so");
        File decoderTarget = new File(runtimeDir, "libmodel.so");
        
        if (!decoderSource.exists()) {
            addLog("Qwen3 QNN decoder not found: " + decoderSource.getAbsolutePath());
            return null;
        }
        
        // Copy decoder libmodel.so if size changed
        if (!decoderTarget.exists() || decoderTarget.length() != decoderSource.length()) {
            addLog("Copying Qwen3 QNN decoder libmodel.so...");
            try {
                copyFile(decoderSource, decoderTarget);
                addLog("Qwen3 QNN decoder copied: " + decoderTarget.length() + " bytes");
            } catch (IOException e) {
                addLog("Qwen3 QNN decoder copy failed: " + e.getMessage());
                Log.e(TAG, "Failed to copy Qwen3 QNN decoder", e);
                return null;
            }
        }
        
        // Copy QNN runtime libs
        File nativeDir = new File(getApplicationInfo().nativeLibraryDir);
        String[] qnnLibs = {
            "libQnnHtp.so",
            "libQnnHtpPrepare.so",
            "libQnnHtpNetRunExtensions.so",
            "libQnnHtpV73Stub.so",
            "libQnnHtpV73CalculatorStub.so",
            "libQnnHtpV73Skel.so",
            "libQnnSystem.so"
        };
        
        for (String lib : qnnLibs) {
            File source = new File(nativeDir, lib);
            File target = new File(runtimeDir, lib);
            if (!source.exists()) continue;
            if (target.exists() && target.length() == source.length()) continue;
            try {
                copyFile(source, target);
            } catch (IOException e) {
                addLog("Qwen3 QNN runtime copy failed: " + lib);
                Log.e(TAG, "Failed to copy Qwen3 QNN runtime lib " + lib, e);
            }
        }
        
        addLog("Qwen3 QNN runtime dir: " + runtimeDir.getAbsolutePath());
        return runtimeDir.getAbsolutePath();
    }

    /**
     * Prepare Paraformer QNN model directory.
     * Copies model .so files from external storage to internal storage because
     * Android linker does not allow dlopen from /sdcard/.
     * @return Path to internal Paraformer QNN model directory, or original modelDir if not applicable
     */
    /**
     * Prepare SenseVoice QNN model directory.
     * Copies libmodel.so from external storage to internal storage because
     * Android linker does not allow dlopen from /sdcard/.
     * @return Path to internal SenseVoice QNN model directory, or original modelDir if not applicable
     */
    private String prepareSenseVoiceQnnModelDir() {
        if (!modelDir.endsWith("sensevoice")) {
            return modelDir;
        }
        File externalDir = new File(modelDir);
        if (!new File(externalDir, "libmodel.so").exists()) {
            return modelDir;
        }
        File internalDir = new File(getFilesDir(), "sensevoice");
        if (!internalDir.exists() && !internalDir.mkdirs()) {
            addLog("SenseVoice QNN dir unavailable: " + internalDir.getAbsolutePath());
            return modelDir;
        }

        String[] modelFiles = new String[] {
                "libmodel.so",
                "model.bin",
                "tokens.txt"
        };

        for (String name : modelFiles) {
            File source = new File(externalDir, name);
            File target = new File(internalDir, name);
            if (!source.exists()) continue;
            if (target.exists() && target.length() == source.length()) continue;
            try {
                copyFile(source, target);
            } catch (IOException e) {
                addLog("SenseVoice QNN copy failed: " + name);
                Log.e(TAG, "Failed to copy SenseVoice QNN model " + name, e);
            }
        }
        return internalDir.getAbsolutePath();
    }

    /**
     * Prepare Zipformer-CTC QNN model directory.
     * Copies libmodel.so from external storage to internal storage because
     * Android linker does not allow dlopen from /sdcard/.
     * @return Path to internal Zipformer QNN model directory, or original modelDir if not applicable
     */
    private String prepareZipformerQnnModelDir() {
        if (!modelDir.endsWith("zipformer-ctc-qnn")) {
            return modelDir;
        }
        File externalDir = new File(modelDir);
        if (!new File(externalDir, "libmodel.so").exists()) {
            return modelDir;
        }
        File internalDir = new File(getFilesDir(), "zipformer-ctc-qnn");
        if (!internalDir.exists() && !internalDir.mkdirs()) {
            addLog("Zipformer QNN dir unavailable: " + internalDir.getAbsolutePath());
            return modelDir;
        }

        String[] modelFiles = new String[] {
                "libmodel.so",
                "model.bin",
                "tokens.txt"
        };

        for (String name : modelFiles) {
            File source = new File(externalDir, name);
            File target = new File(internalDir, name);
            if (!source.exists()) continue;
            if (target.exists() && target.length() == source.length()) continue;
            try {
                copyFile(source, target);
            } catch (IOException e) {
                addLog("Zipformer QNN copy failed: " + name);
                Log.e(TAG, "Failed to copy Zipformer QNN model " + name, e);
            }
        }
        return internalDir.getAbsolutePath();
    }

    private String prepareParaformerQnnModelDir() {
        if (!modelDir.endsWith("paraformer-qnn")) {
            return modelDir;
        }
        File internalDir = new File(getFilesDir(), "paraformer-qnn");
        if (!internalDir.exists() && !internalDir.mkdirs()) {
            addLog("Paraformer QNN dir unavailable: " + internalDir.getAbsolutePath());
            return modelDir;
        }

        File externalDir = new File(modelDir);
        String[] modelFiles = new String[] {
                "libencoder.so",
                "libpredictor.so",
                "libdecoder.so",
                "tokens.txt"
        };

        for (String name : modelFiles) {
            File source = new File(externalDir, name);
            File target = new File(internalDir, name);
            if (!source.exists()) continue;
            if (target.exists() && target.length() == source.length()) continue;
            try {
                copyFile(source, target);
            } catch (IOException e) {
                addLog("Paraformer QNN copy failed: " + name);
                Log.e(TAG, "Failed to copy Paraformer QNN model " + name, e);
            }
        }
        return internalDir.getAbsolutePath();
    }

    private static void copyFile(File source, File target) throws IOException {
        byte[] buffer = new byte[1024 * 1024];
        try (FileInputStream in = new FileInputStream(source);
             FileOutputStream out = new FileOutputStream(target)) {
            int read;
            while ((read = in.read(buffer)) != -1) {
                out.write(buffer, 0, read);
            }
        }
        target.setReadable(true, true);
        target.setExecutable(true, true);
    }

    private String getStatusSafe() {
        if (stopping) {
            return "stopping";
        }
        if (started && nativeLibLoaded) {
            try {
                String status = nativeGetStatus();
                if (status.startsWith("error:")) {
                    lastError = status.substring("error:".length()).trim();
                }
                return status;
            } catch (RuntimeException e) {
                lastError = e.getMessage();
                return "error: " + e.getMessage();
            }
        }
        return "stopped";
    }

    private String snapshotJson() {
        String nativeStatus = getStatusSafe();
        String status = nativeStatus;
        if (nativeStatus.startsWith("error:")) {
            status = "error";
        }
        if (stopping) {
            status = "stopping";
        }

        JSONObject json = new JSONObject();
        try {
            JSONObject runtime = nativeLibLoaded
                    ? new JSONObject(nativeGetRuntimeSnapshot())
                    : new JSONObject();
            json.put("status", status);
            String fallbackBackend = "unknown";
            if (modelDir.contains("sensevoice")) {
                fallbackBackend = "sensevoice_qnn";
            } else if (modelDir.contains("qwen3-asr-0.6b")) {
                fallbackBackend = "qwen3_asr_cpu";
            } else if (modelDir.contains("fire-red-asr2-ctc")) {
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
            json.put("modelDir", modelDir);
            json.put("port", PORT);
            json.put("lastText", runtime.optString("lastText", ""));
            json.put("lastAudioMs", runtime.optInt("lastAudioMs", 0));
            json.put("lastRecognizeMs", runtime.optInt("lastRecognizeMs", 0));
            json.put("lastUpdatedMs", runtime.optLong("lastUpdatedMs", 0));
            json.put("totalRequests", runtime.optInt("totalRequests", 0));
            json.put("cacheHits", runtime.optInt("cacheHits", 0));
            json.put("cacheEnabled", runtime.optBoolean("cacheEnabled", recognitionCacheEnabled));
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
            if (started && nativeLibLoaded) {
                String status = nativeGetStatus();
                if (!status.equals(lastLoggedStatus)) {
                    addLog("Status: " + status);
                    lastLoggedStatus = status;
                }
                if (status.startsWith("error:") || status.equals("stopped")) {
                    started = SttForegroundService.isRunning();
                    if (status.startsWith("error:")) {
                        lastError = status.substring("error:".length()).trim();
                    }
                }
            }
            handler.postDelayed(this, 3000);
        }
    };

    @Override
    protected void onDestroy() {
        handler.removeCallbacks(statusChecker);
        if (activeInstance == this) activeInstance = null;
        super.onDestroy();
    }

    private String prepareFireRedQnnModelDir() {
        // libmodel.so cannot be dlopened from /sdcard; copy to internal storage.
        if (!modelDir.contains("fire-red-asr2-ctc")) {
            return modelDir;
        }
        File externalDir = new File(modelDir);
        if (!new File(externalDir, "libmodel.so").exists()) {
            return modelDir;
        }
        File internalDir = new File(getFilesDir(), "fire_red_qnn_ml");
        if (!internalDir.exists() && !internalDir.mkdirs()) {
            addLog("FireRed QNN dir unavailable: " + internalDir.getAbsolutePath());
            return modelDir;
        }

        String[] modelFiles = new String[] {
                "libmodel.so",
                "cmvn.txt",
                "tokens.txt"
        };

        for (String name : modelFiles) {
            File source = new File(externalDir, name);
            File target = new File(internalDir, name);
            if (!source.exists()) continue;
            if (target.exists() && target.length() == source.length()) continue;
            try {
                copyFile(source, target);
                addLog("FireRed QNN copied: " + name);
            } catch (IOException e) {
                addLog("FireRed QNN copy failed: " + name);
                Log.e(TAG, "Failed to copy FireRed QNN model " + name, e);
            }
        }
        return internalDir.getAbsolutePath();
    }

    private void startServer() {
        if (stopping) {
            addLog("Start ignored while the server is stopping");
            return;
        }
        modelDir = resolveModelDir();
        if (modelDir.endsWith("qwen3-asr-0.6b-qnn")) {
            qnnRuntimeDir = prepareQwen3QnnRuntimeDir();
            if (qnnRuntimeDir == null || qnnRuntimeDir.isEmpty()) {
                qnnRuntimeDir = prepareQnnRuntimeDir();
            }
        } else if (modelDir.endsWith("paraformer-qnn")) {
            modelDir = prepareParaformerQnnModelDir();
            qnnRuntimeDir = prepareQnnRuntimeDir();
        } else if (modelDir.endsWith("sensevoice")) {
            // libmodel.so cannot be dlopened from /sdcard; copy to internal storage.
            modelDir = prepareSenseVoiceQnnModelDir();
            qnnRuntimeDir = prepareQnnRuntimeDir();
        } else if (modelDir.endsWith("zipformer-ctc-qnn")) {
            // libmodel.so cannot be dlopened from /sdcard; copy to internal storage.
            modelDir = prepareZipformerQnnModelDir();
            qnnRuntimeDir = prepareQnnRuntimeDir();
        } else if (modelDir.contains("fire-red-asr2-ctc")) {
            // libmodel.so cannot be dlopened from /sdcard; copy to internal storage.
            modelDir = prepareFireRedQnnModelDir();
            qnnRuntimeDir = prepareQnnRuntimeDir();
        } else {
            qnnRuntimeDir = prepareQnnRuntimeDir();
        }
        addLog("Starting server on port 27000...");
        addLog("Model: " + modelDir);
        SttForegroundService.start(this, modelDir, qnnRuntimeDir);
        started = true;
        lastLoggedStatus = "";
        lastError = "";
    }

    private void stopServer() {
        if (stopping) return;
        stopping = true;
        addLog("Stopping server...");
        Thread stopThread = new Thread(() -> {
            SttForegroundService.stop(this);
            handler.post(() -> {
                started = false;
                stopping = false;
                addLog("Server stopped");
                addLog("Status: stopped");
                lastLoggedStatus = "stopped";
                if (pendingPolicyRestart) {
                    pendingPolicyRestart = false;
                    handler.postDelayed(() -> {
                        if (!started && !stopping) {
                            startServer();
                        }
                    }, 100);
                }
            });
        }, "stt-stop");
        stopThread.start();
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

    private static native boolean nativeSupportsQwenAr1();
    static native boolean nativeInit(String modelDir, String nativeLibraryDir);
    static native void nativeStart();
    static native void nativeStop();
    static native String nativeGetStatus();
    static native String nativeGetRuntimeSnapshot();
    static native void nativeSetRecognitionCacheEnabled(boolean enabled);
}
