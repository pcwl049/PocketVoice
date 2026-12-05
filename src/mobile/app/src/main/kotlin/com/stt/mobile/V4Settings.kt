package com.stt.mobile

import androidx.compose.animation.animateColorAsState
import androidx.compose.animation.core.animateDpAsState
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.gestures.detectTapGestures
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.selection.selectable
import androidx.compose.foundation.selection.selectableGroup
import androidx.compose.foundation.selection.toggleable
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Text
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import kotlinx.coroutines.delay

@Composable
internal fun V4Settings(
    snapshot: PocketSnapshot,
    host: ComposeUiHost,
    onDismiss: () -> Unit,
    onLogs: () -> Unit,
) {
    val choose: (String) -> Unit = { id ->
        if (id != snapshot.backendPolicy) host.setBackendPolicy(id)
    }
    Column(Modifier.fillMaxSize().padding(horizontal = 16.dp)) {
        PageHeader("设置", onDismiss)
        Column(
            Modifier.fillMaxWidth().weight(1f).verticalScroll(rememberScrollState())
                .padding(bottom = 24.dp),
        ) {
            SettingsHeading("识别引擎")
            PaperCard(radius = 20.dp) {
                val policy = snapshot.backendPolicy
                Column(Modifier.fillMaxWidth().selectableGroup().padding(6.dp)) {
                    SingleEngineRow("自动选择", "auto", policy, choose, subtitle = "按设备能力自动匹配最佳引擎")
                    if (policy != "auto" && policy != "standard") SettingsDivider()
                    SingleEngineRow("SenseVoice", "standard", policy, choose, accelerator = "NPU")
                    if (policy != "standard" && policy != "firered" && policy != "firered_qnn") SettingsDivider()
                    DualEngineRow("FireRed", "firered", "firered_qnn", policy, choose)
                    if (policy != "firered" && policy != "firered_qnn" && policy != "mixed" && policy != "fast") SettingsDivider()
                    DualEngineRow("Paraformer", "mixed", "fast", policy, choose)
                    if (policy != "mixed" && policy != "fast" && policy != "rescue") SettingsDivider()
                    SingleEngineRow("Qwen3", "rescue", policy, choose, accelerator = "CPU")
                    if (policy != "rescue" && policy != "zipformer_qnn") SettingsDivider()
                    SingleEngineRow("Zipformer", "zipformer_qnn", policy, choose, accelerator = "NPU", experimental = true)
                }
            }

            Spacer(Modifier.height(22.dp))
            SettingsHeading("模型与运行")
            PaperCard(radius = 20.dp) {
                Column(Modifier.fillMaxWidth().padding(4.dp)) {
                    ImportModelRow(snapshot.importStatus, host::importModelPack)
                    SettingsDivider()
                    SettingsSwitch("识别结果缓存", "重复语句直接复用上次结果", snapshot.cacheEnabled, true, host::setCacheEnabled)
                    SettingsDivider()
                    if (snapshot.historyCleanupPending && !snapshot.historyUpdating) {
                        VoiceActionRow(
                            VoiceIcon.Cache, "重试清除本地历史", subtitle = snapshot.historyError,
                            onClick = { host.setLocalHistoryEnabled(false) },
                        )
                    } else {
                        SettingsSwitch(
                            "本地历史",
                            snapshot.historyError.ifBlank {
                                if (snapshot.localHistoryAvailable) "在本机保存近期语音与文字，最长 7 天。关闭时清除。"
                                else "本机识别引擎不可用"
                            },
                            snapshot.localHistoryEnabled,
                            snapshot.localHistoryAvailable && !snapshot.historyUpdating,
                            host::setLocalHistoryEnabled,
                        )
                        if (snapshot.localHistoryAvailable && !snapshot.historyUpdating
                            && !snapshot.localHistoryEnabled && snapshot.historyError.isNotEmpty()
                        ) {
                            SettingsDivider()
                            VoiceActionRow(
                                VoiceIcon.Cache, "清除本地历史",
                                onClick = { host.setLocalHistoryEnabled(false) },
                            )
                        }
                    }
                    SettingsDivider()
                    VoiceActionRow(
                        VoiceIcon.Log, "运行日志",
                        subtitle = "查看本地服务状态与排错信息",
                        trailingText = "${snapshot.logs.size} 条",
                        onClick = onLogs,
                    )
                }
            }
        }
    }
}

@Composable
private fun SettingsHeading(title: String) {
    Text(title, color = VoiceColors.secondary, fontSize = 13.sp, fontWeight = FontWeight.SemiBold,
        modifier = Modifier.padding(start = 8.dp, bottom = 8.dp).semantics { heading() })
}

@Composable
private fun SettingsDivider() {
    VoiceDivider(Modifier.padding(horizontal = 12.dp))
}

private fun Modifier.engineSurface(selected: Boolean): Modifier {
    val shape = RoundedCornerShape(14.dp)
    return fillMaxWidth().padding(vertical = 2.dp).clip(shape).then(
        if (selected) Modifier.background(VoiceColors.accentSoft).border(1.25.dp, VoiceColors.accent.copy(alpha = 0.55f), shape)
        else Modifier,
    )
}

@OptIn(ExperimentalLayoutApi::class)
@Composable
private fun SingleEngineRow(
    name: String,
    id: String,
    policy: String,
    choose: (String) -> Unit,
    subtitle: String? = null,
    accelerator: String? = null,
    experimental: Boolean = false,
) {
    val active = policy == id
    Row(
        Modifier.engineSurface(active).selectable(active, role = Role.RadioButton) { choose(id) }
            .heightIn(min = 52.dp).padding(horizontal = 12.dp, vertical = 10.dp),
        horizontalArrangement = Arrangement.spacedBy(10.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Column(Modifier.weight(1f)) {
            FlowRow(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                Text(name, color = VoiceColors.ink, fontWeight = FontWeight.SemiBold, fontSize = 16.sp,
                    modifier = Modifier.align(Alignment.CenterVertically))
                if (experimental) VoiceBadge("实验", VoiceColors.warnSoft, VoiceColors.warn,
                    Modifier.align(Alignment.CenterVertically))
            }
            if (subtitle != null) {
                Text(subtitle, color = VoiceColors.secondary, fontSize = 12.sp, lineHeight = 17.sp,
                    modifier = Modifier.padding(top = 3.dp))
            }
        }
        if (accelerator != null) VoiceBadge(accelerator)
        if (active) {
            Box(Modifier.size(22.dp).background(VoiceColors.accent, CircleShape), Alignment.Center) {
                VoiceGlyph(VoiceIcon.Check, Color.White, Modifier.size(16.dp))
            }
        }
    }
}

@Composable
private fun DualEngineRow(
    name: String,
    cpu: String,
    npu: String,
    policy: String,
    choose: (String) -> Unit,
) {
    val active = policy == cpu || policy == npu
    val currentChoose by rememberUpdatedState(choose)
    Box(Modifier.engineSurface(active)) {
        // The two backend radios already expose both actions to keyboards and TalkBack.
        // The model label and remaining space are a pointer shortcut, not a third radio.
        if (!active) Box(Modifier.matchParentSize().pointerInput(npu) {
            detectTapGestures { currentChoose(npu) }
        })
        BoxWithConstraints(Modifier.fillMaxWidth().padding(horizontal = 12.dp, vertical = 6.dp)) {
            val fontScale = LocalDensity.current.fontScale.coerceAtLeast(1f)
            val stacked = maxWidth < 320.dp * fontScale
            if (stacked) {
                Column(Modifier.fillMaxWidth(), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                    EngineName(name, Modifier.padding(top = 4.dp))
                    BackendSegments(name, cpu, npu, policy, choose)
                }
            } else {
                Row(Modifier.fillMaxWidth().heightIn(min = 42.dp),
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                    EngineName(name, Modifier.weight(1f))
                    BackendSegments(name, cpu, npu, policy, choose)
                }
            }
        }
    }
}

@Composable
private fun EngineName(name: String, modifier: Modifier = Modifier) {
    Text(name, modifier = modifier, color = VoiceColors.ink,
        fontSize = 16.sp, fontWeight = FontWeight.SemiBold)
}

@Composable
private fun BackendSegments(
    name: String, cpu: String, npu: String, policy: String, choose: (String) -> Unit,
) {
    Row(
        Modifier.clip(RoundedCornerShape(9.dp)).background(VoiceColors.well).padding(2.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        BackendSegment(name, "CPU", cpu, policy, choose)
        if (policy != cpu && policy != npu) {
            Box(Modifier.width(1.dp).height(14.dp).background(VoiceColors.borderStrong))
        }
        BackendSegment(name, "NPU", npu, policy, choose)
    }
}

@Composable
private fun BackendSegment(name: String, label: String, id: String, policy: String, choose: (String) -> Unit) {
    val active = policy == id
    Box(
        Modifier.widthIn(min = 48.dp).heightIn(min = 28.dp).clip(RoundedCornerShape(7.dp))
            .background(if (active) VoiceColors.ink else Color.Transparent)
            .selectable(active, role = Role.RadioButton) { choose(id) }
            .semantics { contentDescription = "$name $label" }
            .padding(horizontal = 9.dp, vertical = 3.dp),
        contentAlignment = Alignment.Center,
    ) {
        Text(label, color = if (active) Color.White else VoiceColors.secondary,
            fontSize = 12.sp, fontWeight = FontWeight.SemiBold)
    }
}

@Composable
private fun ImportModelRow(status: String, onImport: () -> Unit) {
    var awaitingPicker by remember { mutableStateOf(false) }
    val importing = status == "导入中"
    LaunchedEffect(awaitingPicker, importing) {
        if (awaitingPicker) {
            if (!importing) delay(2_000L)
            awaitingPicker = false
        }
    }
    VoiceActionRow(
        VoiceIcon.Import, "导入模型包",
        subtitle = when {
            importing -> "正在导入…"
            awaitingPicker -> "等待选择文件…"
            else -> null
        },
        enabled = !awaitingPicker && !importing,
        onClick = {
            if (!awaitingPicker && !importing) {
                awaitingPicker = true
                onImport()
            }
        },
    )
    if (status.isNotBlank() && !importing && !awaitingPicker) {
        val error = status.startsWith("导入失败")
        Text(
            status, color = if (error) VoiceColors.error else VoiceColors.live,
            fontSize = 13.sp, lineHeight = 18.sp,
            modifier = Modifier.fillMaxWidth().padding(start = 12.dp, end = 12.dp, bottom = 10.dp)
                .background(if (error) VoiceColors.errorSoft else VoiceColors.liveSoft, RoundedCornerShape(10.dp))
                .semantics { liveRegion = LiveRegionMode.Polite }
                .padding(horizontal = 12.dp, vertical = 8.dp),
        )
    }
}

@Composable
private fun SettingsSwitch(
    title: String,
    description: String,
    checked: Boolean,
    enabled: Boolean,
    onChange: (Boolean) -> Unit,
) {
    Row(
        Modifier.fillMaxWidth().clip(RoundedCornerShape(14.dp))
            .toggleable(checked, enabled = enabled, role = Role.Switch, onValueChange = onChange)
            .padding(horizontal = 16.dp, vertical = 14.dp),
        horizontalArrangement = Arrangement.spacedBy(12.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Box(Modifier.size(34.dp).background(VoiceColors.wellSubtle, RoundedCornerShape(10.dp)), Alignment.Center) {
            VoiceGlyph(VoiceIcon.Cache, VoiceColors.ink, Modifier.size(18.dp))
        }
        Column(Modifier.weight(1f)) {
            Text(title, color = VoiceColors.ink, fontSize = 15.sp, fontWeight = FontWeight.SemiBold)
            Text(description, color = VoiceColors.secondary, fontSize = 12.sp,
                lineHeight = 17.sp, modifier = Modifier.padding(top = 2.dp))
        }
        val offset by animateDpAsState(if (checked) 20.dp else 0.dp)
        val track by animateColorAsState(if (checked) VoiceColors.accent else VoiceColors.borderStrong)
        Box(
            Modifier.size(48.dp, 28.dp).background(track, CircleShape).padding(3.dp),
            contentAlignment = Alignment.CenterStart,
        ) {
            Box(Modifier.offset(x = offset).size(22.dp).background(Color.White, CircleShape))
        }
    }
}
