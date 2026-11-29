package com.stt.mobile

import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.selection.selectable
import androidx.compose.foundation.selection.selectableGroup
import androidx.compose.foundation.selection.toggleable
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp

@Composable
internal fun V4Settings(
    snapshot: PocketSnapshot, host: ComposeUiHost, onDismiss: () -> Unit, onLogs: () -> Unit,
) {
    val choosePolicy: (String) -> Unit = { id ->
        if (id != snapshot.backendPolicy) host.setBackendPolicy(id)
    }
    Column(Modifier.fillMaxSize().padding(horizontal = 16.dp)) {
        PageHeader("设置", onDismiss)
        Column(Modifier.verticalScroll(rememberScrollState()).padding(bottom = 24.dp)) {
            Text("模型", color = VoiceColors.ink, fontSize = 20.sp,
                modifier = Modifier.padding(start = 8.dp, bottom = 10.dp))
            GlassCard {
                Column(Modifier.selectableGroup().padding(vertical = 3.dp)) {
                    val autoSelected = snapshot.backendPolicy == "auto"
                    ModelSelectionRow(autoSelected) {
                        Row(Modifier.fillMaxWidth().heightIn(min = 57.dp)
                            .selectable(autoSelected, role = Role.RadioButton, onClick = { choosePolicy("auto") })
                            .padding(horizontal = 24.dp, vertical = 10.dp), verticalAlignment = Alignment.CenterVertically) {
                            Text("自动", color = VoiceColors.ink, fontSize = 22.sp, fontWeight = FontWeight.SemiBold,
                                modifier = Modifier.weight(1f))
                            if (autoSelected) SelectedMark()
                        }
                    }
                    ModelRow("SenseVoice", listOf("NPU" to "standard"), snapshot.backendPolicy, choosePolicy)
                    SettingsDivider()
                    ModelRow("FireRed", listOf("CPU" to "firered", "NPU" to "firered_qnn"), snapshot.backendPolicy, choosePolicy)
                    SettingsDivider()
                    ModelRow("Paraformer", listOf("CPU" to "mixed", "NPU" to "fast"), snapshot.backendPolicy, choosePolicy)
                    SettingsDivider()
                    ModelRow("Qwen3", listOf("CPU" to "rescue"), snapshot.backendPolicy, choosePolicy)
                    SettingsDivider()
                    ModelRow("Zipformer", listOf("NPU" to "zipformer_qnn"), snapshot.backendPolicy, choosePolicy, experimental = true)
                }
            }
            Spacer(Modifier.height(32.dp))
            GlassCard {
                Column(Modifier.padding(horizontal = 8.dp)) {
                    VoiceActionRow(VoiceIcon.Import,
                        if (snapshot.importStatus == "导入中") "正在导入…" else "导入模型",
                        onClick = { host.importModelPack() }, enabled = snapshot.importStatus != "导入中")
                    if (snapshot.importStatus.isNotBlank() && snapshot.importStatus != "导入中") {
                        Text(snapshot.importStatus,
                            color = if (snapshot.importStatus.startsWith("导入失败")) VoiceColors.error else VoiceColors.secondary,
                            fontSize = 13.sp, modifier = Modifier.padding(start = 14.dp, end = 14.dp, bottom = 12.dp))
                    }
                    VoiceDivider(Modifier.padding(horizontal = 8.dp))
                    Row(Modifier.fillMaxWidth().clip(RoundedCornerShape(14.dp))
                        .toggleable(snapshot.cacheEnabled, role = Role.Switch, onValueChange = { host.setCacheEnabled(it) })
                        .semantics { contentDescription = "识别缓存" }
                        .padding(horizontal = 14.dp, vertical = 15.dp), verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.spacedBy(16.dp)) {
                        VoiceGlyph(VoiceIcon.Cache, VoiceColors.ink, Modifier.size(24.dp))
                        Text("缓存", color = VoiceColors.ink, fontSize = 18.sp, fontWeight = FontWeight.Medium,
                            modifier = Modifier.weight(1f))
                        Box(Modifier.size(60.dp, 30.dp).background(
                            if (snapshot.cacheEnabled) VoiceColors.accent else Color(0xFFCFD0D2), CircleShape,
                        ).padding(2.5.dp)) {
                            Box(Modifier.align(if (snapshot.cacheEnabled) Alignment.CenterEnd else Alignment.CenterStart)
                                .size(25.dp).background(Color.White, CircleShape).border(.5.dp, Color(0xFFC7C9D0), CircleShape))
                        }
                    }
                    VoiceDivider(Modifier.padding(horizontal = 8.dp))
                    VoiceActionRow(VoiceIcon.Document, "日志", onLogs)
                }
            }
        }
    }
}

@Composable
private fun SettingsDivider() {
    VoiceDivider(Modifier.padding(horizontal = 16.dp))
}

@OptIn(ExperimentalLayoutApi::class)
@Composable
private fun ModelRow(
    name: String, backends: List<Pair<String, String>>, policy: String,
    onSelect: (String) -> Unit, experimental: Boolean = false,
) {
    val selected = backends.any { it.second == policy }
    val showMark = selected && backends.size == 1
    ModelSelectionRow(selected) {
        Row(Modifier.fillMaxWidth().heightIn(min = 57.dp)
            .padding(start = 24.dp, end = if (showMark) 24.dp else 17.dp, top = 4.dp, bottom = 4.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(if (showMark) 12.dp else 8.dp)) {
            FlowRow(Modifier.weight(1f), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                Text(name, color = VoiceColors.ink, fontSize = 22.sp, fontWeight = FontWeight.Bold,
                    modifier = Modifier.align(Alignment.CenterVertically))
                if (experimental) Text("实验", color = Color(0xFF82520C), fontSize = 12.sp,
                    modifier = Modifier.align(Alignment.CenterVertically).background(Color(0xFFFFD989), CircleShape)
                        .padding(horizontal = 9.dp, vertical = 1.dp))
            }
            backends.forEach { (label, id) ->
                val active = id == policy
                Box(Modifier.widthIn(min = 72.dp).heightIn(min = 48.dp).clip(CircleShape)
                    .semantics { contentDescription = "$name $label${if (experimental) "，实验性" else ""}" }
                    .selectable(active, role = Role.RadioButton, onClick = { onSelect(id) }), Alignment.Center) {
                    Box(Modifier.widthIn(min = 72.dp).heightIn(min = 31.dp).background(Color(0x6EFFFFFF), CircleShape)
                        .border(1.dp, if (active) VoiceColors.accent else Color(0xFF989DB7), CircleShape),
                        contentAlignment = Alignment.Center) {
                        Text(label, color = if (active) VoiceColors.accent else VoiceColors.secondary,
                            fontSize = 18.sp, fontWeight = FontWeight.SemiBold,
                            modifier = Modifier.padding(horizontal = 10.dp, vertical = 2.dp))
                    }
                }
            }
            if (showMark) SelectedMark()
        }
    }
}

@Composable
private fun ModelSelectionRow(selected: Boolean, content: @Composable () -> Unit) {
    val shape = RoundedCornerShape(14.dp)
    Box(Modifier.fillMaxWidth().clip(shape)) {
        if (selected) Box(Modifier.matchParentSize().padding(2.dp)
            .background(Brush.horizontalGradient(listOf(Color(0x237F6EFF), Color(0x1D685BE2))), shape)
            .border(1.25.dp, Brush.horizontalGradient(listOf(Color(0xFFAA97FD), VoiceColors.accent)), shape))
        content()
    }
}

@Composable
private fun SelectedMark() {
    Box(Modifier.size(24.dp).background(Brush.linearGradient(listOf(Color(0xFF9D8CFF), VoiceColors.accent)), CircleShape),
        Alignment.Center) {
        VoiceGlyph(VoiceIcon.Check, Color.White, Modifier.size(18.dp))
    }
}
