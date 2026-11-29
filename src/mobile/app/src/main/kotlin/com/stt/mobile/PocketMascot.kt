package com.stt.mobile

import androidx.compose.animation.core.Animatable
import androidx.compose.animation.core.LinearEasing
import androidx.compose.animation.core.RepeatMode
import androidx.compose.animation.core.Spring
import androidx.compose.animation.core.animateFloat
import androidx.compose.animation.core.infiniteRepeatable
import androidx.compose.animation.core.rememberInfiniteTransition
import androidx.compose.animation.core.spring
import androidx.compose.animation.core.tween
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.clickable
import androidx.compose.foundation.interaction.MutableInteractionSource
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.size
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.Path
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.graphics.StrokeJoin
import androidx.compose.ui.graphics.drawscope.DrawScope
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.graphics.drawscope.clipPath
import androidx.compose.ui.graphics.drawscope.rotate
import androidx.compose.ui.graphics.drawscope.scale
import androidx.compose.ui.graphics.drawscope.withTransform
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp
import kotlin.math.PI
import kotlin.math.cos
import kotlin.math.sin
import kotlinx.coroutines.delay
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch

/**
 * Translucent peacock-teal jelly slime mascot inspired by the original PocketVoice slime,
 * recolored in the character's teal/midnight/gold palette with gentle breathing, blinking,
 * and a bouncy squish on tap.
 */
@Composable
internal fun PocketMascot(
    status: String,
    modifier: Modifier = Modifier,
    width: Dp = 112.dp,
    height: Dp = 80.dp,
    onPoke: (() -> Unit)? = null,
) {
    val running = status == "running"
    val error = status == "error"

    val infinite = rememberInfiniteTransition()
    val phase by infinite.animateFloat(
        initialValue = 0f,
        targetValue = 1f,
        animationSpec = infiniteRepeatable(
            animation = tween(if (running) 1700 else 3000, easing = LinearEasing),
            repeatMode = RepeatMode.Restart,
        ),
    )

    var blinking by remember { mutableStateOf(false) }
    LaunchedEffect(status) {
        while (isActive) {
            delay(if (running) 3200L else 4500L)
            blinking = true
            delay(130L)
            blinking = false
        }
    }

    var happy by remember { mutableStateOf(false) }
    val squish = remember { Animatable(0f) }
    val scope = rememberCoroutineScope()
    val interaction = remember { MutableInteractionSource() }

    Box(
        modifier = modifier
            .size(width, height)
            .semantics { contentDescription = "史莱姆小宠，点击互动" }
            .clickable(interactionSource = interaction, indication = null, role = Role.Button) {
                onPoke?.invoke()
                scope.launch {
                    happy = true
                    squish.snapTo(1f)
                    squish.animateTo(
                        0f,
                        animationSpec = spring(
                            dampingRatio = Spring.DampingRatioLowBouncy,
                            stiffness = Spring.StiffnessMediumLow,
                        ),
                    )
                    delay(950L)
                    happy = false
                }
            },
        contentAlignment = Alignment.Center,
    ) {
        Canvas(Modifier.size(width, height)) {
            val sxUnit = size.width / 140f
            val syUnit = size.height / 100f
            val angle = phase * 2.0 * PI
            val breath = sin(angle).toFloat()
            val sq = squish.value
            val scaleX = 1f + breath * (if (running) 0.032f else 0.018f) + sq * 0.14f
            val scaleY = 1f - breath * (if (running) 0.036f else 0.02f) - sq * 0.16f
            val bobY = if (running) -kotlin.math.abs(breath) * 3.5f else 0f

            scale(sxUnit, syUnit, pivot = Offset.Zero) {
                // Soft teal contact shadow
                drawOval(Color(0x220A5B6B), Offset(4f, 82f), Size(132f, 16f))
                drawOval(Color(0x28084A57), Offset(16f, 84f), Size(108f, 10f))

                withTransform({
                    translate(left = 0f, top = bobY)
                    scale(scaleX = scaleX, scaleY = scaleY, pivot = Offset(70f, 88f))
                }) {
                    val body = Path().apply {
                        moveTo(15f, 76f)
                        cubicTo(11f, 47f, 34f, 10f, 67f, 9f)
                        cubicTo(100f, 7f, 126f, 39f, 126f, 73f)
                        cubicTo(127f, 88f, 116f, 92f, 104f, 88f)
                        cubicTo(90f, 83f, 87f, 97f, 72f, 91f)
                        cubicTo(56f, 83f, 52f, 94f, 38f, 89f)
                        cubicTo(27f, 85f, 17f, 91f, 15f, 76f)
                        close()
                    }

                    // Peacock-teal translucent jelly gradient (matching character hoodie palette)
                    val bodyColors = when {
                        error -> listOf(Color(0xFFFDECEF), Color(0xFFF2BAC4), Color(0xFFD97C8C))
                        running -> listOf(Color(0xFFE0FAF6), Color(0xFF6AD5CC), Color(0xFF159A8E))
                        else -> listOf(Color(0xFFE3F8FA), Color(0xFF70CEDB), Color(0xFF178EA1))
                    }
                    drawPath(body, Brush.linearGradient(bodyColors, Offset(24f, 11f), Offset(118f, 96f)))

                    // Internal translucent glow & cream-tinted subsurface bounce
                    clipPath(body) {
                        drawRect(
                            Brush.radialGradient(
                                listOf(Color(0xD8F8FFFF), Color.Transparent),
                                center = Offset(38f, 18f),
                                radius = 66f,
                            ),
                        )
                        drawRect(
                            Brush.radialGradient(
                                listOf(Color(0x96FAF6E8), Color.Transparent),
                                center = Offset(66f, 98f),
                                radius = 62f,
                            ),
                        )
                    }

                    // Crisp glass-jelly rim
                    drawPath(
                        body,
                        Brush.linearGradient(
                            listOf(Color.White, Color(0x99DCF7FA), Color(0xCC7AC9D6)),
                            Offset(34f, 12f),
                            Offset(103f, 95f),
                        ),
                        style = Stroke(1.7f),
                    )

                    // Glossy jelly highlights
                    rotate(-30f, pivot = Offset(52f, 24f)) {
                        drawOval(Color(0xF5FFFFFF), Offset(39f, 20f), Size(24f, 8f))
                    }
                    rotate(-35f, pivot = Offset(33f, 35f)) {
                        drawOval(Color(0xEBFFFFFF), Offset(30f, 31f), Size(7f, 7f))
                    }
                    drawOval(Color(0x90FFFFFF), Offset(66f, 14f), Size(15f, 3f))

                    // Bottom glossy wave reflection
                    drawPath(
                        Path().apply {
                            moveTo(24f, 73f)
                            cubicTo(25f, 88f, 42f, 87f, 50f, 85f)
                            cubicTo(60f, 83f, 69f, 89f, 78f, 89f)
                            cubicTo(89f, 89f, 95f, 84f, 104f, 86f)
                        },
                        Color(0x88FFFFFF),
                        style = Stroke(2.6f, cap = StrokeCap.Round),
                    )

                    // Soft cheeks when happy or running
                    if (happy || running) {
                        drawOval(Color(0x45F28AA0), Offset(41f, 59f), Size(11f, 5.5f))
                        drawOval(Color(0x45F28AA0), Offset(92f, 59f), Size(11f, 5.5f))
                    }

                    // Eyes & cute expression in deep midnight-teal ink
                    val ink = VoiceColors.ink
                    when {
                        happy -> {
                            val arcStroke = Stroke(2.5f, cap = StrokeCap.Round)
                            drawPath(Path().apply { moveTo(50f, 55f); cubicTo(53f, 48f, 59f, 48f, 62f, 55f) }, ink, style = arcStroke)
                            drawPath(Path().apply { moveTo(84f, 55f); cubicTo(87f, 48f, 93f, 48f, 96f, 55f) }, ink, style = arcStroke)
                        }
                        error -> {
                            val s = Stroke(2.3f, cap = StrokeCap.Round, join = StrokeJoin.Round)
                            drawPath(Path().apply { moveTo(51f, 49f); lineTo(59f, 53f); lineTo(51f, 57f) }, ink, style = s)
                            drawPath(Path().apply { moveTo(95f, 49f); lineTo(87f, 53f); lineTo(95f, 57f) }, ink, style = s)
                        }
                        blinking -> {
                            drawLine(ink, Offset(51f, 54f), Offset(61f, 54f), 2.5f, StrokeCap.Round)
                            drawLine(ink, Offset(85f, 54f), Offset(95f, 54f), 2.5f, StrokeCap.Round)
                        }
                        else -> {
                            listOf(53f, 87f).forEach { x ->
                                drawOval(ink, Offset(x, 47f), Size(6.5f, 11.5f))
                                drawOval(Color(0xD8FFFFFF), Offset(x + 1.5f, 48.5f), Size(2f, 3f))
                            }
                        }
                    }

                    // Cute small mouth
                    val mouthStroke = Stroke(2.1f, cap = StrokeCap.Round)
                    if (error) {
                        drawPath(
                            Path().apply { moveTo(68f, 64f); cubicTo(70f, 60f, 75f, 60f, 77f, 64f) },
                            ink,
                            style = mouthStroke,
                        )
                    } else {
                        drawPath(
                            Path().apply { moveTo(68f, 59f); cubicTo(70f, 65f, 75f, 65f, 77f, 59f) },
                            ink,
                            style = mouthStroke,
                        )
                    }

                    // Warm gold sparkle on poke or active listening
                    if (happy || running) {
                        val alpha = if (happy) 1f else (0.45f + 0.45f * cos(angle * 2.0).toFloat())
                        drawJellySparkle(Offset(122f, 18f), if (happy) 8.5f else 6.5f, VoiceColors.gold.copy(alpha = alpha))
                        if (happy) {
                            drawJellySparkle(Offset(18f, 24f), 6f, VoiceColors.gold.copy(alpha = 0.9f))
                        }
                    }
                }
            }
        }
    }
}

private fun DrawScope.drawJellySparkle(center: Offset, radius: Float, color: Color) {
    val path = Path().apply {
        moveTo(center.x, center.y - radius)
        quadraticBezierTo(center.x, center.y, center.x + radius, center.y)
        quadraticBezierTo(center.x, center.y, center.x, center.y + radius)
        quadraticBezierTo(center.x, center.y, center.x - radius, center.y)
        quadraticBezierTo(center.x, center.y, center.x, center.y - radius)
        close()
    }
    drawPath(path, color)
}
