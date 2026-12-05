package com.stt.mobile;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.app.Service;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.content.pm.ServiceInfo;
import android.os.Build;
import android.os.Handler;
import android.os.IBinder;
import android.os.Looper;
import android.os.PowerManager;
import android.os.SystemClock;
import android.util.Log;

import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.IOException;
import java.nio.charset.StandardCharsets;

public class SttForegroundService extends Service {
    private static final String TAG = "PocketVoiceService";
    private static final String ACTION_START = "com.stt.mobile.START";
    private static final String ACTION_STOP = "com.stt.mobile.STOP";
    private static final String ACTION_RESTART = "com.stt.mobile.RESTART";
    private static final String EXTRA_MODEL_DIR = "modelDir";
    private static final String EXTRA_RUNTIME_DIR = "runtimeDir";
    private static final String EXTRA_ORDINARY = "ordinaryStart";
    private static final String EXTRA_RESTART_GENERATION = "restartGeneration";
    private static final String CHANNEL_ID = "stt_foreground";
    private static final int NOTIFICATION_ID = 27000;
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
    private static final long WORKER_START_TIMEOUT_MS = 45_000;
    private static final long WORKER_STOP_GRACE_MS = 5_000;

    private record PreparedRecognition(String modelDir, String runtimeDir, boolean fireRedCpuOnly,
                                       String fallbackFireRedCpuDir) {}

    private static volatile String status = "stopped";
    private static volatile String activeModelDir = "";
    private static boolean restartRequested;
    private static boolean userStopRequested;
    private static long restartGeneration;
    private static boolean stoppingNative;
    private static SttForegroundService preparingOwner;
    private final Handler handler = new Handler(Looper.getMainLooper());
    private boolean nativeStarted;
    private boolean destroyed;
    private int latestStartId;
    private long startupRunNs;
    private PowerManager.WakeLock wakeLock;
    private RecognitionProcess recognitionProcess;
    private PreparedRecognition preparedRecognition;
    private long workerAttempt;
    private long workerStartDeadline;
    private boolean workerFallbackAttempted;

    public static void start(Context context) {
        if (isActive()) return;
        userStopRequested = false;
        status = "starting";
        Intent intent = new Intent(context, SttForegroundService.class);
        intent.setAction(ACTION_START);
        intent.putExtra(EXTRA_ORDINARY, true);
        try {
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
                context.startForegroundService(intent);
            } else {
                context.startService(intent);
            }
        } catch (RuntimeException e) {
            status = "error: 无法启动语音服务";
            Log.e(TAG, status, e);
        }
    }

    public static void stop(Context context) {
        boolean previousRestart = restartRequested;
        boolean previousUserStop = userStopRequested;
        restartRequested = false;
        userStopRequested = true;
        Intent intent = new Intent(context, SttForegroundService.class);
        intent.setAction(ACTION_STOP);
        String previous = status;
        if (!isActive()) return;
        status = "stopping";
        try {
            context.startService(intent);
        } catch (RuntimeException e) {
            restartRequested = previousRestart;
            userStopRequested = previousUserStop;
            status = previous;
            throw e;
        }
    }

    static void restartForPolicy(Context context) {
        if (!isActive() || restartRequested || userStopRequested) return;
        restartRequested = true;
        try {
            Intent intent = new Intent(context, SttForegroundService.class).setAction(ACTION_RESTART);
            intent.putExtra(EXTRA_RESTART_GENERATION, ++restartGeneration);
            context.startService(intent);
        } catch (RuntimeException error) {
            restartRequested = false;
            throw error;
        }
    }

    static String getStatus() {
        return status;
    }

    static String getActiveModelDir() {
        return activeModelDir;
    }

    static boolean isActive() {
        return status.equals("starting") || status.equals("running") || status.equals("stopping");
    }

    @Override
    public void onCreate() {
        super.onCreate();
        createNotificationChannel();
    }

    @Override
    public int onStartCommand(Intent intent, int flags, int startId) {
        latestStartId = startId;
        String action = intent != null ? intent.getAction() : ACTION_START;
        if (ACTION_STOP.equals(action)) {
            restartRequested = false;
            userStopRequested = true;
            if ((preparingOwner != null && preparingOwner != this) || (stoppingNative && !nativeStarted)) {
                stopSelfResult(startId);
                return START_NOT_STICKY;
            }
            stopRecognition("stopped");
            return START_NOT_STICKY;
        }
        if (ACTION_RESTART.equals(action)) {
            if (restartRequested && !userStopRequested
                    && intent.getLongExtra(EXTRA_RESTART_GENERATION, 0) == restartGeneration) {
                stopRecognition("stopped");
            } else if (!nativeStarted && preparingOwner == null && !stoppingNative) {
                stopSelfResult(startId);
                return START_NOT_STICKY;
            }
            return START_STICKY;
        }
        if (status.equals("stopping")) {
            startInForeground();
            // A queued STOP will close this service. A previous instance may
            // also own the native join after Android has destroyed it.
            if ((stoppingNative || preparingOwner != null) && !nativeStarted && preparingOwner != this) {
                stopSelfResult(startId);
            }
            return START_NOT_STICKY;
        }
        if (nativeStarted || preparingOwner != null) return START_STICKY;
        userStopRequested = false;
        status = "starting";
        startupRunNs = SystemClock.elapsedRealtimeNanos();
        traceStartup(startupRunNs, "foreground_requested");
        startInForeground();
        traceStartup(startupRunNs, "foreground_promoted");
        if (!MainActivity.hasNativeEngine()) {
            finishStartup(startupRunNs, "native_unavailable");
            Log.e(TAG, "Cannot start service without the native recognizer");
            completeStop("error: 本机识别引擎不可用");
            return START_NOT_STICKY;
        }
        // START_STICKY can recreate the service without the original intent.
        prepareRecognition(intent, intent == null || intent.getBooleanExtra(EXTRA_ORDINARY, false));
        return START_STICKY;
    }

    private void prepareRecognition(Intent intent, boolean ordinary) {
        preparingOwner = this;
        status = "starting";
        long runNs = startupRunNs;
        traceStartup(runNs, "prepare_queued");
        new Thread(() -> {
            try {
                traceStartup(runNs, "prepare_entered");
                PreparedRecognition preparedModel = prepareModel(intent, ordinary, runNs);
                traceStartup(runNs, "prepare_complete");
                handler.post(() -> startPreparedRecognition(preparedModel, runNs));
            } catch (IOException | RuntimeException error) {
                traceStartup(runNs, "prepare_exception");
                Log.e(TAG, "Cannot prepare recognition models", error);
                handler.post(() -> {
                    finishStartup(runNs, "prepare_failed");
                    preparingOwner = null;
                    completeStop(status.equals("stopping") ? "stopped" : "error: " + error.getMessage());
                });
            }
        }, "PocketVoicePrepare").start();
    }

    private PreparedRecognition prepareModel(Intent intent, boolean ordinary, long runNs) throws IOException {
        boolean pinned = false;
        try (RecognitionLease lease = BuildConfig.PROCESS_ISOLATION_TRIAL ? RecognitionLease.acquire(this) : null) {
            traceStartup(runNs, "model_access_requested");
            if (!ModelPackImport.beginReading(new File(getExternalFilesDir(null), "models"))) {
                throw new IOException("模型导入尚未完成");
            }
            try {
                traceStartup(runNs, "model_access_acquired");
                String policy = getBackendPolicy();
                boolean fireRedCpuOnly = ordinary && POLICY_FIRERED.equals(policy);
                String selectedModel = ordinary || intent == null ? null : intent.getStringExtra(EXTRA_MODEL_DIR);
                String runtimeDir = ordinary || intent == null ? null : intent.getStringExtra(EXTRA_RUNTIME_DIR);
                if (selectedModel == null || selectedModel.isEmpty()) {
                    selectedModel = resolveModelDir(this, policy);
                }
                traceStartup(runNs, "model_resolved");
                traceStartup(runNs, "model_files_preparing");
                String modelDir = selectedModel;
                String fallbackFireRedCpuDir = "";
                if (ordinary && POLICY_AUTO.equals(policy) && new File(selectedModel).getName().equals("sensevoice")) {
                    String candidate = resolveModelDir(this, POLICY_FIRERED);
                    if (hasFireRedCpuModel(candidate)) fallbackFireRedCpuDir = candidate;
                }
                if (fireRedCpuOnly) {
                    if (!hasFireRedCpuModel(selectedModel)) {
                        throw new IOException("请先导入 FireRed CPU 模型包");
                    }
                    runtimeDir = "";
                } else {
                    modelDir = prepareModelFiles(selectedModel);
                }
                traceStartup(runNs, "model_files_ready");
                if (!fireRedCpuOnly && (runtimeDir == null || runtimeDir.isEmpty())) {
                    traceStartup(runNs, "runtime_preparing");
                    runtimeDir = prepareQnnRuntimeDir(selectedModel, ordinary);
                }
                traceStartup(runNs, "runtime_ready");
                if (!BuildConfig.PROCESS_ISOLATION_TRIAL) {
                    traceStartup(runNs, "native_init_requested");
                    if (!MainActivity.nativeInit(modelDir, runtimeDir, fireRedCpuOnly, fallbackFireRedCpuDir)) {
                        throw new IOException("无法初始化识别引擎");
                    }
                    traceStartup(runNs, "native_init_complete");
                    if (!MainActivity.openLocalHistory(this)) {
                        Log.w(TAG, "Local history initialization unavailable");
                    }
                }
                // Pin before releasing the import lock. The main thread either
                // starts this exact model or releases the pin on cancellation.
                ModelPackImport.retainForEngine();
                pinned = true;
                return new PreparedRecognition(modelDir, runtimeDir, fireRedCpuOnly, fallbackFireRedCpuDir);
            } finally {
                ModelPackImport.endReading();
            }
        } catch (IOException | RuntimeException error) {
            if (pinned) ModelPackImport.releaseEngine();
            throw error;
        }
    }

    private static boolean hasFireRedCpuModel(String modelDir) {
        File directory = new File(modelDir);
        return new File(directory, "model.int8.onnx").isFile() && new File(directory, "tokens.txt").isFile();
    }

    private String prepareModelFiles(String modelDir) throws IOException {
        // External storage cannot be used to dlopen QNN model libraries.
        if (modelDir.contains("fire-red-asr2-ctc") || modelDir.contains("fire_red_qnn_ml")) {
            return prepareFireRedQnnModelDir(modelDir);
        }
        if (modelDir.endsWith("paraformer-qnn")) {
            return prepareParaformerQnnModelDir(modelDir);
        }
        if (modelDir.endsWith("sensevoice")) {
            return SenseVoiceModelFiles.prepare(modelDir, getFilesDir());
        }
        if (modelDir.contains("zipformer") && new File(modelDir, "libmodel.so").exists()) {
            return prepareZipformerQnnModelDir(modelDir);
        }
        return modelDir;
    }

    private void startPreparedRecognition(PreparedRecognition prepared, long runNs) {
        traceStartup(runNs, "prepared_callback");
        preparingOwner = null;
        if (destroyed || status.equals("stopping") || restartRequested) {
            finishStartup(runNs, "prepared_cancelled");
            ModelPackImport.releaseEngine();
            completeStop("stopped");
            return;
        }
        try {
            acquireWakeLock(prepared.modelDir());
            if (BuildConfig.PROCESS_ISOLATION_TRIAL) {
                recognitionProcess = RecognitionProcess.get(this);
                preparedRecognition = prepared;
                workerFallbackAttempted = false;
                startWorker(prepared.modelDir(), prepared.runtimeDir(), prepared.fireRedCpuOnly());
            } else {
                traceStartup(runNs, "native_start_requested");
                MainActivity.nativeStart();
                traceStartup(runNs, "native_start_returned");
            }
            nativeStarted = true;
            activeModelDir = prepared.modelDir();
            handler.post(checkNativeStatus);
        } catch (RuntimeException error) {
            finishStartup(runNs, "native_start_failed");
            ModelPackImport.releaseEngine();
            Log.e(TAG, "Cannot start native recognition", error);
            completeStop("error: 无法启动识别引擎");
        }
    }

    private void startWorker(String modelDir, String runtimeDir, boolean cpuOnly) {
        workerAttempt = recognitionProcess.start(modelDir, runtimeDir, cpuOnly);
        workerStartDeadline = SystemClock.elapsedRealtime() + WORKER_START_TIMEOUT_MS;
        Log.i(TAG, "PV_WORKER attempt=" + workerAttempt + " phase=start_requested cpu_only=" + cpuOnly);
    }

    private final Runnable checkNativeStatus = new Runnable() {
        @Override
        public void run() {
            if (!nativeStarted || status.equals("stopping")) return;
            String nativeStatus = recognitionProcess == null ? MainActivity.nativeGetStatus() : recognitionProcess.status();
            if (recognitionProcess != null && status.equals("starting") && nativeStatus.equals("starting")
                    && SystemClock.elapsedRealtime() >= workerStartDeadline) {
                Log.w(TAG, "PV_WORKER attempt=" + workerAttempt + " phase=start_timeout");
                stopRecognition("error: 识别进程启动超时");
                return;
            }
            if (nativeStatus.startsWith("error:") || nativeStatus.equals("stopped")) {
                finishStartup(startupRunNs, "not_ready");
                stopRecognition(nativeStatus.equals("stopped") ? "error: 识别引擎已退出" : nativeStatus);
                return;
            }
            if (nativeStatus.equals("running") && !status.equals("running")) {
                status = "running";
                finishStartup(startupRunNs, "ready");
                if (recognitionProcess != null) Log.i(TAG, "PV_WORKER attempt=" + workerAttempt + " phase=ready");
                getSystemService(NotificationManager.class).notify(NOTIFICATION_ID, buildNotification());
                Log.i(TAG, "PocketVoice foreground service started");
            }
            handler.postDelayed(this, status.equals("running") ? 1000 : 250);
        }
    };

    private static void traceStartup(long runNs, String phase) {
        Log.i(TAG, "PV_START run_boottime_ns=" + runNs + " phase=" + phase
                + " elapsed_ns=" + (SystemClock.elapsedRealtimeNanos() - runNs));
    }

    private void finishStartup(long runNs, String phase) {
        if (runNs == 0 || startupRunNs != runNs) return;
        traceStartup(runNs, phase);
        startupRunNs = 0;
    }

    @Override
    public void onDestroy() {
        destroyed = true;
        if (nativeStarted || preparingOwner == this) {
            restartRequested = false;
            userStopRequested = true;
            stopRecognition("stopped");
        }
        super.onDestroy();
    }

    @Override
    public IBinder onBind(Intent intent) {
        return null;
    }

    private void startInForeground() {
        Notification notification = buildNotification();
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
            startForeground(NOTIFICATION_ID, notification, ServiceInfo.FOREGROUND_SERVICE_TYPE_DATA_SYNC);
        } else {
            startForeground(NOTIFICATION_ID, notification);
        }
    }

    private Notification buildNotification() {
        Intent launch = new Intent(this, MainActivity.class);
        launch.setFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP | Intent.FLAG_ACTIVITY_CLEAR_TOP);
        PendingIntent pendingLaunch = PendingIntent.getActivity(
                this,
                0,
                launch,
                PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_IMMUTABLE);

        Notification.Builder builder = Build.VERSION.SDK_INT >= Build.VERSION_CODES.O
                ? new Notification.Builder(this, CHANNEL_ID)
                : new Notification.Builder(this);
        return builder
                .setSmallIcon(android.R.drawable.ic_btn_speak_now)
                .setContentTitle("PocketVoice")
                .setContentText(status.equals("running") ? "语音服务正在运行"
                        : status.equals("stopping") ? "语音服务正在停止" : "语音服务正在启动")
                .setContentIntent(pendingLaunch)
                .setOngoing(true)
                .setShowWhen(false)
                .build();
    }

    private void createNotificationChannel() {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.O) return;
        NotificationChannel channel = new NotificationChannel(
                CHANNEL_ID,
                "PocketVoice",
                NotificationManager.IMPORTANCE_LOW);
        channel.setDescription("PocketVoice 语音服务");
        NotificationManager manager = getSystemService(NotificationManager.class);
        if (manager != null) {
            manager.createNotificationChannel(channel);
        }
    }

    private void acquireWakeLock(String modelDir) {
        if (wakeLock != null && wakeLock.isHeld()) return;
        PowerManager powerManager = (PowerManager) getSystemService(Context.POWER_SERVICE);
        if (powerManager == null) return;
        boolean ar1 = modelDir != null && new File(modelDir, "qwen3_ar1.txt").isFile();
        wakeLock = powerManager.newWakeLock(PowerManager.PARTIAL_WAKE_LOCK,
                ar1 ? "PocketVoice:Startup" : "PocketVoice:SttService");
        wakeLock.setReferenceCounted(false);
        if (ar1) {
            wakeLock.acquire(15000L);
        } else {
            wakeLock.acquire();
        }
    }

    private void stopRecognition(String finalStatus) {
        if (stoppingNative) return;
        finishStartup(startupRunNs, "stop_requested");
        handler.removeCallbacks(checkNativeStatus);
        status = "stopping";
        if (preparingOwner == this) return;
        if (!nativeStarted) {
            completeStop(finalStatus);
            return;
        }
        stoppingNative = true;
        if (!destroyed) {
            getSystemService(NotificationManager.class).notify(NOTIFICATION_ID, buildNotification());
        }
        if (recognitionProcess != null) {
            stopWorker(finalStatus);
            return;
        }
        new Thread(() -> {
            MainActivity.nativeStop();
            ModelPackImport.releaseEngine();
            handler.post(() -> completeStop(finalStatus));
        }, "PocketVoiceStop").start();
    }

    private void stopWorker(String finalStatus) {
        long stoppedAttempt = workerAttempt;
        recognitionProcess.stop(stoppedAttempt, false);
        long deadline = SystemClock.elapsedRealtime() + WORKER_STOP_GRACE_MS;
        handler.post(new Runnable() {
            private boolean terminationRequested;

            @Override
            public void run() {
                if (recognitionProcess.closed(stoppedAttempt)) {
                    if (finalStatus.startsWith("error:") && startWorkerFallback()) return;
                    ModelPackImport.releaseEngine();
                    completeStop(userStopRequested ? "stopped" : finalStatus);
                    return;
                }
                if (!terminationRequested && SystemClock.elapsedRealtime() >= deadline) {
                    terminationRequested = true;
                    Log.w(TAG, "PV_WORKER attempt=" + stoppedAttempt + " phase=terminate_requested");
                    recognitionProcess.stop(stoppedAttempt, true);
                }
                handler.postDelayed(this, 100);
            }
        });
    }

    private boolean startWorkerFallback() {
        if (destroyed || userStopRequested || restartRequested || workerFallbackAttempted
                || preparedRecognition.fallbackFireRedCpuDir().isEmpty()) return false;
        workerFallbackAttempted = true;
        String fallback = preparedRecognition.fallbackFireRedCpuDir();
        try {
            startWorker(fallback, "", true);
        } catch (RuntimeException error) {
            Log.e(TAG, "Cannot start isolated FireRed CPU fallback", error);
            return false;
        }
        stoppingNative = false;
        status = "starting";
        activeModelDir = fallback;
        startupRunNs = SystemClock.elapsedRealtimeNanos();
        handler.post(checkNativeStatus);
        return true;
    }

    private void completeStop(String finalStatus) {
        nativeStarted = false;
        stoppingNative = false;
        activeModelDir = "";
        preparedRecognition = null;
        if (wakeLock != null && wakeLock.isHeld()) {
            wakeLock.release();
        }
        wakeLock = null;
        Log.i(TAG, "PocketVoice foreground service stopped");
        if (restartRequested && !userStopRequested && !destroyed) {
            restartRequested = false;
            status = "starting";
            startupRunNs = SystemClock.elapsedRealtimeNanos();
            traceStartup(startupRunNs, "foreground_requested");
            startInForeground();
            traceStartup(startupRunNs, "foreground_promoted");
            prepareRecognition(null, true);
            return;
        }
        status = finalStatus;
        if (!destroyed) {
            stopForeground(true);
            stopSelfResult(latestStartId);
        }
    }

    static String resolveModelDir(Context context, String policy) {
        File root = new File(context.getExternalFilesDir(null), "models");
        File sensevoice = new File(root, "sensevoice");
        File qwen3 = new File(root, "qwen3-asr-0.6b");
        File qwen3Qnn = new File(root, "qwen3-asr-0.6b-qnn");
        File qwen3QnnTokenizer = new File(qwen3Qnn, "tokenizer");
        File zipformer = new File(root, "zipformer-ctc");
        File zipformerQnn = new File(root, "zipformer-ctc-qnn");
        File paraformer = new File(root, "paraformer");
        File paraformerQnn = new File(root, "paraformer-qnn");
        File paraformerOffline = new File(root, "paraformer-offline");
        File fireRedAsr2Ctc = new File(root, "fire-red-asr2-ctc");
        File fireRedAsr2CtcQnn = new File(root, "fire-red-asr2-ctc-qnn");

        if (POLICY_FIRERED.equals(policy)) {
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
            Log.i(TAG, "Using standard backend policy -> sensevoice");
            return sensevoice.getAbsolutePath();
        }

        if (POLICY_FAST.equals(policy)
                && new File(paraformerQnn, "libencoder.so").exists()
                && new File(paraformerQnn, "libpredictor.so").exists()
                && new File(paraformerQnn, "libdecoder.so").exists()
                && new File(paraformerQnn, "tokens.txt").exists()) {
            Log.i(TAG, "Using fast backend policy -> paraformer-qnn");
            return paraformerQnn.getAbsolutePath();
        }

        if (POLICY_MIXED.equals(policy)
                && paraformerOffline.exists()
                && new File(paraformerOffline, "tokens.txt").exists()
                && (new File(paraformerOffline, "model.int8.onnx").exists()
                    || new File(paraformerOffline, "model.onnx").exists())) {
            Log.i(TAG, "Using mixed backend policy -> paraformer-offline");
            return paraformerOffline.getAbsolutePath();
        }

        if (POLICY_RESCUE.equals(policy)) {
            File ar1 = findQwenAr1Model(context, root);
            if (ar1 != null) return ar1.getAbsolutePath();
        }

        if (POLICY_RESCUE.equals(policy)
                && new File(qwen3, "conv_frontend.onnx").exists()
                && new File(qwen3, "encoder.int8.onnx").exists()
                && new File(qwen3, "decoder.int8.onnx").exists()
                && new File(qwen3, "tokenizer").exists()) {
            Log.i(TAG, "Using rescue backend policy -> qwen3-asr-0.6b");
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
            Log.i(TAG, "Found Paraformer QNN model at: " + paraformerQnn.getAbsolutePath());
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

    private String prepareZipformerQnnModelDir(String modelDir) {
        File externalDir = new File(modelDir);
        File externalLib = new File(externalDir, "libmodel.so");
        if (!externalLib.exists()) {
            return modelDir;
        }
        File internalDir = new File(getFilesDir(), "zipformer-ctc-qnn");
        if (!internalDir.exists() && !internalDir.mkdirs()) {
            Log.e(TAG, "Zipformer QNN dir unavailable: " + internalDir.getAbsolutePath());
            return modelDir;
        }

        File internalLib = new File(internalDir, "libmodel.so");
        File fingerprintFile = new File(internalDir, "libmodel.so.meta");
        String fingerprint = modelFingerprint(externalLib);
        boolean modelChanged = !internalLib.exists()
                || internalLib.length() != externalLib.length()
                || !fingerprint.equals(readSmallFile(fingerprintFile));
        if (modelChanged) {
            File contextBinary = new File(internalDir, "model.bin");
            if (contextBinary.exists()) {
                if (!contextBinary.delete()) {
                    Log.w(TAG, "Failed to delete stale Zipformer QNN context binary: "
                            + contextBinary.getAbsolutePath());
                } else {
                    Log.i(TAG, "Deleted stale Zipformer QNN context binary");
                }
            }
        }

        String[] modelFiles = new String[] {
                "libmodel.so",
                "model.bin",
                "tokens.txt"
        };

        boolean libSynced = !modelChanged;
        for (String name : modelFiles) {
            File source = new File(externalDir, name);
            File target = new File(internalDir, name);
            if (!source.exists()) continue;
            if (target.exists() && target.length() == source.length()
                    && (!"libmodel.so".equals(name) || !modelChanged)) {
                continue;
            }
            try {
                copyFile(source, target);
                if ("libmodel.so".equals(name)) {
                    libSynced = true;
                }
            } catch (IOException e) {
                Log.e(TAG, "Failed to copy Zipformer QNN model " + name, e);
            }
        }
        if (libSynced && internalLib.exists() && internalLib.length() == externalLib.length()) {
            writeSmallFile(fingerprintFile, fingerprint);
        }
        return internalDir.getAbsolutePath();
    }

    private String prepareFireRedQnnModelDir(String modelDir) {
        File externalDir = new File(modelDir);
        if (!new File(externalDir, "libmodel.so").exists()) {
            return modelDir;
        }
        File internalDir = new File(getFilesDir(), "fire_red_qnn_ml");
        if (!internalDir.exists() && !internalDir.mkdirs()) {
            Log.e(TAG, "FireRed QNN dir unavailable: " + internalDir.getAbsolutePath());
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
            } catch (IOException e) {
                Log.e(TAG, "Failed to copy FireRed QNN model " + name, e);
            }
        }
        return internalDir.getAbsolutePath();
    }

    private String prepareParaformerQnnModelDir(String modelDir) {
        File internalDir = new File(getFilesDir(), "paraformer-qnn");
        if (!internalDir.exists() && !internalDir.mkdirs()) {
            Log.e(TAG, "Paraformer QNN dir unavailable: " + internalDir.getAbsolutePath());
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
                Log.e(TAG, "Failed to copy Paraformer QNN model " + name, e);
            }
        }
        return internalDir.getAbsolutePath();
    }

    static String packagedQnnRuntimeDir(Context context) {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.S
                || !"SM8735".equalsIgnoreCase(Build.SOC_MODEL)) {
            return null;
        }
        File nativeDir = new File(context.getApplicationInfo().nativeLibraryDir);
        // The APK contains a matched runtime. Keep it separate from legacy files/qnn-runtime.
        if (new File(nativeDir, "libQnnHtp.so").isFile()
                && new File(nativeDir, "libQnnHtpV73Skel.so").isFile()) {
            return nativeDir.getAbsolutePath();
        }
        return null;
    }

    static File findQwenAr1Model(Context context, File root) {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.S || !"SM8735".equals(Build.SOC_MODEL)
                || !MainActivity.supportsQwenAr1() || packagedQnnRuntimeDir(context) == null) {
            return null;
        }
        for (String name : new String[]{"qwen3-asr-1.7b-ar1", "qwen3-asr-0.6b-ar1"}) {
            File bundle = new File(root, name);
            if (new File(bundle, "qwen3_ar1.txt").isFile()
                    && new File(bundle, "shared-6.bin").isFile()
                    && new File(bundle, "head.bin").isFile()
                    && new File(bundle, "tokenizer/vocab.json").isFile()) {
                return bundle;
            }
        }
        return null;
    }

    private String prepareQnnRuntimeDir(String currentModelDir, boolean ordinary) {
        if (currentModelDir.endsWith("qwen3-asr-0.6b-qnn")) {
            String qwen3RuntimeDir = prepareQwen3QnnRuntimeDir(currentModelDir, ordinary);
            if (qwen3RuntimeDir != null && !qwen3RuntimeDir.isEmpty()) {
                return qwen3RuntimeDir;
            }
        }

        String packagedRuntime = packagedQnnRuntimeDir(this);
        if (packagedRuntime != null) {
            return packagedRuntime;
        }

        File runtimeDir = new File(getFilesDir(), "qnn-runtime");
        if (!runtimeDir.exists() && !runtimeDir.mkdirs()) {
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
                Log.e(TAG, "Failed to copy QNN runtime lib " + lib, e);
            }
        }
        return runtimeDir.getAbsolutePath();
    }

    private String prepareQwen3QnnRuntimeDir(String modelDir, boolean ordinary) {
        File runtimeDir = new File(getFilesDir(), "qnn-runtime-qwen3");
        if (!runtimeDir.exists() && !runtimeDir.mkdirs()) {
            return null;
        }

        File qnnModelDir = modelDir.endsWith("-qnn") ? new File(modelDir) : new File(modelDir + "-qnn");
        // Preserve the ordinary UI's legacy decoder choice; explicit service
        // starts retain their longer-window preference.
        File decoderSource = new File(qnnModelDir, ordinary ? "decoder-w4/libmodel.so" : "decoder-w128/libmodel.so");
        if (!ordinary && !decoderSource.exists()) {
            decoderSource = new File(qnnModelDir, "decoder-w4/libmodel.so");
        }
        if (!decoderSource.exists()) {
            return null;
        }
        File decoderTarget = new File(runtimeDir, "libmodel.so");
        try {
            if (!decoderTarget.isFile() || !SenseVoiceModelFiles.sameBytes(decoderSource, decoderTarget)) {
                copyFile(decoderSource, decoderTarget);
            }

            File nativeDir = new File(getApplicationInfo().nativeLibraryDir);
            String[] qnnLibs = new String[] {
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
                } catch (IOException error) {
                    if (!ordinary) throw error;
                    Log.e(TAG, "Failed to copy Qwen3 QNN support library " + lib, error);
                }
            }
        } catch (IOException e) {
            Log.e(TAG, "Failed to prepare Qwen3 QNN runtime", e);
            return null;
        }
        return runtimeDir.getAbsolutePath();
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

    private static String modelFingerprint(File file) {
        return file.length() + ":" + file.lastModified();
    }

    private static String readSmallFile(File file) {
        if (!file.exists() || file.length() > 128) {
            return "";
        }
        byte[] data = new byte[(int) file.length()];
        try (FileInputStream in = new FileInputStream(file)) {
            int total = 0;
            while (total < data.length) {
                int read = in.read(data, total, data.length - total);
                if (read < 0) {
                    break;
                }
                total += read;
            }
            return total == 0 ? "" : new String(data, 0, total, StandardCharsets.US_ASCII);
        } catch (IOException e) {
            Log.w(TAG, "Failed to read model metadata " + file.getAbsolutePath(), e);
            return "";
        }
    }

    private static void writeSmallFile(File file, String value) {
        try (FileOutputStream out = new FileOutputStream(file)) {
            out.write(value.getBytes(StandardCharsets.US_ASCII));
        } catch (IOException e) {
            Log.w(TAG, "Failed to write model metadata " + file.getAbsolutePath(), e);
        }
    }
}
