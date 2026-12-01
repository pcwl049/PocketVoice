#include "qwen3_ar1_utterance_vote.h"

#include <cassert>
#include <initializer_list>
#include <stdexcept>
#include <vector>

int __android_log_print(int, const char*, const char*, ...) { return 0; }

namespace {

enum Step { Create, Cool, Turbo, Latency, Poll, Reset, Nominal, Destroy };
std::vector<Step> observed;
std::vector<Step> failures;
AThermalStatus thermalStatus = ATHERMAL_STATUS_NONE;
constexpr uint32_t voteId = 7;

Qnn_ErrorHandle_t record(Step step) {
    observed.push_back(step);
    if (!failures.empty() && failures.front() == step) {
        failures.erase(failures.begin());
        return QNN_COMMON_ERROR_GENERAL;
    }
    return QNN_SUCCESS;
}

Qnn_ErrorHandle_t create(uint32_t device, uint32_t core, uint32_t* id) {
    assert(device == 0 && core == 0);
    *id = voteId;
    return record(Create);
}

Qnn_ErrorHandle_t destroy(uint32_t id) {
    assert(id == voteId);
    return record(Destroy);
}

Qnn_ErrorHandle_t configure(uint32_t id, const QnnHtpPerfInfrastructure_PowerConfig_t** options) {
    assert(id == voteId && options[0] && !options[1]);
    const auto& config = *options[0];
    switch (config.option) {
    case QNN_HTP_PERF_INFRASTRUCTURE_POWER_CONFIGOPTION_DCVS_V3: {
        const auto& clock = config.dcvsV3Config;
        const auto corner = clock.coreVoltageCornerTarget;
        assert(clock.contextId == voteId && clock.coreVoltageCornerMin == corner);
        assert(clock.coreVoltageCornerMax == corner && clock.busVoltageCornerMin == corner);
        assert(clock.busVoltageCornerTarget == corner && clock.busVoltageCornerMax == corner);
        assert(corner == DCVS_VOLTAGE_VCORNER_TURBO || corner == DCVS_VOLTAGE_VCORNER_NOM);
        return record(corner == DCVS_VOLTAGE_VCORNER_TURBO ? Turbo : Nominal);
    }
    case QNN_HTP_PERF_INFRASTRUCTURE_POWER_CONFIGOPTION_RPC_CONTROL_LATENCY:
        assert(config.rpcControlLatencyConfig == 100);
        return record(Latency);
    case QNN_HTP_PERF_INFRASTRUCTURE_POWER_CONFIGOPTION_RPC_POLLING_TIME:
        assert(config.rpcPollingTimeConfig == 0 || config.rpcPollingTimeConfig == 9999);
        return record(config.rpcPollingTimeConfig ? Poll : Reset);
    default:
        throw std::logic_error("unexpected QNN power config");
    }
}

Qnn_ErrorHandle_t getInfrastructure(const QnnDevice_Infrastructure_t* out) {
    static _QnnDevice_Infrastructure_t infrastructure{};
    infrastructure.infraType = QNN_HTP_DEVICE_INFRASTRUCTURE_TYPE_PERF;
    infrastructure.perfInfra.createPowerConfigId = create;
    infrastructure.perfInfra.setPowerConfig = configure;
    infrastructure.perfInfra.destroyPowerConfigId = destroy;
    *const_cast<QnnDevice_Infrastructure_t*>(out) = &infrastructure;
    return QNN_SUCCESS;
}

AThermalStatus sample() {
    record(Cool);
    return thermalStatus;
}

void verify(std::initializer_list<Step> expected) {
    assert(observed == std::vector<Step>(expected));
    assert(failures.empty());
    observed.clear();
}

}

int main() {
    for (auto status : {ATHERMAL_STATUS_NONE, ATHERMAL_STATUS_LIGHT}) {
        thermalStatus = status;
        { stt::UtteranceVote vote(getInfrastructure, sample, false, false); }
        verify({Create, Cool, Turbo, Latency, Poll, Reset, Destroy});
    }

    for (auto status : {ATHERMAL_STATUS_MODERATE, ATHERMAL_STATUS_SEVERE, ATHERMAL_STATUS_ERROR}) {
        thermalStatus = status;
        { stt::UtteranceVote vote(getInfrastructure, sample, false, false); }
        verify({Create, Cool, Nominal, Destroy});
    }

    thermalStatus = ATHERMAL_STATUS_NONE;
    { stt::UtteranceVote vote(getInfrastructure, sample, true, false); }
    verify({Create, Nominal, Destroy});
    { stt::UtteranceVote vote(getInfrastructure, sample, false, true); }
    verify({Create, Cool, Turbo, Destroy});
    { stt::UtteranceVote vote(nullptr, sample, false, false); }
    verify({});

    failures = {Create};
    { stt::UtteranceVote vote(getInfrastructure, sample, false, false); }
    verify({Create});
    failures = {Turbo};
    { stt::UtteranceVote vote(getInfrastructure, sample, false, false); }
    verify({Create, Cool, Turbo, Nominal, Destroy});
    failures = {Latency};
    { stt::UtteranceVote vote(getInfrastructure, sample, false, false); }
    verify({Create, Cool, Turbo, Latency, Nominal, Destroy});
    failures = {Poll};
    { stt::UtteranceVote vote(getInfrastructure, sample, false, false); }
    verify({Create, Cool, Turbo, Latency, Poll, Reset, Nominal, Destroy});
    failures = {Poll, Reset};
    { stt::UtteranceVote vote(getInfrastructure, sample, false, false); }
    verify({Create, Cool, Turbo, Latency, Poll, Reset, Nominal, Reset, Destroy});

    struct DecodeFailure {};
    try {
        stt::UtteranceVote vote(getInfrastructure, sample, false, false);
        throw DecodeFailure{};
    } catch (const DecodeFailure&) {
        verify({Create, Cool, Turbo, Latency, Poll, Reset, Destroy});
    }
}
