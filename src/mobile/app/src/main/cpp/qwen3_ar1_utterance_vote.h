#pragma once

#include <android/log.h>
#include <android/thermal.h>
#include <QnnInterface.h>
#include <HTP/QnnHtpDevice.h>

namespace stt {

class UtteranceVote {
public:
    UtteranceVote(QnnDevice_GetInfrastructureFn_t getInfrastructure, AThermalStatus (*getThermalStatus)(),
                  bool nominalOnly, bool disablePolling, bool traceEnabled = false) {
        const auto traceDecision = [traceEnabled](AThermalStatus status, const char* reason,
                                                   const char* vote, int pollingUs) {
            if (traceEnabled) {
                __android_log_print(ANDROID_LOG_INFO, logTag,
                                    "HTP decision: thermal=%d reason=%s vote=%s polling_us=%d",
                                    static_cast<int>(status), reason, vote, pollingUs);
            }
        };
        QnnDevice_Infrastructure_t infra = nullptr;
        if (!getInfrastructure ||
            getInfrastructure(&infra) != QNN_SUCCESS ||
            !infra || infra->infraType != QNN_HTP_DEVICE_INFRASTRUCTURE_TYPE_PERF) {
            traceDecision(ATHERMAL_STATUS_ERROR, "perf_unavailable", "none", 0);
            return;
        }
        perf_ = &infra->perfInfra;
        if (!perf_->createPowerConfigId || !perf_->setPowerConfig || !perf_->destroyPowerConfigId ||
            perf_->createPowerConfigId(0, 0, &id_) != QNN_SUCCESS) {
            perf_ = nullptr;
            traceDecision(ATHERMAL_STATUS_ERROR, "config_unavailable", "none", 0);
            return;
        }
        const auto thermalStatus = nominalOnly ? ATHERMAL_STATUS_ERROR : getThermalStatus();
        const bool turbo = thermalStatus == ATHERMAL_STATUS_NONE || thermalStatus == ATHERMAL_STATUS_LIGHT;
        const char* nominalReason = nominalOnly ? "forced_nominal" :
            thermalStatus == ATHERMAL_STATUS_ERROR ? "thermal_read_failed" : "thermal_state";
        if (turbo) nominalReason = "turbo_vote_rejected";
        if (turbo && clockVote(DCVS_VOLTAGE_VCORNER_TURBO)) {
            if (disablePolling) {
                __android_log_print(ANDROID_LOG_INFO, logTag, "HTP vote turbo, RPC polling disabled for validation");
                traceDecision(thermalStatus, "polling_disabled", "turbo", 0);
                return;
            }
            nominalReason = "rpc_latency_rejected";
            QnnHtpPerfInfrastructure_PowerConfig_t control{};
            control.option = QNN_HTP_PERF_INFRASTRUCTURE_POWER_CONFIGOPTION_RPC_CONTROL_LATENCY;
            control.rpcControlLatencyConfig = 100;
            if (apply(control)) {
                nominalReason = "rpc_polling_rejected";
                pollingRequested_ = true;
                if (poll(9999)) {
                    __android_log_print(ANDROID_LOG_INFO, logTag, "HTP vote turbo, RPC polling 9999 us");
                    traceDecision(thermalStatus, "thermal_state", "turbo", 9999);
                    return;
                }
                clearPolling();
            }
        }
        const bool accepted = clockVote(DCVS_VOLTAGE_VCORNER_NOM);
        __android_log_print(accepted ? ANDROID_LOG_INFO : ANDROID_LOG_WARN, logTag,
                            "HTP nominal vote %s", accepted ? "accepted" : "rejected");
        traceDecision(thermalStatus, nominalReason, accepted ? "nominal" : "nominal_rejected",
                      pollingRequested_ ? -1 : 0);
    }

    ~UtteranceVote() {
        if (!perf_) return;
        clearPolling();
        if (perf_->destroyPowerConfigId(id_) != QNN_SUCCESS) {
            __android_log_print(ANDROID_LOG_WARN, logTag, "Failed to release HTP vote");
        }
    }

    UtteranceVote(const UtteranceVote&) = delete;
    UtteranceVote& operator=(const UtteranceVote&) = delete;

private:
    static constexpr char logTag[] = "Qwen3Ar1";
    QnnHtpDevice_PerfInfrastructure_t* perf_ = nullptr;
    uint32_t id_ = 0;
    bool pollingRequested_ = false;

    bool apply(const QnnHtpPerfInfrastructure_PowerConfig_t& option) const {
        const QnnHtpPerfInfrastructure_PowerConfig_t* configs[] = {&option, nullptr};
        return perf_->setPowerConfig(id_, configs) == QNN_SUCCESS;
    }

    bool poll(uint32_t us) const {
        QnnHtpPerfInfrastructure_PowerConfig_t config{};
        config.option = QNN_HTP_PERF_INFRASTRUCTURE_POWER_CONFIGOPTION_RPC_POLLING_TIME;
        config.rpcPollingTimeConfig = us;
        return apply(config);
    }

    void clearPolling() {
        if (pollingRequested_) {
            pollingRequested_ = !poll(0);
            __android_log_print(pollingRequested_ ? ANDROID_LOG_WARN : ANDROID_LOG_INFO,
                                logTag, "HTP RPC polling reset %s", pollingRequested_ ? "failed" : "to 0");
        }
    }

    bool clockVote(QnnHtpPerfInfrastructure_VoltageCorner_t corner) const {
        QnnHtpPerfInfrastructure_PowerConfig_t config{};
        config.option = QNN_HTP_PERF_INFRASTRUCTURE_POWER_CONFIGOPTION_DCVS_V3;
        auto& vote = config.dcvsV3Config;
        vote.contextId = id_;
        vote.setDcvsEnable = 1;
        vote.dcvsEnable = 0;
        vote.powerMode = QNN_HTP_PERF_INFRASTRUCTURE_POWERMODE_PERFORMANCE_MODE;
        vote.setSleepLatency = 1;
        vote.sleepLatency = 40;
        vote.setBusParams = 1;
        vote.busVoltageCornerMin = vote.busVoltageCornerTarget = vote.busVoltageCornerMax = corner;
        vote.setCoreParams = 1;
        vote.coreVoltageCornerMin = vote.coreVoltageCornerTarget = vote.coreVoltageCornerMax = corner;
        return apply(config);
    }
};

}
