package com.stt.mobile;

import android.content.ComponentName;
import android.content.Context;
import android.content.Intent;
import android.content.ServiceConnection;
import android.os.Handler;
import android.os.IBinder;
import android.os.Looper;
import android.os.RemoteException;
import android.os.SystemClock;
import android.util.Log;

/** Main-process connection to one recognizer. Start/stop operations run on the main looper. */
final class RecognitionProcess {
    private static final String TAG = "PocketVoiceProcess";
    private static RecognitionProcess instance;

    private record Start(long token, String modelDir, String runtimeDir, boolean cpuOnly) {}

    private final Context app;
    private final Handler handler = new Handler(Looper.getMainLooper());
    private volatile IRecognitionWorker remote;
    private volatile String snapshot = "{}";
    private volatile boolean historyEnabled;
    private boolean cacheEnabled;
    private boolean dispatched;
    private boolean bound;
    private Start current;
    private String status = "stopped";

    static synchronized RecognitionProcess get(Context context) {
        if (instance == null) instance = new RecognitionProcess(context.getApplicationContext());
        return instance;
    }

    private RecognitionProcess(Context app) {
        this.app = app;
    }

    void connect() {
        if (!bound) {
            bound = app.bindService(new Intent(app, RecognitionWorkerService.class), connection,
                                    Context.BIND_AUTO_CREATE | Context.BIND_IMPORTANT);
        }
    }

    private final ServiceConnection connection = new ServiceConnection() {
        @Override
        public void onServiceConnected(ComponentName name, IBinder binder) {
            if (remote != null) {
                IBinder previous = remote.asBinder();
                if (previous == binder) return;
                if (previous.isBinderAlive()) return;
                disconnected(previous);
            }
            IRecognitionWorker worker = IRecognitionWorker.Stub.asInterface(binder);
            remote = worker;
            try {
                binder.linkToDeath(() -> handler.post(() -> disconnected(binder)), 0);
                worker.observe(new IRecognitionObserver.Stub() {
                    @Override
                    public void stateChanged(long token, String observed, String json, boolean history) {
                        handler.post(() -> received(binder, token, observed, json, history));
                    }
                });
                worker.setCacheEnabled(cacheEnabled);
                dispatchStart();
            } catch (RemoteException e) {
                Log.w(TAG, "Cannot establish recognizer connection", e);
                if (!binder.isBinderAlive()) disconnected(binder);
            }
        }

        @Override
        public void onServiceDisconnected(ComponentName name) {
            // The binder death recipient identifies the exact disconnected worker.
        }

        @Override
        public void onBindingDied(ComponentName name) {
            app.unbindService(this);
            bound = false;
            connect();
        }
    };

    long start(String modelDir, String runtimeDir, boolean cpuOnly) {
        if (current != null) throw new IllegalStateException("Recognizer attempt still active");
        current = new Start(SystemClock.elapsedRealtimeNanos(), modelDir, runtimeDir, cpuOnly);
        long token = current.token();
        status = "starting";
        dispatched = false;
        try {
            connect();
        } catch (RuntimeException e) {
            current = null;
            status = "error: 无法连接识别进程";
            throw e;
        }
        if (!bound) {
            current = null;
            status = "error: 无法连接识别进程";
        } else {
            dispatchStart();
        }
        return token;
    }

    private void dispatchStart() {
        if (remote == null || current == null || dispatched) return;
        Start request = current;
        dispatched = true;
        try {
            remote.start(request.token(), request.modelDir(), request.runtimeDir(), request.cpuOnly());
        } catch (RemoteException e) {
            status = "error: 无法启动识别进程";
            Log.w(TAG, status, e);
        }
    }

    void stop(long token, boolean force) {
        if (closed(token)) return;
        if (!dispatched) {
            current = null;
            status = "stopped";
            return;
        }
        if (remote != null) {
            try {
                if (force) remote.terminate(token);
                else remote.stop(token);
            } catch (RemoteException e) {
                Log.w(TAG, "Cannot signal recognizer shutdown", e);
            }
        }
    }

    private void received(IBinder binder, long token, String observed, String json, boolean history) {
        if (remote == null || remote.asBinder() != binder) return;
        if (token == 0 ? current != null : closed(token)) return;
        if (json != null) {
            snapshot = json;
            historyEnabled = history;
        }
        if (token != 0) {
            status = observed;
            if (observed.equals("stopped")) current = null;
        }
    }

    private void disconnected(IBinder binder) {
        if (remote == null || remote.asBinder() != binder) return;
        remote = null;
        snapshot = "{}";
        historyEnabled = false;
        if (current != null && dispatched) {
            current = null;
            status = "error: 识别进程已退出";
        }
    }

    boolean closed(long token) {
        return current == null || current.token() != token;
    }

    String status() {
        return status;
    }

    String snapshot() {
        return snapshot;
    }

    boolean available() {
        return remote != null;
    }

    boolean isHistoryEnabled() {
        return historyEnabled;
    }

    void setCacheEnabled(boolean enabled) {
        cacheEnabled = enabled;
        if (remote == null) return;
        try {
            remote.setCacheEnabled(enabled);
        } catch (RemoteException e) {
            Log.w(TAG, "Cannot apply recognizer cache setting", e);
        }
    }

    boolean setHistoryEnabled(boolean enabled) {
        IRecognitionWorker worker = remote;
        if (worker == null) return false;
        try {
            return worker.setHistoryEnabled(enabled);
        } catch (RemoteException e) {
            Log.w(TAG, "Cannot apply recognizer history setting", e);
            return false;
        }
    }
}
