const assert = require("assert");
const fs = require("fs");
const path = require("path");

// The sherpa QNN path (SenseVoice QNN / Paraformer QNN) writes an HTP backend
// extensions config at init time. soc_id/dsp_arch must match the target device
// by default (SM8735 = soc 85 / v73) while still allowing per-model overrides
// via files or env, mirroring qnn_vtcm_mb.txt.
const engineSource = fs.readFileSync(
  path.join(__dirname, "..", "src", "mobile", "app", "src", "main", "cpp", "stt_engine.cpp"),
  "utf8",
);

assert(
  engineSource.includes("qnn_soc_id.txt") && engineSource.includes("STT_QNN_SOC_ID"),
  "HTP config should accept soc_id overrides from qnn_soc_id.txt or STT_QNN_SOC_ID",
);
assert(
  engineSource.includes("qnn_dsp_arch.txt") && engineSource.includes("STT_QNN_DSP_ARCH"),
  "HTP config should accept dsp_arch overrides from qnn_dsp_arch.txt or STT_QNN_DSP_ARCH",
);
assert(
  !/"soc_id": \d+/.test(engineSource) && !/"dsp_arch": "\w+"/.test(engineSource),
  "HTP config writer must not hardcode soc_id/dsp_arch literals",
);
assert(
  /return 85;/.test(engineSource) &&
    /return "v73";/.test(engineSource) &&
    /if \(!raw \|\| !\*raw\) return 8;/.test(engineSource),
  "Default soc_id=85, dsp_arch=v73, and vtcm_mb=8 must match SM8735",
);
assert(
  engineSource.includes("readQnnSocId(modelDir)") &&
    engineSource.includes("readQnnDspArch(modelDir)"),
  "writeQnnHtpConfig should consume the override helpers",
);

console.log("qnn_htp_config_override tests passed");
