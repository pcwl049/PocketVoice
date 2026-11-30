const fs = require("node:fs");
const path = require("node:path");

const qairtVersion = "2.52.1";
const androidLibraries = [
  "libQnnHtp.so",
  "libQnnHtpPrepare.so",
  "libQnnHtpV69CalculatorStub.so",
  "libQnnHtpV69Stub.so",
  "libQnnHtpV73Stub.so",
  "libQnnHtpV75CalculatorStub.so",
  "libQnnHtpV75Stub.so",
  "libQnnHtpV79Stub.so",
  "libQnnHtpV81CalculatorStub.so",
  "libQnnHtpV81Stub.so",
  "libQnnSystem.so",
];

try {
  const sdkRoot = process.env.QNN_SDK_ROOT || process.env.QAIRT_SDK_ROOT || process.env.QNN_SDK;
  const destination = process.argv[2];
  if (!sdkRoot || !destination) {
    throw new Error("Set QNN_SDK_ROOT to the QAIRT SDK and supply an Android JNI destination.");
  }

  const sdkManifest = fs.readFileSync(path.join(sdkRoot, "sdk.yaml"), "utf8");
  const version = sdkManifest.match(/^version:[^\S\r\n]*([^\s#]+)/m)?.[1];
  if (version !== qairtVersion) {
    throw new Error(`Expected QAIRT ${qairtVersion}, found ${version || "an unknown version"}.`);
  }

  const files = androidLibraries.map((name) => path.join(sdkRoot, "lib", "aarch64-android", name));
  files.push(path.join(sdkRoot, "lib", "hexagon-v73", "unsigned", "libQnnHtpV73Skel.so"));
  for (const file of files) {
    fs.accessSync(file, fs.constants.R_OK);
  }

  fs.mkdirSync(destination, { recursive: true });
  for (const file of files) {
    fs.copyFileSync(file, path.join(destination, path.basename(file)));
  }
  console.log(`Staged QAIRT ${qairtVersion} Android libraries and the matching v73 Skel.`);
} catch (error) {
  console.error(`[ERROR] ${error.message}`);
  process.exitCode = 1;
}
