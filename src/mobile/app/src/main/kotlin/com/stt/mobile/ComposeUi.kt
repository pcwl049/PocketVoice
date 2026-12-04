package com.stt.mobile

import android.content.Context
import android.view.View
import androidx.activity.compose.BackHandler
import androidx.compose.animation.AnimatedContent
import androidx.compose.animation.ExperimentalAnimationApi
import androidx.compose.animation.core.LinearEasing
import androidx.compose.animation.core.RepeatMode
import androidx.compose.animation.core.animateFloat
import androidx.compose.animation.core.animateFloatAsState
import androidx.compose.animation.core.infiniteRepeatable
import androidx.compose.animation.core.rememberInfiniteTransition
import androidx.compose.animation.core.tween
import androidx.compose.animation.fadeIn
import androidx.compose.animation.fadeOut
import androidx.compose.animation.togetherWith
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.border
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.interaction.MutableInteractionSource
import androidx.compose.foundation.interaction.collectIsPressedAsState
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.selection.SelectionContainer
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.material3.lightColorScheme
import androidx.compose.runtime.*
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.drawBehind
import androidx.compose.ui.draw.drawWithCache
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.ui.draw.shadow
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.ui.platform.ComposeView
import androidx.compose.ui.platform.LocalClipboardManager
import androidx.compose.ui.platform.ViewCompositionStrategy
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.text.AnnotatedString
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale
import kotlin.math.sin
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.isActive
import kotlinx.coroutines.withContext

object ComposeUi {
    @JvmStatic
    fun createView(context: Context, host: ComposeUiHost): View = ComposeView(context).apply {
        setViewCompositionStrategy(ViewCompositionStrategy.DisposeOnViewTreeLifecycleDestroyed)
        setContent { PocketVoiceApp(host) }
    }
}

@OptIn(ExperimentalAnimationApi::class)
@Composable
private fun PocketVoiceApp(host: ComposeUiHost) {
    var snapshot by remember(host) { mutableStateOf(PocketSnapshot()) }
    var hasSnapshot by remember(host) { mutableStateOf(false) }
    var syncWarning by remember(host) { mutableStateOf(false) }
    var page by rememberSaveable { mutableStateOf("home") }
    var logsParent by rememberSaveable { mutableStateOf("home") }

    LaunchedEffect(host) {
        var lastValidRaw: String? = null
        while (isActive) {
            try {
                val change = withContext(Dispatchers.Default) {
                    val raw = host.getSnapshotJson()
                    if (raw == lastValidRaw) null else {
                        // MainActivity uses this exact sentinel when its native JSON read fails.
                        check(raw != """{"status":"error","lastError":"snapshot failed"}""")
                        raw to parseSnapshotJson(raw)
                    }
                }
                if (change != null) {
                    lastValidRaw = change.first
                    snapshot = change.second
                    hasSnapshot = true
                }
                syncWarning = false
            } catch (cancel: CancellationException) {
                throw cancel
            } catch (_: Exception) {
                syncWarning = true
            }
            delay(250)
        }
    }

    // Keep the optimistic latch across navigation. The observed service state takes over
    // as soon as it acknowledges the command; an ignored permission request times out.
    var pendingTarget by remember(host) { mutableStateOf<String?>(null) }
    val status = snapshot.status
    LaunchedEffect(pendingTarget) {
        if (pendingTarget != null) {
            delay(3000)
            pendingTarget = null
        }
    }
    LaunchedEffect(status, pendingTarget) {
        val acknowledged = if (pendingTarget == "stopped") status == "stopping" else status == "starting"
        if (pendingTarget != null && (acknowledged || status == pendingTarget || status == "error")) pendingTarget = null
    }
    val onBack: () -> Unit = { page = if (page == "logs") logsParent else "home" }
    BackHandler(enabled = page != "home", onBack = onBack)
    val palette = remember {
        lightColorScheme(
            primary = VoiceColors.accentDark, secondary = VoiceColors.secondary, tertiary = VoiceColors.live,
            background = VoiceColors.canvas, surface = VoiceColors.surface, surfaceVariant = VoiceColors.well,
            onSurface = VoiceColors.ink, onBackground = VoiceColors.ink, onSurfaceVariant = VoiceColors.secondary,
            error = VoiceColors.error, outline = VoiceColors.borderStrong,
        )
    }
    MaterialTheme(colorScheme = palette) {
        Box(
            Modifier
                .fillMaxSize()
                .background(
                    Brush.verticalGradient(
                        listOf(Color(0xFFECF6F8), Color(0xFFF3F9FA), Color(0xFFEAF4F6)),
                    ),
                )
                .drawWithCache {
                    val tealGlow = Brush.radialGradient(
                        listOf(Color(0x30149BB0), Color.Transparent),
                        center = Offset(size.width * 0.88f, size.height * 0.22f),
                        radius = size.width * 0.82f,
                    )
                    val goldGlow = Brush.radialGradient(
                        listOf(Color(0x22DCA443), Color.Transparent),
                        center = Offset(size.width * 0.14f, size.height * 0.72f),
                        radius = size.width * 0.78f,
                    )
                    onDrawBehind {
                        drawRect(tealGlow)
                        drawRect(goldGlow)
                    }
                }
                .safeDrawingPadding(),
        ) {
            AnimatedContent(
                targetState = page, modifier = Modifier.fillMaxSize(),
                transitionSpec = { fadeIn(tween(180)) togetherWith fadeOut(tween(180)) },
            ) { shown ->
                when (shown) {
                    "settings" -> V4Settings(snapshot, host, onBack) { logsParent = "settings"; page = "logs" }
                    "history" -> HistoryPage(snapshot, onBack)
                    "logs" -> LogsPage(snapshot, onBack) { host.clearLog() }
                    else -> HomePage(
                        snapshot = snapshot, syncWarning = syncWarning, active = page == "home",
                        pendingTarget = pendingTarget, hasSnapshot = hasSnapshot,
                        onSettings = { page = "settings" }, onHistory = { page = "history" },
                        onLogs = { logsParent = "home"; page = "logs" },
                        onToggle = {
                            if (pendingTarget == null && status != "stopping" && hasSnapshot && !syncWarning) {
                                val stop = status == "running" || status == "starting"
                                pendingTarget = if (stop) "stopped" else "running"
                                if (stop) host.stop() else host.start()
                            }
                        },
                    )
                }
            }
        }
    }
}

@Composable
private fun HomePage(
    snapshot: PocketSnapshot, syncWarning: Boolean, active: Boolean, pendingTarget: String?,
    hasSnapshot: Boolean, onSettings: () -> Unit, onHistory: () -> Unit, onLogs: () -> Unit,
    onToggle: () -> Unit,
) {
    Column(Modifier.fillMaxSize().padding(horizontal = 18.dp)) {
        Column(Modifier.weight(1f).fillMaxWidth().verticalScroll(rememberScrollState())) {
            // Bare header directly on canvas — zero extra boxes
            Row(
                Modifier.fillMaxWidth().padding(start = 4.dp, top = 8.dp, bottom = 2.dp),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Text(
                    "PocketVoice",
                    color = VoiceColors.ink,
                    fontSize = 29.sp,
                    fontWeight = FontWeight.ExtraBold,
                    letterSpacing = (-0.2).sp,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                    modifier = Modifier.weight(1f),
                )
                Box(
                    Modifier
                        .size(48.dp)
                        .clip(CircleShape)
                        .clickable(role = Role.Button, onClickLabel = "打开设置", onClick = onSettings),
                    contentAlignment = Alignment.Center,
                ) {
                    VoiceGlyph(VoiceIcon.Settings, VoiceColors.ink, Modifier.size(24.dp))
                }
            }

            // Bare live status line directly on canvas
            LiveStatusRow(snapshot.status)

            if (syncWarning) {
                Text("状态同步异常，正在重试", fontSize = 13.sp, color = VoiceColors.ink,
                    modifier = Modifier.padding(top = 8.dp).fillMaxWidth()
                        .background(VoiceColors.warnSoft, RoundedCornerShape(12.dp)).padding(10.dp))
            }
            if (snapshot.status == "error" && snapshot.lastError.isNotBlank()) {
                Text(snapshot.lastError, fontSize = 13.sp, lineHeight = 19.sp, color = VoiceColors.error,
                    modifier = Modifier.padding(top = 8.dp).fillMaxWidth()
                        .background(VoiceColors.errorSoft, RoundedCornerShape(12.dp)).padding(10.dp))
            }

            // Surface #1: Frosted main transcript stage with peacock-teal slime perched on top-right
            Box(Modifier.fillMaxWidth().padding(top = 24.dp)) {
                LatestRecognition(snapshot, active && snapshot.lastUpdatedMs > 0)
                PocketMascot(
                    status = snapshot.status,
                    width = 108.dp,
                    height = 76.dp,
                    modifier = Modifier.align(Alignment.TopEnd).offset(x = (-14).dp, y = (-48).dp),
                )
            }

            // Recessed middle section: bare on canvas (no card boxes!)
            Row(
                Modifier.fillMaxWidth().padding(start = 6.dp, top = 16.dp),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Text("最近", fontSize = 18.sp, color = VoiceColors.ink, fontWeight = FontWeight.Bold,
                    modifier = Modifier.weight(1f))
                if (snapshot.history.isNotEmpty()) {
                    StudioTextAction("全部 (${snapshot.history.size}) ›", onHistory, color = VoiceColors.accent)
                }
            }
            val recent = remember(snapshot.history) { snapshot.history.drop(1).take(2) }
            if (recent.isEmpty()) {
                Text(
                    "暂无更早记录",
                    color = VoiceColors.muted,
                    fontSize = 14.sp,
                    modifier = Modifier.padding(start = 6.dp, top = 6.dp, bottom = 8.dp),
                )
            } else {
                Column(Modifier.padding(top = 2.dp)) {
                    recent.forEachIndexed { index, item ->
                        RecognitionRow(item, detailed = false)
                        if (index < recent.lastIndex) VoiceDivider(Modifier.padding(horizontal = 6.dp))
                    }
                }
            }
            Row(
                Modifier
                    .fillMaxWidth()
                    .padding(top = 4.dp, bottom = 10.dp)
                    .clip(RoundedCornerShape(12.dp))
                    .clickable(role = Role.Button, onClick = onLogs)
                    .padding(horizontal = 6.dp, vertical = 12.dp),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(10.dp),
            ) {
                VoiceGlyph(VoiceIcon.Log, VoiceColors.secondary, Modifier.size(19.dp))
                Text("运行日志", color = VoiceColors.secondary, fontSize = 15.sp, fontWeight = FontWeight.Medium,
                    modifier = Modifier.weight(1f))
                VoiceGlyph(VoiceIcon.Chevron, VoiceColors.muted, Modifier.size(16.dp))
            }
        }

        // Surface #2: Floating concentric control dock
        ServiceDock(snapshot, pendingTarget, hasSnapshot && !syncWarning, onSettings, onToggle)
    }
}

@Composable
private fun LiveStatusRow(status: String) {
    val live = status == "running"
    val changing = status == "starting" || status == "stopping"
    val signal = when {
        live -> VoiceColors.live
        changing -> VoiceColors.warn
        status == "error" -> VoiceColors.error
        else -> VoiceColors.accent
    }
    val phase = if (live || changing) {
        rememberInfiniteTransition().animateFloat(0f, 1f, infiniteRepeatable(
            animation = tween(if (live) 1250 else 1650, easing = LinearEasing),
            repeatMode = RepeatMode.Restart,
        ))
    } else null

    Row(
        Modifier.padding(start = 6.dp, top = 2.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Spacer(Modifier.size(14.dp).drawBehind {
            if (live) {
                val pulse = (.5 + .5 * sin((phase?.value ?: 0f) * 2.0 * Math.PI)).toFloat()
                drawCircle(signal.copy(alpha = .14f + .14f * (1f - pulse)),
                    radius = (5f + 2.4f * pulse).dp.toPx())
            }
            drawCircle(signal, radius = 4.dp.toPx())
        })
        Text(
            statusLabel(status),
            color = VoiceColors.ink,
            fontSize = 16.sp,
            fontWeight = FontWeight.SemiBold,
            modifier = Modifier.padding(start = 8.dp),
        )
        if (live || changing) {
            Canvas(Modifier.padding(start = 10.dp).size(26.dp, 13.dp)) {
                val t = (phase?.value ?: 0f) * 2.0 * Math.PI
                val w = 2.2.dp.toPx()
                repeat(5) { i ->
                    val env = 1.0 - kotlin.math.abs(2 - i) * .2
                    val wave = ((.45 + .55 * (.5 + .5 * sin(t + i * 1.35))) * env * if (live) 1.0 else .35).toFloat()
                    val half = (size.height - w) * wave / 2
                    val x = size.width * (i + .5f) / 5f
                    drawLine(signal, Offset(x, center.y - half), Offset(x, center.y + half), w, StrokeCap.Round)
                }
            }
        }
    }
}

@Composable
private fun StudioTextAction(
    text: String, action: () -> Unit, enabled: Boolean = true, color: Color = VoiceColors.accentDark,
    background: Color = Color.Transparent,
) {
    Box(Modifier.heightIn(min = 48.dp).widthIn(min = 48.dp).clip(RoundedCornerShape(10.dp))
        .background(background).clickable(enabled = enabled, role = Role.Button, onClick = action)
        .padding(horizontal = 8.dp), contentAlignment = Alignment.Center) {
        Text(text, fontSize = 13.sp, fontWeight = FontWeight.SemiBold,
            color = if (enabled) color else VoiceColors.secondary)
    }
}

@Composable
private fun LatestRecognition(snapshot: PocketSnapshot, tickAge: Boolean) {
    val clipboard = LocalClipboardManager.current
    val text = snapshot.lastText
    val hasResult = snapshot.lastUpdatedMs > 0 || text.isNotBlank()
    var copies by remember(text, snapshot.lastUpdatedMs) { mutableStateOf(0) }
    var expanded by remember(text, snapshot.lastUpdatedMs) { mutableStateOf(false) }
    var clipped by remember(text, snapshot.lastUpdatedMs) { mutableStateOf(false) }
    LaunchedEffect(copies) { if (copies > 0) { delay(1800); copies = 0 } }
    PaperCard(radius = 28.dp, containerColor = Color(0xF0FFFFFF), elevation = 8.dp) {
        Column(Modifier.padding(start = 22.dp, end = 22.dp, top = 20.dp, bottom = 18.dp)) {
            Text(
                "最近识别",
                fontWeight = FontWeight.Bold,
                fontSize = 15.sp,
                color = VoiceColors.secondary,
            )
            if (hasResult) {
                val longText = text.length > 38
                SelectionContainer {
                    Text(
                        text.ifBlank { "未识别到文字" },
                        fontSize = if (longText) 22.sp else 32.sp,
                        lineHeight = if (longText) 32.sp else 44.sp,
                        fontWeight = FontWeight.Bold,
                        color = VoiceColors.ink,
                        maxLines = if (expanded) Int.MAX_VALUE else 5,
                        overflow = TextOverflow.Ellipsis,
                        onTextLayout = { if (!expanded) clipped = it.hasVisualOverflow },
                        modifier = Modifier.fillMaxWidth().heightIn(min = 126.dp).padding(top = 12.dp, bottom = 8.dp),
                    )
                }
                if (longText || clipped || expanded) {
                    StudioTextAction(if (expanded) "收起" else "展开全文", { expanded = !expanded }, color = VoiceColors.accent)
                }
            } else {
                Column(Modifier.fillMaxWidth().heightIn(min = 126.dp).padding(top = 14.dp, bottom = 8.dp)) {
                    Text(
                        "等待第一句话",
                        color = VoiceColors.ink,
                        fontSize = 30.sp,
                        lineHeight = 40.sp,
                        fontWeight = FontWeight.Bold,
                    )
                    Text(
                        if (snapshot.status == "running") "说话后文字会实时出现在这里"
                        else "启动服务后，在 PC 端说句话试试",
                        color = VoiceColors.muted,
                        fontSize = 14.sp,
                        lineHeight = 20.sp,
                        modifier = Modifier.padding(top = 8.dp),
                    )
                }
            }
            Row(
                Modifier.fillMaxWidth(),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                if (copies > 0) {
                    Text("已复制", fontSize = 13.sp, color = VoiceColors.live, fontWeight = FontWeight.Medium,
                        modifier = Modifier.weight(1f))
                } else if (snapshot.lastUpdatedMs > 0) {
                    Box(Modifier.weight(1f)) { RelativeAge(snapshot.lastUpdatedMs, tickAge) }
                } else {
                    Text("尚无记录", fontSize = 13.sp, color = VoiceColors.muted, modifier = Modifier.weight(1f))
                }
                Box(
                    Modifier
                        .size(44.dp)
                        .clip(CircleShape)
                        .clickable(enabled = text.isNotBlank(), role = Role.Button, onClickLabel = "复制最近识别") {
                            clipboard.setText(AnnotatedString(text))
                            copies++
                        },
                    contentAlignment = Alignment.Center,
                ) {
                    VoiceGlyph(
                        if (copies > 0) VoiceIcon.Check else VoiceIcon.Copy,
                        (if (copies > 0) VoiceColors.live else VoiceColors.accent).copy(alpha = if (text.isNotBlank()) 1f else 0.35f),
                        Modifier.size(20.dp),
                    )
                }
            }
            VoiceDivider(Modifier.padding(top = 6.dp, bottom = 14.dp))
            Row(
                Modifier.fillMaxWidth(),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Row(
                    Modifier.weight(1f),
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.Center,
                ) {
                    Text(
                        if (hasResult) "${snapshot.lastRecognizeMs} ms" else "— ms",
                        color = VoiceColors.ink,
                        fontSize = 14.sp,
                        fontWeight = FontWeight.SemiBold,
                        fontFamily = FontFamily.Monospace,
                    )
                    Text(" 识别", color = VoiceColors.muted, fontSize = 13.sp)
                }
                Box(Modifier.width(1.dp).height(18.dp).background(VoiceColors.border))
                Row(
                    Modifier.weight(1f),
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.Center,
                ) {
                    Text(
                        if (hasResult) String.format(Locale.US, "%.1f s", snapshot.lastAudioMs / 1000.0) else "— s",
                        color = VoiceColors.ink,
                        fontSize = 14.sp,
                        fontWeight = FontWeight.SemiBold,
                        fontFamily = FontFamily.Monospace,
                    )
                    Text(" 音频", color = VoiceColors.muted, fontSize = 13.sp)
                }
            }
        }
    }
}

@Composable
private fun RelativeAge(timestamp: Long, ticking: Boolean) {
    var now by remember(timestamp, ticking) { mutableStateOf(System.currentTimeMillis()) }
    LaunchedEffect(timestamp, ticking) {
        if (ticking) while (isActive) { now = System.currentTimeMillis(); delay(1000) }
    }
    Text(formatAge(timestamp, now), fontSize = 12.sp, color = VoiceColors.secondary,
        modifier = Modifier.padding(end = 4.dp))
}

private fun audioSeconds(ms: Int): String = String.format(Locale.US, "%.1f s", ms / 1000.0)

@Composable
private fun Metric(label: String, number: String, unit: String, modifier: Modifier) {
    Column(modifier.padding(horizontal = 8.dp)) {
        Text(label, color = VoiceColors.muted, fontSize = 11.sp, lineHeight = 15.sp, maxLines = 1,
            overflow = TextOverflow.Ellipsis)
        Row(Modifier.padding(top = 3.dp), verticalAlignment = Alignment.Bottom,
            horizontalArrangement = Arrangement.spacedBy(3.dp)) {
            Text(number, color = VoiceColors.ink, fontSize = 16.sp, fontWeight = FontWeight.SemiBold,
                fontFamily = FontFamily.Monospace)
            Text(unit, color = VoiceColors.muted, fontSize = 12.sp, modifier = Modifier.padding(bottom = 1.dp))
        }
    }
}

@Composable
private fun ServiceDock(
    snapshot: PocketSnapshot, pendingTarget: String?, ready: Boolean,
    onSettings: () -> Unit, onToggle: () -> Unit,
) {
    val running = snapshot.status == "running"
    val starting = snapshot.status == "starting"
    val stopping = pendingTarget == "stopped" || snapshot.status == "stopping"
    val enabled = ready && !stopping && pendingTarget == null
    val interaction = remember { MutableInteractionSource() }
    val pressed by interaction.collectIsPressedAsState()
    val buttonScale by animateFloatAsState(if (pressed && enabled) 0.985f else 1f)

    val dark = starting || running || stopping
    val modelTitle = backendName(snapshot.backend)
    val subLine = "${policyTitle(snapshot.backendPolicy)} · ${accelLabel(snapshot)}"

    PaperCard(
        modifier = Modifier.padding(top = 6.dp, bottom = 10.dp),
        radius = 28.dp,
        containerColor = Color(0xF0FFFFFF),
        elevation = 8.dp,
    ) {
        Column(Modifier.padding(10.dp)) {
            // Bare engine selector row — zero inner grey box, zero pill clutter
            Row(
                Modifier
                    .fillMaxWidth()
                    .clip(RoundedCornerShape(18.dp))
                    .clickable(role = Role.Button, onClickLabel = "选择模型", onClick = onSettings)
                    .padding(horizontal = 12.dp, vertical = 8.dp),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(12.dp),
            ) {
                VoiceGlyph(VoiceIcon.Spark, VoiceColors.accent, Modifier.size(22.dp))
                Column(Modifier.weight(1f)) {
                    Text(
                        modelTitle,
                        color = VoiceColors.ink,
                        fontSize = 17.sp,
                        fontWeight = FontWeight.Bold,
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis,
                    )
                    Text(
                        subLine,
                        color = if (snapshot.cpuFallback) VoiceColors.warn else VoiceColors.secondary,
                        fontSize = 13.sp,
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis,
                        modifier = Modifier.padding(top = 1.dp),
                    )
                }
                VoiceGlyph(VoiceIcon.Chevron, VoiceColors.muted, Modifier.size(18.dp))
            }

            Spacer(Modifier.height(6.dp))

            // Concentric full-width pill CTA with teal glow
            val btnBrush = if (dark) {
                Brush.horizontalGradient(listOf(Color(0xFF132E3F), VoiceColors.ink))
            } else {
                Brush.horizontalGradient(listOf(Color(0xFF159EB3), VoiceColors.accent))
            }
            val glowColor = if (dark) Color(0x450C2230) else Color(0x550E869A)
            Box(
                Modifier
                    .fillMaxWidth()
                    .height(56.dp)
                    .graphicsLayer { scaleX = buttonScale; scaleY = buttonScale }
                    .shadow(10.dp, CircleShape, clip = false, ambientColor = glowColor, spotColor = glowColor)
                    .clip(CircleShape)
                    .background(btnBrush)
                    .border(
                        1.dp,
                        Brush.verticalGradient(listOf(Color(0x4DFFFFFF), Color.Transparent)),
                        CircleShape,
                    )
                    .clickable(
                        interactionSource = interaction,
                        indication = null,
                        enabled = enabled,
                        role = Role.Button,
                        onClick = onToggle,
                    ),
                contentAlignment = Alignment.Center,
            ) {
                Row(
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.Center,
                ) {
                    VoiceGlyph(
                        if (dark) VoiceIcon.Stop else VoiceIcon.Play,
                        if (dark) Color(0xFF6CE3BE) else Color(0xFFFFF4DC),
                        Modifier.size(if (dark) 18.dp else 20.dp),
                    )
                    val label = when {
                        stopping -> "正在停止…"
                        pendingTarget == "running" -> "正在启动…"
                        !ready -> "等待状态同步…"
                        starting -> "取消启动"
                        running -> "停止服务"
                        snapshot.status == "error" -> "重试启动"
                        else -> "启动服务"
                    }
                    Text(
                        label,
                        color = Color.White,
                        fontSize = 18.sp,
                        fontWeight = FontWeight.Bold,
                        modifier = Modifier.padding(start = 10.dp),
                    )
                }
            }
        }
    }
}

@Composable
private fun RecognitionRow(item: RecognitionItem, detailed: Boolean) {
    val clipboard = LocalClipboardManager.current
    var copies by remember(item) { mutableStateOf(0) }
    LaunchedEffect(copies) { if (copies > 0) { delay(1800); copies = 0 } }
    val locale = Locale.getDefault()
    val time = remember(item.updatedMs, locale, detailed) {
        if (item.updatedMs <= 0L) "—" else
            SimpleDateFormat(if (detailed) "MM-dd HH:mm" else "HH:mm", locale).format(Date(item.updatedMs))
    }
    Row(Modifier.fillMaxWidth().heightIn(min = 52.dp)
        .clickable(enabled = item.text.isNotBlank(), role = Role.Button, onClickLabel = "复制识别文字") {
            clipboard.setText(AnnotatedString(item.text))
            copies++
        }.padding(horizontal = 14.dp, vertical = 9.dp),
        verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(10.dp)) {
        Column(Modifier.weight(1f)) {
            Text(item.text.ifBlank { "未识别到文字" }, color = VoiceColors.ink, fontWeight = FontWeight.Medium,
                fontSize = 15.sp, lineHeight = 22.sp, maxLines = if (detailed) Int.MAX_VALUE else 2,
                overflow = TextOverflow.Ellipsis)
            if (detailed) {
                Text("$time · ${item.recognizeMs} ms · ${audioSeconds(item.audioMs)} · ${if (item.cacheHit) "缓存命中" else "未命中缓存"}",
                    color = VoiceColors.secondary, fontFamily = FontFamily.Monospace, fontSize = 11.sp,
                    lineHeight = 16.sp, modifier = Modifier.padding(top = 4.dp))
            }
        }
        if (copies > 0) {
            Text("已复制", color = VoiceColors.live, fontSize = 12.sp)
        } else if (detailed) {
            VoiceGlyph(VoiceIcon.Copy, VoiceColors.secondary, Modifier.size(16.dp))
        } else {
            Column(horizontalAlignment = Alignment.End) {
                Text(time, color = VoiceColors.secondary, fontSize = 12.sp, fontFamily = FontFamily.Monospace)
                Text("${item.recognizeMs} ms", color = VoiceColors.secondary, fontSize = 11.sp,
                    fontFamily = FontFamily.Monospace)
            }
        }
    }
}

// Native history prepends entries, while the Java log buffer appends. Number equal
// records from the non-growing end so an insert doesn't re-key the old duplicates.
// Preserve the complete identity, not a hash: equal timestamps and hash collisions are legal.
private fun <T> rowKeys(rows: List<T>, newestFirst: Boolean, identity: (T) -> String): List<String> {
    val occurrences = mutableMapOf<String, Int>()
    val keys = MutableList(rows.size) { "" }
    val indices = if (newestFirst) rows.indices.reversed() else rows.indices
    for (index in indices) {
        val id = identity(rows[index])
        val seen = occurrences[id] ?: 0
        keys[index] = "$seen:$id"
        occurrences[id] = seen + 1
    }
    return keys
}

@Composable
private fun HistoryPage(snapshot: PocketSnapshot, onBack: () -> Unit) {
    val rows = snapshot.history
    val keys = remember(rows) {
        rowKeys(rows, newestFirst = true) { "${it.updatedMs}:${it.audioMs}:${it.recognizeMs}:${it.cacheHit}:${it.text}" }
    }
    Column(Modifier.fillMaxSize().padding(horizontal = 16.dp)) {
        PageHeader("识别记录", onBack) { VoiceBadge("${rows.size} 条") }
        if (rows.isEmpty()) {
            PaperCard { Text("暂无识别记录", color = VoiceColors.secondary, modifier = Modifier.padding(18.dp)) }
        } else {
            LazyColumn(contentPadding = PaddingValues(bottom = 14.dp), verticalArrangement = Arrangement.spacedBy(7.dp)) {
                itemsIndexed(rows, key = { i, _ -> keys[i] }) { _, item ->
                    PaperCard(radius = 14.dp, elevation = 0.dp) { RecognitionRow(item, detailed = true) }
                }
            }
        }
    }
}

@Composable
private fun LogsPage(snapshot: PocketSnapshot, onBack: () -> Unit, onClear: () -> Unit) {
    var confirm by remember { mutableStateOf(false) }
    val rows = snapshot.logs
    val keys = remember(rows) { rowKeys(rows, newestFirst = false) { it } }
    LaunchedEffect(confirm) { if (confirm) { delay(3000); confirm = false } }
    Column(Modifier.fillMaxSize().padding(horizontal = 16.dp)) {
        PageHeader("运行日志", onBack) {
            StudioTextAction(if (confirm) "确认清空？" else "清空", {
                if (confirm) { confirm = false; onClear() } else confirm = true
            }, enabled = rows.isNotEmpty(), color = if (confirm) VoiceColors.error else VoiceColors.accentDark,
                background = if (confirm) VoiceColors.errorSoft else Color.Transparent)
        }
        PaperCard(radius = 16.dp, containerColor = VoiceColors.surface, elevation = 0.dp) {
            SelectionContainer {
                Column(Modifier.padding(horizontal = 14.dp, vertical = 12.dp),
                    verticalArrangement = Arrangement.spacedBy(10.dp)) {
                    Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                        LogMetaCell("后端", snapshot.backend, Modifier.weight(1f))
                        LogMetaCell("端口", "${snapshot.port}", Modifier.weight(1f))
                    }
                    Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                        LogMetaCell("累计识别", "${snapshot.totalRequests} 次", Modifier.weight(1f))
                        LogMetaCell("缓存命中", "${snapshot.cacheHits} 次", Modifier.weight(1f))
                    }
                    VoiceDivider()
                    LogMetaCell("模型路径", snapshot.modelDir.ifBlank { "未指定" }, Modifier.fillMaxWidth())
                }
            }
        }
        Spacer(Modifier.height(10.dp))
        SelectionContainer(
            Modifier.weight(1f).fillMaxWidth().padding(bottom = 12.dp)
                .clip(RoundedCornerShape(18.dp))
                .background(VoiceColors.terminalBg)
                .border(1.dp, VoiceColors.terminalBorder, RoundedCornerShape(18.dp))
        ) {
            LazyColumn(Modifier.fillMaxSize(), contentPadding = PaddingValues(14.dp),
                verticalArrangement = Arrangement.spacedBy(7.dp)) {
                if (rows.isEmpty()) item(key = "empty") {
                    Text("暂无日志", color = VoiceColors.terminalMuted, fontFamily = FontFamily.Monospace, fontSize = 13.sp)
                }
                itemsIndexed(rows, key = { i, _ -> keys[i] }) { _, line ->
                    val lineColor = when {
                        line.contains("error", ignoreCase = true) || line.contains("失败") -> VoiceColors.terminalError
                        line.equals("Ready", ignoreCase = true) || line.contains("running", ignoreCase = true) -> VoiceColors.terminalLive
                        else -> VoiceColors.terminalInk
                    }
                    Text(line, color = lineColor, fontSize = 12.sp, lineHeight = 18.sp,
                        fontFamily = FontFamily.Monospace)
                }
            }
        }
    }
}

@Composable
private fun LogMetaCell(label: String, value: String, modifier: Modifier) {
    Column(modifier) {
        Text(label, color = VoiceColors.muted, fontSize = 11.sp, lineHeight = 14.sp)
        Text(value, color = VoiceColors.ink, fontSize = 12.sp, lineHeight = 17.sp,
            fontFamily = FontFamily.Monospace, fontWeight = FontWeight.Medium,
            modifier = Modifier.padding(top = 2.dp))
    }
}
