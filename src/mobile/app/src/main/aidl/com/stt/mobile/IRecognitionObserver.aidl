package com.stt.mobile;

oneway interface IRecognitionObserver {
    void stateChanged(long attempt, String status, String snapshot, boolean historyEnabled);
}
