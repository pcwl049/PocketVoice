#include "qwen3_ar1_utterance_vote.h"

#include <cassert>
#include <cstdarg>
#include <cstdio>
#include <initializer_list>
#include <stdexcept>
#include <string>
#include <string_view>
#include <vector>

static std::vector<std::string> decisions;

int __android_log_print(int, const char*, const char* format, ...) {
    if (!std::string_view(format).starts_with("HTP decision: ")) return 0;
    char message[192];
    va_list args;
    va_start(args, format);
    const auto length = std::vsnprintf(message, sizeof(message), format, args);
    va_end(args);
    assert(length > 0 && static_cast<size_t>(length) < sizeof(message));
    decisions.emplace_back(message);
    return length;
}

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

void verify(std::initializer_list<Step> expected, std::string_view decision = {}) {
    assert(observed == std::vector<Step>(expected));
    assert(failures.empty());
    if (decision.empty()) {
        assert(decisions.empty());
    } else {
        assert(decisions.size() == 1 && decisions.front() == std::string("HTP decision: ") + std::string(decision));
    }
    decisions.clear();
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
    { stt::UtteranceVote vote(nullptr, sample, false, false, true); }
    verify({}, "thermal=-1 reason=perf_unavailable vote=none polling_us=0");

    failures = {Create};
    { stt::UtteranceVote vote(getInfrastructure, sample, false, false, true); }
    verify({Create}, "thermal=-1 reason=config_unavailable vote=none polling_us=0");
    failures = {Turbo};
    { stt::UtteranceVote vote(getInfrastructure, sample, false, false, true); }
    verify({Create, Cool, Turbo, Nominal, Destroy},
           "thermal=0 reason=turbo_vote_rejected vote=nominal polling_us=0");
    failures = {Latency};
    { stt::UtteranceVote vote(getInfrastructure, sample, false, false, true); }
    verify({Create, Cool, Turbo, Latency, Nominal, Destroy},
           "thermal=0 reason=rpc_latency_rejected vote=nominal polling_us=0");
    failures = {Poll};
    { stt::UtteranceVote vote(getInfrastructure, sample, false, false); }
    verify({Create, Cool, Turbo, Latency, Poll, Reset, Nominal, Destroy});
    failures = {Poll, Reset};
    { stt::UtteranceVote vote(getInfrastructure, sample, false, false); }
    verify({Create, Cool, Turbo, Latency, Poll, Reset, Nominal, Reset, Destroy});

    thermalStatus = ATHERMAL_STATUS_MODERATE;
    { stt::UtteranceVote vote(getInfrastructure, sample, false, true, true); }
    verify({Create, Cool, Nominal, Destroy}, "thermal=2 reason=thermal_state vote=nominal polling_us=0");
    thermalStatus = ATHERMAL_STATUS_ERROR;
    { stt::UtteranceVote vote(getInfrastructure, sample, false, false, true); }
    verify({Create, Cool, Nominal, Destroy}, "thermal=-1 reason=thermal_read_failed vote=nominal polling_us=0");
    { stt::UtteranceVote vote(getInfrastructure, sample, true, false, true); }
    verify({Create, Nominal, Destroy}, "thermal=-1 reason=forced_nominal vote=nominal polling_us=0");
    thermalStatus = ATHERMAL_STATUS_NONE;
    { stt::UtteranceVote vote(getInfrastructure, sample, false, true, true); }
    verify({Create, Cool, Turbo, Destroy}, "thermal=0 reason=polling_disabled vote=turbo polling_us=0");
    failures = {Poll, Reset};
    { stt::UtteranceVote vote(getInfrastructure, sample, false, false, true); }
    verify({Create, Cool, Turbo, Latency, Poll, Reset, Nominal, Reset, Destroy},
           "thermal=0 reason=rpc_polling_rejected vote=nominal polling_us=-1");

    struct DecodeFailure {};
    try {
        stt::UtteranceVote vote(getInfrastructure, sample, false, false);
        throw DecodeFailure{};
    } catch (const DecodeFailure&) {
        verify({Create, Cool, Turbo, Latency, Poll, Reset, Destroy});
    }
}
