package com.stt.mobile

import android.content.Context
import android.view.View
import androidx.activity.compose.BackHandler
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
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
import androidx.compose.ui.draw.drawWithCache
import androidx.compose.ui.draw.shadow
import androidx.compose.ui.geometry.CornerRadius
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.Path
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.graphics.StrokeJoin
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.graphics.drawscope.clipPath
import androidx.compose.ui.graphics.drawscope.rotate
import androidx.compose.ui.graphics.drawscope.scale
import androidx.compose.ui.platform.ComposeView
import androidx.compose.ui.platform.LocalClipboardManager
import androidx.compose.ui.platform.ViewCompositionStrategy
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.AnnotatedString
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import kotlinx.coroutines.delay
import kotlinx.coroutines.isActive
import org.json.JSONObject
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale

internal object VoiceColors {
    val background = Color(0xFFEAF1FF)
    val ink = Color(0xFF211D42)
    val secondary = Color(0xFF666884)
    val accent = Color(0xFF7063E9)
    val line = Color(0xFFD3DAF0)
    val error = Color(0xFFB63E58)
}

object ComposeUi {
    @JvmStatic
    fun createView(context: Context, host: ComposeUiHost): View = ComposeView(context).apply {
        setViewCompositionStrategy(ViewCompositionStrategy.DisposeOnViewTreeLifecycleDestroyed)
        setContent { PocketVoiceApp(host) }
    }
}

@Composable
private fun PocketVoiceApp(host: ComposeUiHost) {
    var snapshot by remember { mutableStateOf(readSnapshot(host)) }
    var nowMs by remember { mutableStateOf(System.currentTimeMillis()) }
    var page by rememberSaveable { mutableStateOf("home") }
    var logsParent by rememberSaveable { mutableStateOf("home") }
    LaunchedEffect(host) {
        while (isActive) {
            snapshot = readSnapshot(host)
            nowMs = System.currentTimeMillis() / 1000 * 1000
            delay(250)
        }
    }
    val onBack = { page = if (page == "logs") logsParent else "home" }
    BackHandler(enabled = page != "home", onBack = onBack)
    MaterialTheme(colorScheme = lightColorScheme(
        primary = VoiceColors.accent, background = VoiceColors.background,
        surface = VoiceColors.background, onSurface = VoiceColors.ink,
    )) {
        Box(Modifier.fillMaxSize().background(Brush.verticalGradient(listOf(
            Color(0xFFF0F4FE), Color(0xFFE7EFFB), Color(0xFFEAF1FF),
        ))).drawWithCache {
            val wash = Brush.radialGradient(listOf(Color(0x667F94E9), Color.Transparent),
                center = Offset(size.width * .88f, size.height * .58f), radius = size.width * .83f)
            val light = Brush.radialGradient(listOf(Color(0x96FFFFFF), Color.Transparent),
                center = Offset(size.width * .16f, size.height * .70f), radius = size.width * .88f)
            onDrawBehind { drawRect(wash, alpha = .28f); drawRect(light, alpha = .60f) }
        }.safeDrawingPadding()) {
            when (page) {
                "settings" -> V4Settings(snapshot, host, onBack) {
                    logsParent = "settings"
                    page = "logs"
                }
                "logs" -> LogsPage(snapshot, onBack, onClear = { host.clearLog() })
                "history" -> HistoryPage(snapshot, onBack)
                else -> HomePage(snapshot, nowMs, host,
                    onSettings = { page = "settings" },
                    onHistory = { page = "history" },
                    onLogs = { logsParent = "home"; page = "logs" },
                )
            }
        }
    }
}

@Composable
private fun HomePage(
    snapshot: PocketSnapshot, nowMs: Long, host: ComposeUiHost,
    onSettings: () -> Unit, onHistory: () -> Unit, onLogs: () -> Unit,
) {
    Column(Modifier.fillMaxSize().padding(horizontal = 16.dp)) {
        Column(Modifier.weight(1f).verticalScroll(rememberScrollState())) {
            Row(Modifier.fillMaxWidth().padding(start = 10.dp, top = 2.dp, bottom = 8.dp),
                verticalAlignment = Alignment.CenterVertically) {
                Text("PocketVoice", color = VoiceColors.ink, fontSize = 32.sp,
                    fontWeight = FontWeight.ExtraBold, letterSpacing = .35.sp, modifier = Modifier.weight(1f))
                VoiceIconButton(VoiceIcon.Settings, "打开设置", onClick = onSettings)
            }
            val statusColor = when (snapshot.status) {
                "running" -> Color(0xFF38B94C)
                "starting", "stopping" -> Color(0xFFD19B37)
                "error" -> VoiceColors.error
                else -> VoiceColors.secondary
            }
            Row(Modifier.padding(start = 12.dp), verticalAlignment = Alignment.CenterVertically) {
                Box(Modifier.size(12.dp).background(statusColor, CircleShape))
                Text(statusLabel(snapshot.status), color = VoiceColors.ink, fontSize = 19.sp,
                    fontWeight = FontWeight.SemiBold, modifier = Modifier.padding(start = 12.dp))
            }
            Box(Modifier.fillMaxWidth().padding(top = 28.dp)) {
                LatestRecognition(snapshot, nowMs, Modifier.padding(top = 4.dp))
                StaticJelly(Modifier.align(Alignment.TopEnd).offset(x = (-15).dp, y = (-46).dp).size(106.dp, 68.dp))
            }
            if (snapshot.lastError.isNotBlank() && snapshot.status == "error") {
                Text(snapshot.lastError, color = VoiceColors.error, fontSize = 14.sp,
                    modifier = Modifier.padding(horizontal = 12.dp, vertical = 12.dp))
            }
            Text("最近", color = VoiceColors.ink, fontSize = 22.sp, fontWeight = FontWeight.Bold,
                modifier = Modifier.padding(top = 10.dp).fillMaxWidth().clip(RoundedCornerShape(12.dp))
                    .clickable(role = Role.Button, onClickLabel = "查看全部识别记录", onClick = onHistory)
                    .padding(start = 10.dp, end = 10.dp, top = 10.dp, bottom = 4.dp))
            val recent = snapshot.history.dropWhile {
                it.updatedMs == snapshot.lastUpdatedMs && it.text == snapshot.lastText
            }.take(2)
            if (recent.isEmpty()) {
                Text("暂无更早记录", color = VoiceColors.secondary, fontSize = 16.sp,
                    modifier = Modifier.padding(horizontal = 14.dp, vertical = 10.dp))
            }
            recent.forEachIndexed { index, item ->
                RecognitionRow(item)
                if (index < recent.lastIndex) VoiceDivider(Modifier.padding(horizontal = 12.dp))
            }
            VoiceActionRow(VoiceIcon.Log, "运行日志", onLogs,
                modifier = Modifier.padding(vertical = 6.dp), color = VoiceColors.secondary)
        }
        Spacer(Modifier.height(5.dp))
        ServiceDock(snapshot, host, onSettings)
        Spacer(Modifier.height(9.dp))
    }
}

@Composable
private fun LatestRecognition(snapshot: PocketSnapshot, nowMs: Long, modifier: Modifier = Modifier) {
    val clipboard = LocalClipboardManager.current
    var copied by remember(snapshot.lastUpdatedMs, snapshot.lastText) { mutableStateOf(false) }
    LaunchedEffect(copied) { if (copied) { delay(1800); copied = false } }
    val hasResult = snapshot.lastUpdatedMs > 0
    val latest = snapshot.lastText.ifBlank { if (hasResult) "未识别到文字" else "等待第一句话" }
    GlassCard(modifier, radius = 31, brightRim = true) {
        Column(Modifier.padding(start = 26.dp, end = 26.dp, top = 18.dp, bottom = 22.dp)) {
            Text("最近识别", color = VoiceColors.ink, fontSize = 20.sp, fontWeight = FontWeight.Bold)
            SelectionContainer {
                Text(latest, color = if (hasResult) VoiceColors.ink else VoiceColors.secondary,
                    fontSize = if (latest.length > 36) 28.sp else 43.sp,
                    lineHeight = if (latest.length > 36) 42.sp else 61.sp,
                    fontWeight = FontWeight.Bold,
                    modifier = Modifier.fillMaxWidth().heightIn(min = 148.dp).padding(top = 14.dp, bottom = 10.dp))
            }
            Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                Text(if (copied) "已复制" else if (hasResult) formatAge(snapshot.lastUpdatedMs, nowMs) else "尚无记录",
                    color = VoiceColors.secondary, fontSize = 16.sp, modifier = Modifier.weight(1f))
                VoiceIconButton(VoiceIcon.Copy, "复制最近识别", enabled = snapshot.lastText.isNotBlank()) {
                    clipboard.setText(AnnotatedString(snapshot.lastText))
                    copied = true
                }
            }
            VoiceDivider(Modifier.padding(top = 6.dp, bottom = 14.dp))
            Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                Row(Modifier.weight(1f), verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(9.dp, Alignment.CenterHorizontally)) {
                    VoiceGlyph(VoiceIcon.Bolt, VoiceColors.accent, Modifier.size(22.dp))
                    Text(if (hasResult) "${snapshot.lastRecognizeMs} ms 识别" else "— ms 识别",
                        color = VoiceColors.secondary, fontSize = 16.sp)
                }
                Box(Modifier.width(1.dp).height(22.dp).background(VoiceColors.line))
                Row(Modifier.weight(1f), verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.Center) {
                    VoiceGlyph(VoiceIcon.Wave, VoiceColors.accent, Modifier.size(22.dp))
                    Text(if (hasResult) String.format(Locale.US, "  %.1f s 音频", snapshot.lastAudioMs / 1000.0) else "  — s 音频",
                        color = VoiceColors.secondary, fontSize = 16.sp)
                }
            }
        }
    }
}

@Composable
private fun ServiceDock(snapshot: PocketSnapshot, host: ComposeUiHost, onSettings: () -> Unit) {
    val busy = snapshot.status == "starting" || snapshot.status == "stopping"
    val running = snapshot.status == "running"
    GlassCard(radius = 29, brightRim = true) {
        Column(Modifier.padding(8.dp)) {
            Row(Modifier.fillMaxWidth().clip(RoundedCornerShape(20.dp))
                .clickable(role = Role.Button, onClickLabel = "选择模型", onClick = onSettings)
                .padding(horizontal = 16.dp, vertical = 9.dp), verticalAlignment = Alignment.CenterVertically) {
                VoiceGlyph(VoiceIcon.Spark, VoiceColors.accent, Modifier.size(28.dp))
                Column(Modifier.weight(1f).padding(horizontal = 16.dp)) {
                    Text(backendName(snapshot.backend), color = VoiceColors.ink, fontSize = 21.sp, fontWeight = FontWeight.Bold)
                    Text("${policyTitle(snapshot.backendPolicy)} · ${accelLabel(snapshot)}",
                        color = VoiceColors.secondary, fontSize = 16.sp)
                }
                VoiceGlyph(VoiceIcon.Chevron, VoiceColors.ink, Modifier.size(20.dp))
            }
            Row(Modifier.padding(top = 8.dp, bottom = 9.dp).fillMaxWidth().heightIn(min = 60.dp)
                .clip(CircleShape).background(Brush.horizontalGradient(listOf(
                    Color(0xFF7A78E6).copy(alpha = if (busy) .55f else 1f),
                    Color(0xFF6063DC).copy(alpha = if (busy) .55f else 1f),
                )))
                .clickable(enabled = !busy, role = Role.Button) {
                    if (running) host.stop() else host.start()
                }.padding(12.dp),
                verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.Center) {
                VoiceGlyph(if (running) VoiceIcon.Stop else VoiceIcon.Play, Color.White, Modifier.size(25.dp))
                Text(when (snapshot.status) {
                    "running" -> "停止服务"
                    "starting" -> "正在启动…"
                    "stopping" -> "正在停止…"
                    "error" -> "重试启动"
                    else -> "启动服务"
                }, color = Color.White, fontSize = 22.sp, fontWeight = FontWeight.Bold,
                    modifier = Modifier.padding(start = 16.dp))
            }
        }
    }
}

@Composable
private fun RecognitionRow(item: RecognitionItem) {
    val clipboard = LocalClipboardManager.current
    var copied by remember(item) { mutableStateOf(false) }
    LaunchedEffect(copied) { if (copied) { delay(1800); copied = false } }
    Row(Modifier.fillMaxWidth().clip(RoundedCornerShape(12.dp))
        .clickable(enabled = item.text.isNotBlank(), role = Role.Button, onClickLabel = "复制识别文字") {
            clipboard.setText(AnnotatedString(item.text)); copied = true
        }.padding(horizontal = 14.dp, vertical = 9.dp),
        verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(16.dp)) {
        Text(item.text.ifBlank { "未识别到文字" }, color = VoiceColors.ink, fontSize = 18.sp, fontWeight = FontWeight.Medium,
            lineHeight = 24.sp, modifier = Modifier.weight(1f))
        Text(if (copied) "已复制" else if (item.updatedMs > 0)
            SimpleDateFormat("HH:mm", Locale.getDefault()).format(Date(item.updatedMs)) else "—",
            color = VoiceColors.secondary, fontSize = 16.sp)
    }
}

@Composable
private fun HistoryPage(snapshot: PocketSnapshot, onBack: () -> Unit) {
    Column(Modifier.fillMaxSize().padding(horizontal = 16.dp)) {
        PageHeader("最近", onBack)
        LazyColumn {
            if (snapshot.history.isEmpty()) item {
                Text("暂无识别记录", color = VoiceColors.secondary, modifier = Modifier.padding(16.dp))
            }
            items(snapshot.history) { item ->
                RecognitionRow(item)
                VoiceDivider(Modifier.padding(horizontal = 14.dp))
            }
        }
    }
}

@Composable
private fun LogsPage(snapshot: PocketSnapshot, onBack: () -> Unit, onClear: () -> Unit) {
    Column(Modifier.fillMaxSize().padding(horizontal = 16.dp)) {
        PageHeader("运行日志", onBack, onClear)
        SelectionContainer {
            LazyColumn(Modifier.fillMaxSize(), contentPadding = PaddingValues(12.dp),
                verticalArrangement = Arrangement.spacedBy(12.dp)) {
                item {
                    Text("${snapshot.backend}\n${snapshot.modelDir}\n端口 ${snapshot.port} · 已识别 ${snapshot.totalRequests} · 缓存命中 ${snapshot.cacheHits}",
                        color = VoiceColors.secondary, fontSize = 13.sp, lineHeight = 20.sp)
                }
                items(snapshot.logs.ifEmpty { listOf("暂无日志") }) { line ->
                    Text(line, color = VoiceColors.ink, fontSize = 13.sp, lineHeight = 20.sp,
                        fontFamily = FontFamily.Monospace)
                }
            }
        }
    }
}

@Composable
internal fun PageHeader(title: String, onBack: () -> Unit, onClear: (() -> Unit)? = null) {
    Row(Modifier.fillMaxWidth().padding(top = 2.dp, bottom = 18.dp), verticalAlignment = Alignment.CenterVertically) {
        VoiceIconButton(VoiceIcon.Back, "返回", onClick = onBack)
        Text(title, color = VoiceColors.ink, fontSize = 28.sp, fontWeight = FontWeight.Bold,
            modifier = Modifier.weight(1f).padding(start = 16.dp))
        if (onClear != null) Text("清空", color = VoiceColors.accent, fontSize = 16.sp,
            modifier = Modifier.clip(RoundedCornerShape(12.dp)).clickable(role = Role.Button, onClick = onClear).padding(14.dp))
    }
}

@Composable
internal fun GlassCard(
    modifier: Modifier = Modifier, radius: Int = 20, brightRim: Boolean = false,
    content: @Composable () -> Unit,
) {
    val shape = RoundedCornerShape(radius.dp)
    val shadowColor = Color(0xFF9DAEDE)
    val rim = if (brightRim) Brush.linearGradient(listOf(Color.White, Color(0xB8FFFFFF), Color(0xEBFFFFFF)))
    else Brush.verticalGradient(listOf(Color(0xFFDAE3F8), Color(0xFFCFDAF3)))
    Box(modifier.fillMaxWidth().shadow(if (brightRim) 8.dp else 4.dp, shape, clip = false,
        ambientColor = shadowColor, spotColor = shadowColor).clip(shape).drawWithCache {
        val frostColors = if (brightRim) listOf(Color(0xFFF8FAFE), Color(0xFFF0F3FD), Color(0xFFE4E9FA))
        else listOf(Color(0xFFF5F7FD), Color(0xFFF0F4FD), Color(0xFFEBEFFB))
        val frost = Brush.linearGradient(frostColors,
            start = Offset.Zero, end = Offset(size.width, size.height))
        val reflection = Brush.radialGradient(listOf(Color(0x78FFFFFF), Color.Transparent),
            center = Offset(size.width * .02f, size.height * .86f), radius = size.width * .89f)
        onDrawBehind { drawRect(frost); drawRect(reflection) }
    }.border(if (brightRim) 1.5.dp else 1.dp, rim, shape)) { content() }
}

@Composable
internal fun VoiceDivider(modifier: Modifier = Modifier) {
    Box(modifier.fillMaxWidth().height(1.dp).background(VoiceColors.line))
}

@Composable
internal fun VoiceActionRow(
    icon: VoiceIcon, title: String, onClick: () -> Unit, modifier: Modifier = Modifier,
    color: Color = VoiceColors.ink, enabled: Boolean = true,
) {
    Row(modifier.fillMaxWidth().clip(RoundedCornerShape(14.dp))
        .clickable(enabled = enabled, role = Role.Button, onClick = onClick)
        .padding(horizontal = 14.dp, vertical = 15.dp),
        verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(16.dp)) {
        VoiceGlyph(icon, color, Modifier.size(24.dp))
        Text(title, color = color, fontSize = 18.sp, fontWeight = FontWeight.Medium, modifier = Modifier.weight(1f))
        VoiceGlyph(VoiceIcon.Chevron, VoiceColors.secondary, Modifier.size(20.dp))
    }
}

internal enum class VoiceIcon { Settings, Back, Chevron, Copy, Bolt, Wave, Spark, Stop, Play, Log, Document, Import, Cache, Check }

@Composable
internal fun VoiceIconButton(icon: VoiceIcon, label: String, enabled: Boolean = true, onClick: () -> Unit) {
    Box(Modifier.size(48.dp).clip(CircleShape).semantics { contentDescription = label }
        .clickable(enabled = enabled, role = Role.Button, onClick = onClick), Alignment.Center) {
        VoiceGlyph(icon, (if (icon == VoiceIcon.Copy) VoiceColors.accent else VoiceColors.ink)
            .copy(alpha = if (enabled) 1f else .35f), Modifier.size(if (icon == VoiceIcon.Settings) 31.dp else 27.dp))
    }
}

@Composable
internal fun VoiceGlyph(icon: VoiceIcon, color: Color, modifier: Modifier = Modifier) {
    Canvas(modifier) {
        scale(size.width / 24f, size.height / 24f, pivot = Offset.Zero) {
            val stroke = Stroke(1.8f, cap = StrokeCap.Round, join = StrokeJoin.Round)
            fun line(vararg points: Float) {
                val path = Path().apply {
                    moveTo(points[0], points[1])
                    for (index in 2 until points.size step 2) lineTo(points[index], points[index + 1])
                }
                drawPath(path, color, style = stroke)
            }
            when (icon) {
                VoiceIcon.Back -> { line(10f, 4f, 2f, 12f, 10f, 20f); line(3f, 12f, 22f, 12f) }
                VoiceIcon.Chevron -> line(9f, 5f, 15f, 12f, 9f, 19f)
                VoiceIcon.Check -> line(5f, 12f, 10f, 17f, 19f, 7f)
                VoiceIcon.Copy -> {
                    drawRoundRect(color, Offset(9f, 3f), Size(13f, 14f), CornerRadius(2.5f), style = stroke)
                    drawRoundRect(VoiceColors.background, Offset(3f, 8f), Size(13f, 14f), CornerRadius(2.5f))
                    drawRoundRect(color, Offset(3f, 8f), Size(13f, 14f), CornerRadius(2.5f), style = stroke)
                }
                VoiceIcon.Stop -> drawRoundRect(color, Offset(3f, 3f), Size(18f, 18f), CornerRadius(2.5f))
                VoiceIcon.Play -> drawPath(Path().apply { moveTo(7f, 3f); lineTo(21f, 12f); lineTo(7f, 21f); close() }, color)
                VoiceIcon.Bolt -> line(15f, 2f, 5f, 13f, 11f, 14f, 8f, 22f, 19f, 10f, 13f, 9f, 15f, 2f)
                VoiceIcon.Wave -> {
                    listOf(7f, 13f, 20f, 13f, 7f).forEachIndexed { index, height ->
                        line(3f + index * 4.5f, 12f - height / 2, 3f + index * 4.5f, 12f + height / 2)
                    }
                }
                VoiceIcon.Log -> {
                    drawRoundRect(color, Offset(3f, 3f), Size(18f, 18f), CornerRadius(2f), style = stroke)
                    line(7f, 8f, 16f, 8f); line(7f, 13f, 15f, 13f)
                }
                VoiceIcon.Document -> {
                    line(6f, 2f, 14f, 2f, 21f, 9f, 21f, 22f, 4f, 22f, 4f, 4f, 6f, 2f)
                    line(14f, 2f, 14f, 9f, 21f, 9f)
                    line(8f, 13f, 16f, 13f); line(8f, 17f, 16f, 17f)
                }
                VoiceIcon.Import -> {
                    line(12f, 16f, 12f, 2f); line(6f, 8f, 12f, 2f, 18f, 8f)
                    line(3f, 15f, 3f, 21f, 21f, 21f, 21f, 15f)
                }
                VoiceIcon.Cache -> {
                    drawOval(color, Offset(3f, 2f), Size(18f, 7f), style = stroke)
                    line(3f, 6f, 3f, 18f); line(21f, 6f, 21f, 18f)
                    drawArc(color, 0f, 180f, false, Offset(3f, 8f), Size(18f, 7f), style = stroke)
                    drawArc(color, 0f, 180f, false, Offset(3f, 14f), Size(18f, 7f), style = stroke)
                }
                VoiceIcon.Spark -> {
                    val path = Path().apply {
                        moveTo(12f, 1f); cubicTo(15f, 9f, 15f, 9f, 23f, 12f)
                        cubicTo(15f, 15f, 15f, 15f, 12f, 23f)
                        cubicTo(9f, 15f, 9f, 15f, 1f, 12f)
                        cubicTo(9f, 9f, 9f, 9f, 12f, 1f); close()
                    }
                    drawPath(path, color, style = stroke)
                }
                VoiceIcon.Settings -> {
                    val path = Path().apply {
                        moveTo(10f, 2f); lineTo(14f, 2f); lineTo(15.3f, 5.4f); lineTo(17.2f, 6.5f)
                        lineTo(20.8f, 5.9f); lineTo(22.8f, 9.4f); lineTo(20.5f, 12f)
                        lineTo(22.8f, 14.6f); lineTo(20.8f, 18.1f); lineTo(17.2f, 17.5f)
                        lineTo(15.3f, 18.6f); lineTo(14f, 22f); lineTo(10f, 22f)
                        lineTo(8.7f, 18.6f); lineTo(6.8f, 17.5f); lineTo(3.2f, 18.1f)
                        lineTo(1.2f, 14.6f); lineTo(3.5f, 12f); lineTo(1.2f, 9.4f)
                        lineTo(3.2f, 5.9f); lineTo(6.8f, 6.5f); lineTo(8.7f, 5.4f); close()
                    }
                    drawPath(path, color, style = stroke)
                    drawCircle(color, 4f, Offset(12f, 12f), style = stroke)
                }
            }
        }
    }
}

@Composable
private fun StaticJelly(modifier: Modifier) {
    Canvas(modifier) {
        scale(size.width / 140f, size.height / 100f, pivot = Offset.Zero) {
            drawOval(Color(0x237178C7), Offset(2f, 81f), Size(136f, 18f))
            drawOval(Color(0x28636CC3), Offset(14f, 83f), Size(112f, 11f))
            val body = Path().apply {
                moveTo(15f, 76f)
                cubicTo(11f, 47f, 34f, 10f, 67f, 9f)
                cubicTo(100f, 7f, 126f, 39f, 126f, 73f)
                cubicTo(127f, 88f, 116f, 92f, 104f, 88f)
                cubicTo(90f, 83f, 87f, 97f, 72f, 91f)
                cubicTo(56f, 83f, 52f, 94f, 38f, 89f)
                cubicTo(27f, 85f, 17f, 91f, 15f, 76f); close()
            }
            drawPath(body, Brush.linearGradient(listOf(Color(0xFFEEEDFF), Color(0xFFC6C7FF), Color(0xFFABADEC)),
                Offset(24f, 11f), Offset(118f, 96f)))
            clipPath(body) {
                drawRect(Brush.radialGradient(listOf(Color(0xCFFBFAFF), Color.Transparent),
                    center = Offset(36f, 17f), radius = 67f))
                drawRect(Brush.radialGradient(listOf(Color(0x92FAF8FF), Color.Transparent),
                    center = Offset(62f, 99f), radius = 61f))
            }
            drawPath(body, Brush.linearGradient(listOf(Color.White, Color(0x8DF1F2FF), Color(0xFFDCDDFD)),
                Offset(34f, 12f), Offset(103f, 95f)), style = Stroke(1.6f))
            rotate(-30f, pivot = Offset(52f, 24f)) {
                drawOval(Color(0xF7FFFFFF), Offset(39f, 20f), Size(24f, 8f))
            }
            rotate(-35f, pivot = Offset(33f, 35f)) {
                drawOval(Color(0xEFFFFFFF), Offset(30f, 31f), Size(7f, 7f))
            }
            drawOval(Color(0x94FFFFFF), Offset(66f, 14f), Size(15f, 3f))
            drawPath(Path().apply {
                moveTo(24f, 73f); cubicTo(25f, 88f, 42f, 87f, 50f, 85f)
                cubicTo(60f, 83f, 69f, 89f, 78f, 89f)
                cubicTo(89f, 89f, 95f, 84f, 104f, 86f)
            }, Color(0x8AFFFFFF), style = Stroke(2.7f, cap = StrokeCap.Round))
            listOf(53f, 87f).forEach { x ->
                drawOval(VoiceColors.ink, Offset(x, 47f), Size(6f, 11f))
                drawOval(Color(0x90FFFFFF), Offset(x + 1.5f, 48f), Size(1.5f, 2.5f))
            }
            drawPath(Path().apply { moveTo(68f, 59f); cubicTo(69f, 65f, 75f, 65f, 77f, 59f) },
                VoiceColors.ink, style = Stroke(2f, cap = StrokeCap.Round))
        }
    }
}

private fun statusLabel(status: String): String = when (status) {
    "running" -> "运行中"
    "starting" -> "启动中"
    "stopping" -> "停止中"
    "error" -> "启动失败"
    else -> "已停止"
}

internal fun backendName(id: String): String = when {
    id.startsWith("sensevoice") -> "SenseVoice"
    id.startsWith("fire_red") -> "FireRed"
    id.startsWith("paraformer") -> "Paraformer"
    id.startsWith("qwen3") -> "Qwen3"
    id.startsWith("zipformer") -> "Zipformer"
    else -> "自动"
}

private fun accelLabel(snapshot: PocketSnapshot): String = when {
    snapshot.cpuFallback -> "CPU 兜底"
    snapshot.backend == "unknown" -> "待启动"
    snapshot.backend.contains("qnn") -> "NPU"
    else -> "CPU"
}

private fun policyTitle(id: String): String = when (id) {
    "standard" -> "标准中文"
    "fast" -> "极速"
    "mixed" -> "兼顾中英"
    "rescue" -> "兼容兜底"
    "firered", "firered_qnn" -> "精准识别"
    "zipformer_qnn" -> "实验"
    else -> "自动选择"
}

private fun formatAge(ms: Long, nowMs: Long): String {
    val seconds = ((nowMs - ms) / 1000).coerceAtLeast(0)
    return when {
        seconds < 5 -> "刚刚"
        seconds < 60 -> "$seconds 秒前"
        seconds < 3600 -> "${seconds / 60} 分钟前"
        else -> "${seconds / 3600} 小时前"
    }
}

internal data class RecognitionItem(
    val text: String,
    val audioMs: Int,
    val recognizeMs: Int,
    val updatedMs: Long,
    val cacheHit: Boolean,
)

internal data class PocketSnapshot(
    val status: String = "stopped",
    val backend: String = "unknown",
    val cpuFallback: Boolean = false,
    val backendPolicy: String = "auto",
    val modelDir: String = "",
    val port: Int = 27000,
    val lastText: String = "",
    val lastAudioMs: Int = 0,
    val lastRecognizeMs: Int = 0,
    val lastUpdatedMs: Long = 0,
    val totalRequests: Int = 0,
    val cacheHits: Int = 0,
    val cacheEnabled: Boolean = false,
    val importStatus: String = "",
    val lastError: String = "",
    val history: List<RecognitionItem> = emptyList(),
    val logs: List<String> = emptyList(),
)

private fun readSnapshot(host: ComposeUiHost): PocketSnapshot {
    return try {
        val json = JSONObject(host.getSnapshotJson())
        val history = buildList {
            json.optJSONArray("history")?.let { array ->
                for (i in 0 until array.length()) {
                    val item = array.optJSONObject(i) ?: continue
                    add(RecognitionItem(
                        text = item.optString("text"),
                        audioMs = item.optInt("audioMs"),
                        recognizeMs = item.optInt("recognizeMs"),
                        updatedMs = item.optLong("updatedMs"),
                        cacheHit = item.optBoolean("cacheHit"),
                    ))
                }
            }
        }
        val logs = buildList {
            json.optJSONArray("logs")?.let { array ->
                for (i in 0 until array.length()) add(array.optString(i))
            }
        }
        PocketSnapshot(
            status = json.optString("status", "stopped"),
            backend = json.optString("backend", "unknown"),
            cpuFallback = json.optBoolean("cpuFallback"),
            backendPolicy = json.optString("backendPolicy", "auto"),
            modelDir = json.optString("modelDir"), port = json.optInt("port", 27000),
            lastText = json.optString("lastText"), lastAudioMs = json.optInt("lastAudioMs"),
            lastRecognizeMs = json.optInt("lastRecognizeMs"), lastUpdatedMs = json.optLong("lastUpdatedMs"),
            totalRequests = json.optInt("totalRequests"), cacheHits = json.optInt("cacheHits"),
            cacheEnabled = json.optBoolean("cacheEnabled"), importStatus = json.optString("importStatus"),
            lastError = json.optString("lastError"), history = history, logs = logs,
        )
    } catch (_: Exception) {
        PocketSnapshot(status = "error", lastError = "无法读取运行状态", logs = listOf("Failed to read runtime snapshot"))
    }
}
