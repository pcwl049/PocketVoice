package com.stt.mobile;

import com.stt.mobile.IRecognitionObserver;

interface IRecognitionWorker {
    oneway void observe(IRecognitionObserver observer);
    oneway void start(long attempt, String modelDir, String runtimeDir, boolean fireRedCpuOnly);
    oneway void stop(long attempt);
    oneway void terminate(long attempt);
    oneway void setCacheEnabled(boolean enabled);
    boolean setHistoryEnabled(boolean enabled);
}
