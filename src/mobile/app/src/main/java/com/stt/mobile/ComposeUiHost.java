package com.stt.mobile;

/**
 * Narrow UI boundary between the Compose screen and the existing Java/native
 * service controller.
 */
public interface ComposeUiHost {
    String getSnapshotJson();

    void start();

    void stop();

    void setCacheEnabled(boolean enabled);

    void setLocalHistoryEnabled(boolean enabled);

    void clearLog();

    void setBackendPolicy(String policy);

    void importModelPack();
}
