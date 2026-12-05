package com.stt.mobile;

import android.app.Service;
import android.content.Intent;
import android.os.Handler;
import android.os.HandlerThread;
import android.os.IBinder;
import android.os.Process;
import android.os.RemoteException;
import android.util.Log;

import java.io.IOException;
import java.util.concurrent.atomic.AtomicLong;
import java.util.concurrent.atomic.AtomicReference;

/** Owns the native engine in the isolated-recognition trial. */
public final class RecognitionWorkerService extends Service {
    private static final String TAG = "PocketVoiceWorker";
    private static final long DECODE_TIMEOUT_MS = 30_000;
    private final AtomicLong attempt = new AtomicLong();
    private final AtomicReference<IBinder> controller = new AtomicReference<>();
    private HandlerThread thread;
    private Handler handler;
    private IRecognitionObserver observer;
    private long runningAttempt;
    private RecognitionLease modelLease;
    private volatile boolean available;
    private volatile boolean historyAvailable;

    private final IRecognitionWorker.Stub control = new IRecognitionWorker.Stub() {
        @Override
        public void observe(IRecognitionObserver receiver) {
            IBinder owner = receiver.asBinder();
            if (!controller.compareAndSet(null, owner) && controller.get() != owner) {
                // A newly created controller must not inherit a still-live recognizer.
                Process.killProcess(Process.myPid());
                return;
            }
            try {
                owner.linkToDeath(() -> {
                    Log.w(TAG, "Recognizer controller died");
                    Process.killProcess(Process.myPid());
                }, 0);
            } catch (RemoteException e) {
                Process.killProcess(Process.myPid());
                return;
            }
            handler.post(() -> {
                observer = receiver;
                publishCurrent();
            });
        }

        @Override
        public void start(long token, String modelDir, String runtimeDir, boolean fireRedCpuOnly) {
            if (controller.get() == null || token <= 0 || !attempt.compareAndSet(0, token)) return;
            handler.post(() -> {
                if (attempt.get() != token) return;
                try {
                    modelLease = RecognitionLease.acquire(RecognitionWorkerService.this);
                } catch (IOException error) {
                    publish(token, "error: 识别模型正在使用");
                    return;
                }
                if (!available || !MainActivity.nativeInit(modelDir, runtimeDir, fireRedCpuOnly, "")) {
                    publish(token, "error: 无法初始化识别引擎");
                    return;
                }
                runningAttempt = token;
                MainActivity.nativeStart();
                handler.post(poll);
            });
        }

        @Override
        public void stop(long token) {
            handler.post(() -> {
                if (attempt.get() != token) return;
                handler.removeCallbacks(poll);
                if (available) MainActivity.nativeStop();
                releaseModel();
                runningAttempt = 0;
                if (attempt.compareAndSet(token, 0)) publish(token, "stopped");
            });
        }

        @Override
        public void terminate(long token) {
            // This transaction runs on a Binder thread even if nativeStop is blocked.
            if (token > 0 && attempt.compareAndSet(token, -token)) {
                Process.killProcess(Process.myPid());
            }
        }

        @Override
        public void setCacheEnabled(boolean enabled) {
            if (available) {
                MainActivity.nativeSetRecognitionCacheEnabled(enabled);
                handler.post(RecognitionWorkerService.this::publishCurrent);
            }
        }

        @Override
        public boolean setHistoryEnabled(boolean enabled) {
            if (!historyAvailable) return false;
            boolean applied = MainActivity.nativeSetLocalHistoryEnabled(enabled);
            handler.post(RecognitionWorkerService.this::publishCurrent);
            return applied;
        }
    };

    private final Runnable poll = new Runnable() {
        @Override
        public void run() {
            long token = attempt.get();
            if (token <= 0) return;
            long overdueMs = MainActivity.nativeStopOverdueDecode(DECODE_TIMEOUT_MS);
            if (overdueMs > 0) {
                Log.w(TAG, "PV_WORKER attempt=" + token + " phase=decode_timeout elapsed_ms=" + overdueMs);
                publish(token, "error: 识别请求超时", false);
                return;
            }
            String status = nativeStatus();
            publish(token, status);
            if (status.equals("running") || status.equals("starting")) {
                handler.postDelayed(this, status.equals("running") ? 500 : 200);
            }
        }
    };

    @Override
    public void onCreate() {
        super.onCreate();
        available = MainActivity.hasNativeEngine();
        if (available) MainActivity.nativeEnableDecodeWatchdog();
        historyAvailable = available && MainActivity.openLocalHistory(this);
        thread = new HandlerThread("PocketVoiceWorker");
        thread.start();
        handler = new Handler(thread.getLooper());
    }

    @Override
    public IBinder onBind(Intent intent) {
        return control;
    }

    @Override
    public void onDestroy() {
        handler.removeCallbacks(poll);
        handler.post(() -> {
            if (available && attempt.get() != 0) MainActivity.nativeStop();
            releaseModel();
            thread.quitSafely();
        });
        super.onDestroy();
    }

    private void publish(long token, String status) {
        publish(token, status, true);
    }

    private void publish(long token, String status, boolean includeSnapshot) {
        if (observer == null) return;
        try {
            String snapshot = includeSnapshot ? (available ? MainActivity.nativeGetRuntimeSnapshot() : "{}") : null;
            boolean history = includeSnapshot && historyAvailable && MainActivity.nativeIsLocalHistoryEnabled();
            observer.stateChanged(token, status, snapshot, history);
        } catch (RemoteException e) {
            Log.w(TAG, "Recognizer controller disconnected", e);
            observer = null;
        }
    }

    private String nativeStatus() {
        if (!available) return "error: 本机识别引擎不可用";
        String status = MainActivity.nativeGetStatus();
        return runningAttempt != 0 && status.equals("stopped") ? "error: 识别引擎已退出" : status;
    }

    private void publishCurrent() {
        publish(runningAttempt, nativeStatus());
    }

    private void releaseModel() {
        if (modelLease == null) return;
        try {
            modelLease.close();
        } catch (IOException error) {
            Log.w(TAG, "Cannot release model lease", error);
        }
        modelLease = null;
    }
}
