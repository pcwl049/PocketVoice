#pragma once

#include <atomic>
#include <memory>
#include <optional>
#include <span>
#include <string>
#include <vector>

namespace stt {

class Qwen3Ar1Backend {
public:
    Qwen3Ar1Backend();
    ~Qwen3Ar1Backend();

    bool init(const std::string& modelDir, const std::string& runtimeDir);
    std::optional<std::vector<int>> transcribe(std::span<const float> audio, const std::atomic<bool>* keepRunning);

private:
    struct Impl;
    std::unique_ptr<Impl> impl_;
};

}
