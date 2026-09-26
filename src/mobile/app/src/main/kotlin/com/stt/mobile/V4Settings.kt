package com.stt.mobile

import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.WindowInsets
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.navigationBars
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.windowInsetsPadding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.selection.toggleable
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.ModalBottomSheet
import androidx.compose.material3.Text
import androidx.compose.material3.rememberModalBottomSheetState
import androidx.compose.runtime.Composable
import androidx.compose.runtime.remember
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.shadow
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.Path
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.graphics.StrokeJoin
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.role
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp

@OptIn(ExperimentalMaterial3Api::class)
@Composable
internal fun V4Settings(
    snapshot: PocketSnapshot,
    host: ComposeUiHost,
    onDismiss: () -> Unit,
    onNotice: (String) -> Unit,
) {
    val p = LocalV4Palette.current
    val state = rememberModalBottomSheetState(skipPartiallyExpanded = true)
    ModalBottomSheet(
        onDismissRequest = onDismiss,
        sheetState = state,
        containerColor = p.paper,
        tonalElevation = 0.dp,
        dragHandle = {
            Box(Modifier.padding(top = 10.dp).size(44.dp, 5.dp).clip(CircleShape).background(p.ink3.copy(alpha = .35f)))
        },
    ) {
        Column(
            Modifier.fillMaxWidth().verticalScroll(rememberScrollState()).windowInsetsPadding(WindowInsets.navigationBars).padding(horizontal = 18.dp, vertical = 10.dp),
        ) {
            Row(Modifier.fillMaxWidth(), Arrangement.SpaceBetween, Alignment.Top) {
                Column {
                    Text("设置", color = p.ink2, fontSize = 12.sp)
                    Text("识别策略", color = p.ink, fontFamily = DisplayFont, fontSize = 25.sp, fontWeight = FontWeight.SemiBold, modifier = Modifier.padding(top = 3.dp))
                }
                Box(Modifier.size(40.dp).clip(CircleShape).background(p.cardSolid).clickable(onClick = onDismiss), Alignment.Center) { Text("×", color = p.ink, fontSize = 24.sp) }
            }
            Spacer(Modifier.height(18.dp))
            Row(Modifier.fillMaxWidth().clip(RoundedCornerShape(20.dp)).background(p.card).padding(14.dp), verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                BackendBean(snapshot)
                Column(Modifier.weight(1f)) {
                    Text("正在使用", color = p.ink2, fontSize = 12.sp)
                    Text(backendName(snapshot.backend), color = p.ink, fontSize = 18.sp, fontWeight = FontWeight.SemiBold, modifier = Modifier.padding(top = 2.dp))
                    Text(policyNote(snapshot.backendPolicy), color = p.ink2, fontSize = 12.sp, lineHeight = 17.sp, modifier = Modifier.padding(top = 3.dp))
                }
            }
            Text("选一个策略", color = p.ink2, fontSize = 13.sp, fontWeight = FontWeight.Bold, modifier = Modifier.padding(top = 20.dp, bottom = 10.dp))
            Column(verticalArrangement = Arrangement.spacedBy(10.dp)) {
                PolicyTile(policyOptions[0], policyOptions[0].first == snapshot.backendPolicy, true) {
                    choosePolicy(snapshot, host, onNotice, policyOptions[0].first)
                }
                PolicyPair(policyOptions[1], policyOptions[2], snapshot, host, onNotice)
                PolicyPair(policyOptions[3], policyOptions[4], snapshot, host, onNotice)
                PolicyPair(policyOptions[5], policyOptions[6], snapshot, host, onNotice)
                PolicyTile(policyOptions[7], policyOptions[7].first == snapshot.backendPolicy, true) {
                    choosePolicy(snapshot, host, onNotice, policyOptions[7].first)
                }
            }
            Text("模型包", color = p.ink2, fontSize = 13.sp, fontWeight = FontWeight.Bold, modifier = Modifier.padding(top = 20.dp, bottom = 10.dp))
            val importBusy = snapshot.importStatus == "导入中"
            val importDone = snapshot.importStatus.startsWith("导入完成")
            val importError = snapshot.importStatus.startsWith("导入失败")
            val importBorder = when {
                importBusy -> p.lilac
                importDone -> p.mint
                importError -> p.danger
                else -> p.ink3.copy(alpha = .28f)
            }
            Row(Modifier.fillMaxWidth().clip(RoundedCornerShape(22.dp)).background(p.card).border(2.dp, importBorder, RoundedCornerShape(22.dp)).clickable(enabled = !importBusy) { host.importModelPack() }.padding(14.dp), verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(14.dp)) {
                Box(Modifier.size(46.dp).clip(RoundedCornerShape(16.dp)).background(Brush.linearGradient(if (importDone) listOf(Color(0xFF72E6C0), Color(0xFF22C296)) else if (importError) listOf(Color(0xFFFF8F96), Color(0xFFEE4F5B)) else listOf(p.lilac, Color(0xFF8A78FF)))), Alignment.Center) { PackageGlyph() }
                Column(Modifier.weight(1f)) {
                    Text(if (importBusy) "正在导入…" else if (importDone) "导入完成" else if (importError) "导入失败" else "导入模型包", color = p.ink, fontSize = 15.sp, fontWeight = FontWeight.Bold)
                    Text(importNote(snapshot.importStatus), color = p.ink2, fontSize = 12.sp, lineHeight = 17.sp, modifier = Modifier.padding(top = 2.dp))
                }
            }
            Row(Modifier.fillMaxWidth().padding(vertical = 14.dp).clip(RoundedCornerShape(22.dp)).background(p.card).toggleable(snapshot.cacheEnabled, role = Role.Switch, onValueChange = { enabled -> host.setCacheEnabled(enabled) }).semantics { contentDescription = "识别缓存"; role = Role.Switch }.padding(14.dp), Arrangement.SpaceBetween, Alignment.CenterVertically) {
                Column(Modifier.weight(1f)) {
                    Text("识别缓存", color = p.ink, fontSize = 15.sp, fontWeight = FontWeight.Bold)
                    Text("同样的音频直接复用上次结果，更快也更省电", color = p.ink2, fontSize = 12.sp, modifier = Modifier.padding(top = 2.dp))
                }
                JellyEyeSwitch(snapshot.cacheEnabled)
            }
        }
    }
}

@Composable
private fun PolicyTile(option: Triple<String, String, String>, selected: Boolean, wide: Boolean, modifier: Modifier = Modifier, onClick: () -> Unit) {
    val p = LocalV4Palette.current
    val tileModifier = modifier.then(if (wide) Modifier.fillMaxWidth() else Modifier)
    val colors = beanColors(option.first, p)
    Row(tileModifier.height(if (wide) 76.dp else 120.dp).clip(RoundedCornerShape(22.dp)).background(if (selected) Brush.linearGradient(listOf(Color(0xFFFFF3EA), Color(0xFFFFE9F1))) else Brush.linearGradient(listOf(p.cardSolid, p.cardSolid))).border(2.dp, if (selected) p.coral else if (option.first == "zipformer_qnn") p.amber.copy(alpha = .55f) else p.line, RoundedCornerShape(22.dp)).clickable(role = Role.RadioButton, onClick = onClick).semantics { contentDescription = option.second; role = Role.RadioButton }.padding(12.dp), verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(10.dp)) {
        val letter = option.first.take(1).uppercase().replace("A", "✦")
        Box(Modifier.size(38.dp).clip(RoundedCornerShape(13.dp)).background(Brush.linearGradient(colors)), Alignment.Center) { Text(letter, color = Color.White, fontFamily = DisplayFont, fontWeight = FontWeight.Bold) }
        Column(Modifier.weight(1f)) {
            Text(option.second, color = p.ink, fontSize = 14.sp, fontWeight = FontWeight.Bold)
            Text(if (option.first == "auto") "看情况挑最合适的" else option.third, color = if (option.first == "zipformer_qnn") p.amber else p.ink2, fontSize = 11.sp, lineHeight = 15.sp)
        }
        if (selected) Box(Modifier.size(24.dp).clip(CircleShape).background(if (option.first == "zipformer_qnn") p.amber else p.coral), Alignment.Center) { Text("✓", color = Color.White, fontSize = 15.sp, fontWeight = FontWeight.Bold) }
    }
}

@Composable
private fun PolicyPair(
    first: Triple<String, String, String>,
    second: Triple<String, String, String>,
    snapshot: PocketSnapshot,
    host: ComposeUiHost,
    onNotice: (String) -> Unit,
) {
    Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(10.dp)) {
        PolicyTile(first, first.first == snapshot.backendPolicy, false, Modifier.weight(1f)) {
            choosePolicy(snapshot, host, onNotice, first.first)
        }
        PolicyTile(second, second.first == snapshot.backendPolicy, false, Modifier.weight(1f)) {
            choosePolicy(snapshot, host, onNotice, second.first)
        }
    }
}

private fun choosePolicy(snapshot: PocketSnapshot, host: ComposeUiHost, onNotice: (String) -> Unit, id: String) {
    if (id == snapshot.backendPolicy) return
    host.setBackendPolicy(id)
    if (snapshot.status == "running") onNotice("切换中，识别会自动重启")
}

private fun beanColors(id: String, p: V4Palette): List<Color> = when (id) {
    "auto" -> listOf(p.sun, p.pink)
    "standard" -> listOf(p.tangerine, p.coral)
    "firered" -> listOf(Color(0xFFFF8A4C), Color(0xFFF0443A))
    "firered_qnn" -> listOf(Color(0xFFFFB14A), Color(0xFFFF6A3D))
    "fast" -> listOf(p.sky, Color(0xFF3B9CFF))
    "mixed" -> listOf(Color(0xFF6FE3BD), p.mint)
    "rescue" -> listOf(Color(0xFFC3B6FF), p.lilac)
    "zipformer_qnn" -> listOf(Color(0xFFFFE27A), p.amber)
    else -> listOf(p.ink3, p.ink2)
}

private fun importNote(status: String): String = when {
    status == "导入中" -> "正在解压到 models 目录，稍等一下"
    status.startsWith("导入完成") -> status.removePrefix("导入完成").trimStart(':', '：').ifBlank { "模型包" } + " 已就位，可以去选策略了"
    status.startsWith("导入失败") -> status.removePrefix("导入失败").trimStart(':', '：').ifBlank { "再试一次" }
    else -> "选择 zip 文件，自动放进 models 目录"
}

@Composable
private fun JellyEyeSwitch(checked: Boolean) {
    val p = LocalV4Palette.current
    Box(
        Modifier.size(60.dp, 34.dp).clip(CircleShape).background(
            if (checked) Brush.verticalGradient(listOf(Color(0xFF52DDB1), p.mint))
            else Brush.verticalGradient(listOf(Color(0xFFE2D6DD), p.ink3.copy(alpha = .45f))),
        ),
    ) {
        Box(
            Modifier.padding(start = if (checked) 29.dp else 3.dp, top = 3.dp).size(28.dp)
                .clip(CircleShape).background(Color(0xFFFFF5EE)),
            contentAlignment = Alignment.Center,
        ) {
            Row(horizontalArrangement = Arrangement.spacedBy(4.dp)) {
                repeat(2) {
                    Box(
                        Modifier.size(if (checked) 4.dp else 6.dp, if (checked) 5.dp else 2.dp)
                            .clip(RoundedCornerShape(3.dp)).background(Color(0xFF2B1B2E)),
                    )
                }
            }
        }
    }
}

@Composable
private fun PackageGlyph() {
    androidx.compose.foundation.Canvas(Modifier.size(24.dp)) {
        val stroke = Stroke(2.dp.toPx(), cap = StrokeCap.Round, join = StrokeJoin.Round)
        val path = Path().apply {
            moveTo(size.width / 2f, 2.dp.toPx())
            lineTo(size.width - 2.dp.toPx(), 7.dp.toPx())
            lineTo(size.width / 2f, 12.dp.toPx())
            lineTo(2.dp.toPx(), 7.dp.toPx())
            close()
        }
        drawPath(path, Color.White, style = stroke)
        drawLine(Color.White, Offset(2.dp.toPx(), 7.dp.toPx()), Offset(2.dp.toPx(), size.height - 6.dp.toPx()), stroke.width)
        drawLine(Color.White, Offset(size.width - 2.dp.toPx(), 7.dp.toPx()), Offset(size.width - 2.dp.toPx(), size.height - 6.dp.toPx()), stroke.width)
        drawLine(Color.White, Offset(2.dp.toPx(), size.height - 6.dp.toPx()), Offset(size.width / 2f, size.height - 2.dp.toPx()), stroke.width)
        drawLine(Color.White, Offset(size.width - 2.dp.toPx(), size.height - 6.dp.toPx()), Offset(size.width / 2f, size.height - 2.dp.toPx()), stroke.width)
        drawLine(Color.White, Offset(size.width / 2f, 12.dp.toPx()), Offset(size.width / 2f, size.height - 2.dp.toPx()), stroke.width)
    }
}
