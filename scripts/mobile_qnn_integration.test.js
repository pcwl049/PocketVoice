const assert = require("assert");
const fs = require("fs");
const path = require("path");

const root = path.resolve(__dirname, "..");
const cmake = fs.readFileSync(
  path.join(root, "src/mobile/app/src/main/cpp/CMakeLists.txt"),
  "utf8",
);
const buildScript = fs.readFileSync(path.join(root, "scripts/build_mobile_apk.bat"), "utf8");
const linuxCpuBuildScript = fs.readFileSync(
  path.join(root, "scripts/build_mobile_apk_linux.sh"),
  "utf8",
);
const linuxQnnBuildScript = fs.readFileSync(
  path.join(root, "scripts/build_mobile_apk_qnn_linux.sh"),
  "utf8",
);
const pushQnnModelScript = fs.readFileSync(
  path.join(root, "scripts/push_sensevoice_qnn_model.bat"),
  "utf8",
);
const engineHeader = fs.readFileSync(
  path.join(root, "src/mobile/app/src/main/cpp/stt_engine.h"),
  "utf8",
);
const engineSource = fs.readFileSync(
  path.join(root, "src/mobile/app/src/main/cpp/stt_engine.cpp"),
  "utf8",
);
const zipformerQnnSource = fs.readFileSync(
  path.join(
    root,
    "third_party/sherpa-onnx-src/sherpa-onnx/csrc/qnn/offline-zipformer-ctc-model-qnn.cc",
  ),
  "utf8",
);
const jniBridge = fs.readFileSync(
  path.join(root, "src/mobile/app/src/main/cpp/jni_bridge.cpp"),
  "utf8",
);
const networkSource = fs.readFileSync(
  path.join(root, "src/mobile/app/src/main/cpp/network.cpp"),
  "utf8",
);
const mainActivity = fs.readFileSync(
  path.join(root, "src/mobile/app/src/main/java/com/stt/mobile/MainActivity.java"),
  "utf8",
);
const composeUiPath = path.join(
  root,
  "src/mobile/app/src/main/kotlin/com/stt/mobile/ComposeUi.kt",
);
const composeSettingsPath = path.join(
  root,
  "src/mobile/app/src/main/kotlin/com/stt/mobile/V4Settings.kt",
);
const composeUi =
  fs.readFileSync(composeUiPath, "utf8") +
  (fs.existsSync(composeSettingsPath) ? fs.readFileSync(composeSettingsPath, "utf8") : "");
const composeHostPath = path.join(
  root,
  "src/mobile/app/src/main/java/com/stt/mobile/ComposeUiHost.java",
);
const composeHost = fs.readFileSync(composeHostPath, "utf8");
const appBuildGradlePath = path.join(root, "src/mobile/app/build.gradle");
const appBuildGradle = fs.readFileSync(appBuildGradlePath, "utf8");
const foregroundServicePath = path.join(root, "src/mobile/app/src/main/java/com/stt/mobile/SttForegroundService.java");
const foregroundService = fs.existsSync(foregroundServicePath) ? fs.readFileSync(foregroundServicePath, "utf8") : "";
const manifest = fs.readFileSync(
  path.join(root, "src/mobile/app/src/main/AndroidManifest.xml"),
  "utf8",
);
const androidStyles = fs.readFileSync(
  path.join(root, "src/mobile/app/src/main/res/values/styles.xml"),
  "utf8",
);
const uiIndexPath = path.join(root, "src/mobile/app/src/main/assets/ui/index.html");
const uiStylesPath = path.join(root, "src/mobile/app/src/main/assets/ui/styles.css");
const uiAppPath = path.join(root, "src/mobile/app/src/main/assets/ui/app.js");

assert(
  cmake.includes("STT_USE_QNN") && cmake.includes("${ANDROID_ABI}-qnn"),
  "Android CMake should support STT_USE_QNN and the arm64-v8a-qnn lib directory",
);
assert(
  cmake.includes("audio_job_queue.cpp") && cmake.includes("audio_job_queue.h"),
  "Android CMake should build the native audio job queue",
);
assert(
  buildScript.includes('set "USE_QNN=1"') &&
    buildScript.includes("--cpu") &&
    buildScript.includes("gradlew.bat") &&
    buildScript.includes(":app:assembleDebug") &&
    buildScript.includes("-PsttUseQnn=%CMAKE_QNN_ARG%") &&
    buildScript.includes("src\\main\\jniLibs") &&
    buildScript.includes("stage_android_qairt.js") &&
    buildScript.includes("sensevoice-act16-fixed-prompt-expanded-preserve-layout-restrict") &&
    buildScript.includes("models\\sensevoice\\libmodel.so") &&
    buildScript.includes("STT_SKIP_QNN_LIBMODEL_REPAIR"),
  "APK build script should build the Kotlin/Compose app through Gradle and stage QNN runtime/model libraries",
);
assert(
  linuxCpuBuildScript.includes(":app:assembleDebug") &&
    linuxCpuBuildScript.includes("-PsttUseQnn=false") &&
    linuxCpuBuildScript.includes("rm -rf \"$APP_DIR/src/main/jniLibs\"") &&
    linuxQnnBuildScript.includes(":app:assembleDebug") &&
    linuxQnnBuildScript.includes("-PsttUseQnn=true") &&
    linuxQnnBuildScript.includes("stage_android_qairt.js") &&
    linuxQnnBuildScript.includes("STT_SKIP_QNN_LIBMODEL_REPAIR"),
  "Linux Android build scripts should use the Compose Gradle build and stage the correct CPU/QNN libraries",
);
assert(
  engineHeader.includes("SenseVoiceQnn"),
  "BackendType should include SenseVoiceQnn",
);
assert(
  engineSource.includes("sensevoice_qnn") &&
    engineSource.includes("SherpaOnnxCreateOfflineRecognizer") &&
    engineSource.includes("SherpaOnnxAcceptWaveformOffline") &&
    engineSource.includes("qnn_backend_lib") &&
    engineSource.includes("qnn_context_binary") &&
    engineSource.includes("qnn_system_lib") &&
    engineSource.includes("STT_QNN_VTCM_MB") &&
    engineSource.includes("qnn_vtcm_mb.txt") &&
    engineSource.includes("vtcm_mb"),
  "STT engine should implement the SenseVoice QNN offline recognizer path",
);
assert(
  engineSource.includes("readCpuFallbackThreads") &&
    engineSource.includes("cpu_threads.txt") &&
    engineSource.includes("STT_CPU_FALLBACK_THREADS") &&
    engineSource.includes("return 2") &&
    engineSource.includes("return 4") &&
    engineSource.includes("CPU fallback threads"),
  "STT engine should clamp CPU fallback recognizer threads to the 2-4 range",
);
assert(
  foregroundService.includes('new File(root, "sensevoice")') &&
    foregroundService.includes('new File(sensevoice, "model.bin")') &&
    foregroundService.includes('new File(sensevoice, "libmodel.so")') &&
    mainActivity.includes("SttForegroundService.resolveModelDir(this, getBackendPolicy())"),
  "The service and the Activity preview should use the same SenseVoice model selector",
);
assert(
    mainActivity.includes("extends ComponentActivity") &&
    mainActivity.includes("APP_BACKGROUND") &&
    mainActivity.includes("ComposeUi.createView") &&
    mainActivity.includes("new ComposeUiHost") &&
    mainActivity.includes("getSnapshotJson") &&
    mainActivity.includes("setContentView") &&
    mainActivity.includes("SYSTEM_UI_FLAG_LAYOUT_FULLSCREEN") &&
    mainActivity.includes("SYSTEM_UI_FLAG_LIGHT_STATUS_BAR") &&
    mainActivity.includes("SYSTEM_UI_FLAG_LIGHT_NAVIGATION_BAR") &&
    !mainActivity.includes("SYSTEM_UI_FLAG_IMMERSIVE_STICKY") &&
    mainActivity.includes("setDecorFitsSystemWindows(false)") &&
    mainActivity.includes("setNavigationBarContrastEnforced(false)") &&
    mainActivity.includes("LAYOUT_IN_DISPLAY_CUTOUT_MODE_SHORT_EDGES") &&
    mainActivity.includes("onWindowFocusChanged") &&
    !mainActivity.includes("new WebView") &&
    !mainActivity.includes("addJavascriptInterface") &&
    !mainActivity.includes("@JavascriptInterface") &&
    !mainActivity.includes("file:///android_asset/ui/index.html"),
  "MainActivity should host Compose with visible light system bars and edge-to-edge insets",
);
assert(
  composeHost.includes("getSnapshotJson") &&
    composeHost.includes("setBackendPolicy") &&
    composeHost.includes("importModelPack"),
  "ComposeUiHost should define the controller boundary used by the Compose UI",
);
assert(
  fs.existsSync(composeUiPath) &&
    composeUi.includes("androidx.compose") &&
    composeUi.includes("ComposeView") &&
    composeUi.includes("LaunchedEffect") &&
    (composeUi.includes("delay(500)") || composeUi.includes("delay(250)")) &&
    composeUi.includes("BackHandler") &&
    composeUi.includes("safeDrawingPadding") &&
    composeUi.includes('SingleEngineRow("Zipformer"') &&
    composeUi.includes("experimental = true") &&
    composeUi.includes("host.start()") &&
    composeUi.includes("host.stop()") &&
    composeUi.includes("host::setCacheEnabled") &&
    composeUi.includes("host.clearLog") &&
    composeUi.includes("host.setBackendPolicy") &&
    composeUi.includes("host::importModelPack"),
  "Compose UI should render the dashboard, poll runtime state, expose every controller action, and mark Zipformer experimental",
);
assert(
  composeUi.includes("PaperCard") &&
    composeUi.includes("LiveStatusRow") &&
    !composeUi.includes("ModalBottomSheet") &&
    !composeUi.includes("V4Creature("),
  "The UI should use native PaperCard surfaces and LiveStatusRow without legacy WebView or ModalBottomSheet",
);
assert(
  composeUi.includes('"standard"') &&
    composeUi.includes('"firered"') &&
    composeUi.includes('"firered_qnn"') &&
    composeUi.includes('"mixed"') &&
    composeUi.includes('"fast"') &&
    composeUi.includes('"rescue"') &&
    composeUi.includes('"zipformer_qnn"') &&
    composeUi.includes('"auto"'),
  "Grouped model controls should preserve all eight existing backend policies",
);
assert(
  appBuildGradle.includes("org.jetbrains.kotlin.android") &&
    appBuildGradle.includes("compose true") &&
    appBuildGradle.includes("kotlinCompilerExtensionVersion '1.5.1'") &&
    appBuildGradle.includes("compose-bom:2023.08.00") &&
    appBuildGradle.includes("activity-compose:1.8.0") &&
    appBuildGradle.includes("jniLibs.srcDirs") &&
    appBuildGradle.includes("STT_USE_QNN"),
  "Android Gradle configuration should compile Kotlin/Compose and preserve the QNN CMake switch",
);
assert(
  mainActivity.includes("Manifest.permission.POST_NOTIFICATIONS") &&
    mainActivity.includes("requestPermissions") &&
    mainActivity.includes("SttForegroundService.start") &&
    mainActivity.includes("SttForegroundService.stop") &&
    mainActivity.includes("SttForegroundService.getStatus()") &&
    mainActivity.includes("SttForegroundService.isActive()") &&
    !mainActivity.includes("if (started) SttForegroundService.stop(this)") &&
    !mainActivity.includes("if (started) nativeStop()"),
  "MainActivity should request notification permission and delegate long-running STT work to the foreground service without stopping it on Activity destruction",
);
assert(
  fs.existsSync(foregroundServicePath) &&
    foregroundService.includes("extends Service") &&
    foregroundService.includes("startForeground") &&
    foregroundService.includes("FOREGROUND_SERVICE_TYPE_DATA_SYNC") &&
    foregroundService.includes("NotificationChannel") &&
    foregroundService.includes("PowerManager.PARTIAL_WAKE_LOCK") &&
    foregroundService.includes("setReferenceCounted(false)") &&
    foregroundService.includes("wakeLock.release()") &&
    foregroundService.includes("START_STICKY") &&
    foregroundService.includes("MainActivity.nativeInit") &&
    foregroundService.includes("MainActivity.nativeStart") &&
    foregroundService.includes("MainActivity.nativeStop") &&
    foregroundService.includes("libmodel.so.meta") &&
    foregroundService.includes("modelFingerprint") &&
    foregroundService.includes("modelChanged") &&
    foregroundService.includes('modelDir.contains("zipformer")') &&
    foregroundService.includes("Deleted stale Zipformer QNN context binary"),
  "SttForegroundService should keep the native STT server alive with a foreground notification and partial wake lock",
);
assert(
  mainActivity.includes("lastLoggedStatus") &&
    mainActivity.includes("Status: ") &&
    mainActivity.includes("lastLoggedStatus = status") &&
    mainActivity.includes("SttForegroundService.restartForPolicy(this)") &&
    !mainActivity.includes("pendingPolicyRestart") &&
    /if \(restartRequested && !userStopRequested && !destroyed\)[\s\S]*prepareRecognition\(null, true\)/.test(foregroundService) &&
    /nativeStatus\.equals\("running"\)[\s\S]*status = "running"/.test(foregroundService) &&
    /new Thread\(\(\) -> \{\s*MainActivity\.nativeStop\(\);\s*ModelPackImport\.releaseEngine\(\);\s*handler\.post\(\(\) -> completeStop\(finalStatus\)\)/.test(foregroundService) &&
    !mainActivity.includes("addLog(\"[status] \" + status)") &&
    !mainActivity.includes("requires:"),
  "The foreground service should publish native readiness and own restart after STOP completes off the UI thread",
);
assert(
  manifest.includes('android:theme="@style/AppTheme"') &&
    manifest.includes('android:versionCode="1"') &&
    manifest.includes('android:minSdkVersion="24"') &&
    manifest.includes('android:targetSdkVersion="34"') &&
    manifest.includes('android.permission.FOREGROUND_SERVICE') &&
    manifest.includes('android.permission.FOREGROUND_SERVICE_DATA_SYNC') &&
    manifest.includes('android.permission.POST_NOTIFICATIONS') &&
    manifest.includes('android.permission.WAKE_LOCK') &&
    manifest.includes('android:name=".SttForegroundService"') &&
    manifest.includes('android:foregroundServiceType="dataSync"') &&
    androidStyles.includes("windowNoTitle") &&
    androidStyles.includes('name="android:windowFullscreen">false') &&
    androidStyles.includes("NoActionBar"),
  "Android Compose activity should use a no-title theme with visible system bars",
);
assert(fs.existsSync(uiIndexPath), "WebView UI should include index.html asset");
assert(fs.existsSync(uiStylesPath), "WebView UI should include styles.css asset");
assert(fs.existsSync(uiAppPath), "WebView UI should include app.js asset");
const uiIndex = fs.existsSync(uiIndexPath) ? fs.readFileSync(uiIndexPath, "utf8") : "";
const uiStyles = fs.existsSync(uiStylesPath) ? fs.readFileSync(uiStylesPath, "utf8") : "";
const uiApp = fs.existsSync(uiAppPath) ? fs.readFileSync(uiAppPath, "utf8") : "";
assert(
  uiIndex.includes("PocketVoice") &&
    !uiIndex.includes("VRChat ChatBox STT") &&
    !uiIndex.includes("Voice Bridge") &&
    uiIndex.includes("data-cache-toggle") &&
    uiIndex.includes("user-scalable=no") &&
    uiIndex.includes("maximum-scale=1") &&
    uiIndex.includes("styles.css") &&
    uiIndex.includes("app.js"),
  "WebView HTML should use PocketVoice branding, prevent viewport zoom, and load local CSS/JS",
);
assert(
  uiStyles.includes("prefers-reduced-motion") &&
    (uiStyles.includes("room-light-a") || uiStyles.includes(".ambient")) &&
    uiStyles.includes("background: var(--bg)") &&
    uiStyles.includes("width: 100%") &&
    uiStyles.includes("overflow-wrap: anywhere") &&
    uiStyles.includes("flex: 0 0 auto") &&
    uiStyles.includes(".log-panel") &&
    uiStyles.includes("flex: 1 1 166px") &&
    !uiStyles.includes("margin-top: auto") &&
    !uiStyles.includes("box-shadow: 0 0"),
  "WebView CSS should include low-motion ambient background and avoid auto-pushed dead space",
);
assert(
  uiApp.includes("window.STT") &&
    uiApp.includes("getSnapshot") &&
    uiApp.includes("formatBackend") &&
    uiApp.includes("cpuFallback") &&
    uiApp.includes("setCacheEnabled") &&
    uiApp.includes("setInterval") &&
    uiApp.includes("500") &&
    uiApp.includes('status === "stopped"') &&
    (uiApp.includes("\\u7b49\\u5f85") || uiApp.includes("等待")),
  "WebView JS should poll the STT bridge snapshot for status updates",
);
assert(
    jniBridge.includes("ADSP_LIBRARY_PATH") &&
    jniBridge.includes("nativeSetRecognitionCacheEnabled") &&
    jniBridge.includes("setBackendSnapshot") &&
    jniBridge.includes("cpuFallback") &&
    jniBridge.includes("setenv"),
  "Native init should set ADSP_LIBRARY_PATH and expose the actual recognizer backend in runtime snapshots",
);
assert(
  jniBridge.includes("audio_job_queue.h") &&
    jniBridge.includes("AudioJobQueue") &&
    jniBridge.includes("recognizerWorker") &&
    jniBridge.includes("tryPush") &&
    jniBridge.includes("waitPop") &&
    jniBridge.includes("Audio queue full"),
  "JNI bridge should queue audio on the network thread and recognize on a worker thread",
);
assert(
  jniBridge.includes("audio.segment_id") &&
    networkSource.includes("FLAG_HAS_SEGMENT_ID") &&
    networkSource.includes("message->segment_id") &&
    networkSource.includes("request.segment_id") &&
    /wire::encodeText\(text,[^\n]+segmentId\)/.test(networkSource),
  "Android native transport should parse audio segment ids and return them with text responses",
);
const stopNetwork = networkSource.match(/void NetworkServer::stop\(\) \{[\s\S]*?^\}/m)?.[0] ?? "";
const closeNetworkClient =
  networkSource.match(/void NetworkServer::closeClientIfCurrent\(int clientSocket\) \{[\s\S]*?^\}/m)?.[0] ?? "";
const retireNetworkClient = networkSource.match(/void NetworkServer::retireClient\(\) \{[\s\S]*?^\}/m)?.[0] ?? "";
const listenerShutdown = stopNetwork.indexOf("shutdown(m_impl->serverSocket, SHUT_RDWR)");
const clientRetire = stopNetwork.indexOf("retireClient()");
const acceptJoin = stopNetwork.indexOf("m_acceptThread.join()");
const clientJoin = stopNetwork.indexOf("m_clientThread.join()");
assert(
  listenerShutdown >= 0 &&
    clientRetire >= 0 &&
    retireNetworkClient.includes("shutdown(m_clientSocket, SHUT_RDWR)") &&
    acceptJoin > Math.max(listenerShutdown, clientRetire) &&
    clientJoin > acceptJoin &&
    stopNetwork.slice(0, clientRetire).includes("lock(m_clientMutex)") &&
    networkSource.includes("closeClientIfCurrent(clientSocket)") &&
    /lock\(m_clientMutex\)[\s\S]*?m_clientSocket == clientSocket[\s\S]*?close\(m_clientSocket\)/.test(closeNetworkClient),
  "NetworkServer should shutdown sockets before joining worker threads and close client sockets through the shared lock",
);
assert(
  pushQnnModelScript.includes("model.bin or") &&
    pushQnnModelScript.includes("libmodel.so") &&
    pushQnnModelScript.includes("rm -f") &&
    pushQnnModelScript.includes("DEVICE_DIR%/model.bin") &&
    pushQnnModelScript.includes("DEVICE_DIR%/libmodel.so") &&
    pushQnnModelScript.includes("STT_QNN_VTCM_MB") &&
    pushQnnModelScript.includes("qnn_vtcm_mb.txt") &&
    pushQnnModelScript.includes("STT_SENSEVOICE_QNN_LIBMODEL") &&
    pushQnnModelScript.includes("STT_SENSEVOICE_QNN_LIBMODEL_FIRST"),
  "SenseVoice QNN push script should support libmodel.so first-run context generation and push vtcm tuning",
);
assert(
  zipformerQnnSource.includes("kOverlapFrames") &&
    zipformerQnnSource.includes("fixed QNN windows") &&
    zipformerQnnSource.includes("valid_output_frames") &&
    !zipformerQnnSource.includes("Truncate it to"),
  "Zipformer QNN must stitch fixed-window logits instead of truncating long utterances",
);

const qnnSuite = fs.readFileSync(path.join(root, "scripts/test_qnn_pc_wav_suite.bat"), "utf8");
assert(
  qnnSuite.includes("sensevoice-act16-fixed-prompt-expanded-preserve-layout-restrict") &&
    qnnSuite.includes("STT_SKIP_QNN_LIBMODEL_REPAIR=1") &&
    qnnSuite.includes("STT_SENSEVOICE_QNN_LIBMODEL_FIRST=1"),
  "QNN PC WAV suite should use the verified act16 fixed-prompt model library",
);

console.log("mobile_qnn_integration tests passed");
