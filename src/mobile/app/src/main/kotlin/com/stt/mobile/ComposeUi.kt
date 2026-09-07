package com.stt.mobile

import android.content.Context
import android.view.View
import androidx.compose.animation.AnimatedContent
import androidx.compose.animation.AnimatedVisibility
import androidx.compose.animation.ExperimentalAnimationApi
import androidx.compose.animation.fadeIn
import androidx.compose.animation.fadeOut
import androidx.compose.animation.slideInVertically
import androidx.compose.animation.togetherWith
import androidx.compose.animation.core.FastOutSlowInEasing
import androidx.compose.animation.core.RepeatMode
import androidx.compose.animation.core.animateFloat
import androidx.compose.animation.core.animateFloatAsState
import androidx.compose.animation.core.infiniteRepeatable
import androidx.compose.animation.core.rememberInfiniteTransition
import androidx.compose.animation.core.tween
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.interaction.MutableInteractionSource
import androidx.compose.foundation.interaction.collectIsPressedAsState
import androidx.compose.foundation.selection.selectable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.BoxScope
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ColumnScope
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.WindowInsets
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.navigationBars
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.systemBars
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.layout.windowInsetsPadding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.ModalBottomSheet
import androidx.compose.material3.rememberModalBottomSheetState
import androidx.compose.material3.Surface
import androidx.compose.material3.Switch
import androidx.compose.material3.SwitchDefaults
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.shadow
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.ui.geometry.Offset
import androidx.compose.foundation.LocalIndication
import androidx.compose.ui.platform.ComposeView
import androidx.compose.ui.platform.ViewCompositionStrategy
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.role
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import kotlinx.coroutines.delay
import kotlinx.coroutines.isActive
import org.json.JSONObject
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale

private object PocketColors {
    val background = Color(0xFF121313)
    val backgroundTop = Color(0xFF151615)
    val backgroundBottom = Color(0xFF101111)
    val panel = Color(0xE01E1F1E)
    val panelSoft = Color(0xD0272826)
    val line = Color(0x1AEFE9DC)
    val text = Color(0xFFF0EDE6)
    val muted = Color(0xFFAAA49A)
    val soft = Color(0xFFD5CBB8)
    val green = Color(0xFF9BBB8F)
    val greenDark = Color(0xFF132014)
    val warning = Color(0xFFD6B783)
    val danger = Color(0xFFD27A70)
    val shadow = Color(0x3D000000)
}

private val Mono = FontFamily.Monospace

private data class PocketSnapshot(
    val status: String = "stopped",
    val backend: String = "unknown",
    val cpuFallback: Boolean = false,
    val backendPolicy: String = "auto",
    val modelDir: String = "",
    val port: Int = 27000,
    val lastText: String = "",
    val lastAudioMs: Int = 0,
    val lastRecognizeMs: Int = 0,
    val totalRequests: Int = 0,
    val cacheHits: Int = 0,
    val cacheEnabled: Boolean = false,
    val importStatus: String = "",
    val lastError: String = "",
    val logs: List<String> = emptyList(),
)

private data class PolicyOption(
    val id: String,
    val title: String,
    val subtitle: String,
)

private val policyOptions = listOf(
    PolicyOption("auto", "自动", "按当前场景选择实际后端"),
    PolicyOption("standard", "标准中文", "SenseVoiceQnn"),
    PolicyOption("firered", "FireRed 精准", "FireRedASR2-Ctc"),
    PolicyOption("firered_qnn", "FireRed NPU", "FireRedASR2-Ctc Qnn"),
    PolicyOption("fast", "极速", "ParaformerQnn"),
    PolicyOption("mixed", "兼顾中英", "ParaformerXnnpack"),
    PolicyOption("rescue", "兼容兜底", "Qwen3AsrCpu"),
    PolicyOption("zipformer_qnn", "Zipformer（实验性）", "仅用于测试，不建议生产使用"),
)

object ComposeUi {
    @JvmStatic
    fun createView(context: Context, host: ComposeUiHost): View {
        return ComposeView(context).apply {
            setViewCompositionStrategy(
                ViewCompositionStrategy.DisposeOnViewTreeLifecycleDestroyed,
            )
            setContent {
                PocketVoiceApp(host)
            }
        }
    }
}

@Composable
private fun PocketVoiceApp(host: ComposeUiHost) {
    var snapshot by remember { mutableStateOf(readSnapshot(host)) }
    var settingsOpen by remember { mutableStateOf(false) }
    var stopRequested by remember { mutableStateOf(false) }

    LaunchedEffect(host) {
        while (isActive) {
            snapshot = readSnapshot(host)
            delay(500)
        }
    }

    LaunchedEffect(snapshot.status) {
        if (snapshot.status != "stopping") {
            stopRequested = false
        }
    }

    val stopping = snapshot.status == "stopping" || stopRequested

    Box(
        modifier = Modifier
            .fillMaxSize()
            .background(
                Brush.verticalGradient(
                    colors = listOf(
                        PocketColors.backgroundTop,
                        PocketColors.background,
                        PocketColors.backgroundBottom,
                    ),
                ),
            )
            .background(
                Brush.linearGradient(
                    colors = listOf(Color.White.copy(alpha = 0.025f), Color.Transparent),
                    start = Offset.Zero,
                    end = Offset(1050f, 760f),
                ),
            ),
    ) {
        AmbientBackdrop()
        Column(
            modifier = Modifier
                .fillMaxSize()
                .verticalScroll(rememberScrollState())
                .padding(horizontal = 16.dp, vertical = 14.dp)
                .windowInsetsPadding(WindowInsets.navigationBars),
            verticalArrangement = Arrangement.spacedBy(13.dp),
        ) {
            Hero(snapshot, stopping)
            ListenCard(
                snapshot = snapshot,
                stopping = stopping,
                onStart = { host.start() },
                onStop = {
                    stopRequested = true
                    host.stop()
                },
            )
            NowCard(snapshot)
            MetricRow(snapshot)
            ModelCard(
                snapshot = snapshot,
                onSettings = { settingsOpen = true },
            )
            LogCard(snapshot, onClear = { host.clearLog() })
        }

        if (settingsOpen) {
            SettingsSheet(
                snapshot = snapshot,
                onDismiss = { settingsOpen = false },
                onPolicy = { host.setBackendPolicy(it) },
                onImport = { host.importModelPack() },
                onCacheChanged = { host.setCacheEnabled(it) },
            )
        }
    }
}

private fun readSnapshot(host: ComposeUiHost): PocketSnapshot {
    return try {
        val json = JSONObject(host.getSnapshotJson())
        val logsJson = json.optJSONArray("logs")
        val logs = buildList {
            if (logsJson != null) {
                for (index in 0 until logsJson.length()) {
                    add(logsJson.optString(index))
                }
            }
        }
        PocketSnapshot(
            status = json.optString("status", "stopped"),
            backend = json.optString("backend", "unknown"),
            cpuFallback = json.optBoolean("cpuFallback", false),
            backendPolicy = json.optString("backendPolicy", "auto"),
            modelDir = json.optString("modelDir", ""),
            port = json.optInt("port", 27000),
            lastText = json.optString("lastText", ""),
            lastAudioMs = json.optInt("lastAudioMs", 0),
            lastRecognizeMs = json.optInt("lastRecognizeMs", 0),
            totalRequests = json.optInt("totalRequests", 0),
            cacheHits = json.optInt("cacheHits", 0),
            cacheEnabled = json.optBoolean("cacheEnabled", false),
            importStatus = json.optString("importStatus", ""),
            lastError = json.optString("lastError", ""),
            logs = logs,
        )
    } catch (_: Exception) {
        PocketSnapshot(
            status = "error",
            backend = "unknown",
            lastError = "无法读取运行状态",
            logs = listOf("Failed to read runtime snapshot"),
        )
    }
}

@Composable
private fun AmbientBackdrop() {
    val transition = rememberInfiniteTransition()
    val driftA by transition.animateFloat(
        initialValue = 0f,
        targetValue = 1f,
        animationSpec = infiniteRepeatable(
            animation = tween(19000, easing = FastOutSlowInEasing),
            repeatMode = RepeatMode.Reverse,
        ),
    )
    val driftB by transition.animateFloat(
        initialValue = 1f,
        targetValue = 0f,
        animationSpec = infiniteRepeatable(
            animation = tween(23000, easing = FastOutSlowInEasing),
            repeatMode = RepeatMode.Reverse,
        ),
    )

    Canvas(modifier = Modifier.fillMaxSize()) {
        val radius = size.minDimension * 0.38f
        val aCenter = androidx.compose.ui.geometry.Offset(
            x = -size.width * 0.04f + size.width * 0.05f * driftA,
            y = size.height * 0.18f + size.height * 0.10f * driftA,
        )
        val bCenter = androidx.compose.ui.geometry.Offset(
            x = size.width * 1.04f - size.width * 0.05f * driftB,
            y = size.height * 0.40f - size.height * 0.04f * driftB,
        )
        val cCenter = androidx.compose.ui.geometry.Offset(
            x = size.width * 0.34f + size.width * 0.02f * driftA,
            y = size.height * 1.08f - size.height * 0.07f * driftB,
        )
        drawCircle(
            brush = Brush.radialGradient(
                colors = listOf(
                    Color(0x3291AE84),
                    Color.Transparent,
                ),
                radius = radius,
            ),
            radius = radius,
            center = aCenter,
        )
        drawCircle(
            brush = Brush.radialGradient(
                colors = listOf(
                    Color(0x1FD6B783),
                    Color.Transparent,
                ),
                radius = radius,
            ),
            radius = radius,
            center = bCenter,
        )
        drawCircle(
            brush = Brush.radialGradient(
                colors = listOf(
                    Color(0x1DBEAA8C),
                    Color.Transparent,
                ),
                radius = radius,
            ),
            radius = radius,
            center = cCenter,
        )
    }
}

@Composable
private fun Hero(snapshot: PocketSnapshot, stopping: Boolean) {
    Row(
        modifier = Modifier
            .fillMaxWidth()
            .height(64.dp)
            .padding(start = 2.dp, top = 6.dp, end = 2.dp, bottom = 2.dp),
        horizontalArrangement = Arrangement.SpaceBetween,
        verticalAlignment = Alignment.Top,
    ) {
        Column {
            Text(
                text = "VRChat ChatBox",
                color = PocketColors.muted,
                fontSize = 13.sp,
            )
            Spacer(modifier = Modifier.height(6.dp))
            Text(
                text = "PocketVoice",
                color = PocketColors.text,
                fontSize = 30.sp,
                lineHeight = 31.sp,
                fontWeight = FontWeight(680),
            )
        }
        StatusChip(snapshot.status, stopping)
    }
}

@Composable
private fun StatusChip(status: String, stopping: Boolean) {
    val effectiveStatus = when {
        stopping -> "stopping"
        else -> status
    }
    val color = when (effectiveStatus) {
        "running" -> PocketColors.green
        "starting", "stopping" -> PocketColors.warning
        "error" -> PocketColors.danger
        else -> PocketColors.muted
    }
    val background = when (effectiveStatus) {
        "running" -> PocketColors.green.copy(alpha = 0.10f)
        "starting", "stopping" -> PocketColors.warning.copy(alpha = 0.08f)
        else -> Color.White.copy(alpha = 0.035f)
    }
    val label = when (effectiveStatus) {
        "running" -> "监听中"
        "starting" -> "启动中"
        "stopping" -> "停止中"
        "error" -> "需要处理"
        else -> "等待"
    }

    val transition = rememberInfiniteTransition()
    val pulseAlpha by transition.animateFloat(
        initialValue = 0.44f,
        targetValue = 1f,
        animationSpec = infiniteRepeatable(
            animation = tween(1200),
            repeatMode = RepeatMode.Reverse,
        ),
    )
    val pulseScale by transition.animateFloat(
        initialValue = 0.82f,
        targetValue = 1.08f,
        animationSpec = infiniteRepeatable(
            animation = tween(1200),
            repeatMode = RepeatMode.Reverse,
        ),
    )

    Row(
        modifier = Modifier
            .clip(CircleShape)
            .background(background)
            .border(1.dp, PocketColors.line, CircleShape)
            .padding(horizontal = 9.dp, vertical = 7.dp),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(7.dp),
    ) {
        Box(
            modifier = Modifier
                .size(8.dp)
                .graphicsLayer(
                    alpha = pulseAlpha,
                    scaleX = pulseScale,
                    scaleY = pulseScale,
                )
                .background(color, CircleShape),
        )
        Text(text = label, color = color, fontSize = 13.sp)
    }
}

@Composable
private fun ListenCard(
    snapshot: PocketSnapshot,
    stopping: Boolean,
    onStart: () -> Unit,
    onStop: () -> Unit,
) {
    Panel {
        Column(
            modifier = Modifier.padding(14.dp),
            verticalArrangement = Arrangement.spacedBy(13.dp),
        ) {
            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.SpaceBetween,
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Column(modifier = Modifier.weight(1f)) {
                    Text(
                        text = serviceTitle(snapshot.status, stopping),
                        color = PocketColors.text,
                        fontSize = 17.sp,
                        fontWeight = FontWeight(650),
                    )
                    Spacer(modifier = Modifier.height(4.dp))
                    Text(
                        text = "语音会转换成 ChatBox 文本。",
                        color = PocketColors.muted,
                        fontSize = 13.sp,
                        lineHeight = 18.sp,
                    )
                }
                Pill(text = "tcp:${snapshot.port}", mono = true)
            }
            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.spacedBy(10.dp),
            ) {
                val starting = snapshot.status == "starting"
                ActionButton(
                    modifier = Modifier.weight(1f),
                    label = "开始",
                    primary = true,
                    enabled = snapshot.status != "starting" &&
                        snapshot.status != "running" &&
                        !stopping,
                    busy = starting,
                    onClick = onStart,
                )
                ActionButton(
                    modifier = Modifier.weight(0.72f),
                    label = "停止",
                    primary = false,
                    enabled = snapshot.status != "stopped" || stopping,
                    stopping = stopping,
                    active = snapshot.status == "running" && !stopping,
                    onClick = onStop,
                )
            }
        }
    }
}

private fun serviceTitle(status: String, stopping: Boolean): String {
    return when {
        stopping -> "正在停止"
        status == "running" -> "正在转换语音"
        status == "starting" -> "正在启动"
        status == "error" -> "遇到问题"
        else -> "准备好了"
    }
}

@Composable
private fun ActionButton(
    modifier: Modifier,
    label: String,
    primary: Boolean,
    enabled: Boolean,
    busy: Boolean = false,
    stopping: Boolean = false,
    active: Boolean = false,
    onClick: () -> Unit,
) {
    val shape = RoundedCornerShape(12.dp)
    val interactionSource = remember { MutableInteractionSource() }
    val pressed by interactionSource.collectIsPressedAsState()
    val scale by animateFloatAsState(
        targetValue = if (pressed) 0.985f else 1f,
        animationSpec = tween(150),
    )
    val background = when {
        primary -> PocketColors.green
        active -> PocketColors.green.copy(alpha = 0.10f)
        stopping -> PocketColors.warning.copy(alpha = 0.10f)
        else -> Color.White.copy(alpha = 0.04f)
    }
    val contentColor = when {
        primary -> PocketColors.greenDark
        stopping -> PocketColors.warning
        active -> PocketColors.green
        else -> PocketColors.soft
    }

    Row(
        modifier = modifier
            .height(48.dp)
            .graphicsLayer(scaleX = scale, scaleY = scale)
            .clip(shape)
            .background(background)
            .border(1.dp, if (primary) Color.Transparent else PocketColors.line, shape)
            .graphicsLayer(alpha = if (enabled) 1f else 0.42f)
            .clickable(
                interactionSource = interactionSource,
                indication = LocalIndication.current,
                enabled = enabled,
                role = Role.Button,
                onClick = onClick,
            )
            .semantics {
                contentDescription = label
                role = Role.Button
            },
        horizontalArrangement = Arrangement.Center,
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Text(
            text = label,
            color = contentColor,
            fontSize = 15.sp,
            fontWeight = FontWeight(680),
        )
        AnimatedVisibility(visible = busy || stopping) {
            Row {
                Spacer(modifier = Modifier.width(8.dp))
                CircularProgressIndicator(
                    modifier = Modifier.size(14.dp),
                    color = contentColor,
                    strokeWidth = 2.dp,
                )
            }
        }
    }
}

@OptIn(ExperimentalAnimationApi::class)
@Composable
private fun NowCard(snapshot: PocketSnapshot) {
    Panel(modifier = Modifier.heightIn(min = 98.dp)) {
        Column(
            modifier = Modifier
                .fillMaxWidth()
                .background(
                    Brush.verticalGradient(
                        listOf(
                            Color.White.copy(alpha = 0.04f),
                            Color.White.copy(alpha = 0.018f),
                        ),
                    ),
                )
                .padding(16.dp),
        ) {
            SectionHeader(
                title = "刚刚听到",
                trailing = {
                    Pill(text = if (snapshot.lastText.isNotBlank()) "刚刚" else "暂无")
                },
            )
            Spacer(modifier = Modifier.height(12.dp))
            AnimatedContent(
                targetState = snapshot.lastText,
                transitionSpec = {
                    (fadeIn(tween(420)) + slideInVertically(tween(420)) { it / 12 }) togetherWith
                        fadeOut(tween(160))
                },
            ) { text ->
                Text(
                    text = text.ifBlank { "等待第一段语音。" },
                    color = PocketColors.text,
                    fontSize = 18.sp,
                    lineHeight = 28.sp,
                    modifier = Modifier.fillMaxWidth(),
                )
            }
        }
    }
}

@Composable
private fun MetricRow(snapshot: PocketSnapshot) {
    Row(
        modifier = Modifier.fillMaxWidth(),
        horizontalArrangement = Arrangement.spacedBy(10.dp),
    ) {
        MetricCard(
            modifier = Modifier.weight(1f),
            label = "识别耗时",
            value = if (snapshot.lastRecognizeMs > 0) "${snapshot.lastRecognizeMs}ms" else "--",
        )
        MetricCard(
            modifier = Modifier.weight(1f),
            label = "音频长度",
            value = formatDuration(snapshot.lastAudioMs),
        )
    }
}

@OptIn(ExperimentalAnimationApi::class)
@Composable
private fun MetricCard(modifier: Modifier, label: String, value: String) {
    Panel(
        modifier = modifier.height(78.dp),
        color = PocketColors.panelSoft,
    ) {
        Column(modifier = Modifier.padding(12.dp)) {
            Text(text = label, color = PocketColors.muted, fontSize = 12.sp)
            Spacer(modifier = Modifier.height(8.dp))
            AnimatedContent(
                targetState = value,
                transitionSpec = {
                    (fadeIn(tween(340)) + slideInVertically(tween(340)) { it / 8 }) togetherWith
                        fadeOut(tween(120))
                },
            ) { animatedValue ->
                Text(
                    text = animatedValue,
                    color = PocketColors.text,
                    fontFamily = Mono,
                    fontSize = 20.sp,
                    lineHeight = 20.sp,
                    fontWeight = FontWeight(660),
                )
            }
        }
    }
}

@Composable
private fun ModelCard(snapshot: PocketSnapshot, onSettings: () -> Unit) {
    Panel {
        Column(modifier = Modifier.padding(horizontal = 14.dp, vertical = 13.dp)) {
            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.SpaceBetween,
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Text(
                    text = "模型",
                    color = PocketColors.soft,
                    fontSize = 14.sp,
                    fontWeight = FontWeight(650),
                )
                Row(
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    Pill(text = formatBackend(snapshot), mono = true)
                    QuietChip(text = "高级", onClick = onSettings)
                }
            }
            Spacer(modifier = Modifier.height(12.dp))
            Text(
                text = snapshot.modelDir.ifBlank { "未找到模型路径" },
                color = PocketColors.muted,
                fontFamily = Mono,
                fontSize = 12.sp,
                lineHeight = 17.sp,
                overflow = TextOverflow.Clip,
            )
            Spacer(modifier = Modifier.height(8.dp))
            Text(
                text = "缓存 ${snapshot.cacheHits} / ${snapshot.totalRequests}",
                color = PocketColors.soft,
                fontSize = 12.sp,
            )
            Spacer(modifier = Modifier.height(6.dp))
            Text(
                text = "策略：${policyText(snapshot.backendPolicy)}",
                color = PocketColors.muted,
                fontSize = 12.sp,
            )
            Spacer(modifier = Modifier.height(6.dp))
            Text(
                text = snapshot.importStatus.ifBlank { "模型包：未导入" },
                color = PocketColors.soft,
                fontSize = 12.sp,
            )
        }
    }
}

@Composable
private fun LogCard(snapshot: PocketSnapshot, onClear: () -> Unit) {
    Panel(modifier = Modifier.heightIn(min = 214.dp)) {
        Column(modifier = Modifier.padding(horizontal = 14.dp, vertical = 13.dp)) {
            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.SpaceBetween,
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Text(
                    text = "最近日志",
                    color = PocketColors.soft,
                    fontSize = 14.sp,
                    fontWeight = FontWeight(650),
                )
                QuietButton(text = "清空", onClick = onClear)
            }
            Spacer(modifier = Modifier.height(9.dp))
            val visibleRows = snapshot.logs.takeLast(4)
            if (visibleRows.isEmpty()) {
                LogRow(time = "--:--", text = "暂无日志")
            } else {
                LazyColumn(
                    modifier = Modifier.heightIn(max = 150.dp),
                    verticalArrangement = Arrangement.spacedBy(7.dp),
                    userScrollEnabled = false,
                ) {
                    itemsIndexed(
                        items = visibleRows,
                        key = { index, row -> "$index:$row" },
                    ) { _, row ->
                        AnimatedVisibility(
                            visible = true,
                            enter = fadeIn(tween(240)) + slideInVertically(tween(240)) { it / 6 },
                        ) {
                            LogRow(
                                time = remember(row) {
                                    SimpleDateFormat("HH:mm", Locale.CHINA).format(Date())
                                },
                                text = row,
                            )
                        }
                    }
                }
            }
        }
    }
}

@Composable
private fun LogRow(time: String, text: String) {
    Row(
        modifier = Modifier.fillMaxWidth(),
        horizontalArrangement = Arrangement.spacedBy(8.dp),
    ) {
        Text(
            text = time,
            color = PocketColors.muted,
            fontFamily = Mono,
            fontSize = 12.sp,
            modifier = Modifier.width(55.dp),
        )
        Text(
            text = text,
            color = PocketColors.muted,
            fontSize = 12.sp,
            lineHeight = 17.sp,
            modifier = Modifier.weight(1f),
            overflow = TextOverflow.Clip,
        )
    }
}

@Composable
private fun Panel(
    modifier: Modifier = Modifier,
    color: Color = PocketColors.panel,
    content: @Composable BoxScope.() -> Unit,
) {
    val shape = RoundedCornerShape(12.dp)
    Box(
        modifier = modifier
            .fillMaxWidth()
            .shadowPanel(shape, color),
        content = content,
    )
}

private fun Modifier.shadowPanel(shape: RoundedCornerShape, color: Color): Modifier {
    return this
        .shadow(
            elevation = 18.dp,
            shape = shape,
            clip = false,
            ambientColor = PocketColors.shadow,
            spotColor = PocketColors.shadow,
        )
        .clip(shape)
        .background(color)
        .border(1.dp, PocketColors.line, shape)
}

@Composable
private fun SectionHeader(title: String, trailing: @Composable () -> Unit) {
    Row(
        modifier = Modifier.fillMaxWidth(),
        horizontalArrangement = Arrangement.SpaceBetween,
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Text(
            text = title,
            color = PocketColors.soft,
            fontSize = 14.sp,
            fontWeight = FontWeight(650),
        )
        trailing()
    }
}

@Composable
private fun Pill(text: String, mono: Boolean = false) {
    Box(
        modifier = Modifier
            .clip(CircleShape)
            .background(PocketColors.green.copy(alpha = 0.11f))
            .padding(horizontal = 8.dp, vertical = 4.dp),
    ) {
        Text(
            text = text,
            color = PocketColors.green,
            fontFamily = if (mono) Mono else FontFamily.Default,
            fontSize = 12.sp,
            maxLines = 1,
            overflow = TextOverflow.Ellipsis,
        )
    }
}

@Composable
private fun QuietChip(text: String, onClick: () -> Unit) {
    QuietButton(
        text = text,
        onClick = onClick,
        chip = true,
    )
}

@Composable
private fun QuietButton(text: String, onClick: () -> Unit, chip: Boolean = false) {
    val shape = if (chip) CircleShape else RoundedCornerShape(8.dp)
    val interactionSource = remember { MutableInteractionSource() }
    val pressed by interactionSource.collectIsPressedAsState()
    val scale by animateFloatAsState(
        targetValue = if (pressed) 0.985f else 1f,
        animationSpec = tween(150),
    )
    Text(
        text = text,
        color = PocketColors.muted.takeIf { !chip } ?: PocketColors.soft,
        fontSize = 12.sp,
        modifier = Modifier
            .graphicsLayer(scaleX = scale, scaleY = scale)
            .clip(shape)
            .then(
                if (chip) {
                    Modifier
                        .border(1.dp, PocketColors.line, shape)
                        .background(Color.White.copy(alpha = 0.035f))
                        .padding(horizontal = 10.dp, vertical = 6.dp)
                } else {
                    Modifier.padding(horizontal = 4.dp, vertical = 4.dp)
                },
            )
            .clickable(
                interactionSource = interactionSource,
                indication = LocalIndication.current,
                role = Role.Button,
                onClick = onClick,
            )
            .semantics {
                contentDescription = text
                role = Role.Button
            },
    )
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
private fun SettingsSheet(
    snapshot: PocketSnapshot,
    onDismiss: () -> Unit,
    onPolicy: (String) -> Unit,
    onImport: () -> Unit,
    onCacheChanged: (Boolean) -> Unit,
) {
    val sheetState = rememberModalBottomSheetState(skipPartiallyExpanded = true)
    ModalBottomSheet(
        onDismissRequest = onDismiss,
        sheetState = sheetState,
        containerColor = Color(0xF7181918),
        contentColor = PocketColors.text,
        tonalElevation = 0.dp,
        dragHandle = {
            Box(
                modifier = Modifier
                    .padding(top = 12.dp, bottom = 2.dp)
                    .size(width = 46.dp, height = 5.dp)
                    .clip(CircleShape)
                    .background(Color.White.copy(alpha = 0.12f)),
            )
        },
    ) {
        Column(
            modifier = Modifier
                .fillMaxWidth()
                .verticalScroll(rememberScrollState())
                .windowInsetsPadding(WindowInsets.navigationBars)
                .padding(horizontal = 16.dp, vertical = 12.dp),
        ) {
            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.SpaceBetween,
                verticalAlignment = Alignment.Top,
            ) {
                Column {
                    Text(text = "设置", color = PocketColors.muted, fontSize = 12.sp)
                    Spacer(modifier = Modifier.height(6.dp))
                    Text(
                        text = "后端策略",
                        color = PocketColors.text,
                        fontSize = 21.sp,
                        lineHeight = 23.sp,
                        fontWeight = FontWeight(680),
                    )
                }
                QuietButton(text = "关闭", onClick = onDismiss)
            }

            SheetBlock(title = "当前实际使用") {
                Text(
                    text = formatBackend(snapshot),
                    color = PocketColors.text,
                    fontFamily = Mono,
                    fontSize = 15.sp,
                )
                Spacer(modifier = Modifier.height(8.dp))
                Text(
                    text = policyNote(snapshot.backendPolicy),
                    color = PocketColors.muted,
                    fontSize = 12.sp,
                    lineHeight = 17.sp,
                )
            }

            SheetBlock(title = "策略") {
                Column(verticalArrangement = Arrangement.spacedBy(10.dp)) {
                    policyOptions.asSequence().forEach { option: PolicyOption ->
                        PolicyOptionRow(
                            option = option,
                            selected = option.id == snapshot.backendPolicy,
                            onClick = { onPolicy(option.id) },
                        )
                    }
                }
            }

            SheetBlock(title = "模型包") {
                SheetAction(text = "导入模型包", onClick = onImport)
                Spacer(modifier = Modifier.height(8.dp))
                Text(
                    text = snapshot.importStatus.ifBlank {
                        "支持 zip 文件，导入后自动放入 models 目录。"
                    },
                    color = PocketColors.muted,
                    fontSize = 12.sp,
                    lineHeight = 17.sp,
                )
            }

            SheetBlock {
                Row(
                    modifier = Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.SpaceBetween,
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    Text(text = "识别缓存", color = PocketColors.soft, fontSize = 13.sp)
                    Switch(
                        checked = snapshot.cacheEnabled,
                        onCheckedChange = onCacheChanged,
                        modifier = Modifier.semantics {
                            contentDescription = "识别缓存"
                        },
                        colors = SwitchDefaults.colors(
                            checkedThumbColor = PocketColors.greenDark,
                            checkedTrackColor = PocketColors.green,
                            uncheckedThumbColor = PocketColors.soft,
                            uncheckedTrackColor = Color.White.copy(alpha = 0.16f),
                            uncheckedBorderColor = PocketColors.line,
                        ),
                    )
                }
            }
        }
    }
}

@Composable
private fun SheetBlock(
    title: String? = null,
    content: @Composable ColumnScope.() -> Unit,
) {
    Column(
        modifier = Modifier
            .fillMaxWidth()
            .padding(top = 18.dp),
        content = {
            if (title != null) {
                Text(
                    text = title,
                    color = PocketColors.soft,
                    fontSize = 13.sp,
                    fontWeight = FontWeight(650),
                    modifier = Modifier.padding(bottom = 10.dp),
                )
            }
            content()
        },
    )
}

@Composable
private fun PolicyOptionRow(
    option: PolicyOption,
    selected: Boolean,
    onClick: () -> Unit,
) {
    val shape = RoundedCornerShape(14.dp)
    val background = if (selected) {
        PocketColors.green.copy(alpha = 0.08f)
    } else {
        Color.White.copy(alpha = 0.03f)
    }
    val borderColor = if (selected) {
        PocketColors.green.copy(alpha = 0.42f)
    } else {
        PocketColors.line
    }
    Row(
        modifier = Modifier
            .fillMaxWidth()
            .clip(shape)
            .background(background)
            .border(1.dp, borderColor, shape)
            .selectable(
                selected = selected,
                role = Role.RadioButton,
                onClick = onClick,
            )
            .semantics {
                contentDescription = if (selected) {
                    "${option.title}，已选中"
                } else {
                    option.title
                }
            }
            .padding(horizontal = 14.dp, vertical = 13.dp),
        horizontalArrangement = Arrangement.SpaceBetween,
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Column(modifier = Modifier.weight(1f)) {
            Text(
                text = option.title,
                color = PocketColors.text,
                fontSize = 15.sp,
                fontWeight = FontWeight(650),
            )
            Spacer(modifier = Modifier.height(5.dp))
            Text(
                text = option.subtitle,
                color = if (option.id == "zipformer_qnn") {
                    PocketColors.warning
                } else {
                    PocketColors.muted
                },
                fontFamily = if (option.id == "zipformer_qnn") FontFamily.Default else Mono,
                fontSize = 12.sp,
                lineHeight = 17.sp,
            )
        }
        if (selected) {
            Text(
                text = "✓",
                color = PocketColors.green,
                fontSize = 18.sp,
                modifier = Modifier.padding(start = 10.dp),
            )
        }
    }
}

@Composable
private fun SheetAction(text: String, onClick: () -> Unit) {
    val shape = RoundedCornerShape(12.dp)
    Surface(
        modifier = Modifier
            .fillMaxWidth()
            .height(42.dp)
            .semantics {
                contentDescription = text
                role = Role.Button
            }
            .clickable(role = Role.Button, onClick = onClick),
        shape = shape,
        color = Color.White.copy(alpha = 0.04f),
        border = androidx.compose.foundation.BorderStroke(1.dp, PocketColors.line),
    ) {
        Box(contentAlignment = Alignment.Center) {
            Text(text = text, color = PocketColors.text, fontSize = 14.sp)
        }
    }
}

private fun formatDuration(ms: Int): String {
    if (ms <= 0) return "--"
    return if (ms >= 1000) {
        String.format(Locale.US, "%.2fs", ms / 1000.0)
    } else {
        "${ms}ms"
    }
}

private fun formatBackend(snapshot: PocketSnapshot): String {
    val value = snapshot.backend.ifBlank { "unknown" }
    val suffix = buildList {
        if (snapshot.cpuFallback) add("CPU fallback")
        if (value.contains("zipformer", ignoreCase = true)) add("实验性")
    }
    return if (suffix.isEmpty()) value else "$value ${suffix.joinToString(" · ")}"
}

private fun policyText(policy: String): String {
    return when (policy) {
        "standard" -> "标准中文"
        "fast" -> "极速"
        "mixed" -> "兼顾中英"
        "rescue" -> "兼容兜底"
        "firered" -> "FireRed 精准"
        "firered_qnn" -> "FireRed NPU"
        "zipformer_qnn" -> "Zipformer（实验性）"
        else -> "自动"
    }
}

private fun policyNote(policy: String): String {
    return when (policy) {
        "standard" -> "优先使用 SenseVoice QNN。"
        "fast" -> "优先使用低延迟后端。"
        "mixed" -> "优先使用中英混合场景表现更稳的后端。"
        "rescue" -> "优先使用兼容性更高的兜底路径。"
        "firered" -> "优先使用 FireRedASR2-CTC：中文精度高、支持 20+ 方言、单次前向识别。"
        "firered_qnn" -> "FireRedASR2-CTC 走 ORT QNN EP（NPU/HTP 加速），失败自动回退 CPU。"
        "zipformer_qnn" -> "实验性 Zipformer-CTC QNN，仅用于真机测试；当前不建议用于生产。"
        else -> "系统会按当前策略自动选择实际后端。"
    }
}
