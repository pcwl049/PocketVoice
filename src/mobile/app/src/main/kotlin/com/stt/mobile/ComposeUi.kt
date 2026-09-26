package com.stt.mobile

import android.content.Context
import android.view.View
import androidx.compose.animation.AnimatedContent
import androidx.compose.animation.AnimatedVisibility
import androidx.compose.animation.ExperimentalAnimationApi
import androidx.compose.animation.fadeIn
import androidx.compose.animation.fadeOut
import androidx.compose.animation.scaleIn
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
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.ModalBottomSheet
import androidx.compose.material3.Surface
import androidx.compose.material3.Switch
import androidx.compose.material3.SwitchDefaults
import androidx.compose.material3.Text
import androidx.compose.material3.rememberModalBottomSheetState
import androidx.compose.runtime.Composable
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.compositionLocalOf
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.shadow
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Rect
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.Path
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.ui.platform.ComposeView
import androidx.compose.ui.platform.ViewCompositionStrategy
import androidx.compose.ui.semantics.Role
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
import kotlin.math.cos
import kotlin.math.sin

internal data class V4Palette(
    val paper: Color,
    val paper2: Color,
    val card: Color,
    val cardSolid: Color,
    val ink: Color,
    val ink2: Color,
    val ink3: Color,
    val line: Color,
    val coral: Color,
    val tangerine: Color,
    val sun: Color,
    val pink: Color,
    val lilac: Color,
    val sky: Color,
    val mint: Color,
    val leaf: Color,
    val amber: Color,
    val danger: Color,
)

internal val LocalV4Palette = compositionLocalOf {
    V4Palette(
        paper = Color(0xFFFFF6EC), paper2 = Color(0xFFFFEBDD), card = Color(0xD9FFFDF8),
        cardSolid = Color(0xFFFFFDFA), ink = Color(0xFF2E2236), ink2 = Color(0xFF6F5F74),
        ink3 = Color(0xFFA898AA), line = Color(0x172E2236), coral = Color(0xFFFF6A55),
        tangerine = Color(0xFFFF9D3F), sun = Color(0xFFFFCC47), pink = Color(0xFFFF7DB2),
        lilac = Color(0xFF9B8BFF), sky = Color(0xFF45B4FF), mint = Color(0xFF25C79A),
        leaf = Color(0xFF45C567), amber = Color(0xFFF0A232), danger = Color(0xFFEE4F5B),
    )
}

internal val DisplayFont = FontFamily.SansSerif
internal val BodyFont = FontFamily.SansSerif
internal val MonoFont = FontFamily.Monospace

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

internal val policyOptions = listOf(
    Triple("auto", "自动", "按场景选择实际后端"),
    Triple("standard", "标准中文", "SenseVoice · QNN"),
    Triple("firered", "FireRed 精准", "FireRedASR2-CTC"),
    Triple("firered_qnn", "FireRed NPU", "FireRedASR2-CTC · QNN"),
    Triple("fast", "极速", "Paraformer · QNN"),
    Triple("mixed", "兼顾中英", "Paraformer · XNNPACK"),
    Triple("rescue", "兼容兜底", "Qwen3-ASR · CPU"),
    Triple("zipformer_qnn", "Zipformer（实验性）", "仅用于测试，不建议生产使用"),
)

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
    var settingsOpen by remember { mutableStateOf(false) }
    var stopRequested by remember { mutableStateOf(false) }
    val palette = LocalV4Palette.current

    LaunchedEffect(host) {
        while (isActive) {
            snapshot = readSnapshot(host)
            delay(250)
        }
    }
    LaunchedEffect(snapshot.status) {
        if (snapshot.status != "stopping") stopRequested = false
    }
    val effectiveStatus = if (stopRequested) "stopping" else snapshot.status

    CompositionLocalProvider(LocalV4Palette provides palette) {
        Box(
            modifier = Modifier
                .fillMaxSize()
                .background(
                    Brush.radialGradient(
                        listOf(Color(0xFFFFC6A3).copy(alpha = .50f), Color.Transparent),
                        center = Offset(0f, 0f), radius = 800f,
                    ),
                )
                .background(
                    Brush.verticalGradient(listOf(palette.paper, Color(0xFFFFEDE0), palette.paper2)),
                ),
        ) {
            V4World()
            Column(
                modifier = Modifier
                    .fillMaxSize()
                    .verticalScroll(rememberScrollState())
                    .windowInsetsPadding(WindowInsets.systemBars)
                    .windowInsetsPadding(WindowInsets.navigationBars)
                    .padding(horizontal = 16.dp, vertical = 10.dp),
                verticalArrangement = Arrangement.spacedBy(16.dp),
            ) {
                V4TopBar(onSettings = { settingsOpen = true })
                V4Hero(
                    snapshot = snapshot.copy(status = effectiveStatus),
                    onPoke = { },
                )
                V4ActionDock(
                    status = effectiveStatus,
                    onStart = { host.start() },
                    onStop = { stopRequested = true; host.stop() },
                )
                V4Stats(snapshot)
                V4Feed(snapshot)
                V4Model(snapshot, onSettings = { settingsOpen = true })
                V4Logs(snapshot, onClear = { host.clearLog() })
                Text(
                    text = "在电脑前说话，在 VRChat 里冒泡",
                    color = palette.ink3,
                    fontSize = 12.sp,
                    fontFamily = BodyFont,
                    modifier = Modifier.fillMaxWidth().padding(bottom = 12.dp),
                    textAlign = androidx.compose.ui.text.style.TextAlign.Center,
                )
            }
            if (settingsOpen) {
                V4Settings(
                    snapshot = snapshot,
                    host = host,
                    onDismiss = { settingsOpen = false },
                    onNotice = { },
                )
            }
        }
    }
}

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

@Composable
private fun V4World() {
    val p = LocalV4Palette.current
    val loop = rememberInfiniteTransition()
    val drift by loop.animateFloat(0f, 1f, infiniteRepeatable(tween(16000, easing = FastOutSlowInEasing), RepeatMode.Reverse))
    Canvas(Modifier.fillMaxSize()) {
        val r = size.minDimension * .52f
        drawCircle(Brush.radialGradient(listOf(Color(0xFFFFC6A3).copy(alpha = .48f), Color.Transparent), center = Offset(size.width * (.08f + drift * .03f), size.height * .13f), radius = r), r, Offset(size.width * (.08f + drift * .03f), size.height * .13f))
        drawCircle(Brush.radialGradient(listOf(Color(0xFFFFB6D4).copy(alpha = .35f), Color.Transparent), center = Offset(size.width * (.95f - drift * .04f), size.height * .52f), radius = r), r, Offset(size.width * (.95f - drift * .04f), size.height * .52f))
        drawCircle(Brush.radialGradient(listOf(Color(0xFFBDEED6).copy(alpha = .42f), Color.Transparent), center = Offset(size.width * .22f, size.height * 1.04f), radius = r), r, Offset(size.width * .22f, size.height * 1.04f))
    }
}

@Composable
private fun V4TopBar(onSettings: () -> Unit) {
    val p = LocalV4Palette.current
    Row(Modifier.fillMaxWidth().padding(top = 2.dp), Arrangement.SpaceBetween, Alignment.CenterVertically) {
        Column {
            Text("VRChat ChatBox 语音桥", color = p.ink2, fontSize = 12.sp, letterSpacing = .3.sp)
            Row {
                Text("Pocket", color = p.ink, fontFamily = DisplayFont, fontWeight = FontWeight.Bold, fontSize = 31.sp)
                Text("Voice", color = p.coral, fontFamily = DisplayFont, fontWeight = FontWeight.Bold, fontSize = 31.sp)
            }
        }
        RoundIconButton(label = "打开设置", onClick = onSettings) {
            Text("☷", color = p.ink, fontSize = 24.sp)
        }
    }
}

@Composable
private fun RoundIconButton(label: String, onClick: () -> Unit, content: @Composable () -> Unit) {
    val p = LocalV4Palette.current
    val source = remember { MutableInteractionSource() }
    val pressed by source.collectIsPressedAsState()
    val scale by animateFloatAsState(if (pressed) .92f else 1f, tween(140))
    Box(
        Modifier.size(46.dp).graphicsLayer(scaleX = scale, scaleY = scale).clip(CircleShape)
            .background(p.cardSolid).shadow(8.dp, CircleShape)
            .clickable(interactionSource = source, indication = null, enabled = true, onClickLabel = label, role = Role.Button, onClick = onClick),
        Alignment.Center,
    ) { content() }
}

@Composable
private fun V4Hero(snapshot: PocketSnapshot, onPoke: () -> Unit) {
    val p = LocalV4Palette.current
    val status = snapshot.status
    val sky = when (status) {
        "running" -> listOf(Color(0xFF7FD0FF), Color(0xFFFFE2C2))
        "starting", "stopping" -> listOf(Color(0xFFFF9F8A), Color(0xFFFFF0CC))
        "error" -> listOf(Color(0xFF8F96B8), Color(0xFFE2D9E0))
        else -> listOf(Color(0xFF5F5AB8), Color(0xFFF9BCD8))
    }
    Box(
        Modifier.fillMaxWidth().height(392.dp).clip(RoundedCornerShape(34.dp)).shadow(18.dp, RoundedCornerShape(34.dp))
            .background(Brush.verticalGradient(sky)),
    ) {
        val infinite = rememberInfiniteTransition()
        val sunX by infinite.animateFloat(if (status == "running") .84f else .5f, if (status == "running") .86f else .5f, infiniteRepeatable(tween(2200), RepeatMode.Reverse))
        Canvas(Modifier.fillMaxSize()) {
            if (status == "stopped") {
                repeat(22) { i ->
                    val x = (i * 47 % size.width.toInt()).toFloat()
                    val y = (28 + i * 29 % 145).toFloat()
                    drawCircle(Color(0xFFFFF8DC), 1.5f + (i % 3), Offset(x, y), alpha = .7f)
                }
                drawCircle(Color(0xFFFFF3C4), 18.dp.toPx(), Offset(size.width - 62.dp.toPx(), 65.dp.toPx()), alpha = .95f)
                drawCircle(sky[0], 18.dp.toPx(), Offset(size.width - 51.dp.toPx(), 60.dp.toPx()), alpha = 1f)
            } else {
                drawCircle(Color(0xFFFFD766), 45.dp.toPx(), Offset(size.width * sunX, size.height * .27f), alpha = .95f)
            }
            drawCloud(Offset(size.width * .16f, size.height * .28f), .75f)
            drawCloud(Offset(size.width * .75f, size.height * .38f), .52f)
            val back = if (status == "running") Color(0xFF86D9A0) else Color(0xFF7169C9)
            val front = if (status == "running") Color(0xFF5CC77B) else Color(0xFF8E84DE)
            val hill = Path().apply { moveTo(0f, size.height * .74f); cubicTo(size.width * .22f, size.height * .48f, size.width * .68f, size.height * .48f, size.width, size.height * .67f); lineTo(size.width, size.height); lineTo(0f, size.height); close() }
            drawPath(hill, back)
            val hill2 = Path().apply { moveTo(0f, size.height * .86f); cubicTo(size.width * .24f, size.height * .58f, size.width * .70f, size.height * .58f, size.width, size.height * .79f); lineTo(size.width, size.height); lineTo(0f, size.height); close() }
            drawPath(hill2, front)
            repeat(minOf(snapshot.totalRequests, 8)) { i ->
                val x = size.width * (0.12f + ((i * 0.14f) % .76f))
                val y = size.height * (.80f - ((i * 13) % 12) / 100f)
                drawLine(Color(0xFF3A9D55), Offset(x, y), Offset(x, y - 14.dp.toPx()), 2.dp.toPx(), StrokeCap.Round)
                drawCircle(p.sun, 4.dp.toPx(), Offset(x, y - 17.dp.toPx()))
                drawCircle(if (i % 2 == 0) p.pink else p.lilac, 5.dp.toPx(), Offset(x - 4.dp.toPx(), y - 18.dp.toPx()))
            }
        }
        V4Creature(
            status = status,
            phraseKey = snapshot.lastUpdatedMs,
            phraseText = snapshot.lastText,
            reducedMotion = false,
            modifier = Modifier.align(Alignment.BottomCenter).padding(bottom = 44.dp).size(210.dp),
            onPoke = { onPoke() },
        )
        Row(Modifier.fillMaxWidth().padding(14.dp), Arrangement.SpaceBetween, Alignment.CenterVertically) {
            StatePill(status)
            Text("端口 ${snapshot.port}", color = p.ink2, fontSize = 12.sp, modifier = Modifier.clip(CircleShape).background(Color.White.copy(alpha = .62f)).padding(horizontal = 12.dp, vertical = 7.dp))
        }
        if (snapshot.lastText.isNotBlank() && status == "running") {
            Text(snapshot.lastText, color = p.ink, fontSize = 15.sp, fontWeight = FontWeight.SemiBold,
                modifier = Modifier.align(Alignment.TopCenter).padding(top = 57.dp).clip(RoundedCornerShape(22.dp)).background(Color.White).shadow(8.dp, RoundedCornerShape(22.dp)).padding(horizontal = 16.dp, vertical = 11.dp), maxLines = 2, overflow = TextOverflow.Ellipsis)
        }
    }
}

private fun androidx.compose.ui.graphics.drawscope.DrawScope.drawCloud(center: Offset, scale: Float) {
    val c = Color.White.copy(alpha = .62f)
    drawOval(c, topLeft = Offset(center.x - 45f * scale, center.y), size = androidx.compose.ui.geometry.Size(90f * scale, 22f * scale))
    drawCircle(c, 22f * scale, Offset(center.x - 20f * scale, center.y))
    drawCircle(c, 17f * scale, Offset(center.x + 12f * scale, center.y + 3f * scale))
}

@Composable
private fun JellyMascot(status: String, modifier: Modifier = Modifier) {
    val p = LocalV4Palette.current
    val loop = rememberInfiniteTransition()
    val bob by loop.animateFloat(-2f, 2f, infiniteRepeatable(tween(1700), RepeatMode.Reverse))
    val top = when (status) { "stopped" -> Color(0xFFC9BAFF); "starting", "stopping" -> Color(0xFFFFC98C); "error" -> Color(0xFFCBD2E2); else -> Color(0xFFFFB56C) }
    val bottom = when (status) { "stopped" -> Color(0xFF8D79EF); "starting", "stopping" -> Color(0xFFFF896A); "error" -> Color(0xFF8F9BBA); else -> Color(0xFFFF5B6B) }
    Canvas(modifier.then(Modifier.size(width = 190.dp, height = 190.dp).graphicsLayer(translationY = bob))) {
        val body = Path().apply {
            moveTo(size.width * .13f, size.height * .80f)
            cubicTo(size.width * .06f, size.height * .47f, size.width * .25f, size.height * .16f, size.width * .50f, size.height * .16f)
            cubicTo(size.width * .76f, size.height * .16f, size.width * .94f, size.height * .47f, size.width * .87f, size.height * .80f)
            cubicTo(size.width * .78f, size.height * .96f, size.width * .22f, size.height * .96f, size.width * .13f, size.height * .80f)
            close()
        }
        drawPath(body, Brush.verticalGradient(listOf(top, bottom)))
        drawOval(Color.White.copy(alpha = .5f), topLeft = Offset(size.width * .24f, size.height * .23f), size = androidx.compose.ui.geometry.Size(size.width * .12f, size.height * .09f))
        drawCircle(Color(0xFF2B1B2E), 11f, Offset(size.width * .39f, size.height * .47f))
        drawCircle(Color(0xFF2B1B2E), 11f, Offset(size.width * .61f, size.height * .47f))
        drawCircle(Color.White, 3.5f, Offset(size.width * .37f, size.height * .44f))
        drawCircle(Color.White, 3.5f, Offset(size.width * .59f, size.height * .44f))
        drawArc(Color(0xFF2B1B2E), 25f, 130f, false, topLeft = Offset(size.width * .43f, size.height * .60f), size = androidx.compose.ui.geometry.Size(size.width * .14f, size.height * .13f), style = Stroke(6f, cap = StrokeCap.Round))
        drawLine(Color(0xFF45C567), Offset(size.width * .5f, size.height * .16f), Offset(size.width * .5f, size.height * .03f), strokeWidth = 4f, cap = StrokeCap.Round)
        drawOval(Color(0xFF45C567), topLeft = Offset(size.width * .49f, size.height * .0f), size = androidx.compose.ui.geometry.Size(size.width * .19f, size.height * .13f))
        if (status == "stopped") {
            drawLine(Color(0xFF2B1B2E), Offset(size.width * .32f, size.height * .46f), Offset(size.width * .44f, size.height * .53f), strokeWidth = 4f, cap = StrokeCap.Round)
            drawLine(Color(0xFF2B1B2E), Offset(size.width * .56f, size.height * .53f), Offset(size.width * .68f, size.height * .46f), strokeWidth = 4f, cap = StrokeCap.Round)
        }
    }
}

@Composable
private fun StatePill(status: String) {
    val p = LocalV4Palette.current
    val (label, dot) = when (status) { "running" -> "聆听中" to p.mint; "starting" -> "起床中" to p.tangerine; "stopping" -> "收工中" to p.tangerine; "error" -> "出了点问题" to p.danger; else -> "休息中" to p.lilac }
    Row(Modifier.clip(CircleShape).background(Color.White.copy(alpha = .86f)).padding(horizontal = 12.dp, vertical = 8.dp), verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(7.dp)) {
        val infinite = rememberInfiniteTransition()
        val scale by infinite.animateFloat(.8f, 1.12f, infiniteRepeatable(tween(900), RepeatMode.Reverse))
        Box(Modifier.size(9.dp).graphicsLayer(scaleX = scale, scaleY = scale).background(dot, CircleShape))
        Text(label, color = when (status) { "running" -> Color(0xFF13875A); "error" -> Color(0xFFC93441); else -> Color(0xFF5E56B6) }, fontSize = 14.sp, fontWeight = FontWeight.Bold)
    }
}

@Composable
private fun V4ActionDock(status: String, onStart: () -> Unit, onStop: () -> Unit) {
    val p = LocalV4Palette.current
    val starting = status == "starting"
    val running = status == "running"
    val stopping = status == "stopping"
    val modeText = when { starting -> "唤醒中…"; running -> "停止聆听"; stopping -> "收工中…"; status == "error" -> "再试一次"; else -> "开始聆听" }
    val top = when { running -> Color(0xFF5A4670); starting -> Color(0xFFFFCB6B); else -> p.coral }
    val bottom = when { running -> Color(0xFF3B2A4A); starting -> Color(0xFFFFA13F); else -> Color(0xFFF24F49) }
    val source = remember { MutableInteractionSource() }
    val pressed by source.collectIsPressedAsState()
    val scale by animateFloatAsState(if (pressed) .97f else 1f, tween(120))
    Column(Modifier.fillMaxWidth().graphicsLayer(translationY = -34f), horizontalAlignment = Alignment.CenterHorizontally) {
        Row(Modifier.graphicsLayer(scaleX = scale, scaleY = scale).height(66.dp).clip(CircleShape).background(Brush.verticalGradient(listOf(top, bottom))).shadow(12.dp, CircleShape).clickable(interactionSource = source, indication = null, enabled = !stopping, role = Role.Button) { if (running || stopping) onStop() else onStart() }.padding(horizontal = 21.dp), verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(12.dp)) {
            Box(Modifier.size(30.dp).clip(CircleShape).background(Color.White.copy(alpha = .24f)), Alignment.Center) { Text(if (running) "Ⅱ" else if (starting || stopping) "…" else "▶", color = Color.White, fontSize = 17.sp, fontWeight = FontWeight.Bold) }
            Text(modeText, color = if (starting) Color(0xFF5A2D0C) else Color.White, fontFamily = DisplayFont, fontSize = 19.sp, fontWeight = FontWeight.SemiBold)
        }
        Text(if (running) "对着电脑说话，文字会发到 ChatBox" else if (stopping) "正在安全地停下来" else "点一下，叫醒它开始干活", color = p.ink2, fontSize = 12.sp, modifier = Modifier.padding(top = 10.dp))
    }
}

@Composable
private fun V4Stats(snapshot: PocketSnapshot) {
    val p = LocalV4Palette.current
    Row(Modifier.fillMaxWidth(), Arrangement.spacedBy(10.dp)) {
        V4Stat(Modifier.weight(1f), "识别耗时", if (snapshot.lastRecognizeMs > 0) "${snapshot.lastRecognizeMs}" else "--", if (snapshot.lastRecognizeMs > 0) "ms" else "", p.coral)
        V4Stat(Modifier.weight(1f), "这句话", if (snapshot.lastAudioMs > 0) String.format(Locale.US, "%.1f", snapshot.lastAudioMs / 1000.0) else "--", "秒", p.sky)
        V4Stat(Modifier.weight(1f), "已识别", snapshot.totalRequests.toString(), "句", p.mint, "缓存命中 ${snapshot.cacheHits} 次")
    }
}

@Composable
private fun V4Stat(modifier: Modifier, label: String, value: String, unit: String, accent: Color, note: String = "等第一句话") {
    val p = LocalV4Palette.current
    Box(modifier.heightIn(min = 112.dp).clip(RoundedCornerShape(24.dp)).background(p.card).border(1.dp, Color.White.copy(alpha = .72f), RoundedCornerShape(24.dp)).shadow(8.dp, RoundedCornerShape(24.dp)).padding(12.dp)) {
        Box(Modifier.align(Alignment.TopEnd).size(62.dp).graphicsLayer(alpha = .16f).background(accent, CircleShape))
        Column {
            Text(label, color = p.ink2, fontSize = 12.sp, fontWeight = FontWeight.SemiBold)
            AnimatedContent("$value$unit", transitionSpec = { (fadeIn(tween(250)) + scaleIn(tween(250))) togetherWith fadeOut(tween(120)) }) { shown ->
                Text(shown, color = p.ink, fontFamily = DisplayFont, fontSize = 25.sp, fontWeight = FontWeight.SemiBold, modifier = Modifier.padding(top = 8.dp))
            }
            Text(note, color = p.ink2, fontSize = 11.sp, modifier = Modifier.padding(top = 6.dp), maxLines = 2)
        }
    }
}

@Composable
private fun V4Feed(snapshot: PocketSnapshot) {
    val p = LocalV4Palette.current
    V4Card(title = "刚刚说过", trailing = "${snapshot.history.size} 句") {
        if (snapshot.history.isEmpty()) {
            Row(Modifier.padding(top = 3.dp), verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(14.dp)) {
                Box(Modifier.size(44.dp).clip(RoundedCornerShape(20.dp)).background(Brush.radialGradient(listOf(Color(0xFFFFC27A), Color(0xFFFF8F4A)))), Alignment.Center) { Text("✦", color = Color.White, fontSize = 18.sp) }
                Text("还没有声音。开始聆听后，对着电脑说句话，文字会从这里冒出来，同时发到 ChatBox。", color = p.ink2, fontSize = 13.sp, lineHeight = 20.sp)
            }
        } else {
            Column(verticalArrangement = Arrangement.spacedBy(10.dp)) {
                snapshot.history.take(8).forEachIndexed { index, item ->
                    V4FeedItem(item, isNew = index == 0 && snapshot.lastUpdatedMs > 0)
                }
            }
        }
    }
}

@Composable
private fun V4FeedItem(item: RecognitionItem, isNew: Boolean) {
    val p = LocalV4Palette.current
    var copied by remember { mutableStateOf(false) }
    Column(Modifier.fillMaxWidth().clip(RoundedCornerShape(20.dp, 20.dp, 20.dp, 6.dp)).background(if (isNew) Brush.linearGradient(listOf(Color(0xFFFFF0E4), Color(0xFFFFE6F0))) else Brush.linearGradient(listOf(p.cardSolid, p.cardSolid))).border(1.dp, if (isNew) p.coral.copy(alpha = .28f) else p.line, RoundedCornerShape(20.dp, 20.dp, 20.dp, 6.dp)).clickable { copied = true }.padding(horizontal = 14.dp, vertical = 11.dp)) {
        Text(item.text, color = p.ink, fontSize = 15.sp, lineHeight = 22.sp, maxLines = 3, overflow = TextOverflow.Ellipsis)
        Row(Modifier.padding(top = 7.dp), horizontalArrangement = Arrangement.spacedBy(7.dp), verticalAlignment = Alignment.CenterVertically) {
            Text(formatAge(item.updatedMs), color = p.ink3, fontSize = 11.sp)
            Text("·", color = p.ink3, fontSize = 11.sp)
            Text(formatDuration(item.recognizeMs), color = p.ink3, fontSize = 11.sp)
            if (item.cacheHit) Text("缓存命中", color = Color(0xFF946400), fontSize = 11.sp, modifier = Modifier.clip(CircleShape).background(Color(0xFFFFF1C2)).padding(horizontal = 7.dp, vertical = 2.dp))
            if (copied) Text("已复制", color = p.coral, fontSize = 11.sp)
        }
    }
}

@Composable
private fun V4Card(title: String, trailing: String? = null, content: @Composable ColumnScope.() -> Unit) {
    val p = LocalV4Palette.current
    Column(Modifier.fillMaxWidth().clip(RoundedCornerShape(28.dp)).background(p.card).border(1.dp, Color.White.copy(alpha = .75f), RoundedCornerShape(28.dp)).shadow(10.dp, RoundedCornerShape(28.dp)).padding(16.dp)) {
        Row(Modifier.fillMaxWidth(), Arrangement.SpaceBetween, Alignment.CenterVertically) {
            Text(title, color = p.ink, fontFamily = DisplayFont, fontSize = 17.sp, fontWeight = FontWeight.SemiBold)
            if (trailing != null) Text(trailing, color = p.coral, fontSize = 12.sp, fontWeight = FontWeight.Bold, modifier = Modifier.clip(CircleShape).background(p.coral.copy(alpha = .13f)).padding(horizontal = 10.dp, vertical = 4.dp))
        }
        content()
    }
}

@Composable
private fun V4Model(snapshot: PocketSnapshot, onSettings: () -> Unit) {
    val p = LocalV4Palette.current
    V4Card("识别大脑", "换一个") {
        Row(Modifier.fillMaxWidth().padding(top = 12.dp).clickable(onClick = onSettings), verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(12.dp)) {
            BackendBean(snapshot)
            Column(Modifier.weight(1f)) {
                Text(backendName(snapshot.backend), color = p.ink, fontFamily = DisplayFont, fontSize = 19.sp, fontWeight = FontWeight.SemiBold)
                Text("策略：${policyTitle(snapshot.backendPolicy)}", color = p.ink2, fontSize = 12.sp, modifier = Modifier.padding(top = 2.dp))
            }
            Text(accelLabel(snapshot), color = if (snapshot.cpuFallback) Color(0xFF9A5C00) else Color(0xFF0C7F53), fontSize = 12.sp, fontWeight = FontWeight.Bold, modifier = Modifier.clip(CircleShape).background(if (snapshot.cpuFallback) Color(0xFFFFEFD2) else Color(0xFFDAF6E9)).padding(horizontal = 10.dp, vertical = 5.dp))
        }
        Column(Modifier.padding(top = 12.dp).clip(RoundedCornerShape(16.dp)).background(p.cardSolid).padding(12.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
            DetailLine("实际后端", snapshot.backend)
            DetailLine("模型路径", snapshot.modelDir.ifBlank { "--" })
            DetailLine("识别缓存", "${if (snapshot.cacheEnabled) "开" else "关"} · 命中 ${snapshot.cacheHits} / ${snapshot.totalRequests}")
            DetailLine("模型包", snapshot.importStatus.ifBlank { "未导入" })
        }
    }
}

@Composable
internal fun BackendBean(snapshot: PocketSnapshot) {
    val p = LocalV4Palette.current
    val colors = when { snapshot.backend.contains("fire", true) -> listOf(Color(0xFFFF8A4C), Color(0xFFF0443A)); snapshot.backend.contains("paraformer", true) -> listOf(Color(0xFF6FE3BD), Color(0xFF1FBF8F)); snapshot.backend.contains("qwen", true) -> listOf(Color(0xFFC3B6FF), Color(0xFF8A78FF)); snapshot.backend.contains("zipformer", true) -> listOf(Color(0xFFFFE27A), Color(0xFFF5B52E)); else -> listOf(Color(0xFFFF9A6B), Color(0xFFFF5F6D)) }
    Box(Modifier.size(58.dp).clip(RoundedCornerShape(20.dp)).background(Brush.linearGradient(colors)).shadow(8.dp, RoundedCornerShape(20.dp)), Alignment.Center) { Text(backendLetter(snapshot.backend), color = Color.White, fontFamily = DisplayFont, fontSize = 25.sp, fontWeight = FontWeight.Bold) }
}

@Composable
private fun DetailLine(label: String, value: String) {
    val p = LocalV4Palette.current
    Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(12.dp)) { Text(label, color = p.ink3, fontSize = 12.sp, modifier = Modifier.width(58.dp)); Text(value, color = p.ink2, fontFamily = MonoFont, fontSize = 11.sp, maxLines = 2, overflow = TextOverflow.Ellipsis, modifier = Modifier.weight(1f)) }
}

@Composable
private fun V4Logs(snapshot: PocketSnapshot, onClear: () -> Unit) {
    val p = LocalV4Palette.current
    V4Card("运行日志", "清空") {
        Column(Modifier.padding(top = 12.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            snapshot.logs.takeLast(5).ifEmpty { listOf("暂无日志") }.forEachIndexed { index, line ->
                AnimatedVisibility(true, enter = fadeIn(tween(220)) + slideInVertically(tween(220)) { it / 5 }) { Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(10.dp)) { Text(SimpleDateFormat("HH:mm", Locale.CHINA).format(Date()), color = p.ink3, fontFamily = MonoFont, fontSize = 11.sp, modifier = Modifier.width(42.dp)); Text(line, color = p.ink2, fontSize = 12.sp, lineHeight = 17.sp, modifier = Modifier.weight(1f)) } }
            }
        }
    }
}

internal fun backendName(id: String): String = when { id.startsWith("sensevoice") -> "SenseVoice"; id.startsWith("fire_red") -> "FireRed ASR2"; id.startsWith("paraformer") -> "Paraformer"; id.startsWith("qwen3") -> "Qwen3-ASR"; id.startsWith("zipformer") -> "Zipformer"; else -> "还没准备好" }
private fun backendLetter(id: String): String = when { id.startsWith("sensevoice") -> "S"; id.startsWith("fire_red") -> "F"; id.startsWith("paraformer") -> "P"; id.startsWith("qwen3") -> "Q"; id.startsWith("zipformer") -> "Z"; else -> "?" }
private fun accelLabel(snapshot: PocketSnapshot): String = if (snapshot.cpuFallback) "CPU 兜底" else if (snapshot.backend.endsWith("qnn")) "NPU 加速" else "CPU"
private fun policyTitle(id: String): String = policyOptions.firstOrNull { it.first == id }?.second ?: "自动"
internal fun policyNote(id: String): String = when (id) {
    "standard" -> "优先使用 SenseVoice QNN。"
    "fast" -> "优先使用低延迟后端。"
    "mixed" -> "优先使用中英混合场景表现更稳的后端。"
    "rescue" -> "优先使用兼容性更高的兜底路径。"
    "firered" -> "优先使用 FireRedASR2-CTC。"
    "firered_qnn" -> "FireRedASR2-CTC 走 QNN/HTP 加速。"
    "zipformer_qnn" -> "实验性 Zipformer-CTC QNN，不建议生产使用。"
    else -> "系统会按当前策略自动选择实际后端。"
}
private fun formatDuration(ms: Int): String = if (ms <= 0) "--" else if (ms >= 1000) String.format(Locale.US, "%.2fs", ms / 1000.0) else "${ms}ms"
private fun formatAge(ms: Long): String { if (ms <= 0) return "刚刚"; val s = ((System.currentTimeMillis() - ms) / 1000).coerceAtLeast(0); return when { s < 5 -> "刚刚"; s < 60 -> "$s 秒前"; s < 3600 -> "${s / 60} 分钟前"; else -> "${s / 3600} 小时前" } }
