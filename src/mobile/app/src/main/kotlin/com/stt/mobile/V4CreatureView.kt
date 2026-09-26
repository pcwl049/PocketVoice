package com.stt.mobile

import android.content.Context
import android.graphics.*
import android.graphics.Matrix
import android.opengl.*
import android.view.*
import android.widget.FrameLayout
import androidx.compose.runtime.Composable
import androidx.compose.ui.Modifier
import androidx.compose.ui.viewinterop.AndroidView
import java.io.BufferedReader
import java.io.InputStreamReader
import java.nio.ByteBuffer
import java.nio.ByteOrder
import java.nio.FloatBuffer
import java.util.concurrent.atomic.AtomicBoolean
import kotlin.math.*

/** Native TextureView/EGL port of prototypes/pocketvoice-v4/js/creature.js. */
class V4CreatureView @JvmOverloads constructor(
    context: Context,
    private val pokeListener: (Boolean) -> Unit = {},
) : FrameLayout(context) {
    private val glView = TextureView(context).apply { isOpaque = false; surfaceTextureListener = Listener() }
    private val face = Face(context)
    private var renderer: Renderer? = null
    private var lifecycleStarted = false
    private var windowVisible = true
    private var downX = 0f
    private var downY = 0f
    private var downHit = false

    init {
        addView(glView, LayoutParams(-1, -1))
        addView(face, LayoutParams(-1, -1))
        isClickable = true
        contentDescription = "PocketVoice mascot"
    }

    fun setStatus(value: String) { renderer?.status(value) }
    fun setPhrase(key: Long, text: String) { renderer?.phrase(key, text) }
    fun setReducedMotion(value: Boolean) { face.reduced = value; renderer?.reduced = value }

    override fun onAttachedToWindow() {
        super.onAttachedToWindow()
        lifecycleStarted = true
        active()
    }

    override fun onDetachedFromWindow() {
        lifecycleStarted = false
        renderer?.close()
        renderer = null
        super.onDetachedFromWindow()
    }

    override fun onVisibilityChanged(view: View, visibility: Int) {
        super.onVisibilityChanged(view, visibility)
        if (view === this) { windowVisible = visibility == VISIBLE; active() }
    }

    override fun onWindowVisibilityChanged(visibility: Int) {
        super.onWindowVisibilityChanged(visibility)
        windowVisible = visibility == VISIBLE
        active()
    }

    override fun dispatchTouchEvent(event: MotionEvent): Boolean {
        when (event.actionMasked) {
            MotionEvent.ACTION_DOWN -> { downX = event.x; downY = event.y; downHit = hit(event.x, event.y) }
            MotionEvent.ACTION_UP -> if (downHit && hypot(event.x - downX, event.y - downY) < 24f * resources.displayMetrics.density) renderer?.poke()
        }
        return true
    }

    private fun hit(x: Float, y: Float): Boolean {
        val s = face.state
        val scale = max(1f, s.w / 1.1f)
        val dx = (x - s.cx) / scale
        val dy = (y - s.cy) / scale
        return dx * dx + dy * dy < 1.35f
    }

    private fun active() { renderer?.active(lifecycleStarted && windowVisible && isShown) }

    private inner class Listener : TextureView.SurfaceTextureListener {
        override fun onSurfaceTextureAvailable(t: SurfaceTexture, w: Int, h: Int) {
            renderer?.close()
            val next = Renderer(Surface(t))
            renderer = next
            next.resize(w, h)
            next.reduced = face.reduced
            next.start()
            active()
        }
        override fun onSurfaceTextureSizeChanged(t: SurfaceTexture, w: Int, h: Int) { renderer?.resize(w, h) }
        override fun onSurfaceTextureDestroyed(t: SurfaceTexture): Boolean { renderer?.close(); renderer = null; return true }
        override fun onSurfaceTextureUpdated(t: SurfaceTexture) = Unit
    }

    private data class FaceState(
        val cx: Float = 0f, val cy: Float = 0f, val w: Float = 0f, val h: Float = 0f,
        val xx: Float = 1f, val xy: Float = 0f, val yx: Float = 0f, val yy: Float = 1f,
        val lookX: Float = 0f, val lookY: Float = 0f, val expr: Int = 0, val blink: Boolean = false,
        val zX: Float = 0f, val zY: Float = 0f, val rainX: Float = 0f, val rainY: Float = 0f,
    )

    private class Face(context: Context) : View(context) {
        @Volatile var state = FaceState()
        var reduced = false
        private val p = Paint(Paint.ANTI_ALIAS_FLAG)
        private val path = Path()
        private val matrix = Matrix()
        override fun onDraw(c: Canvas) {
            val s = state
            if (s.w <= 0f) return
            val lx = s.cx - s.xx * s.w / 2 - s.yx * s.h / 2
            val ly = s.cy - s.xy * s.w / 2 - s.yy * s.h / 2
            val rx = s.cx + s.xx * s.w / 2 - s.yx * s.h / 2
            val ry = s.cy + s.xy * s.w / 2 - s.yy * s.h / 2
            val bx = s.cx - s.xx * s.w / 2 + s.yx * s.h / 2
            val by = s.cy - s.xy * s.w / 2 + s.yy * s.h / 2
            matrix.setPolyToPoly(floatArrayOf(0f, 0f, 200f, 0f, 0f, 120f), 0, floatArrayOf(lx, ly, rx, ry, bx, by), 0, 3)
            c.save(); c.concat(matrix); drawFace(c, s); c.restore()
            if (s.expr == 0 && !reduced) {
                p.color = Color.WHITE; p.textAlign = Paint.Align.CENTER; p.typeface = Typeface.DEFAULT_BOLD
                p.textSize = s.w * .22f; c.drawText("Z", s.zX, s.zY, p)
                p.textSize = s.w * .15f; c.drawText("z", s.zX + s.w * .18f, s.zY - s.w * .18f, p)
                p.textSize = s.w * .11f; c.drawText("z", s.zX + s.w * .31f, s.zY - s.w * .35f, p)
            }
            if (s.expr == 5) rain(c, s)
        }
        private fun drawFace(c: Canvas, s: FaceState) {
            p.style = Paint.Style.FILL; p.color = Color.argb(if (s.expr == 0) 65 else 105, 255, 95, 138)
            c.drawOval(21f, 65.5f, 51f, 82.5f, p); c.drawOval(149f, 65.5f, 179f, 82.5f, p)
            val ink = Color.rgb(43, 27, 46)
            when (s.expr) {
                0, 4 -> { arc(c, 51f, 52f, 13f, 11f, 20f, 140f, ink); arc(c, 123f, 52f, 13f, 11f, 20f, 140f, ink) }
                3 -> { arc(c, 51f, 58f, 13f, 16f, 205f, 130f, ink); arc(c, 123f, 58f, 13f, 16f, 205f, 130f, ink) }
                5 -> { line(c, 54f, 42f, 74f, 52f, ink); line(c, 54f, 62f, 74f, 52f, ink); line(c, 146f, 42f, 126f, 52f, ink); line(c, 146f, 62f, 126f, 52f, ink) }
                else -> {
                    p.color = ink
                    val bottom = if (s.blink) 54f else 67f
                    c.drawOval(52.5f, 37f, 75.5f, bottom, p); c.drawOval(124.5f, 37f, 147.5f, bottom, p)
                    if (!s.blink) { p.color = Color.WHITE; c.drawCircle(60f + s.lookX * 6, 46f + s.lookY * 4, 4.2f, p); c.drawCircle(68.5f + s.lookX * 6, 57f + s.lookY * 4, 2f, p); c.drawCircle(132f + s.lookX * 6, 46f + s.lookY * 4, 4.2f, p); c.drawCircle(140.5f + s.lookX * 6, 57f + s.lookY * 4, 2f, p) }
                }
            }
            when (s.expr) {
                0 -> { p.color = Color.rgb(74, 31, 46); c.drawCircle(100f, 84f, 4.5f, p) }
                1 -> arc(c, 89f, 80f, 11f, 11f, 20f, 140f, ink)
                2, 3, 4 -> { p.color = Color.rgb(74, 31, 46); c.drawOval(90f, 75f, 110f, 93f, p); p.color = Color.rgb(255, 143, 163); c.drawOval(94f, 85.5f, 106f, 92.5f, p) }
                5 -> { p.style = Paint.Style.STROKE; p.strokeWidth = 3f; p.color = ink; path.reset(); path.moveTo(86f, 86f); path.quadTo(93f, 79f, 100f, 86f); path.quadTo(107f, 93f, 114f, 86f); c.drawPath(path, p); p.style = Paint.Style.FILL; p.color = Color.rgb(166, 227, 255); c.drawCircle(176f, 30f, 8f, p) }
            }
        }
        private fun rain(c: Canvas, s: FaceState) { p.color = Color.argb(145, 166, 227, 255); p.strokeWidth = max(2f, s.w * .025f); for (i in 0..3) c.drawLine(s.rainX + s.w * (.12f + i * .15f), s.rainY + s.w * .15f, s.rainX + s.w * (.085f + i * .15f), s.rainY + s.w * .34f, p) }
        private fun arc(c: Canvas, x: Float, y: Float, rx: Float, ry: Float, start: Float, sweep: Float, color: Int) { p.style = Paint.Style.STROKE; p.strokeCap = Paint.Cap.ROUND; p.strokeWidth = 3.2f; p.color = color; c.drawArc(RectF(x - rx, y - ry, x + rx, y + ry), start, sweep, false, p); p.style = Paint.Style.FILL }
        private fun line(c: Canvas, x1: Float, y1: Float, x2: Float, y2: Float, color: Int) { p.style = Paint.Style.STROKE; p.strokeWidth = 3.2f; p.color = color; c.drawLine(x1, y1, x2, y2, p); p.style = Paint.Style.FILL }
    }

    private class Spring(var value: Float, private val k: Float, private val d: Float) { var target = value; var velocity = 0f; fun step(dt: Float) { velocity += (-k * (value - target) - d * velocity) * dt; value += velocity * dt }; fun kick(v: Float) { velocity += v } }
    private data class V3(val x: Float, val y: Float, val z: Float) { operator fun minus(o: V3) = V3(x - o.x, y - o.y, z - o.z) }
    private data class V2(val x: Float, val y: Float)
    private data class Cam(var scale: Float = 110f, var focal: Float = 2f, var ro: V3 = V3(0f, 0f, 7f), var target: V3 = V3(0f, 0f, 0f), var fw: V3 = V3(0f, 0f, -1f), var rt: V3 = V3(1f, 0f, 0f), var up: V3 = V3(0f, 1f, 0f))

    private inner class Renderer(private val surface: Surface) : Thread("v4-creature-gl") {
        private val alive = AtomicBoolean(true); private val playing = AtomicBoolean(false); private val gate = Object()
        private var w = 1; private var h = 1; private var program = 0; private var eglD = EGL14.EGL_NO_DISPLAY; private var eglC = EGL14.EGL_NO_CONTEXT; private var eglS = EGL14.EGL_NO_SURFACE; private var ready = false
        private val uniforms = IntArray(17); private var time = 0f; private var last = 0L; private var statusName = "stopped"; private var firstStatus = true; private var phraseKey = Long.MIN_VALUE
        @Volatile var reduced = false
        private val squash = Spring(1f, 230f, 9f); private val sway = Spring(0f, 45f, 3.5f); private val roll = Spring(0f, 90f, 8f); private val yaw = Spring(0f, 50f, 9f); private val pitch = Spring(.16f, 50f, 9f); private val armL = Spring(-.8f, 150f, 11f); private val armR = Spring(-.8f, 150f, 11f); private val grow = Spring(.55f, 70f, 10f); private val droop = Spring(.6f, 60f, 9f); private val orbs = Spring(0f, 70f, 11f)
        private var hopY = 0f; private var hopV = 0f; private var hopDelay = 0f; private var pendingHop = 0f; private var glow = 0f; private var wobble = .1f; private var spin = 0f; private var spinV = 0f; private var orb = 0f; private var breath = 0f; private var lookX = 0f; private var lookY = 0f
        private var talkUntil = 0L; private var happyUntil = 0L; private var peekUntil = 0L; private var waveUntil = 0L; private var shakeUntil = 0L; private var blinkUntil = 0L; private var nextBlink = 0L; private var cam = Cam(); private var gl: FloatBuffer? = null
        private var cols = arrayOf(color(0xc9baff), color(0x8d79ef), color(0xf4ebff), color(0x6cbf88))
        private var targetCols = cols.map { it.copyOf() }.toTypedArray()
        private val moods = mapOf("stopped" to floatArrayOf(.32f,.55f,.6f,0f,-.8f,.1f), "starting" to floatArrayOf(.9f,1f,0f,.35f,-.2f,.35f), "running" to floatArrayOf(1f,1f,0f,1f,-.45f,.22f), "stopping" to floatArrayOf(.5f,.75f,.35f,0f,-.7f,.18f), "error" to floatArrayOf(.6f,.8f,.75f,0f,-.9f,.14f))

        override fun run() { try { init(); last = System.nanoTime(); while (alive.get()) { if (!playing.get()) { synchronized(gate) { if (alive.get() && !playing.get()) gate.wait(250) }; continue }; val n = System.nanoTime(); val dt = min(.05f, (n - last) / 1e9f); last = n; val ms = n / 1_000_000; update(dt, ms); draw(); face.postInvalidateOnAnimation(); Thread.sleep(16) } } catch (_: Exception) {} finally { release(); surface.release() } }
        fun active(v: Boolean) { playing.set(v); if (v) { last = System.nanoTime(); synchronized(gate) { gate.notifyAll() } } }
        fun resize(x: Int, y: Int) { w = max(1, x); h = max(1, y); camera() }
        fun status(v: String) { val s = v.lowercase(); if (!firstStatus && s == statusName) return; firstStatus = false; statusName = if (moods.containsKey(s)) s else "stopped"; targetCols = moodColors(statusName); if (s == "running") hop(2.2f); if (s == "starting") { hop(2.6f); happyUntil = now() + 700 }; if (s == "error") { shakeUntil = now() + 900; squash.kick(-3f) } }
        fun phrase(k: Long, text: String) { if (k == phraseKey) return; if (phraseKey != Long.MIN_VALUE) speak(text); phraseKey = k }
        fun poke() { val happy = statusName != "stopped"; if (happy) { happyUntil = now() + 1000; squash.kick(4.5f); hop(2f) } else { peekUntil = now() + 1200; squash.kick(3f) }; pokeListener(happy) }
        fun close() { if (!alive.getAndSet(false)) return; playing.set(false); synchronized(gate) { gate.notifyAll() }; interrupt(); if (Thread.currentThread() !== this) join(1000) }
        private fun now() = System.nanoTime() / 1_000_000
        private fun speak(t: String) { val n = now(); val d = min(2800L, max(900L, t.length * 75L)); talkUntil = n + d; happyUntil = n + d + 800; waveUntil = n + min(d, 1600); glow = 1f; wobble = .95f; spinV += 8f; hop(2.2f) }
        private fun hop(v: Float) { if (reduced) { squash.kick(-2f); return }; if (hopY > .001f || hopV > 0) return; squash.kick(-3.2f); pendingHop = v; hopDelay = .11f }
        private fun update(dt: Float, n: Long) { val m = moods[statusName]!!; val blend = 1f - exp(-dt * 2.4f); for (i in cols.indices) for (j in 0..2) cols[i][j] += (targetCols[i][j] - cols[i][j]) * blend; val k = if (reduced) .25f else 1f; time += dt; breath += dt * m[0] * 2.4f; if (hopDelay > 0) { hopDelay -= dt; if (hopDelay <= 0) { hopV = pendingHop; hopY = .0001f; squash.kick(4f) } }; if (hopY > 0 || hopV > 0) { hopV -= 15 * dt; hopY += hopV * dt; if (hopY <= 0) { squash.kick(-min(7f, abs(hopV) * 1.4f)); hopY = 0f; hopV = 0f } }; squash.target = 1 + .03f * sin(breath) * k + abs(hopV) * .025f; val sleepy = if (statusName == "stopped") 1f else 0f; yaw.target = lookX * .45f * k * (1 - sleepy * .7f); pitch.target = lookY * .2f * (1 - sleepy * .7f) + sleepy * .16f + if (statusName == "error") .1f else 0f; roll.target = (-lookX * .05f + if (sleepy > 0) .07f + .06f * sin(time * .4f) else .025f * sin(time * .9f) + if (n < shakeUntil) sin(time * 36f) * .13f else 0f) * k; armL.target = m[4] + .06f * sin(breath) * k; armR.target = if (n < waveUntil) .85f + .35f * sin(time * 13f) else armL.target; grow.target = m[1]; droop.target = m[2]; sway.target = -roll.value * .9f - yaw.value * .25f + sin(time * 1.3f) * .07f * k; orbs.target = m[3]; spinV *= exp(-dt * 1.6f); spin += spinV * dt; orb += dt * (.7f + glow * 2.2f) * k; glow *= exp(-dt * 1.5f); wobble += (m[5] - wobble) * (1 - exp(-dt * 1.8f)); listOf(squash,roll,yaw,pitch,armL,armR,grow,droop,sway,orbs).forEach { it.step(dt) }; squash.value = squash.value.coerceIn(.72f,1.3f); updateFace(n) }
        private fun updateFace(n: Long) { var e = when { statusName == "error" -> 5; n < talkUntil -> 2; n < happyUntil -> 3; n < peekUntil -> 1; statusName == "stopped" -> 0; statusName == "stopping" -> 4; else -> 1 }; if ((e == 1 || e == 2) && n > nextBlink) { blinkUntil = n + 130; nextBlink = n + 2200 + (Math.random() * 3200).toLong() }; val fw = 1.1f * cam.scale; val c = projectLocal(0f,.02f,.8f); val r = projectLocal(.4f,.02f,.8f); val u = projectLocal(0f,.32f,.8f); val unit = fw / 1.1f; val z = projectLocal(.5f,.8f,.25f); val rain = projectLocal(0f,1.12f,0f); face.state = FaceState(c.x,c.y,fw,fw*.6f,(r.x-c.x)/.4f/unit,(r.y-c.y)/.4f/unit,-(u.x-c.x)/.3f/unit,-(u.y-c.y)/.3f/unit,lookX,lookY,e,n < blinkUntil,z.x,z.y,rain.x-fw*.45f,rain.y-fw*.72f) }
        private fun camera() { cam.scale = (w*.29f).coerceIn(90f,118f); val d=7.5f; cam.focal=cam.scale*d/h; val ty=-.78f+(h-54-h/2f)/cam.scale; cam.target=V3(0f,ty,0f); cam.ro=V3(0f,ty+d*sin(.14f),d*cos(.14f)); cam.fw=norm(cam.target-cam.ro); cam.rt=norm(cross(cam.fw,V3(0f,1f,0f))); cam.up=cross(cam.rt,cam.fw) }
        private fun projectLocal(x: Float,y: Float,z: Float): V2 { val q=squash.value; val sx=1/sqrt(max(q,.2f)); var p=V3(x*sx,(y+.78f)*q-.78f,z*sx); p=rotYZ(p,pitch.value); p=rotXZ(p,-yaw.value); p=rotXY(p,roll.value); return project(V3(p.x,p.y+hopY,p.z)) }
        private fun project(p: V3): V2 { val d=p-cam.ro; val z=dot(d,cam.fw); return V2(w/2f+dot(d,cam.rt)/z*cam.focal*h,h/2f-dot(d,cam.up)/z*cam.focal*h) }
        private fun init() { eglD=EGL14.eglGetDisplay(EGL14.EGL_DEFAULT_DISPLAY); check(eglD!=EGL14.EGL_NO_DISPLAY); val v=IntArray(2); check(EGL14.eglInitialize(eglD,v,0,v,1)); val cs=arrayOfNulls<EGLConfig>(1); val count=IntArray(1); check(EGL14.eglChooseConfig(eglD,intArrayOf(EGL14.EGL_RED_SIZE,8,EGL14.EGL_GREEN_SIZE,8,EGL14.EGL_BLUE_SIZE,8,EGL14.EGL_ALPHA_SIZE,8,EGL14.EGL_RENDERABLE_TYPE,EGL14.EGL_OPENGL_ES2_BIT,EGL14.EGL_SURFACE_TYPE,EGL14.EGL_WINDOW_BIT,EGL14.EGL_NONE),0,cs,0,1,count,0)); eglC=EGL14.eglCreateContext(eglD,cs[0],EGL14.EGL_NO_CONTEXT,intArrayOf(EGL14.EGL_CONTEXT_CLIENT_VERSION,2,EGL14.EGL_NONE),0); eglS=EGL14.eglCreateWindowSurface(eglD,cs[0],surface,intArrayOf(EGL14.EGL_NONE),0); check(EGL14.eglMakeCurrent(eglD,eglS,eglS,eglC)); GLES20.glDisable(GLES20.GL_DEPTH_TEST); GLES20.glEnable(GLES20.GL_BLEND); GLES20.glBlendFunc(GLES20.GL_ONE,GLES20.GL_ONE_MINUS_SRC_ALPHA); val vs=shader(GLES20.GL_VERTEX_SHADER,"attribute vec2 aPos; void main(){gl_Position=vec4(aPos,0.0,1.0);}"); val source=this@V4CreatureView.resources.openRawResource(R.raw.v4_creature).use { BufferedReader(InputStreamReader(it)).readText() }; val range=IntArray(2); val precision=IntArray(1); GLES20.glGetShaderPrecisionFormat(GLES20.GL_FRAGMENT_SHADER,GLES20.GL_HIGH_FLOAT,range,0,precision,0); val fs=shader(GLES20.GL_FRAGMENT_SHADER,"precision ${if (precision[0] > 0) "highp" else "mediump"} float;\n$source"); program=GLES20.glCreateProgram(); GLES20.glAttachShader(program,vs); GLES20.glAttachShader(program,fs); GLES20.glLinkProgram(program); val ok=IntArray(1); GLES20.glGetProgramiv(program,GLES20.GL_LINK_STATUS,ok,0); check(ok[0]==GLES20.GL_TRUE){GLES20.glGetProgramInfoLog(program)}; GLES20.glUseProgram(program); gl=ByteBuffer.allocateDirect(24).order(ByteOrder.nativeOrder()).asFloatBuffer().apply { put(floatArrayOf(-1f,-1f,3f,-1f,-1f,3f)); position(0) }; val a=GLES20.glGetAttribLocation(program,"aPos"); GLES20.glEnableVertexAttribArray(a); GLES20.glVertexAttribPointer(a,2,GLES20.GL_FLOAT,false,0,gl ?: error("vertex buffer unavailable")); arrayOf("uRes","uTime","uCamPos","uCamTarget","uFocal","uGround","uBody","uRotA","uRotB","uRotC","uPose","uSprout","uOrbs","uColTop","uColBottom","uColRim","uColLeaf").forEachIndexed { i,n -> uniforms[i]=GLES20.glGetUniformLocation(program,n) }; ready=true }
        private fun shader(type:Int,src:String):Int { val s=GLES20.glCreateShader(type); GLES20.glShaderSource(s,src); GLES20.glCompileShader(s); val ok=IntArray(1); GLES20.glGetShaderiv(s,GLES20.GL_COMPILE_STATUS,ok,0); check(ok[0]==GLES20.GL_TRUE){GLES20.glGetShaderInfoLog(s)}; return s }
        private fun draw() { if(!ready)return; GLES20.glViewport(0,0,w,h); GLES20.glClearColor(0f,0f,0f,0f); GLES20.glClear(GLES20.GL_COLOR_BUFFER_BIT); GLES20.glUniform2f(uniforms[0],w.toFloat(),h.toFloat()); GLES20.glUniform1f(uniforms[1],time); GLES20.glUniform3f(uniforms[2],cam.ro.x,cam.ro.y,cam.ro.z); GLES20.glUniform3f(uniforms[3],cam.target.x,cam.target.y,cam.target.z); GLES20.glUniform1f(uniforms[4],cam.focal); GLES20.glUniform1f(uniforms[5],-.78f); GLES20.glUniform4f(uniforms[6],0f,hopY,squash.value,0f); GLES20.glUniform4f(uniforms[7],cos(roll.value),sin(roll.value),cos(yaw.value),sin(yaw.value)); val leaf=.5f-droop.value; GLES20.glUniform4f(uniforms[8],cos(pitch.value),sin(pitch.value),cos(leaf),sin(leaf)); GLES20.glUniform4f(uniforms[9],cos(armL.value),sin(armL.value),cos(armR.value),sin(armR.value)); GLES20.glUniform4f(uniforms[10],wobble,glow,spin,1f); GLES20.glUniform4f(uniforms[11],max(0f,grow.value),sin(sway.value),cos(sway.value),0f); GLES20.glUniform4f(uniforms[12],max(0f,orbs.value),orb,1.28f,0f); GLES20.glUniform3fv(uniforms[13],1,cols[0],0); GLES20.glUniform3fv(uniforms[14],1,cols[1],0); GLES20.glUniform3fv(uniforms[15],1,cols[2],0); GLES20.glUniform3fv(uniforms[16],1,cols[3],0); GLES20.glDrawArrays(GLES20.GL_TRIANGLES,0,3); EGL14.eglSwapBuffers(eglD,eglS) }
        private fun release() { if(eglD!=EGL14.EGL_NO_DISPLAY){if(eglS!=EGL14.EGL_NO_SURFACE)EGL14.eglDestroySurface(eglD,eglS);if(eglC!=EGL14.EGL_NO_CONTEXT)EGL14.eglDestroyContext(eglD,eglC);EGL14.eglReleaseThread();EGL14.eglTerminate(eglD)} }
    }

    private fun moodColors(name: String): Array<FloatArray> { val values = when (name) { "starting" -> intArrayOf(0xffc98c,0xff896a,0xfff2df,0x58d07a); "running" -> intArrayOf(0xffb56c,0xff5b6b,0xffe9d8,0x48d177); "stopping" -> intArrayOf(0xeab6cb,0xb18adb,0xfbf0ff,0x6cc98a); "error" -> intArrayOf(0xcbd2e2,0x8f9bba,0xf5f7ff,0x8fb59a); else -> intArrayOf(0xc9baff,0x8d79ef,0xf4ebff,0x6cbf88) }; return values.map(::color).toTypedArray() }
    private fun color(v: Int): FloatArray = floatArrayOf(((v shr 16) and 255)/255f,((v shr 8) and 255)/255f,(v and 255)/255f).map { it.toDouble().pow(2.2).toFloat() }.toFloatArray()
    private fun dot(a:V3,b:V3)=a.x*b.x+a.y*b.y+a.z*b.z
    private fun cross(a:V3,b:V3)=V3(a.y*b.z-a.z*b.y,a.z*b.x-a.x*b.z,a.x*b.y-a.y*b.x)
    private fun norm(a:V3):V3{val l=sqrt(dot(a,a)).coerceAtLeast(.0001f);return V3(a.x/l,a.y/l,a.z/l)}
    private fun rotYZ(p:V3,a:Float):V3{val c=cos(a);val s=sin(a);return V3(p.x,c*p.y-s*p.z,s*p.y+c*p.z)}
    private fun rotXZ(p:V3,a:Float):V3{val c=cos(a);val s=sin(a);return V3(c*p.x-s*p.z,p.y,s*p.x+c*p.z)}
    private fun rotXY(p:V3,a:Float):V3{val c=cos(a);val s=sin(a);return V3(c*p.x-s*p.y,s*p.x+c*p.y,p.z)}
}

@Composable
fun V4Creature(status: String, phraseKey: Long, phraseText: String, reducedMotion: Boolean, modifier: Modifier = Modifier, onPoke: (Boolean) -> Unit = {}) {
    AndroidView(modifier = modifier, factory = { V4CreatureView(it, onPoke) }, update = { v -> v.setStatus(status); v.setPhrase(phraseKey, phraseText); v.setReducedMotion(reducedMotion) })
}
