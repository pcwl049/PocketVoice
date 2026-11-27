// FireRedASR2-CTC via QNN model-lib (context binary) on HTP.
//
// Loads the converter-generated libmodel.so (QnnModel_composeGraphs) and runs
// the single-input (x [1, 1030, 80]) / single-output (log_probs [1, 256, 8667])
// CTC model directly on the HTP device. This bypasses the ORT QNN EP entirely,
// which cannot validate the staticized FireRed graph (Slice/Gather/Reshape on
// int8 activations are rejected by the 2.32 op package).
//
// Model contract (converted with QAIRT 2.32 + act16 + int8 weights):
//   input  x        : float32 [1, 1030, 80]   (NTF fbank, CMVN applied)
//   output log_probs: float32 [1, 256, 8667]  (4x time downsampled, CTC greedy)
// The time axis is fixed at 1030 frames (zero-padded); log_probs_len is not an
// output (the fixed-window app computes ceil(realT/4) itself).
#ifndef STT_MOBILE_FIRE_RED_QNN_MODEL_LIB_BACKEND_H_
#define STT_MOBILE_FIRE_RED_QNN_MODEL_LIB_BACKEND_H_

#include <memory>
#include <string>
#include <vector>
#include <cstdint>

namespace stt {

class FireRedQnnModelLibBackend {
public:
    FireRedQnnModelLibBackend();
    ~FireRedQnnModelLibBackend();

    // Optional per-model qnn_ep_options.json bools (all default false):
    // context_binary_cache, dlbc_weights, vtcm_retention, cached_weights.
    // With today's Android model-copy flow, provision this file directly in
    // the resolved private fire_red_qnn_ml directory. Cache writes occur there.
    // modelDir: directory containing libmodel.so + tokens.txt.
    // qnnLibDir: directory containing libQnnHtp.so etc. (qnn-runtime).
    bool init(const std::string& modelDir, const std::string& qnnLibDir);

    // fbank: [frames x 80] float features (CMVN applied, real frame count)
    // available in `frames`; padded/truncated to the static 1030 window here.
    bool recognize(const float* fbank, int frames, std::string* text);

    bool isInitialized() const;
    const std::string& backendName() const;
    int lastDecodeMs() const;
    bool qnnActive() const;
    bool cmvn(const float** mean, const float** invStd, int* dim) const;
    void release();

private:
    struct Impl;
    std::unique_ptr<Impl> m_impl;
};

}  // namespace stt

#endif  // STT_MOBILE_FIRE_RED_QNN_MODEL_LIB_BACKEND_H_