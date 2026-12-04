package com.stt.mobile

import androidx.compose.foundation.Canvas
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.shadow
import androidx.compose.ui.geometry.CornerRadius
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.Path
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.graphics.StrokeJoin
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.graphics.drawscope.scale
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import org.json.JSONObject

internal object VoiceColors {
    // Character-inspired palette: Peacock Teal hoodie + Midnight Teal hair + Cream drawstring + Warm Gold trim
    val canvas = Color(0xFFF1F6F7)        // 雾青奶油画布底
    val surface = Color(0xFFFCFEFE)       // 澄澈雪白卡片
    val well = Color(0xFFE2EEF0)          // 浅青雾凹槽
    val wellSubtle = Color(0xFFEBF3F5)    // 微青雾托盘
    val border = Color(0xFFD2E2E6)        // 柔和青灰细边
    val borderStrong = Color(0xFFB5CDD3)  // 强调细边
    val ink = Color(0xFF0C2230)           // 深海墨蓝（发色主字）
    val secondary = Color(0xFF476675)     // 深海青灰（次文字）
    val muted = Color(0xFF7B97A4)         // 浅青灰（弱辅助）
    val accent = Color(0xFF0E869A)        // 孔雀蓝青（卫衣主色）
    val accentDark = Color(0xFF086170)    // 深孔雀青（按钮立体压边）
    val accentSoft = Color(0xFFE2F4F7)    // 浅孔雀青底
    val gold = Color(0xFFDCA443)          // 卫衣袖条暖金（点睛色）
    val goldSoft = Color(0xFFFDF3DF)      // 暖金浅底
    val goldDark = Color(0xFFA8761E)      // 暖金深字
    val cream = Color(0xFFF4F1E8)         // 卫衣奶油抽绳
    val live = Color(0xFF159A7C)          // 聆听青翠绿
    val liveSoft = Color(0xFFE0F5EF)      // 青翠浅底
    val warn = Color(0xFFC98A22)          // 暖金琥珀
    val warnSoft = Color(0xFFFDF3DF)      // 琥珀浅底
    val error = Color(0xFFC94458)         // 绯红错误
    val errorSoft = Color(0xFFFCEBEF)     // 错误浅底
    val terminalBg = Color(0xFF0D1D28)    // 深海夜蓝终端屏
    val terminalBorder = Color(0xFF1E394A)
    val terminalInk = Color(0xFFE2EFF2)
    val terminalMuted = Color(0xFF7C9AA8)
    val terminalLive = Color(0xFF5AD4B0)
    val terminalError = Color(0xFFF08A98)
}

internal enum class VoiceIcon {
    Settings, Back, Chevron, Copy, Check, Stop, Play,
    Log, Document, Import, Cache, Chip, Spark
}

@Composable
internal fun PaperCard(
    modifier: Modifier = Modifier,
    radius: Dp = 24.dp,
    containerColor: Color = VoiceColors.surface,
    borderColor: Color = Color(0xCCFFFFFF),
    elevation: Dp = 6.dp,
    content: @Composable () -> Unit,
) {
    val shape = RoundedCornerShape(radius)
    val shadowColor = Color(0x380E6E80)
    Box(
        modifier
            .fillMaxWidth()
            .then(
                if (elevation > 0.dp) {
                    Modifier.shadow(elevation, shape, clip = false, ambientColor = shadowColor, spotColor = shadowColor)
                } else {
                    Modifier
                }
            )
            .clip(shape)
            .background(containerColor)
            .border(1.2.dp, borderColor, shape)
    ) {
        content()
    }
}

@Composable
internal fun VoiceDivider(modifier: Modifier = Modifier) {
    Box(modifier.fillMaxWidth().height(1.dp).background(VoiceColors.border))
}

@Composable
internal fun PageHeader(
    title: String,
    onBack: () -> Unit,
    trailing: (@Composable () -> Unit)? = null,
) {
    Row(
        Modifier.fillMaxWidth().padding(top = 6.dp, bottom = 14.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        TactileIconButton(VoiceIcon.Back, "返回", onClick = onBack)
        Text(
            title,
            color = VoiceColors.ink,
            fontSize = 20.sp,
            fontWeight = FontWeight.Bold,
            modifier = Modifier.weight(1f).padding(start = 10.dp),
        )
        if (trailing != null) {
            trailing()
        }
    }
}

@Composable
internal fun TactileIconButton(
    icon: VoiceIcon,
    label: String,
    enabled: Boolean = true,
    tint: Color = VoiceColors.ink,
    onClick: () -> Unit,
) {
    Box(
        Modifier
            .size(48.dp)
            .semantics { contentDescription = label }
            .clip(CircleShape)
            .clickable(enabled = enabled, role = Role.Button, onClick = onClick),
        contentAlignment = Alignment.Center,
    ) {
        Box(
            Modifier
                .size(40.dp)
                .clip(CircleShape)
                .background(VoiceColors.surface)
                .border(1.dp, VoiceColors.border, CircleShape),
            contentAlignment = Alignment.Center,
        ) {
            VoiceGlyph(icon, tint.copy(alpha = if (enabled) 1f else 0.35f), Modifier.size(20.dp))
        }
    }
}

@Composable
internal fun VoiceActionRow(
    icon: VoiceIcon,
    title: String,
    subtitle: String? = null,
    trailingText: String? = null,
    onClick: () -> Unit,
    modifier: Modifier = Modifier,
    color: Color = VoiceColors.ink,
    enabled: Boolean = true,
) {
    Row(
        modifier
            .fillMaxWidth()
            .clip(RoundedCornerShape(14.dp))
            .clickable(enabled = enabled, role = Role.Button, onClick = onClick)
            .padding(horizontal = 16.dp, vertical = 14.dp),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        Box(
            Modifier.size(34.dp).clip(RoundedCornerShape(10.dp)).background(VoiceColors.wellSubtle),
            contentAlignment = Alignment.Center,
        ) {
            VoiceGlyph(icon, color.copy(alpha = if (enabled) 1f else 0.45f), Modifier.size(18.dp))
        }
        Column(Modifier.weight(1f)) {
            Text(
                title,
                color = color.copy(alpha = if (enabled) 1f else 0.5f),
                fontSize = 15.sp,
                fontWeight = FontWeight.SemiBold,
            )
            if (!subtitle.isNullOrBlank()) {
                Text(
                    subtitle,
                    color = VoiceColors.secondary,
                    fontSize = 12.sp,
                    modifier = Modifier.padding(top = 2.dp),
                )
            }
        }
        if (!trailingText.isNullOrBlank()) {
            Text(trailingText, color = VoiceColors.muted, fontSize = 12.sp, fontWeight = FontWeight.Medium)
        }
        VoiceGlyph(VoiceIcon.Chevron, VoiceColors.muted, Modifier.size(16.dp))
    }
}

@Composable
internal fun VoiceBadge(
    text: String,
    containerColor: Color = VoiceColors.well,
    contentColor: Color = VoiceColors.secondary,
    modifier: Modifier = Modifier,
) {
    Box(
        modifier
            .clip(RoundedCornerShape(6.dp))
            .background(containerColor)
            .padding(horizontal = 7.dp, vertical = 2.dp),
        contentAlignment = Alignment.Center,
    ) {
        Text(text, color = contentColor, fontSize = 11.sp, fontWeight = FontWeight.SemiBold)
    }
}

@Composable
internal fun VoiceGlyph(icon: VoiceIcon, color: Color, modifier: Modifier = Modifier) {
    Canvas(modifier) {
        scale(size.width / 24f, size.height / 24f, pivot = Offset.Zero) {
            val stroke = Stroke(1.9f, cap = StrokeCap.Round, join = StrokeJoin.Round)
            fun line(vararg points: Float) {
                val path = Path().apply {
                    moveTo(points[0], points[1])
                    for (index in 2 until points.size step 2) lineTo(points[index], points[index + 1])
                }
                drawPath(path, color, style = stroke)
            }
            when (icon) {
                VoiceIcon.Back -> {
                    line(11f, 5f, 4f, 12f, 11f, 19f)
                    line(5f, 12f, 20f, 12f)
                }
                VoiceIcon.Chevron -> line(9f, 5f, 15f, 12f, 9f, 19f)
                VoiceIcon.Check -> line(5f, 12.5f, 10f, 17.5f, 19f, 7f)
                VoiceIcon.Copy -> {
                    drawRoundRect(color, Offset(9f, 3f), Size(12f, 13f), CornerRadius(2.5f), style = stroke)
                    drawRoundRect(color, Offset(3f, 8f), Size(12f, 13f), CornerRadius(2.5f), style = stroke)
                }
                VoiceIcon.Stop -> {
                    drawRoundRect(color, Offset(5f, 5f), Size(14f, 14f), CornerRadius(3f))
                }
                VoiceIcon.Play -> {
                    val triangle = Path().apply {
                        moveTo(6.5f, 4f)
                        lineTo(20f, 12f)
                        lineTo(6.5f, 20f)
                        close()
                    }
                    drawPath(triangle, color)
                    drawPath(triangle, color, style = Stroke(2.2f, cap = StrokeCap.Round, join = StrokeJoin.Round))
                }
                VoiceIcon.Log -> {
                    drawRoundRect(color, Offset(3f, 4f), Size(18f, 16f), CornerRadius(3f), style = stroke)
                    line(7f, 9f, 10.5f, 12f, 7f, 15f)
                    line(12.5f, 15f, 17f, 15f)
                }
                VoiceIcon.Document -> {
                    line(6f, 2.5f, 14f, 2.5f, 20f, 8.5f, 20f, 21.5f, 4f, 21.5f, 4f, 4.5f, 6f, 2.5f)
                    line(14f, 2.5f, 14f, 8.5f, 20f, 8.5f)
                    line(8f, 13f, 16f, 13f)
                    line(8f, 17f, 15f, 17f)
                }
                VoiceIcon.Import -> {
                    line(12f, 15f, 12f, 3f)
                    line(7f, 8f, 12f, 3f, 17f, 8f)
                    line(4f, 15f, 4f, 20f, 20f, 20f, 20f, 15f)
                }
                VoiceIcon.Cache -> {
                    drawOval(color, Offset(4f, 3f), Size(16f, 6f), style = stroke)
                    line(4f, 6f, 4f, 18f)
                    line(20f, 6f, 20f, 18f)
                    drawArc(color, 0f, 180f, false, Offset(4f, 9f), Size(16f, 6f), style = stroke)
                    drawArc(color, 0f, 180f, false, Offset(4f, 15f), Size(16f, 6f), style = stroke)
                }
                VoiceIcon.Chip -> {
                    drawRoundRect(color, Offset(6f, 6f), Size(12f, 12f), CornerRadius(2.5f), style = stroke)
                    drawRoundRect(color, Offset(9.5f, 9.5f), Size(5f, 5f), CornerRadius(1f), style = stroke)
                    line(9f, 2.5f, 9f, 6f); line(15f, 2.5f, 15f, 6f)
                    line(9f, 18f, 9f, 21.5f); line(15f, 18f, 15f, 21.5f)
                    line(2.5f, 9f, 6f, 9f); line(2.5f, 15f, 6f, 15f)
                    line(18f, 9f, 21.5f, 9f); line(18f, 15f, 21.5f, 15f)
                }
                VoiceIcon.Spark -> {
                    val path = Path().apply {
                        moveTo(12f, 2f); cubicTo(14.5f, 9f, 15f, 9.5f, 22f, 12f)
                        cubicTo(15f, 14.5f, 14.5f, 15f, 12f, 22f)
                        cubicTo(9.5f, 15f, 9f, 14.5f, 2f, 12f)
                        cubicTo(9f, 9.5f, 9.5f, 9f, 12f, 2f); close()
                    }
                    drawPath(path, color, style = stroke)
                }
                VoiceIcon.Settings -> {
                    line(4f, 7f, 20f, 7f)
                    line(4f, 12f, 20f, 12f)
                    line(4f, 17f, 20f, 17f)
                    drawCircle(VoiceColors.surface, 2.4f, Offset(9f, 7f))
                    drawCircle(color, 2.4f, Offset(9f, 7f), style = stroke)
                    drawCircle(VoiceColors.surface, 2.4f, Offset(15.5f, 12f))
                    drawCircle(color, 2.4f, Offset(15.5f, 12f), style = stroke)
                    drawCircle(VoiceColors.surface, 2.4f, Offset(10.5f, 17f))
                    drawCircle(color, 2.4f, Offset(10.5f, 17f), style = stroke)
                }
            }
        }
    }
}

internal fun statusLabel(status: String): String = when (status) {
    "running" -> "正在聆听"
    "starting" -> "正在启动…"
    "stopping" -> "正在停止…"
    "error" -> "服务异常"
    else -> "待机中"
}

internal fun backendName(id: String): String = when {
    id.startsWith("sensevoice") -> "SenseVoice"
    id.startsWith("fire_red") -> "FireRed"
    id.startsWith("paraformer") -> "Paraformer"
    id.startsWith("qwen3") -> "Qwen3"
    id.startsWith("zipformer") -> "Zipformer"
    else -> "自动"
}

internal fun accelLabel(snapshot: PocketSnapshot): String = when {
    snapshot.cpuFallback -> "CPU 兜底"
    snapshot.backend == "unknown" -> "待启动"
    snapshot.backend.contains("qnn") -> "NPU"
    else -> "CPU"
}

internal fun policyTitle(id: String): String = when (id) {
    "standard" -> "标准中文"
    "fast" -> "极速"
    "mixed" -> "兼顾中英"
    "rescue" -> "兼容兜底"
    "firered", "firered_qnn" -> "精准识别"
    "zipformer_qnn" -> "实验性"
    else -> "自动选择"
}

internal fun formatAge(ms: Long, nowMs: Long): String {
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
    val localHistoryAvailable: Boolean = false,
    val localHistoryEnabled: Boolean = false,
    val historyUpdating: Boolean = false,
    val historyCleanupPending: Boolean = false,
    val historyError: String = "",
    val importStatus: String = "",
    val lastError: String = "",
    val history: List<RecognitionItem> = emptyList(),
    val logs: List<String> = emptyList(),
)

internal fun parseSnapshotJson(raw: String): PocketSnapshot {
    val json = JSONObject(raw)
    val history = buildList {
        json.optJSONArray("history")?.let { array ->
            for (i in 0 until array.length()) {
                val item = array.optJSONObject(i) ?: continue
                add(
                    RecognitionItem(
                        text = item.optString("text"),
                        audioMs = item.optInt("audioMs"),
                        recognizeMs = item.optInt("recognizeMs"),
                        updatedMs = item.optLong("updatedMs"),
                        cacheHit = item.optBoolean("cacheHit"),
                    )
                )
            }
        }
    }
    val logs = buildList {
        json.optJSONArray("logs")?.let { array ->
            for (i in 0 until array.length()) add(array.optString(i))
        }
    }
    return PocketSnapshot(
        status = json.optString("status", "stopped"),
        backend = json.optString("backend", "unknown"),
        cpuFallback = json.optBoolean("cpuFallback"),
        backendPolicy = json.optString("backendPolicy", "auto"),
        modelDir = json.optString("modelDir"),
        port = json.optInt("port", 27000),
        lastText = json.optString("lastText"),
        lastAudioMs = json.optInt("lastAudioMs"),
        lastRecognizeMs = json.optInt("lastRecognizeMs"),
        lastUpdatedMs = json.optLong("lastUpdatedMs"),
        totalRequests = json.optInt("totalRequests"),
        cacheHits = json.optInt("cacheHits"),
        cacheEnabled = json.optBoolean("cacheEnabled"),
        localHistoryAvailable = json.optBoolean("localHistoryAvailable"),
        localHistoryEnabled = json.optBoolean("localHistoryEnabled"),
        historyUpdating = json.optBoolean("historyUpdating"),
        historyCleanupPending = json.optBoolean("historyCleanupPending"),
        historyError = json.optString("historyError"),
        importStatus = json.optString("importStatus"),
        lastError = json.optString("lastError"),
        history = history,
        logs = logs,
    )
}
